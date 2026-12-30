"""Signals from files and noise, what a probe can do besides measuring, the options of the solver."""

from __future__ import annotations

import os
import wave

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pyvsm.engine import best_engine
from pyvsm.engine.analysis import run
from pyvsm.live.session import LiveSession
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.model import waves
from pyvsm.netlist import NetlistCompiler

needs_engine = pytest.mark.skipif(best_engine() is None, reason="ngspice is not installed")


def bench(**params) -> CircuitGraph:
    c = CircuitGraph()
    c.add_component(K.WAVE_SOURCE, (0, 0), params=params)
    c.add_component(K.RESISTOR, (10, 0), 90, params={"value": "1k"})
    c.add_component(K.GND, (0, 6))
    s, r = c.components["WS1"].world_pins(), c.components["R1"].world_pins()
    top, bottom = sorted(r.values(), key=lambda p: p[1])
    c.add_wire(s["+"], top)
    c.add_wire(s["-"], bottom)
    c.add_wire(s["-"], (0, 6))
    c.add_probe(s["+"], "OUT")
    return c


def tone(path, hz=100.0, rate=8000, seconds=0.5, channels=1, width=2):
    t = np.arange(int(rate * seconds)) / rate
    y = np.round(np.sin(2 * np.pi * hz * t) * (2 ** (8 * width - 1) - 1)).astype(np.int64)
    if width == 1:
        y = y + 128
    raw = b"".join(int(v).to_bytes(width, "little", signed=width > 1) * channels for v in y)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(channels)
        f.setsampwidth(width)
        f.setframerate(rate)
        f.writeframes(raw)
    return path


BASE = {"file": "", "amplitude": "1", "offset": "0", "rate": "8k", "start": "0", "length": "1", "repeat": True, "seed": "1"}


@pytest.mark.parametrize("width", (1, 2, 3, 4))
def test_audio_has_its_shape_in_every_format(tmp_path, width):
    tone(tmp_path / "a.wav", width=width, channels=2)
    t, v = waves.points({**BASE, "source": "WAV", "file": "a.wav", "amplitude": "2", "offset": "1"}, tmp_path)
    assert len(t) == 4000 and np.allclose(np.diff(t), 1 / 8000)
    assert np.allclose(v, 1 + 2 * np.sin(2 * np.pi * 100 * t), atol=0.03)


def test_audio_is_thinned_out_and_cut(tmp_path):
    tone(tmp_path / "a.wav", rate=48000)
    t, v = waves.points({**BASE, "source": "WAV", "file": "a.wav", "start": "0.1", "length": "50m"}, tmp_path)
    assert len(t) == 400 and t[1] == pytest.approx(1 / 8000)
    assert v[:80] == pytest.approx(np.sin(2 * np.pi * 100 * (t[:80] + 2.5 / 48000)), abs=0.01)     # the middle of six values


def test_noise_has_its_effective_value_and_can_be_repeated():
    t, v = waves.points({**BASE, "source": "NOISE", "amplitude": "0.5"})
    assert np.std(v) == pytest.approx(0.5, rel=0.05) and abs(np.mean(v)) < 0.05 and t[1] == pytest.approx(1 / 8000)
    assert np.array_equal(v, waves.points({**BASE, "source": "NOISE", "amplitude": "0.5"})[1])
    assert not np.array_equal(v, waves.points({**BASE, "source": "NOISE", "amplitude": "0.5", "seed": "2"})[1])


@pytest.mark.parametrize("text", ("time,volts\n0,1\n0.001,2\n0.003,-1\n", "Zeit;Wert\n0;1\n0,001;2\n0,003;-1\n", "0 1\n1e-3 2\n3e-3 -1", "5\t1\n5.001\t2\n5.003\t-1"))
def test_tables_of_other_programs(tmp_path, text):
    (tmp_path / "a.csv").write_text(text, encoding="utf-8")
    t, v = waves.points({**BASE, "source": "CSV", "file": "a.csv"}, tmp_path)
    assert t == pytest.approx([0, 0.001, 0.003]) and v == pytest.approx([1, 2, -1])


