"""Buses and subcircuit sheets: connectivity, simulation, the project file and the window."""
from __future__ import annotations

import json

import pytest

from pyvsm.engine import analysis as runs
from pyvsm.model import CircuitGraph, load_complete_circuit, load_project, save_project
from pyvsm.model import buses, hierarchy
from pyvsm.model.sheets import flatten, load_sheets
from pyvsm.model.types import ComponentKind as K
from pyvsm.netlist import NetlistCompiler, extract_netlist


def label(c, pt, text):
    return c.add_component(K.NET_LABEL, pt, params={"label": text})


def codes(circuit):
    return extract_netlist(circuit).codes()


def voltages(circuit, *signals):
    capture = runs.run(circuit, {"type": "op"})
    return [float(capture.signal(s)[1][-1]) for s in signals]


def bus_circuit(source_labels=("D0", "D1", "D2", "D3"), sink_labels=("D3", "D2", "D1", "D0"), bus="D[0..3]") -> CircuitGraph:
    """Sources of 1, 2, 3, 4 V enter a bus on its left side; resistors leave it on the right."""
    c = CircuitGraph()
    c.add_bus_path([(10, -2), (10, 30)])
    label(c, (10, -2), bus)
    for i, name in enumerate(source_labels):
        y = 2 + 7 * i
        c.add_component(K.V_SOURCE, (0, y + 2), params={"dc": str(i + 1)}, ref=f"V{i + 1}")
        c.add_component(K.GND, (0, y + 4), ref=f"GND{i + 1}")
        c.add_wire_path([(0, y), (9, y), (10, y + 1)])
        if name:
            label(c, (3, y), name)
    for i, name in enumerate(sink_labels):
        y = 4 + 7 * i
        ref = c.add_component(K.RESISTOR, (18, y), ref=f"R{i + 1}")
        c.add_component(K.GND, c.components[ref].pin_world("B"), ref=f"GND{i + 11}")
        c.add_wire_path([(16, y), (11, y), (10, y + 1)])
        if name:
            label(c, (13, y), name)
    return c


# ------------------------------------------------------------------ buses
def test_bus_labels():
    assert buses.members("D[0..3]") == ["D0", "D1", "D2", "D3"]
    assert buses.members("A[2..0], CS ,CLK") == ["A2", "A1", "A0", "CS", "CLK"]
    assert buses.members("CLK") == ["CLK"]
    assert not buses.is_bus_label("D3") and buses.is_bus_label("CS,CLK") and buses.is_bus_label("D[0..7]")
    for bad in ("D[0..999999]", "D0,D0", "D[0..200],E[0..200]"):
        with pytest.raises(ValueError):
            buses.members(bad)


def test_members_of_a_bus_are_simulated():
    c = bus_circuit()
    ext = extract_netlist(c)
    assert not [d for d in ext.diagnostics if d.code.startswith("ERC_BUS")], [d.message for d in ext.diagnostics]
    assert voltages(c, "R1.A", "R2.A", "R3.A", "R4.A") == pytest.approx([4, 3, 2, 1], abs=1e-6)
    assert "D[0..3]" not in runs.net_labels(c)


def test_two_bus_labels_of_equal_width_join_member_by_member():
    c = bus_circuit(sink_labels=("X0", "X1", "X2", "X3"))
    assert "ERC_BUS_NOT_MEMBER" in codes(c)
    c.add_bus_path([(10, 30), (30, 30)])
    label(c, (30, 30), "X[0..3]")
    assert not [code for code in codes(c) if code.startswith("ERC_BUS")]
    assert voltages(c, "R1.A", "R2.A", "R3.A", "R4.A") == pytest.approx([1, 2, 3, 4], abs=1e-6)


def test_the_same_label_is_the_same_bus_also_without_a_line_between():
    c = bus_circuit(sink_labels=("", "", "", ""))
    c.add_bus_path([(40, 0), (40, 10)])
    label(c, (40, 0), "D[0..3]")
    label(c, (40, 10), "Y[0..3]")           # joins the members of both lines
    info = buses.analyse(c)
    assert len(info.buses) == 1 and ("D0", "Y0") in info.aliases


@pytest.mark.parametrize("change, code", [
    (dict(source_labels=("D0", "D1", "D2", "D9")), "ERC_BUS_NOT_MEMBER"),
    (dict(source_labels=("D0", "D1", "D2", "")), "ERC_BUS_NO_MEMBER"),
    (dict(sink_labels=("D3", "D2", "D1", "")), "ERC_BUS_SINGLE"),
    (dict(bus="D[0..1],D0"), "ERC_BUS_LABEL"),
])
def test_bus_messages(change, code):
    assert code in codes(bus_circuit(**change))


