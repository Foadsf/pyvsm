"""Canonical end-to-end tests for Milestones 1-3: core parts, net labels/rails, mirror/clipboard,
DC/Noise sweeps, Pattern Generator, Protocol Decoders, Virtual Terminal, and Docked VSM Debugger."""

from __future__ import annotations

import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine
from pyvsm.engine.capture import TransientRunner
from pyvsm.engine.ngspice_cli import CliNgspiceEngine
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.netlist import NetlistCompiler
from pyvsm.ui.debugger_dock import DebuggerDock, format_hex_dump, parse_intel_hex
from pyvsm.ui.dialogs import DCSweepDialog, NoiseDialog, PickDeviceDialog
from pyvsm.ui.logic_analyser import LogicAnalyserDock
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.protocol_decoders import decode_i2c, decode_spi, decode_uart
from pyvsm.ui.terminal_dock import VirtualTerminalDock


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_mirror_copy_paste_duplicate_and_pick_device_dialog(qapp):
    c = CircuitGraph()
    r1 = c.add_component(K.NPN, (10, 10), ref="Q1")
    before = c.components[r1].world_pins()
    c.mirror_component(r1, "x")
    after = c.components[r1].world_pins()
    assert after["B"] == (12, 10) and before["B"] == (8, 10)
    assert c.components[r1].mirror_x is True
    assert c.to_dict()["components"][0]["mirror_x"] is True

    new_refs, _ = c.duplicate_selection([r1], [], offset=(6, 0))
    assert len(new_refs) == 1 and new_refs[0] == "Q2"
    assert c.components["Q2"].grid_pos == (16, 10)
    assert c.components["Q2"].mirror_x is True

    # Undo restores pre-duplicate state cleanly
    assert c.undo()
    assert "Q2" not in c.components

    dlg = PickDeviceDialog()
    dlg.category_box.setCurrentText("Digital Logic")
    visible = [dlg.list.item(i) for i in range(dlg.list.count()) if not dlg.list.item(i).isHidden()]
    assert len(visible) >= 9
    dlg.search.setText("xor")
    visible_xor = [dlg.list.item(i) for i in range(dlg.list.count()) if not dlg.list.item(i).isHidden()]
    assert len(visible_xor) > 1 and all("XOR" in item.text().upper() for item in visible_xor)     # the kind, then part numbers
    assert visible_xor[0].data(0x0100) == K.XOR2
    dlg.close()


@pytest.mark.ngspice
def test_net_labels_power_rails_ammeter_wattmeter_pushbutton(qapp):
    engine = best_engine()
    assert engine is not None
    c = CircuitGraph()
    # Two separate clusters joined ONLY by POWER_RAIL ("VCC" = 10 V) and NET_LABEL ("LOAD_TOP")
    c.add_component(K.GND, (0, 10), ref="GND1")
    pwr = c.add_component(K.POWER_RAIL, (0, 0), ref="PWR1", params={"rail": "VCC", "voltage": "10", "drive_dc": True})
    pb = c.add_component(K.PUSHBUTTON, (4, 0), ref="PB1", params={"pressed": True})
    am = c.add_component(K.AMMETER, (10, 0), ref="AM1")
    lbl_a = c.add_component(K.NET_LABEL, (14, 0), ref="NET1", params={"label": "LOAD_TOP"})
    c.add_wire(c.components[pwr].pin_world("P"), c.components[pb].pin_world("A"))
    c.add_wire(c.components[pb].pin_world("B"), c.components[am].pin_world("+"))
    c.add_wire(c.components[am].pin_world("-"), c.components[lbl_a].pin_world("P"))

    # Remote load cluster using NET_LABEL ("LOAD_TOP") -> WATTMETER -> 1 kOhm -> GND
    lbl_b = c.add_component(K.NET_LABEL, (30, 0), ref="NET2", params={"label": "LOAD_TOP"})
    wm = c.add_component(K.WATTMETER, (36, 2), ref="WM1")
    r1 = c.add_component(K.RESISTOR, (44, 4), ref="R1", params={"value": "1k"})
    g2 = c.add_component(K.GND, (44, 10), ref="GND2")
    c.add_wire(c.components[lbl_b].pin_world("P"), c.components[wm].pin_world("V+"))
    c.add_wire(c.components[lbl_b].pin_world("P"), c.components[wm].pin_world("I+"))
    c.add_wire(c.components[wm].pin_world("I-"), c.components[r1].pin_world("A"))
    c.add_wire(c.components[r1].pin_world("B"), c.components[g2].pin_world("G"))
    c.add_wire(c.components[wm].pin_world("V-"), c.components[g2].pin_world("G"))

    win = MainWindow(engine=engine, circuit=c)
    win.suppress_dialogs = True
    try:
        win.step()
        # 10 V / 1 kOhm = 10 mA, 10 V * 10 mA = 100 mW
        assert "10" in win.scene._items["AM1"].meter_text and "mA" in win.scene._items["AM1"].meter_text
        assert "100" in win.scene._items["WM1"].meter_text and "mW" in win.scene._items["WM1"].meter_text

        # Release momentary pushbutton -> open circuit (~0 A, ~0 W)
        c.set_param("PB1", "pressed", False, record=False)
        win.step()
        assert "mA" not in win.scene._items["AM1"].meter_text
    finally:
        win.close()


