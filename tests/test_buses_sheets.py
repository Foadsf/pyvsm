"""Buses and subcircuit sheets: connectivity, simulation, the project file and the window."""
from __future__ import annotations

import json
import time

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from pyvsm.engine import analysis as runs
from pyvsm.mcp.safety import Workspace
from pyvsm.mcp.tools import Tools
from pyvsm.model import CircuitGraph, load_complete_circuit, load_project, save_project
from pyvsm.model import buses, hierarchy, user_devices
from pyvsm.model.block import transform
from pyvsm.model.demos import bus_and_subsheets
from pyvsm.model.engineering_tools import generate_bom
from pyvsm.model.sheets import flatten, load_sheets
from pyvsm.model.types import ComponentKind as K
from pyvsm.netlist import NetlistCompiler, extract_netlist
from pyvsm.ui.graphics_items import GRID
from pyvsm.ui.main_window import MainWindow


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


def test_the_sample_converts_the_numbers_on_its_buses():
    flat = flatten(bus_and_subsheets())
    ext = extract_netlist(flat)
    assert not [d for d in ext.diagnostics if d.severity == "error" or d.code.startswith(("ERC_BUS", "ERC_PORT"))], \
        [d.message for d in ext.diagnostics]
    assert voltages(flat, "VA", "VB") == pytest.approx([5 / 3, 4.0], abs=0.02)


# ------------------------------------------------------------------ the window
@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow(circuit=CircuitGraph())
    w.suppress_dialogs = True
    w.resize(1400, 900)
    w.show()
    app.processEvents()
    yield w
    w.stop()
    w.set_theme("Modern Light")
    w._mark_saved()
    w.close()
    app.processEvents()


def click(win, pos, button=Qt.LeftButton):
    win.view._follow = False
    point = win.view.mapFromScene(QPointF(pos[0] * GRID, pos[1] * GRID))
    assert win.view.viewport().rect().contains(point), pos
    QTest.mouseClick(win.view.viewport(), button, pos=point)


def test_drawing_a_bus_and_wires_into_it(win):
    win.act_bus.trigger()
    assert win.act_bus.isChecked() and win.scene.placing == "BUS"
    click(win, (10, 0))
    click(win, (10, 12))
    click(win, (10, 12), Qt.RightButton)
    assert [(b.start, b.end) for b in win.circuit.buses.values()] == [((10, 0), (10, 12))]
    assert win.act_select.isChecked() and win.scene.placing is None
    assert win.scene._buses and not win.circuit.wires
    ref = win.circuit.add_component(K.RESISTOR, (4, 4))
    click(win, win.circuit.components[ref].pin_world("B"))
    click(win, (10, 4))                        # a wire into the bus bends in at 45 degrees
    wires = [(w.start, w.end) for w in win.circuit.wires.values()]
    assert wires == [((6, 4), (9, 4)), ((9, 4), (10, 5))] and win.scene._wire_start is None
    win.undo()
    win.undo()
    win.undo()
    assert not win.circuit.buses and not win.circuit.wires


def test_numbered_labels_and_place_again(win):
    win.place_numbered_labels("D0")
    for y in (0, 4, 8):
        click(win, (4, y))
    assert [c.params["label"] for c in win.circuit.components.values()] == ["D0", "D1", "D2"]
    win.select_mode()
    win.repeat_placement()
    click(win, (4, 12))
    assert [c.params["label"] for c in win.circuit.components.values()][-1] == "D3"