def test_more_bus_messages():
    c = bus_circuit()
    label(c, (10, 30), "E[0..7]")
    assert "ERC_BUS_WIDTH" in codes(c)
    c = CircuitGraph()
    c.add_bus_path([(0, 0), (8, 0)])
    c.add_component(K.GND, (20, 20))
    assert "ERC_BUS_NO_LABEL" in codes(c)
    c = bus_circuit()
    c.add_wire_path([(9, 9), (10, 3)])      # the wire of D1 into the entry of D0
    assert "ERC_BUS_SHORT" in codes(c)


def test_buses_are_saved_only_when_there_are_any(tmp_path):
    plain = CircuitGraph()
    plain.add_component(K.RESISTOR, (0, 0))
    assert not {"buses", "child", "tags", "problems"} & set(plain.to_dict())
    c = bus_circuit()
    save_project(c, tmp_path / "bus.json")
    again = load_project(tmp_path / "bus.json")
    assert again.to_dict() == c.to_dict()


def test_bus_edits_can_be_undone():
    c = CircuitGraph()
    ids = c.add_bus_path([(0, 0), (8, 0), (8, 8)])
    assert ids == ["B1", "B2"]
    copied = c.copy_selection([], ids)
    c.paste_clipboard(copied)
    assert len(c.buses) == 4
    c.remove_wire("B1")
    assert len(c.buses) == 3
    for count in (4, 2, 0):
        c.undo()
        assert len(c.buses) == count


# ------------------------------------------------------------------ subcircuit sheets
def symbol(c, pos, circuit, ports, ref=None, width=10, height=8):
    return c.add_component(K.SHEET_SYMBOL, pos, ref=ref, params={
        "circuit": circuit, "ports": ports, "width": str(width), "height": str(height)})


def divider_child(lower="1k") -> CircuitGraph:
    """IN - R1 1k - OUT - R2 - ground."""
    c = CircuitGraph()
    c.child = True
    c.add_component(K.RESISTOR, (6, 0), ref="R1")
    c.add_component(K.RESISTOR, (14, 0), ref="R2", params={"value": lower})
    c.add_component(K.GND, (16, 0), ref="GND1")
    c.add_wire_path([(8, 0), (12, 0)])
    label(c, (4, 0), "IN")
    label(c, (10, 0), "OUT")
    c.add_probe((10, 0), "MID")
    return c


PORTS = "IN:in:L:2;OUT:out:R:2"


def two_dividers():
    """Two instances of one child, fed with 10 V and 4 V."""
    root = CircuitGraph()
    for n, (volts, y) in enumerate((("10", 0), ("4", 20))):
        root.add_component(K.V_SOURCE, (0, y + 4), params={"dc": volts}, ref=f"V{n + 1}")
        root.add_component(K.GND, (0, y + 6), ref=f"GND{n + 2}")
        ref = symbol(root, (6, y), "DIV", PORTS, ref=f"AMP{n + 1}")
        root.add_wire_path([(0, y + 2), root.components[ref].pin_world("IN")])
        label(root, root.components[ref].pin_world("OUT"), f"Y{n + 1}")
    return [("ROOT SHEET 1", root.to_dict()), ("DIV", divider_child().to_dict())]


def test_two_instances_of_a_child_have_their_own_voltages():
    flat = flatten(two_dividers())
    assert {"R1_AMP1", "R2_AMP1", "R1_AMP2", "R2_AMP2"} <= set(flat.components)
    ext = NetlistCompiler().extract(flat)
    assert not [d for d in ext.diagnostics if d.severity == "error"], [d.message for d in ext.diagnostics]
    assert voltages(flat, "Y1", "Y2", "AMP1/OUT", "AMP2/IN") == pytest.approx([5, 2, 5, 4], abs=1e-6)
    assert [p.label for p in flat.probes.values()] == ["AMP1/MID", "AMP2/MID"]


def test_labels_of_a_child_are_local_but_rails_are_global():
    child = CircuitGraph()
    child.child = True
    child.add_component(K.RESISTOR, (6, 0), ref="R1")
    child.add_component(K.GND, (8, 0), ref="GND1")
    label(child, (4, 0), "VCC")
    child.add_component(K.RESISTOR, (6, 6), ref="R2")
    child.add_component(K.GND, (8, 6), ref="GND2")
    label(child, (4, 6), "SIGNAL")
    root = CircuitGraph()
    root.add_component(K.POWER_RAIL, (0, 0), params={"rail": "VCC", "voltage": "3"}, ref="PWR1")
    symbol(root, (10, 0), "C", "none", ref="S1")
    root.add_component(K.V_SOURCE, (30, 4), params={"dc": "7"}, ref="V1")
    root.add_component(K.GND, (30, 6), ref="GND3")
    label(root, (30, 2), "SIGNAL")
    flat = flatten([("ROOT SHEET 1", root.to_dict()), ("C", child.to_dict())])
    assert voltages(flat, "R1_S1.A", "R2_S1.A", "SIGNAL") == pytest.approx([3, 0, 7], abs=1e-6)