@pytest.mark.ngspice
def test_zener_schottky_nmos_and_current_source_physics():
    engine = best_engine()
    assert engine is not None
    compiler = NetlistCompiler()

    # 1) Current source 2 mA into 1.5 kOhm -> 3.0 V
    c = CircuitGraph()
    i1 = c.add_component(K.I_SOURCE, (0, 0), ref="I1", params={"dc": "2m"})
    r1 = c.add_component(K.RESISTOR, (8, 0), ref="R1", rotation_deg=90, params={"value": "1.5k"})
    g1 = c.add_component(K.GND, (4, 8), ref="GND1")
    # Current flows + -> - inside SPICE I source; route + around the left side to GND so it never crosses -
    c.add_wire(c.components[i1].pin_world("-"), c.components[r1].pin_world("A"))
    c.add_wire_path([c.components[i1].pin_world("+"), (-4, -2), (-4, 8), c.components[g1].pin_world("G")])
    c.add_wire(c.components[r1].pin_world("B"), c.components[g1].pin_world("G"))
    ext = compiler.extract(c)
    res = engine.run_dc_op(compiler.to_spice(c, ext))
    assert res.v(ext.pin_to_node["R1.A"]) == pytest.approx(3.0, abs=1e-3)

    # 2) Zener 5.1 V regulator from 12 V through 1 kOhm
    cz = CircuitGraph()
    v1 = cz.add_component(K.V_SOURCE, (0, 0), ref="V1", params={"dc": "12"})
    rz = cz.add_component(K.RESISTOR, (6, -2), ref="R1", params={"value": "1k"})
    dz = cz.add_component(K.ZENER, (10, 2), ref="D1", rotation_deg=270, params={"bv": "5.1"})
    gz = cz.add_component(K.GND, (4, 8), ref="GND1")
    cz.add_wire(cz.components[v1].pin_world("+"), cz.components[rz].pin_world("A"))
    cz.add_wire(cz.components[rz].pin_world("B"), cz.components[dz].pin_world("K"))
    cz.add_wire(cz.components[dz].pin_world("A"), cz.components[gz].pin_world("G"))
    cz.add_wire(cz.components[v1].pin_world("-"), cz.components[gz].pin_world("G"))
    ext_z = compiler.extract(cz)
    res_z = engine.run_dc_op(compiler.to_spice(cz, ext_z))
    assert 4.9 <= res_z.v(ext_z.pin_to_node["D1.K"]) <= 5.4

    # 3) NMOS 2N7000 low-side switch pulling drain low when Vgs = 5 V
    cm = CircuitGraph()
    vdd = cm.add_component(K.V_SOURCE, (0, 0), ref="V1", params={"dc": "5"})
    vg = cm.add_component(K.V_SOURCE, (0, 10), ref="V2", params={"dc": "5"})
    rd = cm.add_component(K.RESISTOR, (10, -2), ref="R1", rotation_deg=90, params={"value": "1k"})
    m1 = cm.add_component(K.NMOS, (10, 6), ref="M1")
    gm = cm.add_component(K.GND, (-4, 16), ref="GND1")
    cm.add_wire(cm.components[vdd].pin_world("+"), cm.components[rd].pin_world("A"))
    cm.add_wire(cm.components[rd].pin_world("B"), cm.components[m1].pin_world("D"))
    cm.add_wire(cm.components[vg].pin_world("+"), cm.components[m1].pin_world("G"))
    cm.add_wire(cm.components[m1].pin_world("S"), cm.components[gm].pin_world("G"))
    cm.add_wire(cm.components[vdd].pin_world("-"), cm.components[gm].pin_world("G"))
    cm.add_wire(cm.components[vg].pin_world("-"), cm.components[gm].pin_world("G"))
    ext_m = compiler.extract(cm)
    res_m = engine.run_dc_op(compiler.to_spice(cm, ext_m))
    assert res_m.v(ext_m.pin_to_node["M1.D"]) < 0.2


