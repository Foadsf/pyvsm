"""End-to-end tests for PyVSM Wave 3 flagship parity: 8051 & MicroPython MCUs, I2C peripheral suite,
custom SPICE .subckt, interactive Keypad/DIP/H-Bridge/Sensors, auto-wire-split, Title Block & Notes,
Current Flow Arrows, Temperature Sweep, Bode Margins, Math Traces, Scripting Console, Library & Shortcuts."""

from __future__ import annotations

import math
import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine, run_temperature_sweep
from pyvsm.mcu.mcs51_core import MCS51Core
from pyvsm.mcu.pyboard_core import PyBoardCore
from pyvsm.model import SPECS, CircuitGraph, ComponentKind as K
from pyvsm.model.demos import mechatronics_bench
from pyvsm.netlist import NetlistCompiler
from pyvsm.peripherals import (ADS1115, BME280, DS1307, EEPROM24C256, I2CPeripheralBus, MCP23017)
from pyvsm.ui.dialogs import KeyboardShortcutsDialog, LibraryManagerDialog
from pyvsm.ui.graph_dock import compute_bode_margins
from pyvsm.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_mcs51_8051_core_instruction_execution_and_uart():
    core = MCS51Core()
    # Program: MOV A,#0x55 (74 55); MOV P1,A (F5 90); CPL P1.0 (B2 90); MOV SBUF,#'A' (75 99 41); SJMP -2 (80 FE)
    code = bytes([0x74, 0x55, 0xF5, 0x90, 0xB2, 0x90, 0x75, 0x99, 0x41, 0x80, 0xFE])
    core.load_binary(code)
    core.run_cycles(10)
    regs = core.registers()
    assert regs["ACC"] == 0x55
    assert regs["P1"] == 0x54  # 0x55 with bit 0 complemented -> 0x54
    assert core.port_outputs()["P1_0"] == 0
    assert core.port_outputs()["P1_2"] == 1
    assert bytes(core.uart_tx) == b"A"


def test_pyboard_micropython_core():
    pb = PyBoardCore(
        script=(
            "pins['D0'] = 1 if adc['ADC0'] > 2.0 else 0\n"
            "pins['D1'] = 0 if pins['D0'] else 1\n"
            "uart_write(f'V={adc[\"ADC0\"]:.1f}\\n')\n"
        ),
        v_high=3.3,
    )
    out_hi = pb.step(0.01, adc={"ADC0": 3.1})
    assert out_hi["D0"] == pytest.approx(3.3)
    assert out_hi["D1"] == pytest.approx(0.0)
    assert b"V=3.1" in bytes(pb.uart_tx)
    out_lo = pb.step(0.02, adc={"ADC0": 1.0})
    assert out_lo["D0"] == pytest.approx(0.0)
    assert out_lo["D1"] == pytest.approx(3.3)


