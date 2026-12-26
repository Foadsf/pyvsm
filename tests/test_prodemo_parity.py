"""Clean-room tests for virtual instruments, AC Bode / FFT analysis, active meters, and workbench UX."""

from __future__ import annotations

import csv
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine
from pyvsm.engine.base import ac_card
from pyvsm.engine.ngspice_cli import CliNgspiceEngine, parse_ascii_raw_complex
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.netlist import NetlistCompiler
from pyvsm.ui.dialogs import ACSweepDialog, BomExplorerDialog, SimulationLogDialog
from pyvsm.ui.graph_dock import GraphDock
from pyvsm.ui.logic_analyser import LogicAnalyserDock
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.oscilloscope import OscilloscopeDock


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    return app or QApplication([])


def _rc_lowpass_circuit() -> CircuitGraph:
    """1 kOhm + 159.155 nF RC low-pass filter -> analytic fc = 1000.0 Hz."""
    c = CircuitGraph()
    v1 = c.add_component(K.V_SOURCE, (0, 0), ref="V1", params={"dc": "0"})
    r1 = c.add_component(K.RESISTOR, (6, -2), ref="R1", params={"value": "1k"})
    c1 = c.add_component(K.CAPACITOR, (10, 2), ref="C1", rotation_deg=90, params={"value": "159.155n"})
    g1 = c.add_component(K.GND, (0, 6), ref="GND1")
    vp = c.components[v1].world_pins()
    rp = c.components[r1].world_pins()
    cp = c.components[c1].world_pins()
    gp = c.components[g1].world_pins()
    c.add_wire(vp["+"], rp["A"])
    c.add_wire(rp["B"], cp["A"])
    c.add_wire(vp["-"], gp["G"])
    c.add_wire(cp["B"], gp["G"])
    c.add_probe(cp["A"], label="VOUT")
    return c


def test_ac_card_validation():
    assert ac_card("dec", 20, 10, 1e6) == ".ac dec 20 10 1000000"
    assert ac_card("DECADES", 25, 1, 1000) == ".ac dec 25 1 1000"
    assert ac_card("oct", 10, 10, 1000) == ".ac oct 10 10 1000"
    assert ac_card("LINEAR", 50, 100, 1000) == ".ac lin 50 100 1000"
    with pytest.raises(Exception):
        ac_card("invalid", 10, 1, 100)
    with pytest.raises(Exception):
        ac_card("dec", 10, 1000, 10)


def test_parse_ascii_raw_complex():
    raw = (
        "Title: RC\n"
        "Flags: complex\n"
        "No. Variables: 2\n"
        "No. Points: 2\n"
        "Variables:\n"
        "\t0\tfrequency\tfrequency\n"
        "\t1\tv(n2)\tvoltage\n"
        "Values:\n"
        " 0\t1.000000e+02,0.000000e+00\n"
        "\t9.900990e-01,-9.900990e-02\n"
        " 1\t1.000000e+03,0.000000e+00\n"
        "\t5.000000e-01,-5.000000e-01\n"
    )
    vecs = parse_ascii_raw_complex(raw)
    assert len(vecs) == 2
    assert vecs[0][2][1].real == pytest.approx(1000.0)
    assert vecs[1][2][1] == pytest.approx(complex(0.5, -0.5))


@pytest.mark.ngspice
def test_real_ngspice_rc_lowpass_ac_bode_and_ui(qapp):
    engine = best_engine()
    assert engine is not None
    circuit = _rc_lowpass_circuit()
    win = MainWindow(engine=engine, circuit=circuit)
    win.suppress_dialogs = True
    try:
        ac_res = win.run_ac_sweep("dec", 20, 10.0, 1e5, ac_source="V1")
        assert ac_res is not None
        assert len(ac_res.freq_hz) >= 60
        ext = win.compiler.extract(circuit)
        out_node = ext.pin_to_node["C1.A"]
        freqs = np.asarray(ac_res.freq_hz)
        idx_fc = int(np.argmin(np.abs(freqs - 1000.0)))
        mag_fc = ac_res.mag_db(out_node)[idx_fc]
        ph_fc = ac_res.phase_deg(out_node)[idx_fc]
        # Analytic RC low-pass at f = fc: |H| = -3.0103 dB, phase = -45.0 deg
        assert mag_fc == pytest.approx(-3.0103, abs=0.15)
        assert ph_fc == pytest.approx(-45.0, abs=1.0)
        assert win.graph.view_mode.currentText() == "AC Bode (dB / deg)"
        assert "VOUT (dB)" in win.graph._y_active
        assert "VOUT (deg)" in win.graph._y_active
        assert "AC 1" in win.coordinator.last_deck
    finally:
        win.close()