@pytest.mark.parametrize("text, reason", (("0,1\n", "at least two"), ("0,1\n2,1\n1,1\n", "must increase"), ("no numbers", "at least two")))
def test_a_bad_table_says_what_is_wrong(tmp_path, text, reason):
    (tmp_path / "a.csv").write_text(text)
    circuit = bench(source="CSV", file="a.csv")
    circuit.base_dir = tmp_path
    with pytest.raises(ValueError, match=f"WS1: .*{reason}"):
        NetlistCompiler().to_spice(circuit)


def test_missing_and_wrong_files(tmp_path):
    (tmp_path / "a.wav").write_bytes(b"RIFF but no sound")
    for name, reason in (("", "no file is chosen"), ("b.wav", "file not found"), ("a.wav", "not a plain WAV")):
        with pytest.raises(ValueError, match=reason):
            waves.points({**BASE, "source": "WAV", "file": name}, tmp_path)


@needs_engine
def test_transient_follows_the_file_and_repeats_it(tmp_path):
    (tmp_path / "a.csv").write_text("0,0\n0.001,1\n0.002,3\n")
    capture = run(bench(source="CSV", file="a.csv"), {"type": "tran", "duration_s": 0.009, "max_step_s": 1e-5}, tmp_path)
    t, v = np.asarray(capture.x), capture.signal("OUT")[1]
    # 0, 1 and 3 V, then back to 0 V within one more millisecond, and again
    assert np.interp([0.0005, 0.001, 0.0015, 0.002, 0.0025, 0.0035, 0.005, 0.0075], t, v) == pytest.approx([0.5, 1, 2, 3, 1.5, 0.5, 3, 2], abs=0.05)


@needs_engine
def test_a_live_run_goes_on_with_the_signal_after_an_edit(tmp_path):
    tone(tmp_path / "a.wav", hz=50, seconds=0.2)
    circuit = bench(source="WAV", file="a.wav", rate="2k")
    with LiveSession(circuit, tmp_path) as live:
        live.advance(0.013)
        circuit.add_component(K.RESISTOR, (20, 0), 90, params={"value": "2k"})
        a, b = circuit.components["R1"].world_pins(), circuit.components["R2"].world_pins()
        for one, two in zip(sorted(a.values(), key=lambda p: p[1]), sorted(b.values(), key=lambda p: p[1])):
            circuit.add_wire(one, two)
        live.update(circuit)
        live.advance(0.022)
        assert live.time == pytest.approx(0.035, abs=1e-4)
        node = live.ext.pin_to_node["WS1.+"]
        assert live.voltages()[node] == pytest.approx(np.sin(2 * np.pi * 50 * live.time), abs=0.02)
        live.advance(0.17)                          # beyond the end of the file: from its start again
        assert live.voltages()[node] == pytest.approx(np.sin(2 * np.pi * 50 * live.time), abs=0.02)


# ------------------------------------------------------------------ probes
def test_probe_settings_are_saved_and_undone():
    circuit = bench()
    circuit.edit_probe("P1", label="SIG", pause="above", level=1.5, arm=0.01, load=1000)
    data = circuit.to_dict()
    again = CircuitGraph()
    again.load_dict(data)
    assert again.probes["P1"] == circuit.probes["P1"] and again.probes["P1"].load == 1000
    circuit.undo()
    assert circuit.probes["P1"].label == "OUT" and not circuit.probes["P1"].pause
    assert set(circuit.to_dict()["probes"][0]) == {"probe_id", "label", "grid_pos"}         # as older versions write it


def test_probe_names_stay_unique_and_values_sensible():
    circuit = bench()
    circuit.add_probe((3, 3), "B")
    for changes in ({"label": "B"}, {"label": "  "}, {"load": -1}, {"level": float("nan")}, {"pause": "sometimes"}):
        with pytest.raises(ValueError):
            circuit.edit_probe("P1", **changes)
    assert circuit.probes["P1"].label == "OUT"