def test_i2c_peripheral_suite_ds1307_bme280_ads1115_mcp23017_eeprom():
    bus = I2CPeripheralBus()
    rtc = DS1307()
    bme = BME280(temp_c=24.5, pressure_hpa=1012.0, humidity_pct=50.0)
    adc = ADS1115()
    gpio = MCP23017()
    eep = EEPROM24C256()

    bus.attach(DS1307.DEFAULT_ADDR, rtc)
    bus.attach(BME280.DEFAULT_ADDR, bme)
    bus.attach(ADS1115.DEFAULT_ADDR, adc)
    bus.attach(MCP23017.DEFAULT_ADDR, gpio)
    bus.attach(EEPROM24C256.DEFAULT_ADDR, eep)
    assert bus.scan() == [0x20, 0x48, 0x50, 0x68, 0x76]

    # DS1307 tick + read
    rtc.set_datetime(2026, 12, 27, 23, 59, 58)
    rtc.tick_seconds(5)
    raw_t = bus.write_read(0x68, bytes([0x00]), 3)
    assert raw_t == bytes([0x03, 0x00, 0x00])  # 00:00:03 BCD

    # BME280 chip ID 0x60 & non-zero pressure/temp/hum bytes
    assert bus.write_read(0x76, bytes([0xD0]), 1) == bytes([0x60])
    raw_env = bus.write_read(0x76, bytes([0xF7]), 8)
    assert raw_env is not None and len(raw_env) == 8 and any(raw_env)

    # ADS1115 AIN0 single-ended (MUX=100, PGA=001 +/-4.096 V)
    adc.ain[0] = 2.048
    bus.write(0x48, bytes([0x01, 0xC2, 0x83]))  # MUX=4 (AIN0), PGA=1 (4.096V)
    raw_adc = bus.write_read(0x48, bytes([0x00]), 2)
    val = int.from_bytes(raw_adc, "big", signed=True)
    assert abs(val - 16384) <= 2

    # MCP23017 set PORTA lower nibble as output, write 0x0A, read back with upper nibble input 0x50
    gpio.ext_a = 0x50
    bus.write(0x20, bytes([0x00, 0xF0]))  # IODIRA
    bus.write(0x20, bytes([0x12, 0x0A]))  # GPIOA
    assert bus.write_read(0x20, bytes([0x12]), 1) == bytes([0x5A])

    # 24C256 16-bit write & read
    bus.write(0x50, bytes([0x01, 0x20]) + b"PyVSM-24C256")
    assert bus.write_read(0x50, bytes([0x01, 0x20]), 12) == b"PyVSM-24C256"


def test_sensors_hbridge_subckt_keypad_dip_and_auto_wire_split():
    eng = best_engine()
    assert eng is not None
    compiler = NetlistCompiler()

    # 1. Mechatronics bench (L293D H-Bridge + Motor + TMP36 at 35 C -> 0.85 V)
    bench = mechatronics_bench()
    ext = compiler.extract(bench)
    assert not ext.has_errors
    res = eng.run_dc_op(compiler.to_spice(bench, ext))
    assert res.v(ext.pin_to_node["SENS1.OUT"]) == pytest.approx(0.85, abs=0.02)
    v_o1 = res.v(ext.pin_to_node["HB1.OUT1"])
    v_o2 = res.v(ext.pin_to_node["HB1.OUT2"])
    assert v_o1 > 8.5 and v_o2 < 2.0 and (v_o1 - v_o2) > 7.0

    # 2. Custom SPICE_SUBCKT divider (2:1 attenuator)
    c_sub = CircuitGraph()
    c_sub.add_component(K.V_SOURCE, (0, 2), params={"dc": "10"})
    c_sub.add_component(K.SPICE_SUBCKT, (10, 2), params={
        "subckt_name": "DIV2",
        "definition": ".subckt DIV2 p1 p2 p3 p4\nRa p1 p3 1k\nRb p3 p2 1k\nRc p4 p2 10k\n.ends DIV2",
    })
    c_sub.add_component(K.GND, (0, 6))
    # V1+ (0,0), V1- (0,4); X1 P1(6,0) P2(6,4) P3(14,0) P4(14,4)
    c_sub.add_wire_path([(0, 0), (6, 0)])
    c_sub.add_wire_path([(0, 4), (6, 4)])
    c_sub.add_wire_path([(0, 4), (0, 6)])
    ext_s = compiler.extract(c_sub)
    assert not ext_s.has_errors
    res_s = eng.run_dc_op(compiler.to_spice(c_sub, ext_s))
    assert res_s.v(ext_s.pin_to_node["X1.P3"]) == pytest.approx(5.0, abs=0.05)

    # 3. Auto-wire-split when placing a 2-pin resistor onto an existing wire
    c_ws = CircuitGraph()
    c_ws.add_wire((0, 0), (12, 0))
    assert len(c_ws.wires) == 1
    c_ws.add_component(K.RESISTOR, (6, 0), auto_split_wire=True)  # pins at (4,0) and (8,0)
    assert len(c_ws.wires) == 2
    segs = sorted((w.start, w.end) for w in c_ws.wires.values())
    assert segs == [((0, 0), (4, 0)), ((8, 0), (12, 0))]

    # 4. LDR resistance drops at higher lux
    c_ldr = CircuitGraph()
    c_ldr.add_component(K.V_SOURCE, (0, 2), params={"dc": "5"})
    c_ldr.add_component(K.RESISTOR, (6, 0), params={"value": "10k"})
    c_ldr.add_component(K.LDR, (10, 2), 90, {"lux": "10"})
    c_ldr.add_component(K.GND, (10, 6))
    c_ldr.add_wire_path([(0, 0), (4, 0)])
    c_ldr.add_wire_path([(8, 0), (10, 0)])
    c_ldr.add_wire_path([(10, 4), (10, 6)])
    c_ldr.add_wire_path([(0, 4), (0, 6), (10, 6)])
    ext_l = compiler.extract(c_ldr)
    v_dark = eng.run_dc_op(compiler.to_spice(c_ldr, ext_l)).v(ext_l.pin_to_node["LDR1.A"])
    c_ldr.set_param("LDR1", "lux", "1000")
    v_bright = eng.run_dc_op(compiler.to_spice(c_ldr, ext_l)).v(ext_l.pin_to_node["LDR1.A"])
    assert v_dark > v_bright + 1.5

    # 5. Keypad 4x4 & DIP switch 4
    c_kp = CircuitGraph()
    c_kp.add_component(K.V_SOURCE, (0, 2), params={"dc": "5"})
    c_kp.add_component(K.KEYPAD_4X4, (12, 4), params={"pressed_key": "5"})  # R1 -> C1
    c_kp.add_component(K.RESISTOR, (11, 12), 90, {"value": "1k"})
    c_kp.add_component(K.GND, (11, 16))
    # KP1 R1 at (6,3), C1 at (11,10); R1 A(11,10) B(11,14)
    c_kp.add_wire_path([(0, 0), (0, 3), (6, 3)])
    c_kp.add_wire_path([(11, 14), (11, 16)])
    c_kp.add_wire_path([(0, 4), (0, 16), (11, 16)])
    ext_k = compiler.extract(c_kp)
    assert not ext_k.has_errors
    v_c1 = eng.run_dc_op(compiler.to_spice(c_kp, ext_k)).v(ext_k.pin_to_node["KP1.C1"])
    assert v_c1 > 4.5