@pytest.mark.ngspice
def test_real_ngspice_cli_ac_matches_analytic():
    cli = CliNgspiceEngine()
    if not cli.is_available():
        pytest.skip("ngspice CLI not installed")
    circuit = _rc_lowpass_circuit()
    compiler = NetlistCompiler()
    ext = compiler.extract(circuit)
    deck = compiler.to_spice(circuit, ext, ac_source="V1")
    res = cli.run_ac(deck, "dec", 20, 10.0, 1e5)
    out_node = ext.pin_to_node["C1.A"]
    freqs = np.asarray(res.freq_hz)
    idx_fc = int(np.argmin(np.abs(freqs - 1000.0)))
    assert res.mag_db(out_node)[idx_fc] == pytest.approx(-3.0103, abs=0.15)
    assert res.phase_deg(out_node)[idx_fc] == pytest.approx(-45.0, abs=1.0)


@pytest.mark.ngspice
def test_active_voltmeter_logic_state_and_logic_probe(qapp):
    engine = best_engine()
    assert engine is not None
    c = CircuitGraph()
    ls = c.add_component(K.LOGIC_STATE, (0, 0), ref="LS1", params={"high": True, "v_high": "5"})
    lp = c.add_component(K.LOGIC_PROBE, (6, 0), ref="LP1", params={"threshold": "2.5"})
    vm = c.add_component(K.VOLTMETER, (4, 4), ref="VM1")
    g1 = c.add_component(K.GND, (4, 8), ref="GND1")
    c.add_wire(c.components[ls].world_pins()["OUT"], c.components[lp].world_pins()["IN"])
    c.add_wire(c.components[ls].world_pins()["OUT"], c.components[vm].world_pins()["+"])
    c.add_wire(c.components[vm].world_pins()["-"], c.components[g1].world_pins()["G"])

    win = MainWindow(engine=engine, circuit=c)
    win.suppress_dialogs = True
    try:
        win.step()
        assert win.scene._items["LP1"].logic_level == 1
        assert "5" in win.scene._items["VM1"].meter_text

        # Toggle LOGIC_STATE low and step again
        c.set_param("LS1", "high", False, record=False)
        win.step()
        assert win.scene._items["LP1"].logic_level == 0
        assert "0" in win.scene._items["VM1"].meter_text
    finally:
        win.close()


def test_oscilloscope_trigger_math_xy_and_cursors(qapp):
    scope = OscilloscopeDock()
    t = np.linspace(0.0, 0.01, 2001)
    ch_a = 2.0 * np.sin(2 * np.pi * 500.0 * t)
    ch_b = 2.0 * np.cos(2 * np.pi * 500.0 * t)
    scope.set_capture("OSC1", t, {"A": ch_a, "B": ch_b, "C": None, "D": None}, {"A": "n1", "B": "n2"})

    # Trigger rising on channel A at 1.0 V: sin(2*pi*500*t) = 0.5 -> t = 1/6000 s (~166.7 us)
    scope.trigger_source.setCurrentText("A")
    scope.trigger_slope.setCurrentText("Rising")
    scope.trigger_level.setValue(1.0)
    trig = scope.trigger_time()
    assert trig is not None
    assert trig == pytest.approx(1.0 / 6000.0, rel=0.05)

    # Math A+B
    scope.add_ab.setChecked(True)
    assert "A+B:" in scope.readout.text()
    assert len(scope.math_ab_curve.getData()[0]) > 0

    # Cursors
    scope.cursors_check.setChecked(True)
    scope.cursor1.setPos(2.0)
    scope.cursor2.setPos(4.0)
    delta = scope.cursor_delta()
    assert delta is not None
    assert delta[0] == pytest.approx(-2.0 * scope.seconds_per_div())

    # X-Y mode
    scope.display_mode.setCurrentText("X-Y (A vs B)")
    assert "X-Y Mode" in scope.readout.text()
    assert len(scope.xy_curve.getData()[0]) > 10
    scope.close()


