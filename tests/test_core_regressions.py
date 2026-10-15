"""Real-backend checks plus explicit bad-result and invalid-input controls."""

import math
from pathlib import Path

import pytest

from pyvsm.engine import SimulationCoordinator, SimulationError, SimulationResult
from pyvsm.engine.base import build_result
from pyvsm.engine.ngspice_cli import parse_ascii_raw
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.model.demos import voltage_divider
from pyvsm.netlist import NetlistCompiler


def series_graph(kind, value):
    graph = CircuitGraph()
    graph.add_component(K.V_SOURCE, (4, 9), params={"dc": "5"})
    graph.add_component(K.RESISTOR, (10, 4), params={"value": "1k"})
    graph.add_component(kind, (14, 8), 90, {"value": value})
    graph.add_component(K.GND, (14, 12))
    graph.add_wire_path([(4, 7), (4, 4), (8, 4)])
    graph.add_wire_path([(12, 4), (14, 4), (14, 6)])
    graph.add_wire_path([(14, 10), (14, 12)])
    graph.add_wire_path([(4, 11), (4, 12), (14, 12)])
    graph.add_probe((14, 6))
    return graph


@pytest.mark.ngspice
def test_installed_rc_corpus_and_wrong_capacitor_control(engine):
    deck = Path(__file__).with_name("fixtures").joinpath("ngspice_tran_rc_tau.cir").read_text()
    deck = "\n".join(line for line in deck.splitlines() if not line.startswith((".tran", ".meas")))
    result = engine.run_transient(deck, 1e-6, 1e-3)
    expected = 1 - math.exp(-1)
    assert result.v("out") == pytest.approx(expected, abs=1e-3)
    wrong = engine.run_transient(deck.replace("C1 out 0 1u", "C1 out 0 10u"), 1e-6, 1e-3)
    with pytest.raises(AssertionError):
        assert wrong.v("out") == pytest.approx(expected, abs=1e-3)
    print(f"RC_CORPUS engine={engine.name} expected={expected:.9g} measured={result.v('out'):.9g} wrong_cap={wrong.v('out'):.9g} control=REJECTED")


@pytest.mark.ngspice
def test_inductor_continuity_and_tau(engine):
    graph = series_graph(K.INDUCTOR, "1")  # L/R = 1 ms; final current = 5 mA.
    runner = SimulationCoordinator(engine)
    first = runner.step_slice(graph, 0.5e-3)
    second = runner.step_slice(graph, 0.5e-3)
    assert second.i("L1", 0) == pytest.approx(first.i("L1"), abs=5e-6)
    assert second.i("L1") == pytest.approx(5e-3 * (1 - math.exp(-1)), abs=5e-6)
    print(f"RL engine={engine.name} expected={5e-3 * (1-math.exp(-1)):.9g} measured={second.i('L1'):.9g} seam_difference={second.i('L1', 0)-first.i('L1'):.9g}")


@pytest.mark.ngspice
def test_parameter_edit_keeps_capacitor_state(engine):
    graph = series_graph(K.CAPACITOR, "1u")
    runner = SimulationCoordinator(engine)
    first = runner.step_slice(graph, 0.5e-3)
    previous = runner.probe_voltage(graph, "P1")
    graph.set_param("V1", "dc", "0")
    second = runner.step_slice(graph, 0.5e-3)
    node = runner.extracted.pin_to_node["C1.A"]
    assert second.v(node, 0) == pytest.approx(previous, abs=5e-3)
    assert second.v(node) == pytest.approx(previous * math.exp(-0.5), abs=5e-3)
    assert first.v(node) > second.v(node)
    print(f"RC_PARAM engine={engine.name} before={previous:.9g} after={second.v(node):.9g} expected_after={previous * math.exp(-0.5):.9g}")


@pytest.mark.ngspice
def test_dc_seeds_capacitor_state(engine):
    graph = series_graph(K.CAPACITOR, "1u")
    runner = SimulationCoordinator(engine)
    runner.solve_dc(graph)
    assert runner.state["C1"] == pytest.approx(5)
    graph.set_param("V1", "dc", "0")
    runner.step_slice(graph, 0.5e-3)
    assert runner.probe_voltage(graph, "P1") == pytest.approx(5 * math.exp(-0.5), abs=5e-3)


@pytest.mark.ngspice
def test_topology_change_clears_old_node_history(engine):
    graph = voltage_divider()
    runner = SimulationCoordinator(engine)
    runner.step_slice(graph, 1e-3)
    graph.add_component(K.RESISTOR, (30, 8), params={"value": "2k"})
    graph.add_wire_path([(28, 8), (12, 8)])
    graph.add_wire_path([(32, 8), (32, 16), (12, 16)])
    runner.step_slice(graph, 1e-3)
    assert runner.current_time_s == pytest.approx(1e-3)
    assert runner.probe_voltage(graph, "P1") == pytest.approx(2, abs=1e-3)
    assert len(runner.history_t) == 1
    # Use a replacement circuit with different node numbering, the practical load/new-project path.
    replacement = series_graph(K.CAPACITOR, "1u")
    runner.step_slice(replacement, 0.5e-3)
    assert runner.current_time_s == pytest.approx(0.5e-3)
    assert runner.probe_voltage(replacement, "P1") == pytest.approx(5 * (1 - math.exp(-0.5)), abs=5e-3)
    assert len(runner.history_t) == len(runner.probe_series(replacement, "P1"))