def test_temperature_sweep_thermal_diode_drift_and_bode_margins():
    eng = best_engine()
    assert eng is not None

    # Diode + 1k resistor DC sweep at -40, 25, 125 C -> diode forward voltage drops with rising temp
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (0, 2), params={"dc": "5"})
    c.add_component(K.RESISTOR, (6, 0), params={"value": "1k"})
    c.add_component(K.DIODE, (10, 2), 90)
    c.add_component(K.GND, (10, 6))
    c.add_wire_path([(0, 0), (4, 0)])
    c.add_wire_path([(8, 0), (10, 0)])
    c.add_wire_path([(10, 4), (10, 6)])
    c.add_wire_path([(0, 4), (0, 6), (10, 6)])
    c.add_probe((10, 0), "VOUT")
    t_res = run_temperature_sweep(eng, c, temps_c=[-40.0, 25.0, 125.0], analysis="dc",
                                  source="V1", v_start=1.0, v_stop=5.0, v_step=1.0)
    assert len(t_res.curves) == 3
    vf_cold = t_res.curves["T=-40 C"][1][-1]
    vf_room = t_res.curves["T=25 C"][1][-1]
    vf_hot = t_res.curves["T=125 C"][1][-1]
    assert vf_cold > vf_room > vf_hot

    # Bode -3 dB cutoff on analytical 1st-order RC filter (fc = 1591.5 Hz)
    f = np.logspace(1, 6, 500)
    w = 2 * np.pi * f
    H = 1.0 / (1.0 + 1j * w * 1e3 * 100e-9)
    margins = compute_bode_margins(f, 20 * np.log10(np.abs(H)), np.degrees(np.angle(H)))
    assert 1500.0 < margins["fc_hz"] < 1680.0
    assert math.isfinite(margins["peak_db"])