def test_sheet_symbol_child_sheet_and_back(win):
    win.act_subsheet.trigger()
    click(win, (10, 4))
    click(win, (22, 12))
    assert not win.circuit.components             # the dialog is not shown in tests
    ref = win.add_sheet_symbol((10, 4, 12, 8), "AMP1", "DIV", "IN in\nOUT out")
    assert ref == "AMP1" and [p.name for p in win.circuit.components[ref].pins] == ["IN", "OUT"]
    assert win.sheet_tabs.count() == 2 and win.sheet_tabs.tabText(1) == "\u21b3 DIV"
    win.add_port(ref, "B", 4, "EN", "in")
    assert win.circuit.components[ref].pin_world("EN") == (14, 12)
    win.undo()
    assert len(win.circuit.components[ref].pins) == 2
    win.go_to_child(ref)
    assert win.circuit.child and win._path == ("AMP1",) and "AMP1" in win.sheet_header.text()
    assert sorted(c.params["label"] for c in win.circuit.components.values()) == ["IN", "OUT"]
    win.exit_to_parent()
    assert not win.circuit.child and win._path == () and win.scene.selected_refs() == ["AMP1"]
    # a second instance of the same circuit, and no circuit inside itself
    assert win.add_sheet_symbol((10, 20, 12, 8), "AMP2", "DIV", "IN in\nOUT out") == "AMP2"
    assert win.sheet_tabs.count() == 2
    win.go_to_child("AMP2")
    assert win._path == ("AMP2",)
    assert win.add_sheet_symbol((40, 0, 8, 8), "S1", "DIV") is None
    assert win.add_sheet_symbol((40, 0, 8, 8), "AMP1", "OTHER") is None       # the name is in use
    assert win.add_sheet_symbol((40, 0, 8, 8), "S1", "STAGE") == "S1"
    win.go_to_child("S1")
    assert win._path == ("AMP2", "S1") and win.add_sheet_symbol((0, 0, 8, 8), "S2", "DIV") is None
    win.exit_to_parent()
    assert win._path == ("AMP2",) and win.circuit.components["S1"].kind == K.SHEET_SYMBOL
    win.exit_to_parent()
    win.rename_sheet(1, "HALVER")
    assert {hierarchy.circuit_of(win.circuit.components[r].params) for r in ("AMP1", "AMP2")} == {"HALVER"}
    win.rename_sheet(1, "ROOT SHEET 1")
    assert win._sheets[1][0] == "HALVER"
    win.remove_sheet(0)
    assert len(win._sheets) == 3


def test_live_results_of_each_instance_on_its_child_sheet(win, app, tmp_path):
    sheets = two_dividers()
    win._adopt(sheets, "two dividers")
    assert win.project_circuit().components["R1_AMP2"]
    win.run_dc_op()
    assert win.scene._probes == {} and win.coordinator.latest_node_voltages
    for ref, expected in (("AMP1", 5.0), ("AMP2", 2.0)):
        win.go_to_child(ref)
        win.run_dc_op()
        readings = [p.reading for p in win.scene._probes.values()]
        assert readings == [pytest.approx(expected, abs=1e-6)], ref
        assert win.scene._results["ext"].pin_to_node["R2.A"] != "0"
        win.exit_to_parent()
    win._locate_component("R2_AMP2")
    assert win._path == ("AMP2",) and win.scene.selected_refs() == ["R2"]
    # an edit of the child changes every instance
    win.circuit.set_param("R2", "value", "3k")
    flat = win.project_circuit()
    assert flat.components["R2_AMP1"].params["value"] == flat.components["R2_AMP2"].params["value"] == "3k"
    win.undo()
    assert win.circuit.components["R2"].params["value"] == "1k"
    path = tmp_path / "saved.json"
    win.save_project(path)
    win.new_project()
    win.open_project(path)
    assert [data.get("child", False) for _n, data in win._sheets] == [False, True]
    assert voltages(load_complete_circuit(path), "Y1", "Y2") == pytest.approx([5, 2], abs=1e-6)


def test_a_live_run_reaches_child_sheets(win, app):
    win.load_demo("Buses and two subcircuits")
    win.play()
    end = time.monotonic() + 60
    while time.monotonic() < end and not (win.coordinator.latest_node_voltages and win.scene._probes):
        app.processEvents()
    win.step()
    values = {p.label: p.reading for p in win.scene._probes.values()}
    assert values == {"VA": pytest.approx(5 / 3, abs=0.02), "VB": pytest.approx(4.0, abs=0.02)}
    win.go_to_child("DACB")
    win.step()
    node = win.scene._results["ext"].pin_to_node["R4.B"]
    assert win.scene._results["v"][node] == pytest.approx(4.0, abs=0.02)
    assert win.live.active
    win.stop()