@pytest.mark.ngspice
def test_invalid_deck_rejected_by_real_backend(engine):
    good = "* control\nV1 in 0 5\nR1 in 0 1k\n.end\n"
    assert engine.run_dc_op(good).v("in") == pytest.approx(5)
    with pytest.raises(SimulationError) as error:
        engine.run_dc_op(good.replace("R1 in 0 1k", "R1 in 0 nonsense"))
    print(f"INVALID_DECK engine={engine.name} control=REJECTED detail={str(error.value).splitlines()[0]}")
    print(str(error.value))


@pytest.mark.ngspice
def test_diode_and_bjt_switch(engine):
    graph = series_graph(K.CAPACITOR, "1u")
    graph.remove_component("C1")
    graph.add_component(K.DIODE, (14, 8), 90)
    runner = SimulationCoordinator(engine)
    runner.solve_dc(graph)
    assert 0.5 < runner.probe_voltage(graph, "P1") < 0.9
    graph.set_param("V1", "dc", "-5")
    runner.solve_dc(graph)
    assert runner.probe_voltage(graph, "P1") < -4.9
    # The transistor is also exercised through capture -> connectivity -> generated SPICE.
    bjt = CircuitGraph()
    bjt.add_component(K.V_SOURCE, (0, 2), params={"dc": "5"})
    bjt.add_component(K.V_SOURCE, (-10, 6), params={"dc": "5"})
    bjt.add_component(K.RESISTOR, (6, 0), params={"value": "1k"})
    bjt.add_component(K.RESISTOR, (0, 6), params={"value": "10k"})
    bjt.add_component(K.NPN, (10, 6))
    bjt.add_component(K.GND, (12, 12))
    for path in [[(0, 0), (4, 0)], [(8, 0), (12, 0), (12, 4)],
                 [(0, 4), (0, 3), (16, 3), (16, 12), (12, 12)],
                 [(-10, 4), (-6, 4), (-6, 6), (-2, 6)], [(2, 6), (8, 6)],
                 [(12, 8), (12, 12)], [(-10, 8), (-10, 12), (12, 12)]]:
        bjt.add_wire_path(path)
    bjt.add_probe((12, 4))
    runner.solve_dc(bjt)
    saturated = runner.probe_voltage(bjt, "P1")
    bjt.set_param("V2", "dc", "0")
    runner.solve_dc(bjt)
    off = runner.probe_voltage(bjt, "P1")
    assert saturated < 0.3
    assert off > 4.9
    print(f"BJT_GRAPH engine={engine.name} saturated_collector={saturated:.9g} off_collector={off:.9g}")


class BrokenEngine:
    def run_dc_op(self, deck):
        return SimulationResult(time_s=[0.0], node_voltages={"n1": [5]})


def test_missing_nodes_are_errors_and_disconnected_probes_are_unavailable():
    graph = voltage_divider()
    runner = SimulationCoordinator(BrokenEngine())
    assert math.isnan(runner.probe_voltage(graph, "P1"))
    with pytest.raises(SimulationError, match="missing nodes"):
        runner.step_slice(graph, 1e-3)
    assert not runner.latest_node_voltages
    assert runner.current_time_s == 0
    assert math.isnan(runner.led_current("LED1"))


@pytest.mark.parametrize("vectors", [[], [("in", "voltage", [])],
    [("in", "voltage", [math.nan])], [("in", "voltage", [1]), ("out", "voltage", [1, 2])]])
def test_bad_result_controls(vectors):
    assert build_result([("in", "voltage", [5])]).v("in") == 5
    with pytest.raises(SimulationError):
        build_result(vectors)


def test_truncated_rawfile_is_simulation_error():
    raw = "Title: control\nFlags: real\nNo. Variables: 1\nNo. Points: 2\nVariables:\n0 v(in) voltage\nValues:\n0 5\n1 5\n"
    assert parse_ascii_raw(raw) == [("v(in)", "voltage", [5, 5])]
    with pytest.raises(SimulationError, match="truncated"):
        parse_ascii_raw(raw.replace("1 5\n", ""))


def test_partial_transient_cannot_advance_clock_or_publish_results():
    class PartialEngine:
        def run_transient(self, *args, **kwargs):
            return SimulationResult(time_s=[0, 0.1e-3],
                node_voltages={"n1": [5, 5], "n2": [0, 1]})
    graph = series_graph(K.CAPACITOR, "1u")
    runner = SimulationCoordinator(PartialEngine())
    with pytest.raises(SimulationError, match="partial transient"):
        runner.step_slice(graph, 0.5e-3)
    assert runner.current_time_s == 0 and not runner.state and not runner.history_t
    assert math.isnan(runner.probe_voltage(graph, "P1"))


@pytest.mark.ngspice
def test_unconnected_probe_returns_nan_after_success(engine):
    graph = voltage_divider()
    probe = graph.add_probe((100, 100))
    runner = SimulationCoordinator(engine)
    runner.step_slice(graph, 1e-3)
    assert runner.probe_voltage(graph, "P1") == pytest.approx(2.5)
    assert math.isnan(runner.probe_voltage(graph, probe))
    assert runner.probe_series(graph, probe) == []


@pytest.mark.ngspice
def test_runtime_selection_never_uses_test_fallback(engine, monkeypatch):
    import pyvsm.engine as engines
    assert engines.best_engine().name in ("ngspice-cli", "libngspice")
    monkeypatch.setattr(engines.CliNgspiceEngine, "is_available", lambda self: False)
    monkeypatch.setattr(engines.LibNgspiceEngine, "is_available", lambda self: False)
    assert engines.available_engines() == []
    assert engines.best_engine() is None


@pytest.mark.parametrize("duration", [0, -1, math.nan, math.inf])
def test_invalid_slice_duration_rejected(duration):
    with pytest.raises(SimulationError, match="duration"):
        SimulationCoordinator(BrokenEngine()).step_slice(voltage_divider(), duration)
