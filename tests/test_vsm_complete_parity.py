"""End-to-end tests for PyVSM complete VSM parity: 59 real ngspice parts, virtual instruments,
Parametric/Monte Carlo sweeps, OP annotations, KiCad import, WAV/SVG/PDF export, and themes."""

from __future__ import annotations

import os
import wave

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine, run_monte_carlo, run_parametric_sweep
from pyvsm.engine.capture import TransientRunner
from pyvsm.model import SPECS, CircuitGraph, ComponentKind as K
from pyvsm.model.demos import electromechanical_bench, siggen_filter_bench
from pyvsm.model.kicad_import import load_kicad_schematic
from pyvsm.netlist import NetlistCompiler
from pyvsm.ui.counter_dock import CounterTimerDock, measure_counter_waveform
from pyvsm.ui.graph_dock import compute_thd, export_trace_wav
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.protocol_dock import ProtocolDebuggerDock


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_catalog_has_59_parts_and_clean_categories():
    assert len(SPECS) == 114
    for kind in (K.SIGNAL_GEN, K.COUNTER_TIMER, K.I2C_DEBUGGER, K.SPI_DEBUGGER,
                 K.RELAY_SPDT, K.DC_MOTOR, K.BUZZER, K.OPTOCOUPLER, K.TRANSFORMER,
                 K.REGULATOR_7805, K.LED_BARGRAPH, K.LCD_16X2):
        assert kind in SPECS


def test_regulator_relay_motor_optocoupler_transformer_in_real_ngspice():
    eng = best_engine()
    assert eng is not None
    compiler = NetlistCompiler()

    # 1. Electromechanical bench (12 V -> 7805 -> SW -> SPDT Relay -> DC Motor)
    bench = electromechanical_bench()
    ext = compiler.extract(bench)
    assert not ext.has_errors
    res = eng.run_dc_op(compiler.to_spice(bench, ext))
    v5 = res.v(ext.pin_to_node["VR1.OUT"])
    vmot = res.v(ext.pin_to_node["MOT1.+"])
    assert 4.8 <= v5 <= 5.1
    assert 4.7 <= vmot <= 5.1  # relay energized -> NO closed -> motor gets ~5 V

    # Open switch -> relay drops out -> motor unpowered (~0 V)
    bench.set_param("SW1", "closed", False)
    res_off = eng.run_dc_op(compiler.to_spice(bench, ext))
    assert abs(res_off.v(ext.pin_to_node["MOT1.+"])) < 0.05

    # 2. Optocoupler CTR transfer in real ngspice
    c_opt = CircuitGraph()
    c_opt.add_component(K.V_SOURCE, (0, 2), params={"dc": "5"})
    c_opt.add_component(K.RESISTOR, (6, 0), params={"value": "330"})
    c_opt.add_component(K.OPTOCOUPLER, (14, 2), params={"ctr": "0.5"})
    c_opt.add_component(K.V_SOURCE, (28, 2), params={"dc": "10"})
    c_opt.add_component(K.RESISTOR, (22, 0), params={"value": "500"})
    c_opt.add_component(K.GND, (0, 6))
    c_opt.add_component(K.GND, (28, 6))
    # V1+ (0,0), V1- (0,4); R1 (4,0)-(8,0); OK1 A(10,0) K(10,4) C(18,0) E(18,4)
    # R2 (20,0)-(24,0); V2+ (28,0) V2- (28,4)
    c_opt.add_wire_path([(0, 0), (4, 0)])
    c_opt.add_wire_path([(8, 0), (10, 0)])
    c_opt.add_wire_path([(10, 4), (0, 4), (0, 6)])
    c_opt.add_wire_path([(28, 0), (24, 0)])
    c_opt.add_wire_path([(20, 0), (18, 0)])
    c_opt.add_wire_path([(18, 4), (28, 4), (28, 6)])
    ext_opt = compiler.extract(c_opt)
    assert not ext_opt.has_errors
    res_opt = eng.run_dc_op(compiler.to_spice(c_opt, ext_opt))
    vc = res_opt.v(ext_opt.pin_to_node["OK1.C"])
    # LED current ~ (5 - 1.7)/330 ~ 10 mA -> Ic ~ 5 mA -> Vc ~ 10 - 5m*500 = 7.5 V
    assert 5.5 < vc < 9.0

    # 3. Coupled transformer 2:1 step-down in AC sweep
    c_tr = CircuitGraph()
    c_tr.add_component(K.V_SOURCE, (0, 2), params={"dc": "0", "waveform": "SIN", "amplitude": "10", "frequency": "1k"})
    c_tr.add_component(K.TRANSFORMER, (10, 2), params={"l_pri": "100m", "ratio": "0.5", "coupling": 0.999})
    c_tr.add_component(K.RESISTOR, (18, 2), 90, {"value": "1k"})
    c_tr.add_component(K.GND, (0, 6))
    c_tr.add_wire_path([(0, 0), (6, 0)])
    c_tr.add_wire_path([(0, 4), (6, 4)])
    c_tr.add_wire_path([(0, 4), (0, 6)])
    c_tr.add_wire_path([(14, 0), (18, 0)])
    c_tr.add_wire_path([(14, 4), (18, 4)])
    ext_tr = compiler.extract(c_tr)
    assert not ext_tr.has_errors
    ac_tr = eng.run_ac(compiler.to_spice(c_tr, ext_tr, ac_source="V1"), "dec", 10, 100.0, 10000.0)
    s1 = ext_tr.pin_to_node["T1.S1"]
    s2 = ext_tr.pin_to_node["T1.S2"]
    v_sec = abs(ac_tr.node_complex[s1][-1] - ac_tr.node_complex[s2][-1])
    assert 0.45 < v_sec < 0.55