def test_program_code_of_an_unused_child_sheet_is_not_trusted(win, tmp_path, monkeypatch):
    root = CircuitGraph()
    root.add_component(K.GND, (0, 0))
    child = CircuitGraph()
    child.child = True
    child.add_component(K.PYBOARD, (10, 10), params={"script": "print('from a stranger')"})
    sheets = [("ROOT SHEET 1", root.to_dict()), ("SPARE", child.to_dict())]
    path = tmp_path / "foreign.json"
    path.write_text(json.dumps({"schema": 1, **sheets[0][1], "sheets": [{"name": n, "circuit": d} for n, d in sheets]}),
                    encoding="utf-8")
    win.open_project(path)
    assert "print('from a stranger')" in win._opened_code
    win.add_sheet_symbol((20, 0, 8, 8), "S1", "SPARE")
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a[2]) or QMessageBox.No)
    win.suppress_dialogs = False
    assert not win._code_allowed() and "S1" in asked[0]
    win.suppress_dialogs = True


def test_the_server_for_assistants_draws_buses_and_sheets(tmp_path):
    tools = Tools(Workspace(tmp_path))

    def call(tool, **arguments):
        answer = tools.call(tool, arguments)
        assert not answer["isError"], answer["content"][0]["text"]
        return answer["structuredContent"]

    call("project_new", path="p.json")
    call("sheet_symbol_add", name="AMP1", circuit="DIV", ports=["IN in", "OUT out"], position=[10, 0])
    call("sheet_symbol_add", name="AMP2", circuit="DIV", ports=["IN in", "OUT out"], position=[10, 20])
    call("component_add", kind="RESISTOR", ref="R1", sheet="DIV")
    call("component_add", kind="RESISTOR", ref="R2", connect={"A": "R1.B", "B": "GND"}, sheet="DIV")
    call("net_name", pin="R1.A", name="IN")
    call("net_name", pin="R1.B", name="OUT")
    call("component_add", kind="V_SOURCE", ref="V1", params={"dc": "8"}, connect={"-": "GND"})
    call("connect", pins=["V1.+", "AMP1.IN"])
    call("connect", pins=["AMP1.OUT", "AMP2.IN"])
    call("bus_add", points=[[40, 0], [40, 8]], label="D[0..1]")
    assert call("circuit_check")["ok"]
    values = call("sim_operating_point", signals=["AMP1/OUT", "AMP2/OUT"])["signals"]
    assert [values[n]["value"] for n in ("AMP1/OUT", "AMP2/OUT")] == pytest.approx([3.2, 1.6], abs=1e-5)
    assert tools.call("sheet_symbol_add", {"name": "X1", "circuit": "DIV", "sheet": "DIV"})["isError"]
    call("project_save")
    info = call("project_open", path="p.json")
    assert info["sheets"][1]["child"] and len(info["sheets"][0]["buses"]) == 1


def test_editing_a_sheet_symbol_takes_its_wires_along(win):
    ref = win.add_sheet_symbol((10, 0, 12, 8), "A1", "C1", "IN in\nOUT out")
    win.circuit.add_wire_path([(0, 2), (10, 2)])
    win.circuit.add_bus_path([(22, 2), (30, 2)])
    assert win.change_sheet_symbol(ref, "A2", "C1", "IN in left 4\nOUT out right 6", 14, 8)
    assert win.circuit.components["A2"].pin_world("IN") == (10, 4)
    assert [w.end for w in win.circuit.wires.values()] == [(10, 4)]
    assert [b.start for b in win.circuit.buses.values()] == [(24, 6)]
    win.undo()
    assert "A1" in win.circuit.components and [w.end for w in win.circuit.wires.values()] == [(10, 2)]
    win.circuit.rotate_component("A1")
    assert win.circuit.components["A1"].rotation_deg == 0
    with pytest.raises(ValueError):
        hierarchy.ports_from_text("A in left 99", 8, 8)
    win.scene.select_refs(["A1"])
    win.duplicate = win.scene.duplicate_selection()
    assert hierarchy.circuit_of(win.circuit.components["SUB1"].params) == "C1"