@pytest.mark.ngspice
@pytest.mark.parametrize("kind,a,b,expected", [
    (K.AND2, True, True, 1), (K.AND2, True, False, 0),
    (K.OR2, False, True, 1), (K.OR2, False, False, 0),
    (K.NAND2, True, True, 0), (K.NAND2, True, False, 1),
    (K.NOR2, False, False, 1), (K.NOR2, True, False, 0),
    (K.XOR2, True, False, 1), (K.XOR2, True, True, 0),
])
def test_xspice_logic_gates_truth_table(kind, a, b, expected):
    engine = best_engine()
    assert engine is not None
    c = CircuitGraph()
    c.add_component(K.GND, (0, 10), ref="GND1")
    sa = c.add_component(K.LOGIC_STATE, (0, 0), ref="LS1", params={"high": a})
    sb = c.add_component(K.LOGIC_STATE, (0, 4), ref="LS2", params={"high": b})
    g = c.add_component(kind, (10, 2), ref="U1")
    lp = c.add_component(K.LOGIC_PROBE, (18, 2), ref="LP1")
    c.add_wire(c.components[sa].pin_world("OUT"), c.components[g].pin_world("A"))
    c.add_wire(c.components[sb].pin_world("OUT"), c.components[g].pin_world("B"))
    c.add_wire(c.components[g].pin_world("Y"), c.components[lp].pin_world("IN"))
    compiler = NetlistCompiler()
    ext = compiler.extract(c)
    res = engine.run_transient(compiler.to_spice(c, ext), 1e-6, 10e-6)
    v_out = res.v(ext.pin_to_node["LP1.IN"])
    assert (1 if v_out >= 2.5 else 0) == expected


