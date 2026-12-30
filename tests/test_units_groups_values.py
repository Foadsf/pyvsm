"""Packages with several units, hidden supply pins, values per sheet instance, and groups."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pyvsm.engine import analysis as runs
from pyvsm.mcp.safety import Workspace
from pyvsm.mcp.tools import Tools
from pyvsm.model import CircuitGraph, load_project, save_project
from pyvsm.model.demos import units_and_sheet_values
from pyvsm.model.engineering_tools import generate_bom
from pyvsm.model.sheets import annotate, flatten, load_sheets
from pyvsm.model.types import ComponentKind as K
from pyvsm.netlist import NetlistCompiler, extract_netlist
from pyvsm.ui.graphics_items import GRID
from pyvsm.ui.main_window import MainWindow

NAND = {"device": "74HC00"}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow()
    w.suppress_dialogs = True
    w.resize(1366, 768)
    w.show()
    app.processEvents()
    yield w
    w.stop()
    w.close()
    app.processEvents()


def place(c, kind=K.LOGIC_IC, params=NAND, at=(0, 0)):
    return c.add_component(kind, at, params=dict(params), ref=c.next_part_ref(kind, dict(params)))


def nets(circuit):
    groups: dict[str, set[str]] = {}
    for pin, node in extract_netlist(circuit).pin_to_node.items():
        groups.setdefault(node, set()).add(pin)
    return {frozenset(g) for g in groups.values() if len(g) > 1}


def messages(circuit):
    return extract_netlist(circuit).codes()


# ------------------------------------------------------------------ units
def test_the_next_free_unit_is_taken_before_a_new_package():
    c = CircuitGraph()
    refs = [place(c, at=(0, 10 * i)) for i in range(5)]
    assert refs == ["U1:A", "U1:B", "U1:C", "U1:D", "U2:A"]
    c.remove_component("U1:B")
    assert place(c, at=(20, 0)) == "U1:B"
    assert place(c, K.OPAMP, {"part": "LM358"}, (40, 0)) == "U3:A"     # another device, another package
    assert c.next_ref(K.LOGIC_IC) == "U4"


def test_units_share_values_and_can_be_swapped():
    c = CircuitGraph()
    a, b = place(c, K.OPAMP, {"part": "LM358"}), place(c, K.OPAMP, {"part": "LM358"}, (20, 0))
    c.set_param(b, "part", "TL072")
    assert c.components[a].params["part"] == "TL072"
    at = c.components[a].grid_pos
    assert c.set_unit(a, b) == b
    assert c.components[b].grid_pos == at and set(c.components) == {a, b}
    c.undo()
    assert c.components[a].grid_pos == at


def test_units_of_one_package_are_one_element_and_one_bom_line():
    c = CircuitGraph()
    first, second = place(c), place(c, at=(20, 0))
    spice = NetlistCompiler().to_spice(c)
    assert sum(line.startswith("XU1") for line in spice.splitlines()) == 1
    rows = generate_bom(c)
    assert sum(str(row).count("74HC00") for row in rows) >= 1 and len(rows) == 1
    assert {first, second} == set(c.components)


def test_the_check_reports_unused_units_and_an_unpowered_package():
    c = CircuitGraph()
    place(c)
    found = messages(c)
    assert "ERC_UNUSED_UNIT" in found and "ERC_SUPPLY_NOT_DRIVEN" in found
    c.add_component(K.POWER_RAIL, (30, 0), params={"rail": "VCC", "voltage": "5"})
    c.add_component(K.GND, (30, 10))
    assert "ERC_SUPPLY_NOT_DRIVEN" not in messages(c)


def test_supply_pins_shown_on_the_sheet_can_be_wired():
    c = CircuitGraph()
    a = place(c)
    hidden = set(c.components[a].world_pins())
    c.set_param(a, "show_supply", True)
    shown = c.components[a].world_pins()
    assert len(shown) == len(hidden) + 2
    end = shown["VCC"]
    c.add_wire_path([end, (end[0], end[1] - 3)])
    with pytest.raises(ValueError, match="supply pin"):
        c.set_param(a, "show_supply", False)


def test_a_unit_without_letter_stays_the_whole_part():
    c = CircuitGraph()
    ref = c.add_component(K.LOGIC_IC, (0, 0), params=dict(NAND))
    assert ref == "U1" and len(c.components[ref].pins) == 12


def test_copies_take_free_units_or_a_new_package():
    c = CircuitGraph()
    a, b = place(c), place(c, at=(20, 0))
    refs, _wires = c.paste_clipboard(c.copy_selection([a], []), (0, 20))
    assert refs == ["U1:C"]
    refs, _wires = c.paste_clipboard(c.copy_selection([a, b], []), (0, 40))
    assert sorted(refs) == ["U2:A", "U2:B"]


def test_annotate_numbers_in_reading_order_and_packs_units():
    c = CircuitGraph()
    c.add_component(K.RESISTOR, (0, 0), ref="R7")
    c.add_component(K.LOGIC_IC, (20, 0), params=dict(NAND), ref="U5:C")
    c.add_component(K.LOGIC_IC, (40, 0), params=dict(NAND), ref="U9:A")
    [((_name, data), names)] = annotate([("ROOT SHEET 1", c.to_dict())])
    assert names == {"R7": "R1", "U5:C": "U1:A", "U9:A": "U1:B"}


# ------------------------------------------------------------------ files and old projects
def test_save_load_and_undo(tmp_path):
    c = CircuitGraph()
    a, b = place(c), place(c, at=(20, 0))
    c.group([a, b])
    c.set_param(a, "vcc_net", "VDD")
    save_project(c, tmp_path / "u.json")
    back = load_project(tmp_path / "u.json")
    assert back.to_dict()["components"] == c.to_dict()["components"] and back.groups == c.groups
    before = c.to_dict()
    c.set_param(b, "vcc_net", "V33")
    c.undo()
    assert c.to_dict() == before
    c.redo()
    assert c.components[a].params["vcc_net"] == "V33"


def test_an_old_project_has_no_new_keys_and_the_same_netlist(tmp_path):
    c = CircuitGraph()
    ref = c.add_component(K.LOGIC_IC, (0, 0), params=dict(NAND))
    c.add_component(K.RESISTOR, (30, 0))
    data = c.to_dict()
    assert not data.get("groups") and not data.get("parameters")
    assert not set(c.components[ref].params) & {"vcc_net", "gnd_net", "show_supply"}
    save_project(c, tmp_path / "old.json")
    assert nets(load_project(tmp_path / "old.json")) == nets(c)


# ------------------------------------------------------------------ values per instance
def test_each_instance_of_a_sheet_has_its_own_values(tmp_path):
    sheets = units_and_sheet_values()
    flat = flatten(sheets)
    values = extract_netlist(flat).values
    resistors = sorted(v["value"] for ref, v in values.items() if ref.startswith("R"))
    assert resistors == ["10k", "1k"]
    assert not [code for code in messages(flat) if code not in ("ERC_FLOATING_PIN",)]


def test_an_unknown_parameter_is_reported():
    c = CircuitGraph()
    c.add_component(K.RESISTOR, (0, 0), params={"value": "{X}"})
    assert "ERC_UNKNOWN_PARAMETER" in messages(c)


def test_the_sample_simulates():
    flat = flatten(units_and_sheet_values())
    capture = runs.run(flat, {"type": "tran"})
    for name in ("OUT1", "OUT2"):
        wave = capture.signal(name)[1]
        assert max(wave) - min(wave) > 0.2, name


# ------------------------------------------------------------------ groups
def test_groups_nest_and_copy():
    c = CircuitGraph()
    a, b, d = (c.add_component(K.RESISTOR, (10 * i, 0)) for i in range(3))
    c.group([a, b])
    c.group([a, b, d])
    assert len(c.groups) == 2
    with pytest.raises(ValueError):
        c.group([a, b, d])
    refs, _wires = c.paste_clipboard(c.copy_selection([a, b, d], []), (0, 10))
    assert len(refs) == 3 and len(c.groups) == 4
    c.ungroup([a])
    assert len(c.groups) == 3


# ------------------------------------------------------------------ the window
def test_the_window_selects_and_moves_a_group_as_one(win):
    c = win.circuit
    c.clear()
    a, b = c.add_component(K.RESISTOR, (4, 4)), c.add_component(K.RESISTOR, (14, 4))
    win.scene.clearSelection()
    win.act_select_all.trigger()
    win.act_group.trigger()
    assert len(c.groups) == 1
    win.scene.clearSelection()
    item = next(i for i in win.scene.items() if getattr(getattr(i, "comp", None), "ref", "") == a)
    item.setSelected(True)
    QApplication.processEvents()
    assert set(win.scene.selected_refs()) == {a, b}
    win.act_ungroup.trigger()
    assert not c.groups


def test_clicks_with_a_unit_part_place_the_next_unit(win):
    win.circuit.clear()
    win.view._follow = False
    win.view.centerOn(0, 0)
    win.scene.begin_placement(K.LOGIC_IC, dict(NAND))
    for x in (-12, 0, 12):
        point = win.view.mapFromScene(QPointF(x * GRID, 0))
        assert win.view.viewport().rect().contains(point)
        QTest.mouseClick(win.view.viewport(), Qt.LeftButton, pos=point)
    assert sorted(win.circuit.components) == ["U1:A", "U1:B", "U1:C"]


def test_the_sample_opens_saves_and_annotates(win, tmp_path):
    win.load_demo("Units and sheet values")
    win.save_project(tmp_path / "units.json")
    back = load_sheets(tmp_path / "units.json")
    assert nets(flatten(back)) == nets(flatten(win._project_sheets()))
    assert win.annotate_project() >= 0
    win.undo()


def test_parameters_belong_to_a_child_sheet(win):
    win.load_demo("Units and sheet values")
    win.act_sheet_parameters.trigger()
    assert not win.circuit.parameters
    win.switch_sheet(1) if hasattr(win, "switch_sheet") else win.sheet_tabs.setCurrentIndex(1)
    assert win.set_sheet_parameters("R = 2k2\nC = 10n") and win.circuit.parameters == {"R": "2k2", "C": "10n"}
    assert not win.set_sheet_parameters("nonsense")


# ------------------------------------------------------------------ the MCP server
def test_the_tools_know_units_supplies_and_parameters(tmp_path):
    tools = Tools(Workspace(tmp_path))
    tools.project_new("m.json")
    first = tools.component_add("LOGIC_IC", params=NAND)
    second = tools.component_add("LOGIC_IC", params=NAND)
    assert (first["ref"], second["ref"]) == ("U1:A", "U1:B")
    assert "VCC" in str(first["supply"])
    assert tools.unit_set("U1:A", "U1:C")["ref"] == "U1:C"
    with pytest.raises(ValueError, match="child"):
        tools.sheet_parameters("ROOT SHEET 1", {"R": "1k"})