def test_drawings_and_lists_of_parts(win, tmp_path):
    win.load_demo("Buses and two subcircuits")
    text = win.export_dxf(tmp_path / "s.dxf").read_text()
    assert "BUSES" in text and "DACA DAC4" in text
    rows = generate_bom(win.project_circuit())
    refs = [r for row in rows for r in row.refs]
    assert {"R3_DACA", "R3_DACB"} <= set(refs) and "DACA" not in refs
    win.export_spice(tmp_path / "s.cir")
    assert "R3_DACA" in (tmp_path / "s.cir").read_text()


def test_a_child_may_use_the_members_of_a_bus_port_by_name_alone(win):
    child = CircuitGraph()
    child.child = True
    child.add_component(K.RESISTOR, (6, 0), ref="R1")
    child.add_component(K.GND, (8, 0), ref="GND1")
    label(child, (4, 0), "D0")
    label(child, (20, 0), "D1")
    root = CircuitGraph()
    symbol(root, (20, 0), "C", "D[0..1]:in:L:2", ref="S1")
    root.add_bus_path([(10, 2), (20, 2)])
    label(root, (10, 2), "A[0..1]")
    root.add_component(K.V_SOURCE, (0, 8), params={"dc": "3"}, ref="V1")
    root.add_component(K.GND, (0, 10), ref="GND2")
    label(root, (0, 6), "A0")
    flat = flatten([("ROOT SHEET 1", root.to_dict()), ("C", child.to_dict())])
    assert "ERC_PORT_NO_TERMINAL" not in codes(flat)
    assert voltages(flat, "R1_S1.A") == pytest.approx([3], abs=1e-6)


def test_a_click_on_a_bus_label_picks_it(win):
    win.circuit.add_bus_path([(10, 0), (10, 12)])
    win.circuit.add_component(K.NET_LABEL, (10, 0), params={"label": "D[0..3]"})
    click(win, (10, 0))
    assert win.scene._wire_start is None


def stranger_project(tmp_path, part_kind, used, **params):
    """A file with a part on a child sheet that a sheet symbol uses, or that nothing uses yet."""
    root = CircuitGraph()
    root.add_component(K.GND, (0, 0))
    if used:
        symbol(root, (20, 0), "CHILD", "none", ref="S1")
    child = divider_child()
    child.add_component(part_kind, (40, 10), ref="X9")
    child.components["X9"].params.update(params)
    sheets = [("ROOT SHEET 1", root.to_dict()), ("CHILD", child.to_dict())]
    path = tmp_path / "foreign.json"
    path.write_text(json.dumps({"schema": 1, **sheets[0][1], "sheets": [{"name": n, "circuit": d} for n, d in sheets]}),
                    encoding="utf-8")
    return path


@pytest.mark.parametrize("used", [True, False])
@pytest.mark.parametrize("kind, params", [
    (K.PYBOARD, {"script": "print('from a stranger')"}),
    (K.SPICE_SUBCKT, {"definition": ".subckt S a b\n.control\nshell echo x\n.endc\n.ends", "subckt_name": "S"}),
    (K.SPICE_SUBCKT, {"subckt_name": "S file=other.dat"}),      # ends up in a line with node names
])
def test_program_code_on_a_child_sheet_needs_a_yes(win, tmp_path, monkeypatch, used, kind, params):
    win.open_project(stranger_project(tmp_path, kind, used, **params))
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a[2]) or QMessageBox.No)
    monkeypatch.setattr(win, "_confirm_discard", lambda: True)
    if not used:
        win.add_sheet_symbol((20, 0, 8, 8), "S1", "CHILD")
    win.circuit.add_component(K.RESISTOR, (60, 60))        # the nets are numbered anew
    win.suppress_dialogs = False
    assert not win._code_allowed() and any(word in asked[0] for word in ("S1", "shell"))
    win.suppress_dialogs = True


@pytest.mark.parametrize("used", [True, False])
def test_network_files_on_a_child_sheet_are_asked_about_before_opening(win, tmp_path, monkeypatch, used):
    path = stranger_project(tmp_path, K.SPICE_SUBCKT, used, lib_file=r"\\stranger\share\x.lib")
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a[2]) or QMessageBox.No)
    win.suppress_dialogs = False
    win.open_project(path)
    win.suppress_dialogs = True
    assert len(asked) == 1 and "stranger" in asked[0] and win.project_name != "foreign.json"