@pytest.mark.ngspice
def test_real_ngspice_dc_sweep_and_johnson_noise(qapp):
    engine = best_engine()
    assert engine is not None
    # 10 kOhm + 10 kOhm voltage divider -> Vout = 0.5 * Vin; R_th = 5 kOhm -> Johnson noise sqrt(4 k T * 5k) ~ 9.10 nV/rtHz
    c = CircuitGraph()
    v1 = c.add_component(K.V_SOURCE, (0, 0), ref="V1", params={"dc": "5"})
    r1 = c.add_component(K.RESISTOR, (6, -2), ref="R1", params={"value": "10k"})
    r2 = c.add_component(K.RESISTOR, (10, 2), ref="R2", rotation_deg=90, params={"value": "10k"})
    g1 = c.add_component(K.GND, (0, 6), ref="GND1")
    c.add_wire(c.components[v1].pin_world("+"), c.components[r1].pin_world("A"))
    c.add_wire(c.components[r1].pin_world("B"), c.components[r2].pin_world("A"))
    c.add_wire(c.components[v1].pin_world("-"), c.components[g1].pin_world("G"))
    c.add_wire(c.components[r2].pin_world("B"), c.components[g1].pin_world("G"))
    c.add_probe(c.components[r2].pin_world("A"), label="VMID")

    win = MainWindow(engine=engine, circuit=c)
    win.suppress_dialogs = True
    try:
        dc_res = win.run_dc_sweep("V1", 0.0, 10.0, 1.0)
        assert dc_res is not None
        assert len(dc_res.sweep_values) == 11
        assert win.graph.view_mode.currentText() == "DC Sweep"
        assert win.graph._y_active["VMID"][-1] == pytest.approx(5.0, abs=1e-3)

        ext = win.compiler.extract(c)
        mid_node = ext.pin_to_node["R2.A"]
        noise_res = win.run_noise(mid_node, "V1", "dec", 5, 100.0, 1e5)
        assert noise_res is not None
        assert win.graph.view_mode.currentText() == "Noise (V/sqrt(Hz))"
        # Analytic Johnson-Nyquist noise for 5 kOhm at 300.15 K: sqrt(4 * 1.380649e-23 * 300.15 * 5000) ~ 9.10e-9 V/rtHz
        expected_v_rthz = math.sqrt(4.0 * 1.380649e-23 * 300.15 * 5000.0)
        assert noise_res.onoise_spectrum[0] == pytest.approx(expected_v_rthz, rel=0.05)

        # Also check CLI engine DC sweep + Noise
        cli = CliNgspiceEngine()
        if cli.is_available():
            deck = win.compiler.to_spice(c, ext, ac_source="V1")
            cli_dc = cli.run_dc_sweep(deck, "V1", 0.0, 4.0, 1.0)
            assert cli_dc.node_voltages[mid_node][-1] == pytest.approx(2.0, abs=1e-3)
            cli_noise = cli.run_noise(deck, mid_node, "V1", "dec", 5, 100.0, 1e4)
            assert cli_noise.onoise_spectrum[0] == pytest.approx(expected_v_rthz, rel=0.05)

        dc_dlg = DCSweepDialog(c)
        assert dc_dlg.parameters()["source"] == "V1"
        dc_dlg.close()
        n_dlg = NoiseDialog(c, ext.node_names())
        assert n_dlg.parameters()["source"] == "V1"
        n_dlg.close()
    finally:
        win.close()


@pytest.mark.ngspice
def test_pattern_generator_with_logic_analyser(qapp):
    engine = best_engine()
    assert engine is not None
    c = CircuitGraph()
    c.add_component(K.GND, (0, 12), ref="GND1")
    pg = c.add_component(K.PATTERN_GEN, (0, 0), ref="PG1",
                         params={"frequency": "1k", "high": "5", "pattern": "1,5,A,F"})
    la = c.add_component(K.LOGIC_ANALYSER, (12, 4), ref="LA1")
    for bit in range(4):
        c.add_wire(c.components[pg].pin_world(f"D{bit}"), c.components[la].pin_world(f"D{bit}"))
    cap = TransientRunner(engine).run(c, duration_s=0.0038, max_step_s=5e-5)
    t = np.asarray(cap.simulation.time_s)
    ch = {f"D{b}": cap.simulation.node_voltages[cap.extracted.pin_to_node[f"LA1.D{b}"]] for b in range(4)}
    dock = LogicAnalyserDock()
    dock.set_capture("LA1", t, ch)
    bus = dock.bus_values()
    # Sample mid-step at 0.5 ms, 1.5 ms, 2.5 ms, 3.5 ms -> expect 0x01, 0x05, 0x0A, 0x0F
    sampled = [int(bus[int(np.argmin(np.abs(t - ts)))]) for ts in (0.0005, 0.0015, 0.0025, 0.0035)]
    assert sampled == [0x01, 0x05, 0x0A, 0x0F]
    dock.close()