def test_nested_sheets_and_bus_ports():
    """Root bus A[0..1] - sheet PAIR (port D[0..1]) - in it two sheets HALF with a divider each."""
    half = divider_child()
    pair = CircuitGraph()
    pair.child = True
    pair.add_bus_path([(0, 0), (0, 20)])
    label(pair, (0, 0), "D[0..1]")
    for i in range(2):
        y = 4 + 10 * i
        ref = symbol(pair, (8, y - 2), "HALF", PORTS, ref=f"H{i}")
        pair.add_wire_path([pair.components[ref].pin_world("IN"), (1, y), (0, y + 1)])
        label(pair, (4, y), f"D{i}")
        label(pair, pair.components[ref].pin_world("OUT"), f"Q{i}")
    root = CircuitGraph()
    ref = symbol(root, (20, 0), "PAIR", "D[0..1]:in:L:2", ref="P1")
    root.add_bus_path([(10, 2), (20, 2)])
    label(root, (10, 2), "A[0..1]")
    for i, volts in enumerate(("10", "6")):
        x = 2 * i
        root.add_component(K.V_SOURCE, (x * 3, 14), params={"dc": volts}, ref=f"V{i + 1}")
        root.add_component(K.GND, (x * 3, 16), ref=f"GND{i + 5}")
        root.add_wire_path([(x * 3, 12), (x * 3, 3), (x * 3 + 1, 2)])
        label(root, (x * 3, 8), f"A{i}")
    root.add_bus_path([(1, 2), (10, 2)])
    sheets = [("ROOT SHEET 1", root.to_dict()), ("PAIR", pair.to_dict()), ("HALF", half.to_dict())]
    flat = flatten(sheets)
    ext = extract_netlist(flat)
    assert not [d for d in ext.diagnostics if d.severity == "error" or d.code.startswith("ERC_BUS")], \
        [d.message for d in ext.diagnostics]
    assert "R1_P1_H0" in flat.components and "R2_P1_H1" in flat.components
    assert voltages(flat, "R2_P1_H0.A", "R2_P1_H1.A", "P1/Q0", "P1/H1/OUT") == pytest.approx([5, 3, 5, 3], abs=1e-6)


def test_a_circuit_that_contains_itself_is_refused():
    child = divider_child()
    symbol(child, (30, 0), "OTHER", "none", ref="S1")
    other = CircuitGraph()
    other.child = True
    symbol(other, (0, 0), "DIV", PORTS, ref="S2")
    sheets = two_dividers()[:1] + [("DIV", child.to_dict()), ("OTHER", other.to_dict())]
    ext = extract_netlist(flatten(sheets))
    assert "ERC_RECURSIVE_SHEET" in ext.codes() and ext.has_errors
    assert hierarchy.reaches(sheets, "OTHER", "DIV") and not hierarchy.reaches(two_dividers(), "DIV", "OTHER")


def test_missing_circuit_port_and_unused_circuit():
    root, child = two_dividers()
    spare = divider_child()
    ext = extract_netlist(flatten([root, ("SPARE", spare.to_dict())]))
    assert {"ERC_NO_CHILD_SHEET", "ERC_UNUSED_CIRCUIT"} <= ext.codes()
    data = json.loads(json.dumps(root[1]))
    for part in data["components"]:
        if part["kind"] == K.SHEET_SYMBOL.value:
            part["params"]["ports"] += ";EN:in:L:5"
    assert "ERC_PORT_NO_TERMINAL" in extract_netlist(flatten([("ROOT SHEET 1", data), child])).codes()


def test_sheets_of_a_saved_project_simulate_from_the_file(tmp_path):
    sheets = two_dividers()
    path = tmp_path / "h.json"
    path.write_text(json.dumps({"schema": 1, **sheets[0][1],
                                "sheets": [{"name": n, "circuit": d} for n, d in sheets]}), encoding="utf-8")
    assert load_sheets(path)[1][1]["child"] is True
    assert voltages(load_complete_circuit(path), "Y1", "Y2") == pytest.approx([5, 2], abs=1e-6)
    # the flat circuit survives the way to the simulation process
    flat = flatten(sheets)
    again = CircuitGraph()
    again.load_dict(flat.to_dict())
    assert extract_netlist(again).pin_to_node == extract_netlist(flat).pin_to_node
