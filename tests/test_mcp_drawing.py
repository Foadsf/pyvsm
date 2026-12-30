"""Sheets that the MCP server draws: a person has to be able to read them."""

import pytest

from pyvsm.mcp import editing
from pyvsm.mcp.safety import Workspace
from pyvsm.mcp.tools import Tools
from pyvsm.model import CircuitGraph, ComponentKind as K, user_devices


def draw(*parts):
    circuit = CircuitGraph()
    for kind, joins in parts:
        ref = editing.add_part(circuit, kind, {}, None, None, None, joins)
        for own, target in joins.items():
            editing.connect(circuit, [f"{ref}.{own}", target])
    return circuit


AMPLIFIER = ((K.V_SOURCE, {"-": "GND"}), (K.RESISTOR, {"A": "V1.+"}), (K.LM741, {"IN-": "R1.B", "IN+": "GND"}),
             (K.RESISTOR, {"A": "R1.B", "B": "U1.OUT"}), (K.V_SOURCE, {"+": "U1.V+", "-": "GND"}),
             (K.V_SOURCE, {"-": "U1.V-", "+": "GND"}), (K.RESISTOR, {"A": "U1.OUT", "B": "GND"}))
BOARD = ((K.ATMEGA328P, {}), (K.POWER_RAIL, {"P": "U1.VCC"}), (K.RESISTOR, {"A": "U1.PB5"}), (K.LED, {"A": "R1.B", "K": "GND"}),
         (K.RESISTOR, {"A": "U1.PC0", "B": "GND"}), (K.RESISTOR, {"A": "U1.PD2"}), (K.CAPACITOR, {"A": "U1.VCC", "B": "GND"}))


@pytest.mark.parametrize("parts", [AMPLIFIER, BOARD], ids=["amplifier", "board"])
def test_wires_are_short_and_go_around_the_parts(parts):
    circuit = draw(*parts)
    boxes = editing._boxes(circuit)
    for wire in circuit.wires.values():
        assert not any(editing._crosses(wire.start, wire.end, box) for box in boxes)
        assert abs(wire.start[0] - wire.end[0]) + abs(wire.start[1] - wire.end[1]) <= 16
    for k, a in enumerate(boxes):                           # no part lies on another
        assert not any(a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1] for b in boxes[k + 1:])


def test_the_nets_are_those_that_were_asked_for():
    joined = editing.nets(draw(*AMPLIFIER))
    named = [{p for p in group if not p.startswith("GND")} for group in joined]
    for net in ({"V1.+", "R1.A"}, {"R1.B", "U1.IN-", "R2.A"}, {"U1.OUT", "R2.B", "R3.A"}, {"U1.V+", "V2.+"}, {"U1.V-", "V3.-"},
                {"V1.-", "U1.IN+", "V2.-", "V3.+", "R3.B"}):
        assert net in named


def test_a_part_to_ground_hangs_below_its_net():
    circuit = draw((K.V_SOURCE, {"-": "GND"}), (K.RESISTOR, {"A": "V1.+"}), (K.CAPACITOR, {"A": "R1.B", "B": "GND"}))
    top, bottom = circuit.components["C1"].pin_world("A"), circuit.components["C1"].pin_world("B")
    assert top[0] == bottom[0] and top[1] < bottom[1]


def test_disconnecting_one_ground_leaves_the_others_as_they_are():
    circuit = draw(*AMPLIFIER)
    before = {(w.start, w.end) for w in circuit.wires.values()}
    editing.disconnect(circuit, "V1.-")
    assert frozenset({"V1.-"}) in editing.nets(circuit)
    assert any({"U1.IN+", "V2.-", "V3.+", "R3.B"} <= group for group in editing.nets(circuit))
    assert {(w.start, w.end) for w in circuit.wires.values()} < before       # nothing was drawn anew


def test_a_given_place_and_rotation_are_kept():
    circuit = draw((K.V_SOURCE, {"-": "GND"}))
    ref = editing.add_part(circuit, K.RESISTOR, {}, None, (30, 4), 90, {"A": "V1.+"})
    assert (circuit.components[ref].grid_pos, circuit.components[ref].rotation_deg) == ((30, 4), 90)
    ref = editing.add_part(circuit, K.RESISTOR, {}, None, None, 270, {"A": "V1.+"})
    assert circuit.components[ref].rotation_deg == 270