def test_the_server_refuses_code_on_a_child_sheet(tmp_path):
    stranger_project(tmp_path, K.PYBOARD, True, script="print(1)")
    tools = Tools(Workspace(tmp_path))
    assert not tools.call("project_open", {"path": "foreign.json"})["isError"]
    answer = tools.call("sim_operating_point", {})
    assert answer["isError"] and "X9_S1" in answer["content"][0]["text"]


# ------------------------------------------------------------------ together with 2D graphics and own devices
HALVER = ".subckt HALVER a b g\nR1 a b 1k\nR2 b g 1k\n.ends HALVER\n"


def own_device(definition=HALVER, name="Halver"):
    """The key of a self-made part; in every test only this process knows it."""
    made = user_devices.from_subcircuit(definition)
    return user_devices.register({**made, "name": name})


def device_child(key) -> CircuitGraph:
    child = CircuitGraph()
    child.child = True
    pins = child.components[child.add_component(K.SPICE_SUBCKT, (20, 10), params={"@device": key}, ref="X1")].world_pins()
    label(child, pins["a"], "IN")
    label(child, pins["b"], "OUT")
    child.add_component(K.GND, pins["g"], ref="GND1")
    return child


def test_a_self_made_device_on_a_child_sheet_works_in_every_instance_and_elsewhere(tmp_path, monkeypatch):
    sheets = [two_dividers()[0], ("DIV", device_child(own_device()).to_dict())]
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"schema": 1, **sheets[0][1], "sheets": [{"name": n, "circuit": d} for n, d in sheets]}), "utf-8")
    monkeypatch.setattr(user_devices, "_known", {})             # as on another computer
    circuit = load_complete_circuit(path)
    assert voltages(circuit, "Y1", "Y2") == pytest.approx([5, 2], abs=1e-6)
    assert NetlistCompiler().to_spice(circuit).lower().count(".subckt halver") == 1


def test_code_in_a_device_on_a_child_sheet_needs_a_yes(win, tmp_path, monkeypatch):
    key = own_device(HALVER.replace(".ends", ".control\nshell echo x\n.endc\n.ends"), "Bad")
    sheets = [two_dividers()[0], ("DIV", device_child(key).to_dict())]
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"schema": 1, **sheets[0][1], "sheets": [{"name": n, "circuit": d} for n, d in sheets]}), "utf-8")
    monkeypatch.setattr(user_devices, "_known", {})
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a[2]) or QMessageBox.No)
    monkeypatch.setattr(win, "_confirm_discard", lambda: True)
    win.open_project(path)
    win.suppress_dialogs = False
    try:
        assert not win._code_allowed() and "shell" in asked[0]
    finally:
        win.suppress_dialogs = True


def test_block_commands_take_buses_along_and_leave_sheet_symbols_upright(win):
    c = win.circuit
    c.load_dict(bus_circuit().to_dict())

    def groups():
        nodes = NetlistCompiler().extract(c).pin_to_node
        return sorted(sorted(p for p in nodes if nodes[p] == n) for n in set(nodes.values()))
    before, lines, parts = groups(), len(c.buses), len(c.components)
    for operation in ("rotate", "mirror_x", "rotate"):
        transform(c, [*c.components, *c.wires, *c.buses], operation)
        assert groups() == before, operation
    win.scene.select_all()
    win.act_block_copy.trigger()
    assert win.scene.tool is not None
    win.scene.tool.press(QPointF(120 * GRID, 0))
    assert len(c.buses) == 2 * lines and len(c.components) == 2 * parts
    symbol(c, (200, 0), "DIV", PORTS, ref="S1")
    win.scene.clearSelection()
    win.scene._items["S1"].setSelected(True)
    win.act_block_rotate.trigger()
    assert c.components["S1"].rotation_deg == 0
    transform(c, ["S1"], "move", (5, 5))
    assert c.components["S1"].grid_pos == (205, 5)


