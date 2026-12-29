"""Reference results: an unchanged circuit passes, a changed one fails, noise does not matter."""
from __future__ import annotations

import json

import numpy as np
import pytest

from pyvsm.__main__ import main
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.model import CircuitGraph, load_project, save_project
from pyvsm.model import reference as refs
from pyvsm.model.measure import compact, envelope, measure
from pyvsm.model.types import ComponentKind as K

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def rc(resistor: str = "1k") -> CircuitGraph:
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 9), params={"dc": "0", "waveform": "PULSE", "high": "5", "width": "2m", "period": "4m"})
    c.add_component(K.RESISTOR, (12, 6), 90, {"value": resistor})
    c.add_component(K.CAPACITOR, (12, 12), 90, {"value": "1u"})
    c.add_component(K.GND, (12, 16))
    c.add_wire_path([(4, 7), (4, 4), (12, 4)])
    c.add_wire_path([(12, 8), (12, 10)])
    c.add_wire_path([(12, 14), (12, 16)])
    c.add_wire_path([(4, 11), (4, 16), (12, 16)])
    c.add_probe((12, 8), "OUT")
    return c


SETTINGS = {"type": "tran", "duration_s": 8e-3, "max_step_s": 1e-5}


def test_measurements_of_a_known_waveform():
    t = np.linspace(0, 1, 20001)
    m = measure(t, 1 + 2 * np.sin(2 * np.pi * 10 * t))
    assert m["mean"] == pytest.approx(1, abs=1e-4) and m["rms"] == pytest.approx(3 ** 0.5, rel=1e-4)
    assert m["frequency_hz"] == pytest.approx(10, rel=1e-4) and m["duty"] == pytest.approx(0.5, abs=1e-3)
    square = measure([0, 1, 1.001, 2, 2.001, 3, 3.001, 4], [0, 0, 1, 1, 0, 0, 1, 1])
    assert square["frequency_hz"] == pytest.approx(0.5) and square["rise_time_s"] == pytest.approx(0.0008)
    assert measure([0, 1], [3, 3], at=[0.5, 2])["at"] == [{"time_s": 0.5, "value": 3.0}, {"time_s": 2.0, "value": None}]


def test_compaction_and_bands():
    x = np.linspace(0, 1, 5000)
    y = np.sin(7 * x)
    index = compact(x, y, np.full(len(x), 1e-3))
    assert len(index) < 100 and np.max(np.abs(np.interp(x, x[index], y[index]) - y)) <= 1e-3
    low, high = envelope(np.array([0.0, 1, 1.001, 2]), np.array([0.0, 0, 5, 5]), np.array([0.5, 0.999, 1.5]), 0.01)
    assert low.tolist() == [0, 0, 5] and high.tolist() == [0, 5, 5]


def test_noise_passes_and_a_spike_fails():
    x = np.linspace(0, 1e-2, 1001)
    y = 5 * (1 - np.exp(-x / 1e-3))
    analysis = {"type": "tran", "duration_s": 1e-2}
    index = compact(x, y, np.full(len(x), 5e-3))
    entry = {"name": "OUT", "unit": "V", "x": x[index].tolist(), "y": y[index].tolist()}
    other = np.sort(np.random.default_rng(1).uniform(0, 1e-2, 1500))        # other time points, as after an edit
    other[[0, -1]] = 0, 1e-2
    noisy = 5 * (1 - np.exp(-other / 1e-3)) + np.random.default_rng(2).normal(0, 2e-3, 1500)
    assert refs._compare_wave(entry, other, noisy, analysis, refs.TOLERANCE)["passed"]
    spike = noisy.copy()
    spike[700] += 1.0
    result = refs._compare_wave(entry, other, spike, analysis, refs.TOLERANCE)
    assert not result["passed"] and result["at"] == pytest.approx(other[700])
    short = refs._compare_wave(entry, other[:100], noisy[:100], analysis, refs.TOLERANCE)
    assert short["quantity"] == "range" and not short["passed"]