@needs_engine
def test_load_of_a_probe_loads_the_net():
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (0, 0), params={"dc": "10"})
    c.add_component(K.RESISTOR, (6, -2), params={"value": "1k"})
    c.add_component(K.GND, (0, 2))
    a, b = (c.components["R1"].world_pins()[p] for p in "AB")
    c.add_wire(c.components["V1"].world_pins()["+"], a)
    c.add_probe(b, "END")
    c.edit_probe("P1", load=1000)
    assert run(c, {"type": "op"}).signal("END")[1][-1] == pytest.approx(5, rel=1e-6)


@needs_engine
def test_nothing_pauses_before_the_given_time():
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (0, 0), params={"waveform": "SIN", "amplitude": "5", "frequency": "100"})
    c.add_component(K.RESISTOR, (10, 0), 90)
    c.add_component(K.GND, (0, 2))
    top, bottom = sorted(c.components["R1"].world_pins().values(), key=lambda p: p[1])
    c.add_wire((0, -2), top)
    c.add_wire((0, 2), bottom)
    for arm, expected in ((0.0, 0.00102), (0.025, 0.03102)):        # 3 V is reached at asin(0.6)/(2 pi 100) of each period
        with LiveSession(c) as live:
            assert live.set_breakpoints([], [("V1.+", "above", 3.0, "OUT", arm)]) == []
            for _ in range(8):
                live.advance(0.01)
                if live.halt:
                    break
            assert live.halt and live.time == pytest.approx(expected, abs=5e-5)


# ------------------------------------------------------------------ solver
def test_solver_options_reach_the_deck_and_can_be_taken_back():
    circuit = bench()
    circuit.set_simulation(reltol=1e-5, method="gear", itl4=50)
    assert ".options reltol=1e-05 method=gear itl4=50" in NetlistCompiler().to_spice(circuit)
    circuit.set_simulation(reltol=None, method=None, itl4=None)
    assert ".options" not in NetlistCompiler().to_spice(circuit) and circuit.simulation == {}
    for wrong in ({"reltol": 5}, {"method": "euler"}, {"gmin": 0}, {"reltool": 1}, {"temp": "warm"}):
        with pytest.raises(ValueError):
            circuit.set_simulation(**wrong)


@needs_engine
def test_temperature_changes_a_diode():
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (0, 0), params={"dc": "5"})
    c.add_component(K.RESISTOR, (6, -2), params={"value": "1k"})
    c.add_component(K.DIODE, (12, 0), 90)
    c.add_component(K.GND, (0, 2))
    d = c.components["D1"].world_pins()
    c.add_wire((0, -2), c.components["R1"].world_pins()["A"])
    c.add_wire(c.components["R1"].world_pins()["B"], d["A"])
    c.add_wire(d["K"], (0, 2))
    c.add_probe(d["A"], "D")
    cold = run(c, {"type": "op"}).signal("D")[1][-1]
    c.set_simulation(temp=100)
    assert cold - run(c, {"type": "op"}).signal("D")[1][-1] == pytest.approx(0.13, abs=0.05)


# ------------------------------------------------------------------ window
@pytest.fixture
def window():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from pyvsm.ui.main_window import MainWindow
    w = MainWindow()
    w.suppress_dialogs = True
    yield w
    w.deleteLater()
    app.processEvents()


