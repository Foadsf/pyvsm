"""Projects of several sheets: one circuit, unique references, nothing lost on disk."""
from __future__ import annotations

import json

import pytest

from pyvsm.model import CircuitGraph, load_complete_circuit, load_project
from pyvsm.model.sheets import SHEET_PITCH, flatten, load_sheets, sheet_view, unique_refs
from pyvsm.model.types import ComponentKind as K
from pyvsm.netlist import NetlistCompiler


def supply_sheet() -> CircuitGraph:
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 9), params={"dc": "10"})
    c.add_component(K.NET_LABEL, c.components["V1"].pin_world("+"), params={"label": "SUPPLY"})
    c.add_component(K.GND, c.components["V1"].pin_world("-"))
    return c


def load_sheet() -> CircuitGraph:
    """1k over 1k between SUPPLY and ground, with the same references as another sheet might use."""
    c = CircuitGraph()
    c.add_component(K.RESISTOR, (4, 9))
    c.add_component(K.RESISTOR, (8, 9))
    a, b = c.components["R1"], c.components["R2"]
    assert a.pin_world("B") == b.pin_world("A")
    c.add_component(K.NET_LABEL, a.pin_world("A"), params={"label": "SUPPLY"})
    c.add_component(K.GND, b.pin_world("B"))
    c.add_probe(a.pin_world("B"), "MID")
    return c


def test_references_become_unique_and_current_probes_follow():
    second = load_sheet()
    second.add_current_probe("R1")
    sheets, changes = unique_refs([("A", load_sheet().to_dict()), ("B", second.to_dict())])
    refs = [c["ref"] for _name, sheet in sheets for c in sheet["components"]]
    assert len(set(refs)) == len(refs) == 8
    assert set(changes) == {"B"} and changes["B"]["R1"] == "R3"
    assert sheets[1][1]["current_probes"][0]["component_ref"] == "R3"
    assert unique_refs(sheets) == (sheets, {})


def test_sheets_join_by_label_and_ground_but_not_by_position():
    sheets, _ = unique_refs([("Supply", supply_sheet().to_dict()), ("Load", load_sheet().to_dict())])
    flat = flatten(sheets)
    ext = NetlistCompiler().extract(flat)
    assert not ext.has_errors
    nodes = ext.pin_to_node
    assert nodes["V1.+"] == nodes["R1.A"] and nodes["V1.-"] == nodes["R2.B"] == "0"
    assert nodes["R1.B"] not in (nodes["V1.+"], "0")
    view = sheet_view(ext, 1, 2)
    probe = next(iter(load_sheet().probes.values()))
    assert view.point_to_node[probe.grid_pos] == nodes["R1.B"]
    assert all(abs(x) < SHEET_PITCH // 2 for x, _y in view.point_to_node)


def test_equal_probe_names_stay_distinct():
    a, b = load_sheet().to_dict(), load_sheet().to_dict()
    flat = flatten(unique_refs([("A", a), ("B", b)])[0])
    assert sorted(p.label for p in flat.probes.values()) == ["MID", "MID (B)"]


def test_command_line_loader_sees_all_sheets_and_resolves_firmware(tmp_path):
    cpu = CircuitGraph()
    cpu.add_component(K.AT89C51, (10, 10), params={"firmware": "fw/blink.hex"})
    path = tmp_path / "p.json"
    root = supply_sheet().to_dict()
    path.write_text(json.dumps({"schema": 1, **root, "sheets": [
        {"name": "Supply", "circuit": root}, {"name": "Load", "circuit": load_sheet().to_dict()},
        {"name": "CPU", "circuit": cpu.to_dict()}]}))
    assert len(load_project(path).components) == 3
    whole = load_complete_circuit(path)
    assert {"V1", "R1", "R2", "U1"} <= set(whole.components)
    assert whole.components["U1"].params["firmware"] == str((tmp_path / "fw/blink.hex").resolve())


def test_damaged_sheet_list_is_an_error(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"schema": 1, **supply_sheet().to_dict(), "sheets": [{"name": "x"}]}))
    with pytest.raises(ValueError, match="damaged"):
        load_sheets(path)