def test_an_edge_may_move_only_a_little():
    def wave(at):
        return np.array([0, at, at + 1e-6, 1e-2]), np.array([0.0, 0, 5, 5])
    x, y = wave(5e-3)
    entry = {"name": "E", "unit": "V", "x": x.tolist(), "y": y.tolist()}
    analysis = {"type": "tran", "duration_s": 1e-2}                         # 10 us of play
    assert refs._compare_wave(entry, *wave(5.005e-3), analysis, refs.TOLERANCE)["passed"]
    assert not refs._compare_wave(entry, *wave(5.05e-3), analysis, refs.TOLERANCE)["passed"]


@needs_ngspice
def test_project_reference_through_the_command_line(tmp_path, capsys):
    project = tmp_path / "rc.json"
    save_project(rc(), project)
    assert main([str(project), "--check-reference"]) == 2                   # nothing recorded yet
    assert main([str(project), "--save-reference", "--duration", "0.008", "--max-step", "1e-5"]) == 0
    data = json.loads(project.read_text(encoding="utf-8"))
    assert data["reference"]["signals"][0]["name"] == "OUT" and len(data["reference"]["signals"][0]["x"]) < 400
    load_project(project)                                                   # the file opens as before
    capsys.readouterr()
    assert main([str(project), "--check-reference"]) == 0
    assert "PASS" in capsys.readouterr().out
    # A save by the editor, after a change, keeps the reference.
    save_project(rc("1.1k"), project)
    assert refs.stored(project) == data["reference"]
    assert main([str(project), "--check-reference", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["passed"] and report["signals"][0]["deviation"] > 0.1
    # The same circuit computed with other time steps, and a change far below the tolerance, pass.
    save_project(rc("1.0001k"), project)
    assert refs.check(load_project(project), data["reference"])["passed"]
    finer = {**data["reference"], "analysis": {**data["reference"]["analysis"], "max_step_s": 3.7e-6}}
    assert refs.check(rc(), finer)["passed"]
    assert main([str(project), "--save-reference"]) == 0                    # records again with the same settings
    assert refs.stored(project)["analysis"] == data["reference"]["analysis"]


@needs_ngspice
def test_save_as_keeps_or_drops_the_reference(tmp_path):
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    save_project(rc(), first)
    refs.save_reference(first, SETTINGS)
    save_project(rc(), second)
    assert refs.stored(second) is None
    save_project(rc(), second, keep_from=first)
    assert refs.stored(second) == refs.stored(first)
    save_project(rc(), second, keep_from=None)
    assert refs.stored(second) is None


@needs_ngspice
@pytest.mark.parametrize("analysis", [{"type": "op"}, {"type": "ac", "f_start": 10, "f_stop": 1e4},
                                      {"type": "dc", "source": "V1", "start": 0, "stop": 5, "step": 0.25},
                                      {"type": "live", "duration_s": 4e-3}])
def test_every_analysis_has_references(analysis):
    circuit = rc()
    circuit.add_component(K.RESISTOR, (20, 6), 90, {"value": "2k"})
    circuit.add_wire_path([(12, 4), (20, 4)])
    circuit.add_wire_path([(20, 8), (20, 9), (12, 9)])
    circuit.add_component(K.RESISTOR, (30, 9), 90, {"value": "3k"})
    circuit.add_wire_path([(12, 9), (25, 9), (25, 7), (30, 7)])      # R3 from OUT to ground
    circuit.add_wire_path([(30, 11), (30, 16), (12, 16)])
    circuit.set_param("V1", "dc", "5")
    saved = refs.make(circuit, analysis=analysis, signals=["OUT", "I(R3)"])
    assert refs.check(circuit, saved)["passed"]
    circuit.set_param("R3", "value", "3.3k")
    assert not refs.check(circuit, saved)["passed"]