# ------------------------------------------------------------------ devices that the user drew
DIVIDER = """.subckt DIVIDER top tap low
R1 top tap 1k
R2 tap low 3k
.ends DIVIDER
"""


@pytest.fixture
def tools(tmp_path, monkeypatch):
    monkeypatch.setenv("PYVSM_USER_DATA", str(tmp_path / "userdata"))
    made = Tools(Workspace(tmp_path))
    yield made
    made.close()


def ask(tools, name, **arguments):
    answer = tools.call(name, arguments)
    assert not answer["isError"], answer["content"][0]["text"]
    return answer["structuredContent"]


def test_a_device_of_the_library_is_found_placed_and_simulated(tools):
    user_devices.save_to_library({**user_devices.from_subcircuit(DIVIDER), "name": "My divider"})
    assert ask(tools, "parts_search", query="divider")["parts"][0]["kind"] == "device:My divider"
    assert ask(tools, "parts_search")["categories"]["My Devices"] == ["device:My divider"]
    assert ask(tools, "part_info", kind="device:my divider")["pins"] == ["top", "tap", "low"]
    ask(tools, "project_new", path="p.json")
    ask(tools, "component_add", kind="V_SOURCE", params={"dc": "8"}, connect={"-": "GND"})
    placed = ask(tools, "component_add", kind="device:My divider", ref="U7", connect={"top": "V1.+", "low": "GND"})
    assert placed["kind"] == "device:My divider"
    ask(tools, "component_add", kind="RESISTOR", params={"value": "1G"}, connect={"A": "U7.tap", "B": "GND"})
    assert ask(tools, "sim_operating_point", signals=["U7.tap"])["signals"]["U7.tap"]["value"] == pytest.approx(6, rel=1e-4)
    boxes = editing._boxes(tools._sheets()[0][1])
    assert not any(a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1] for k, a in enumerate(boxes) for b in boxes[k + 1:])


def test_a_device_of_the_project_is_found_and_unknown_ones_are_named(tools, monkeypatch):
    key = user_devices.save_to_library({**user_devices.from_subcircuit(DIVIDER), "name": "Mine"})
    ask(tools, "project_new", path="p.json")
    ask(tools, "component_add", kind="device:Mine")
    ask(tools, "project_save")
    user_devices.remove_from_library("Mine")
    monkeypatch.setattr(user_devices, "_known", {})
    ask(tools, "project_open", path="p.json")
    ask(tools, "component_add", kind="device:Mine")
    assert {c.device for c in tools._sheets()[0][1].components.values()} == {key}
    answer = tools.call("component_add", {"kind": "device:Other"})
    assert answer["isError"] and "Mine" in answer["content"][0]["text"]


def test_a_device_with_a_command_is_not_simulated(tools):
    user_devices.save_to_library({**user_devices.from_subcircuit(DIVIDER.replace(".ends", ".control\nshell echo x\n.endc\n.ends")),
                                  "name": "Bad"})
    ask(tools, "project_new", path="p.json")
    ask(tools, "component_add", kind="V_SOURCE", connect={"-": "GND"})
    ask(tools, "component_add", kind="device:Bad", connect={"top": "V1.+", "low": "GND"})
    answer = tools.call("sim_operating_point", {})
    assert answer["isError"] and "allow-scripts" in answer["content"][0]["text"]


def test_part_numbers_are_found_and_placed(tools):
    found = ask(tools, "parts_search", query="74HC138")["parts"]
    assert found[0]["kind"] == "LOGIC_IC" and found[0]["params"] == {"device": "74HC138"}
    ask(tools, "project_new", path="p.json")
    pins = ask(tools, "component_add", kind="LOGIC_IC", params=found[0]["params"])["pins"]
    assert len(pins) > 10
    assert ask(tools, "parts_search", query="AT89C52")["parts"][-1]["params"] == {"chip": "AT89C52"}
