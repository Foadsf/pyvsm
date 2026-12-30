"""The logic packages on a sheet: in the live simulation and in a batch transient."""

import pytest

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.session import LiveSession
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.netlist.spice_writer import NetlistCompiler


def wired(*parts):
    """A sheet from (kind, params, {pin: net}); nets are joined by labels, "0" is ground."""
    circuit = CircuitGraph()
    for index, (kind, params, nets) in enumerate(parts):
        ref = circuit.add_component(kind, (index * 30, 0), params=params)
        comp = circuit.components[ref]
        for pin, net in nets.items():
            if net == "0":
                circuit.add_component(K.GND, comp.pin_world(pin))
            else:
                circuit.add_component(K.NET_LABEL, comp.pin_world(pin), params={"label": net})
    return circuit


def counter():
    return wired((K.DCLOCK, {"frequency": "1k"}, {"OUT": "clk"}),
                 (K.LOGIC_IC, {"device": "74HC393"}, {"/1CLK": "clk", "1CLR": "0", "1QA": "a", "1QB": "b", "1QC": "c", "1QD": "d"}))


def count(volts, nodes):
    return sum((volts[nodes[f"NET:{name}"]] > 2.5) << i for i, name in enumerate("abcd")) if nodes else None


def test_live_counter_counts_the_clock():
    circuit = counter()
    with LiveSession(circuit) as session:
        chip = next(c for c in circuit.components.values() if c.kind == K.LOGIC_IC)
        nodes = [session.ext.pin_to_node[f"{chip.ref}.1Q{x}"] for x in "ABCD"]
        for expected in (5, 9, 14):
            session.advance(expected * 1e-3 + 0.3e-3 - session.time)     # the clock falls at whole milliseconds
            volts = session.voltages()
            assert sum((volts[n] > 2.5) << i for i, n in enumerate(nodes)) == expected % 16


def test_batch_transient_counts_the_same():
    circuit = counter()
    compiler = NetlistCompiler()
    extracted = compiler.extract(circuit)
    assert not extracted.has_errors
    result = LibNgspiceEngine().run_transient(compiler.to_spice(circuit, extracted), 5e-5, 6.3e-3, uic=False)
    chip = next(c for c in circuit.components.values() if c.kind == K.LOGIC_IC)
    volts = [result.v(extracted.pin_to_node[f"{chip.ref}.1Q{x}"]) for x in "ABCD"]
    assert sum((v > 2.5) << i for i, v in enumerate(volts)) == 6


def test_supply_voltage_sets_the_high_level():
    circuit = wired((K.LOGIC_IC, {"device": "CD4050", "vcc": "12"}, {"1A": "in", "1Y": "out"}),
                    (K.V_SOURCE, {"dc": "12"}, {"+": "in", "-": "0"}))
    with LiveSession(circuit) as session:
        session.advance(1e-4)
        chip = next(c for c in circuit.components.values() if c.kind == K.LOGIC_IC)
        assert session.voltages()[session.ext.pin_to_node[f"{chip.ref}.1Y"]] == pytest.approx(12, abs=0.1)
