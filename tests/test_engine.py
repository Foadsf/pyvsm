import math

import pytest

from pyvsm.engine import SimulationCoordinator
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.model.demos import DEMOS, voltage_divider
from pyvsm.netlist import NetlistCompiler

pytestmark = pytest.mark.ngspice


def _node(ext, pin):
    return ext.pin_to_node[pin]


def test_divider_dc_op(engine, tol):
    g = voltage_divider()
    comp = NetlistCompiler()
    ext = comp.extract(g)
    res = engine.run_dc_op(comp.to_spice(g, ext))
    assert abs(res.v(_node(ext, "R1.B")) - 2.5) < 1e-3 * tol
    assert abs(res.v(_node(ext, "R1.A")) - 5.0) < 1e-3 * tol


def _rc(c_value="1u"):
    g = CircuitGraph()
    g.add_component(K.V_SOURCE, (4, 9), params={"dc": "5"})
    g.add_component(K.RESISTOR, (10, 4), params={"value": "1k"})
    g.add_component(K.CAPACITOR, (14, 8), 90, {"value": c_value})
    g.add_component(K.GND, (14, 12))
    g.add_wire_path([(4, 7), (4, 4), (8, 4)])
    g.add_wire_path([(12, 4), (14, 4), (14, 6)])
    g.add_wire_path([(14, 10), (14, 12)])
    g.add_wire_path([(4, 11), (4, 12), (14, 12)])
    return g


def test_rc_three_half_ms_slices(engine, tol):
    g = _rc()
    co = SimulationCoordinator(engine)
    ext_node = None
    volts = []
    for _ in range(3):
        co.step_slice(g, 0.5e-3)
        ext_node = ext_node or co.extracted.pin_to_node["C1.A"]
        volts.append(co.latest_node_voltages[ext_node])
    # tau = 1 ms: slice 2 ends at t = 1 ms, slice 3 at 1.5 ms. 5 mV tolerance (tighter than the plan's 50 mV).
    assert abs(volts[1] - 5 * (1 - math.exp(-1))) < 5e-3 * tol
    assert abs(volts[2] - 5 * (1 - math.exp(-1.5))) < 5e-3 * tol
    assert volts[0] < volts[1] < volts[2]


def test_rc_voltage_continuous_across_slice_boundaries(engine, tol):
    g = _rc()
    co = SimulationCoordinator(engine)
    node = None
    firsts, lasts = [], []
    for _ in range(4):
        res = co.step_slice(g, 0.5e-3)
        node = node or co.extracted.pin_to_node["C1.A"]
        series = res.node_voltages[node]
        firsts.append(series[0]); lasts.append(series[-1])
    for k in range(1, 4):  # start of slice k equals end of slice k-1 (no state loss at the seam)
        assert abs(firsts[k] - lasts[k - 1]) < 5e-3 * tol
    assert co.current_time_s == pytest.approx(2e-3)


def test_switch_toggle_between_slices(engine, tol):
    g = CircuitGraph()
    g.add_component(K.V_SOURCE, (4, 9), params={"dc": "5"})
    g.add_component(K.SWITCH, (10, 4), params={"closed": True})
    g.add_component(K.RESISTOR, (16, 6), 90, {"value": "1k"})
    g.add_component(K.GND, (16, 10))
    g.add_wire_path([(4, 7), (4, 4), (8, 4)])
    g.add_wire_path([(12, 4), (16, 4)])
    g.add_wire_path([(16, 8), (16, 10)])
    g.add_wire_path([(4, 11), (4, 10), (16, 10)])
    co = SimulationCoordinator(engine)
    co.step_slice(g, 1e-3)
    node = co.extracted.pin_to_node["R1.A"]
    assert abs(co.latest_node_voltages[node] - 5.0) < 1e-3 * tol
    g.set_param("SW1", "closed", False)
    co.step_slice(g, 1e-3)
    assert abs(co.latest_node_voltages[node] - 0.0) < 1e-3 * tol


def test_pot_changes_midpoint(engine, tol):
    g = DEMOS["Potentiometer + LED Dimmer"]()
    co = SimulationCoordinator(engine)
    g.set_param("POT1", "alpha", 0.2)
    co.step_slice(g, 1e-3)
    wiper = co.extracted.pin_to_node["POT1.W"]
    low = co.latest_node_voltages[wiper]
    g.set_param("POT1", "alpha", 0.8)
    co.step_slice(g, 1e-3)
    assert co.latest_node_voltages[wiper] > low + 1.0  # alpha = position B->A: higher alpha, higher wiper voltage


def test_led_current_visible(engine):
    g = DEMOS["Potentiometer + LED Dimmer"]()
    g.set_param("POT1", "alpha", 1.0)
    co = SimulationCoordinator(engine)
    co.step_slice(g, 1e-3)
    assert 1e-3 < co.led_current("LED1") < 20e-3


def test_opamp_amplifier_gain(engine):
    g = DEMOS["Op-Amp Amplifier"]()
    co = SimulationCoordinator(engine)
    co.step_slice(g, 1e-3)
    assert co.probe_voltage(g, "P2") == pytest.approx(2.0, abs=0.01)


def test_rc_demo_charges_when_switch_closed(engine):
    g = DEMOS["RC Filter + Switch"]()
    co = SimulationCoordinator(engine)
    co.step_slice(g, 10e-3)
    assert co.probe_voltage(g, "P1") < 0.01          # open: no charge
    g.set_param("SW1", "closed", True)
    for _ in range(30):
        co.step_slice(g, 10e-3)                      # 0.3 s = 3 tau
    assert 4.5 < co.probe_voltage(g, "P1") < 4.9     # 5*(1-exp(-3)) = 4.75
    assert len(co.history_t) == len(co.probe_series(g, "P1"))


def test_erc_error_blocks_simulation(engine):
    from pyvsm.engine import SimulationError
    g = CircuitGraph()
    g.add_component(K.RESISTOR, (4, 4))
    with pytest.raises(SimulationError):
        SimulationCoordinator(engine).step_slice(g, 1e-3)