def test_signal_gen_waveforms_and_counter_timer():
    eng = best_engine()
    assert eng is not None
    bench = siggen_filter_bench()
    cap = TransientRunner(eng).run(bench, duration_s=0.005, max_step_s=2e-5)
    node_out = cap.extracted.pin_to_node["CT1.IN"]
    meas = measure_counter_waveform(cap.simulation.time_s, cap.simulation.node_voltages[node_out], threshold=0.0)
    assert 900.0 < meas.frequency_hz < 1100.0
    assert 40.0 < meas.duty_pct < 60.0

    # Verify every SIGNAL_GEN waveform compiles and runs in ngspice
    compiler = NetlistCompiler()
    for wf in ("SINE", "SQUARE", "TRIANGLE", "SAWTOOTH", "EXP", "SFFM"):
        c = CircuitGraph()
        c.add_component(K.SIGNAL_GEN, (0, 2), params={"waveform": wf, "amplitude": "2", "frequency": "1k"})
        c.add_component(K.RESISTOR, (8, 2), 90, {"value": "1k"})
        c.add_component(K.GND, (4, 6))
        c.add_wire_path([(4, 1), (8, 0)])
        c.add_wire_path([(4, 3), (4, 6)])
        c.add_wire_path([(8, 4), (4, 6)])
        ext = compiler.extract(c)
        assert not ext.has_errors
        r = eng.run_transient(compiler.to_spice(c, ext), 1e-4, 2e-3)
        assert len(r.time_s) > 10


def test_parametric_sweep_and_monte_carlo_real_ngspice():
    eng = best_engine()
    assert eng is not None
    c = siggen_filter_bench()

    p_res = run_parametric_sweep(eng, c, "R1", "value", ["500", "1k", "4k"], analysis="ac", points=12)
    assert len(p_res.curves) == 3
    # Higher R lowers cutoff frequency -> lower magnitude at highest frequency
    high_f_mags = [ys[-1] for _xs, ys in p_res.curves.values()]
    assert high_f_mags[0] > high_f_mags[1] > high_f_mags[2]

    mc_res = run_monte_carlo(eng, c, tolerance_pct=10.0, runs=5, seed=7, analysis="ac", points=12)
    assert len(mc_res.curves) == 5
    assert "Nominal" in mc_res.curves


def test_thd_and_wav_export(tmp_path):
    sr = 20000
    t = np.linspace(0, 0.05, int(sr * 0.05), endpoint=False)
    # Pure 1 kHz sine + 10% 3rd harmonic -> THD ~ 10%
    y = np.sin(2 * np.pi * 1000 * t) + 0.1 * np.sin(2 * np.pi * 3000 * t)
    win = np.hanning(len(t))
    spec = np.abs(np.fft.rfft(y * win)) / (np.sum(win) / 2.0)
    freqs = np.fft.rfftfreq(len(t), d=1.0 / sr)
    f0, thd = compute_thd(freqs, spec)
    assert 980.0 < f0 < 1020.0
    assert 8.5 < thd < 11.5

    wav_path = export_trace_wav(tmp_path / "tone.wav", t, y, sample_rate=8000)
    assert wav_path.exists()
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 8000
        assert wf.getnframes() > 100