def test_protocol_decoders_uart_spi_i2c_and_terminal_debugger(qapp, tmp_path):
    # 1) Synthesize clean 9600-baud UART waveform for b"OK"
    baud = 9600.0
    bit_t = 1.0 / baud
    dt = bit_t / 10.0
    samples = [5.0] * 15  # idle high
    for byte_val in b"OK":
        samples += [0.0] * 10  # start bit
        for b in range(8):
            samples += [5.0 if (byte_val >> b) & 1 else 0.0] * 10
        samples += [5.0] * 15  # stop bit + inter-frame idle
    t_uart = np.arange(len(samples)) * dt
    frames = decode_uart(t_uart, np.asarray(samples), baud=baud)
    assert bytes(f["byte"] for f in frames) == b"OK"
    assert all(f["framing_ok"] for f in frames)

    term = VirtualTerminalDock()
    decoded = term.decode_waveform(t_uart, np.asarray(samples), baud=baud)
    assert decoded == b"OK"
    assert "OK" in term.output.toPlainText()
    term.hex_mode.setChecked(True)
    assert "4F 4B" in term.output.toPlainText()
    sent = []
    term.tx_submitted.connect(sent.append)
    term.input_edit.setText("AT")
    term.send_btn.click()
    assert sent == [b"AT\r\n"]
    term.close()

    # 2) SPI waveform for MOSI=0xA5, MISO=0x3C
    sck, mosi, miso, cs = [0.0], [0.0], [0.0], [5.0]
    for b in range(7, -1, -1):
        m_o = 5.0 if (0xA5 >> b) & 1 else 0.0
        m_i = 5.0 if (0x3C >> b) & 1 else 0.0
        sck += [0.0, 5.0, 0.0]
        mosi += [m_o, m_o, m_o]
        miso += [m_i, m_i, m_i]
        cs += [0.0, 0.0, 0.0]
    sck.append(0.0); mosi.append(0.0); miso.append(0.0); cs.append(5.0)
    t_spi = np.arange(len(sck)) * 1e-6
    spi_frames = decode_spi(t_spi, np.asarray(sck), np.asarray(mosi), np.asarray(miso), np.asarray(cs))
    assert len(spi_frames) == 1 and spi_frames[0]["mosi"] == 0xA5 and spi_frames[0]["miso"] == 0x3C

    # 3) I2C waveform: START, addr 0x40 W (0x80) + ACK, data 0x5A + ACK, STOP
    scl, sda = [5.0, 5.0], [5.0, 0.0]  # START (SDA falls while SCL high)
    scl.append(0.0); sda.append(0.0)
    for byte_bits in ([1, 0, 0, 0, 0, 0, 0, 0, 0], [0, 1, 0, 1, 1, 0, 1, 0, 0]):  # 0x40<<1|W + ACK, 0x5A + ACK
        for bit in byte_bits:
            v = 5.0 if bit else 0.0
            scl += [0.0, 5.0, 0.0]
            sda += [v, v, v]
    scl += [5.0, 5.0]; sda += [0.0, 5.0]  # STOP (SDA rises while SCL high)
    t_i2c = np.arange(len(scl)) * 1e-6
    i2c_ev = decode_i2c(t_i2c, np.asarray(scl), np.asarray(sda))
    assert [e["event"] for e in i2c_ev] == ["START", "ADDR", "DATA", "STOP"]
    assert i2c_ev[1]["addr"] == 0x40 and i2c_ev[1]["rw"] == "W" and i2c_ev[1]["ack"] is True
    assert i2c_ev[2]["data"] == 0x5A and i2c_ev[2]["ack"] is True

    la = LogicAnalyserDock()
    la.set_capture("LA1", t_i2c, {"D0": scl, "D1": sda})
    la.protocol_box.setCurrentText("I2C (D0=SCL, D1=SDA)")
    assert "0x40:W:ACK" in la.readout.text() and "0x5A:ACK" in la.readout.text()
    la.close()

    # 4) DebuggerDock HEX parser, dump, watch, and change highlight
    hex_path = tmp_path / "fw.hex"
    hex_path.write_text(":040000000C94340026\n:00000001FF\n", encoding="ascii")
    mem = parse_intel_hex(hex_path)
    assert mem == {0: 0x0C, 1: 0x94, 2: 0x34, 3: 0x00}
    assert "0C 94 34 00" in format_hex_dump(mem)

    dbg = DebuggerDock()
    assert dbg.load_firmware_hex(hex_path) == 4
    dbg.add_watch("VOUT")
    dbg.update_state(summary="ATMEGA328P", pin_rows=[("PB5", "n1", "0 V", "LOW")], values={"VOUT": "0 V"})
    dbg.update_state(summary="ATMEGA328P", pin_rows=[("PB5", "n1", "5 V", "HIGH")], values={"VOUT": "5 V"})
    assert dbg.watch_table.item(0, 1).text() == "5 V"
    out_mem = tmp_path / "mem.txt"
    dbg.export_memory(out_mem)
    assert "0x0000:" in out_mem.read_text(encoding="utf-8")
    dbg.close()