def test_dialogs_change_the_circuit(window):
    from pyvsm.ui.run_dialogs import ProbeDialog, SolverDialog
    window.circuit.load_dict(bench().to_dict())
    dialog = ProbeDialog(window.circuit.probes["P1"], window)
    dialog.label.setText("SIG")
    dialog.pause.setCurrentIndex(dialog.pause.findData("rising"))
    dialog.level.setText("3.3")
    dialog.arm.setText("10m")
    window.circuit.edit_probe("P1", **dialog.values())
    probe = window.circuit.probes["P1"]
    assert (probe.label, probe.pause, probe.level, probe.arm) == ("SIG", "rising", 3.3, 0.01)
    assert window.scene._probes["P1"].pauses and window.probe_conditions() == [("WS1.+", "rising", 3.3, "SIG", 0.01)]
    solver = SolverDialog({"reltol": 1e-4, "method": "trap"}, window)
    assert solver.values()["reltol"] == 1e-4 and solver.values()["method"] == "trap" and solver.values()["gmin"] is None
    solver.reset()
    assert set(solver.values().values()) == {None}


def test_calculated_traces_follow_a_run(window):
    graph, t = window.graph, np.linspace(0, 1, 50)
    graph.set_data(t, {"A": t, "B": 2 * t})
    name = graph.add_math_trace("B - A")
    t = np.linspace(0, 2, 90)
    graph.update_live(t, {"A": t, "B": 3 * t}, {})
    assert np.allclose(graph._traces[name], 2 * t) and name in graph._curves
    graph.set_data(t, {"A": t})                     # without B it cannot be shown, and comes back with it
    assert name not in graph._traces
    graph.set_data(t, {"A": t, "B": 5 * t})
    assert np.allclose(graph._traces[name], 4 * t)
    graph.remove_math_traces()
    assert name not in graph._traces and set(graph._traces) == {"A", "B"}


def test_flat_top_window_shows_the_height_between_two_lines(window):
    graph, t = window.graph, np.arange(4096) / 4096
    graph.set_data(t, {"A": np.sin(2 * np.pi * 100.5 * t)})
    graph.view_mode.setCurrentText("FFT Spectrum (dB)")
    peaks = {}
    for name in ("Hann", "Flat top (true heights)"):
        graph.window_box.setCurrentText(name)
        peaks[name] = graph._y_active["A"].max()
    assert peaks["Hann"] < -1.2 and abs(peaks["Flat top (true heights)"]) < 0.05


def test_listening_plays_the_chosen_trace(window, monkeypatch):
    from pyvsm.ui import listen
    played = []
    monkeypatch.setattr(listen, "play", lambda path: played.append(wave.open(str(path)).getparams()) or "")
    monkeypatch.setattr(listen, "stop", lambda: None)
    assert window.graph.listen() == "" and not played
    t = np.linspace(0, 0.5, 2000)
    window.graph.set_data(t, {"A": np.sin(2 * np.pi * 440 * t), "B": t})
    assert window.graph.listen("A") == "A" and played[0].nframes == 22050


def test_graph_follows_the_theme(window):
    from pyvsm.ui.graph_dock import LIGHT_TRACE_COLORS, TRACE_COLORS
    from pyvsm.ui.themes import THEMES
    window.graph.set_data(np.arange(5.0), {"A": np.arange(5.0)})
    for name, colors in (("Modern Dark", TRACE_COLORS), ("Modern Light", LIGHT_TRACE_COLORS)):
        window.set_theme(name)
        assert window.graph.plot.backgroundBrush().color().name() == THEMES[name].panel.lower()
        assert window.graph._curves["A"].opts["pen"].color().name() == colors[0]


def test_a_probe_that_paused_the_run_is_in_the_list_and_opens_no_debugger(window):
    window.circuit.load_dict(bench().to_dict())
    window.circuit.edit_probe("P1", pause="above", level=1.0)
    window.all_breakpoints()
    table = window.debugger.breakpoints.table
    assert (table.item(0, 0).text(), table.item(0, 1).text()) == ("OUT goes above 1 V", "armed by its probe")
    table.selectRow(0)
    window.debugger.breakpoints._remove_selected()              # it belongs to the probe, so it stays
    assert table.rowCount() == 1
    window.debugger.hide()
    window._on_halt({"reason": "net", "net": "WS1.+", "ref": "", "text": "OUT went above 1 V"})
    assert not window.debugger.isVisibleTo(window) and table.item(0, 1).text() == "paused here"