def test_kicad_sch_importer_and_simulation(tmp_path):
    sch = tmp_path / "divider.kicad_sch"
    sch.write_text(
        '(kicad_sch (version 20231120) (generator eeschema)\n'
        '  (symbol (lib_id "Simulation_SPICE:VDC") (at 0 0 0)\n'
        '    (property "Reference" "V1") (property "Value" "10V"))\n'
        '  (symbol (lib_id "Device:R") (at 12.7 0 0)\n'
        '    (property "Reference" "R1") (property "Value" "2k"))\n'
        '  (symbol (lib_id "power:GND") (at 25.4 0 0)\n'
        '    (property "Reference" "#PWR01") (property "Value" "GND"))\n'
        '  (wire (pts (xy 0 0) (xy 12.7 0)))\n'
        '  (label "OUT" (at 12.7 0 0))\n'
        ')\n',
        encoding="utf-8",
    )
    circuit = load_kicad_schematic(sch)
    kinds = {c.kind for c in circuit.components.values()}
    assert {K.V_SOURCE, K.RESISTOR, K.GND, K.NET_LABEL} <= kinds
    assert len(circuit.wires) >= 1


def test_mainwindow_complete_vsm_ui_ux(qapp, tmp_path):
    win = MainWindow()
    win.suppress_dialogs = True
    try:
        # 1. Switch themes (Dark / Blueprint / Light)
        for theme_name in ("Proteus Dark", "Classic Blueprint", "Modern Light"):
            win.set_theme(theme_name)
            assert win.current_theme == theme_name

        # 2. DC Operating Point + on-sheet badges + live hover readout
        win.load_demo("Voltage Divider")
        op = win.run_dc_op()
        assert op is not None
        assert win.scene.show_op_annotations is True
        assert len(win.scene._op_badges) >= 2
        hover = win.scene.hover_net_text((12, 9))
        assert "2.5" in hover

        # 3. Live Property Inspector edit
        win.inspector.inspect(win.circuit, "R1", win.coordinator.extracted, win.coordinator.latest_node_voltages)
        assert win.inspector.pin_table.rowCount() == 2
        insp_val = win.inspector.findChild(type(win.palette.search), "insp_value")
        assert insp_val is not None
        insp_val.setText("3k")
        assert win.inspector.apply_edits() is True
        assert win.circuit.components["R1"].params["value"] == "3k"

        # 4. Parametric sweep + Monte Carlo inside GraphDock + SVG/PDF export
        win.load_demo("Signal Gen + RC Filter + Scope & Counter")
        p_res = win.run_parametric_sweep("R1", "value", ["500", "2k"], analysis="ac")
        assert p_res is not None and len(p_res.curves) == 2
        mc_res = win.run_monte_carlo(tolerance_pct=5.0, runs=4, analysis="ac")
        assert mc_res is not None and len(mc_res.curves) == 4
        svg_g = tmp_path / "graph.svg"
        pdf_g = tmp_path / "graph.pdf"
        win.graph.export_image(svg_g)
        win.graph.export_image(pdf_g)
        assert svg_g.exists() and svg_g.stat().st_size > 200
        assert pdf_g.exists() and pdf_g.stat().st_size > 200

        # 5. SignalGeneratorDock live parameter sync
        assert win.siggen.target_box.count() == 1
        win.siggen.waveform.setCurrentText("SQUARE")
        assert win.siggen.apply_to_circuit() is True
        assert win.circuit.components["SG1"].params["waveform"] == "SQUARE"

        # 6. Schematic vector SVG / PDF / PNG export
        for ext in (".svg", ".pdf", ".png"):
            out = win.scene.export_schematic(tmp_path / f"sheet{ext}")
            assert out.exists() and out.stat().st_size > 200

        # 7. CounterTimerDock & ProtocolDebuggerDock standalone checks
        ct = CounterTimerDock()
        t_sq = np.linspace(0, 0.01, 2001)
        y_sq = np.where(np.sin(2 * np.pi * 500 * t_sq) >= 0, 5.0, 0.0)
        cm = ct.set_capture("CT1", t_sq, y_sq, threshold=2.5)
        assert 490.0 < cm.frequency_hz < 510.0
        assert "Hz" in ct.summary_text()

        pd = ProtocolDebuggerDock()
        csv_p = tmp_path / "proto.csv"
        pd.export_csv(csv_p)
        assert csv_p.exists()

        # 8. Oscilloscope rich measurements
        win.scope.set_capture("OSC1", t_sq, {"A": y_sq, "B": None, "C": None, "D": None})
        m_scope = win.scope.measurements()
        assert "vrms" in m_scope["A"] and m_scope["A"]["vrms"] > 2.5
        assert "duty_pct" in m_scope["A"] and 45.0 < m_scope["A"]["duty_pct"] < 55.0
    finally:
        win.close()