def test_mainwindow_wave3_console_library_shortcuts_notes_math(qapp, tmp_path):
    win = MainWindow()
    win.suppress_dialogs = True
    try:
        # 1. Mechatronics demo with Title Block, Note, OP badges, Current Flow Arrows
        win.load_demo("Mechatronics Bench (L293D H-Bridge + Motor + TMP36)")
        win.scene.set_show_title_block(True)
        assert len(win.scene._title_block_items) >= 4
        assert len(win.scene._note_items) >= 1
        win.run_dc_op()

        # 2. Voltage Divider current flow arrows
        win.load_demo("Voltage Divider")
        win.run_dc_op()
        assert len(win.scene._flow_arrows) >= 2

        # 3. Graph Math Expression Trace
        t = [0.0, 0.001, 0.002, 0.003]
        win.graph.set_data(t, {"VIN": [5.0, 5.0, 5.0, 5.0], "VOUT": [2.5, 2.5, 2.5, 2.5]})
        mname = win.graph.add_math_trace("VIN - VOUT")
        assert mname in win.graph._traces
        assert list(win.graph._traces[mname]) == pytest.approx([2.5, 2.5, 2.5, 2.5])

        # 4. Python / SPICE Scripting Console executes live against circuit
        ok, out = win.script_console.run_script("print('NUM_COMPS', len(circuit.components))")
        assert ok is True
        assert f"NUM_COMPS {len(win.circuit.components)}" in out

        # 5. Library Manager & Keyboard Shortcuts dialogs populate cleanly
        lib_dlg = LibraryManagerDialog(win)
        assert lib_dlg.table.rowCount() == len(SPECS) == 115
        assert lib_dlg.tabs.count() == 3
        sc_dlg = KeyboardShortcutsDialog(win.actions(), win)
        assert sc_dlg.table.rowCount() >= 25

        # 6. Recent projects recorded on save
        proj = tmp_path / "recent_demo.json"
        win.save_project(proj)
        assert str(proj.resolve()) in win._recent_files

        # 7. Multi-sheet tabs: add second sheet, place STM32 + OLED + CAN, switch back and forth
        idx2 = win.add_sheet("SUBSHEET_MCU")
        assert win.sheet_tabs.count() == 2 and idx2 == 1
        assert len(win.circuit.components) == 0
        win.circuit.add_component(K.STM32F407, (10, 10), params={"pa_odr": "5"})
        win.circuit.add_component(K.OLED_128X64, (28, 10))
        win.circuit.add_component(K.CAN_TRANSCEIVER, (10, 26))
        win.circuit.add_component(K.MSP430G2553, (28, 26))
        win.circuit.add_component(K.GND, (4, 10))
        assert len(win.circuit.components) == 5
        win.sheet_tabs.setCurrentIndex(0)
        assert len(win.circuit.components) >= 3

        # 8. Click-to-highlight whole electrical net
        first_wire = next(iter(win.circuit.wires))
        net_info = win.scene.highlight_net_for_wire(first_wire)
        assert net_info.startswith("Net ")

        # 9. CAN / LIN Bus Analyzer dock TX, fault injection, and Vector ASC export
        win.can_analyzer.id_edit.setText("0x245")
        win.can_analyzer.data_edit.setText("11 22 33 44")
        row = win.can_analyzer.send_from_inputs()
        assert row is not None and row.arb_id == 0x245 and row.data == b"\x11\x22\x33\x44"
        win.can_analyzer.inject_error()
        asc = win.can_analyzer.export_asc(tmp_path / "bus.asc")
        assert asc.exists() and "245" in asc.read_text(encoding="utf-8")
    finally:
        win.close()