# ------------------------------------------------------------------ names of ports, rails and circuits
def powered_child(rail: bool) -> CircuitGraph:
    """A load from the port VCC to ground, optionally with a power terminal VCC on the same sheet."""
    child = CircuitGraph()
    child.child = True
    child.add_component(K.RESISTOR, (6, 0), ref="R1")
    label(child, (4, 0), "VCC")
    child.add_component(K.GND, (8, 0), ref="GND1")
    if rail:
        child.add_component(K.POWER_RAIL, (4, 0), params={"rail": "VCC", "drive_dc": False}, ref="PWR1")
    return child


def switched_supply(rail=False):
    """The port VCC of a child is fed with 3 V while the project has a rail VCC of 5 V."""
    root = CircuitGraph()
    root.add_component(K.V_SOURCE, (0, 4), params={"dc": "3"}, ref="V1")
    root.add_component(K.GND, (0, 6), ref="GND2")
    symbol(root, (6, 0), "LOAD", "VCC:in:L:2", ref="S1")
    root.add_wire_path([(0, 2), (6, 2)])
    label(root, (2, 2), "SWITCHED")
    root.add_component(K.POWER_RAIL, (40, 0), params={"rail": "VCC", "voltage": "5", "drive_dc": True}, ref="PWR9")
    return flatten([("ROOT SHEET 1", root.to_dict()), ("LOAD", powered_child(rail).to_dict())])


def test_a_port_with_the_name_of_a_rail_belongs_to_its_symbol():
    nodes = NetlistCompiler().extract(switched_supply()).pin_to_node
    assert nodes["R1_S1.A"] == nodes["V1.+"] != nodes["PWR9.P"]
    assert "ERC_PORT_IS_RAIL" not in codes(switched_supply())
    joined = NetlistCompiler().extract(switched_supply(rail=True)).pin_to_node     # a power terminal on the child itself
    assert joined["R1_S1.A"] == joined["PWR9.P"] and "ERC_PORT_IS_RAIL" in codes(switched_supply(rail=True))


@pytest.mark.parametrize("name", ["GND", "Gnd", "gnd", "0"])
def test_ground_labels_are_ground_on_a_child_sheet_too(name):
    child = divider_child()
    child.components["R2"].params["value"] = "1k"
    child.remove_component("GND1")
    label(child, (16, 0), name)
    flat = flatten([two_dividers()[0], ("DIV", child.to_dict())])
    assert voltages(flat, "Y1", "Y2") == pytest.approx([5, 2], abs=1e-6)


def test_undo_after_renaming_a_child_keeps_it_attached(win):
    win._adopt(two_dividers(), "test")
    win.circuit.add_component(K.RESISTOR, (60, 60))
    win.switch_sheet(1) if hasattr(win, "switch_sheet") else win.sheet_tabs.setCurrentIndex(1)
    win.rename_sheet(1, "FILTER")
    win.sheet_tabs.setCurrentIndex(0)
    for _ in range(2):
        assert {hierarchy.circuit_of(c.params) for c in win.circuit.components.values() if c.kind == K.SHEET_SYMBOL} == {"FILTER"}
        assert "R1_AMP1" in win.project_circuit().components
        win.circuit.undo()
    win.rename_sheet(1, "AMPLIFIER")                       # while the symbols are on the shown sheet
    win.circuit.redo()
    assert {hierarchy.circuit_of(c.params) for c in win.circuit.components.values() if c.kind == K.SHEET_SYMBOL} == {"AMPLIFIER"}


@pytest.mark.parametrize("fill", [lambda c: c.add_drawings([{"type": "box", "pts": [[0, 0], [4, 4]]}]),
                                  lambda c: c.add_bus_path([(0, 0), (0, 8)]), lambda c: c.add_note("text", (2, 2)), None])
def test_a_sheet_is_not_removed_with_its_drawings_without_a_question(win, monkeypatch, fill):
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a: asked.append(a[2]) or QMessageBox.No)
    sheet = CircuitGraph()
    if fill:
        fill(sheet)
    win._adopt([("ROOT SHEET 1", CircuitGraph().to_dict()), ("NOTES", sheet.to_dict())], "test")
    win.suppress_dialogs = False
    try:
        win.remove_sheet(1)
    finally:
        win.suppress_dialogs = True
    assert (len(win._sheets), len(asked)) == ((2, 1) if fill else (1, 0))