def test_logic_analyser_bus_decode_trigger_cursors_and_csv(qapp, tmp_path):
    la = LogicAnalyserDock()
    t = np.linspace(0.0, 0.008, 9)
    # Encode bus values: 0x00, 0x01, 0x02, 0x03, 0x05, 0x05, 0x0A, 0x0F, 0x0F
    bus_seq = [0x00, 0x01, 0x02, 0x03, 0x05, 0x05, 0x0A, 0x0F, 0x0F]
    channels = {
        f"D{bit}": [5.0 if (v >> bit) & 1 else 0.0 for v in bus_seq]
        for bit in range(4)
    }
    for bit in range(4, 8):
        channels[f"D{bit}"] = None
    la.set_capture("LA1", t, channels)
    assert list(la.bus_values()) == bus_seq
    assert "0x0F" in la.readout.text()

    # Trigger rising on D1 -> first high at index 2 (t = 0.002 s)
    la.trigger_channel.setCurrentText("D1")
    la.trigger_edge.setCurrentText("Rising")
    assert la.trigger_time() == pytest.approx(0.002)

    # Cursors
    la.cursor1.setPos(0.001)
    la.cursor1.setVisible(True)
    la.cursor2.setPos(0.006)
    la.cursor2.setVisible(True)
    dt, b1, b2 = la.cursor_delta()
    assert dt == pytest.approx(-0.005)
    assert (b1, b2) == (0x01, 0x0A)

    # CSV export
    csv_path = tmp_path / "logic.csv"
    la.export_csv(csv_path)
    rows = list(csv.reader(csv_path.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["time_s", "D0", "D1", "D2", "D3", "bus_hex"]
    assert rows[5][-1] == "0x05"
    la.close()


def test_graph_dock_fft_and_csv_export(qapp, tmp_path):
    dock = GraphDock()
    t = np.linspace(0.0, 0.05, 2001)
    y = 3.0 * np.sin(2 * np.pi * 400.0 * t)
    dock.set_data(t.tolist(), {"V1": y.tolist()})
    dock.view_mode.setCurrentText("FFT Spectrum (dB)")
    freqs = dock._x_active
    mags = dock._y_active["V1"]
    peak_hz = float(freqs[int(np.argmax(mags))])
    assert peak_hz == pytest.approx(400.0, abs=25.0)

    out_csv = tmp_path / "fft.csv"
    dock.export_csv(out_csv)
    rows = list(csv.reader(out_csv.read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["freq_hz", "V1"]
    assert len(rows) == len(freqs) + 1
    dock.close()


def test_bom_simlog_ac_dialog_and_grid_toggle(qapp, tmp_path):
    c = _rc_lowpass_circuit()
    compiler = NetlistCompiler()
    ext = compiler.extract(c)

    bom = BomExplorerDialog(c, ext)
    assert bom.table.rowCount() == 4
    bom.search.setText("R1")
    visible_rows = [r for r in range(bom.table.rowCount()) if not bom.table.isRowHidden(r)]
    assert len(visible_rows) == 1
    bom_csv = tmp_path / "bom.csv"
    bom.export_csv(bom_csv)
    assert "R1,RESISTOR" in bom_csv.read_text(encoding="utf-8")
    bom.close()

    log_dlg = SimulationLogDialog("* deck", "ngspice ok", "ERC clean")
    log_dlg.close()

    ac_dlg = ACSweepDialog(c)
    params = ac_dlg.parameters()
    assert params["ac_source"] == "V1"
    assert params["sweep_mode"] == "decades"
    assert params["f_start"] == pytest.approx(10.0)
    assert params["f_stop"] == pytest.approx(1e6)
    ac_dlg.close()

    win = MainWindow(engine=None, circuit=c)
    try:
        assert win.scene.show_grid is True
        win.act_grid.trigger()
        assert win.scene.show_grid is False
    finally:
        win.close()