def test_wave5_multisheet_persistence_live_silicon_and_servo(qapp, tmp_path):
    win = MainWindow()
    win.suppress_dialogs = True
    try:
        # 1. Multi-sheet save & reload round-trip + sheet_header tracking
        win.load_demo("Voltage Divider")
        root_count = len(win.circuit.components)
        idx2 = win.add_sheet("SUB_SILICON")
        assert idx2 == 1 and win.sheet_tabs.count() == 2
        assert win.sheet_header.text().startswith("SUB_SILICON")
        win.circuit.add_component(K.PYBOARD, (10, 10), params={
            "script": "pins['D0'] = 1; pins['D2'] = 1; uart_write('PB_OK\\n')"
        })
        win.circuit.add_component(K.GND, (4, 16))
        ms_file = tmp_path / "multi_sheet.json"
        win.save_project(ms_file)

        win.new_project()
        assert win.sheet_tabs.count() == 1
        assert win.sheet_header.text().startswith("ROOT SHEET 1")

        win.open_project(ms_file)
        assert win.sheet_tabs.count() == 2
        assert win.sheet_tabs.tabText(1) == "SUB_SILICON"
        assert len(win.circuit.components) == root_count
        win.sheet_tabs.setCurrentIndex(1)
        assert win.sheet_header.text().startswith("SUB_SILICON")
        assert any(c.kind == K.PYBOARD for c in win.circuit.components.values())

        # 2. The PyBoard on the second sheet runs with the circuit: pins, terminal and debugger follow it
        win.debugger.setVisible(True)
        win.show()
        win.step()
        pb = next(c.ref for c in win.circuit.components.values() if c.kind == K.PYBOARD)
        nodes, volts = win.coordinator.extracted.pin_to_node, win.coordinator.latest_node_voltages
        assert volts[nodes[f"{pb}.D0"]] < 0.1               # no supply connected, so no high level
        assert "PB_OK" in win.terminal.output.toPlainText()
        assert win.debugger.reg_table.rowCount() >= 8

        # 3. Live built-in 8051 core populates CPU Registers + IRAM hex dump
        win.new_project()
        cpu = win.circuit.components[win.circuit.add_component(K.AT89C51, (10, 10), params={"p1_latch": "170"})]
        win.circuit.add_component(K.GND, cpu.pin_world("GND"))
        win.circuit.add_component(K.POWER_RAIL, cpu.pin_world("VCC"), params={"drive_dc": True, "voltage": "5"})
        win.debugger.show()
        win.step()
        nodes, volts = win.coordinator.extracted.pin_to_node, win.coordinator.latest_node_voltages
        assert [volts[nodes[f"{cpu.ref}.P1_{k}"]] > 2.5 for k in range(6)] == [False, True] * 3
        assert win.debugger.reg_table.rowCount() >= 5
        assert "RAM/ROM snapshot:" in win.debugger.mem_info.text()

        # 4. Live Servo PWM pulse width -> horn angle (50 Hz, 7.5% duty = 1.5 ms -> 90 deg)
        win.new_project()
        win.circuit.add_component(K.SIGNAL_GEN, (4, 8), params={
            "waveform": "SQUARE", "amplitude": "2.5", "offset": "2.5", "frequency": "50", "duty": "7.5"
        })
        srv_ref = win.circuit.add_component(K.SERVO_MOTOR, (18, 8), params={"angle_deg": "0"})
        win.circuit.add_component(K.V_SOURCE, (10, 12), params={"dc": "5"})
        win.circuit.add_component(K.GND, (10, 16))
        win.circuit.add_wire_path([(8, 7), (8, 6), (14, 6)])
        win.circuit.add_wire_path([(10, 10), (10, 8), (14, 8)])
        win.circuit.add_wire_path([(8, 9), (8, 16), (10, 16)])
        win.circuit.add_wire_path([(14, 10), (14, 16), (10, 16)])
        win.circuit.add_wire_path([(10, 14), (10, 16)])
        from pyvsm.engine import SimulationCoordinator
        eng = best_engine()
        comp = NetlistCompiler()
        ext = comp.extract(win.circuit)
        assert not ext.has_errors, ext.diagnostics
        deck = comp.to_spice(win.circuit, ext)
        sim = eng.run_transient(deck, t_stop=0.060, t_step=1e-4)
        win.coordinator = SimulationCoordinator(eng)
        win.coordinator.publish_capture(win.circuit, sim, ext, deck=deck)
        win._update_counter_and_protocols()
        srv_item = win.scene._items[srv_ref]
        assert 80.0 <= srv_item.servo_angle <= 100.0
    finally:
        win.close()
