"""Sheets that the MCP server draws: a person has to be able to read them."""

import pytest

from pyvsm.mcp import editing
from pyvsm.model import CircuitGraph, ComponentKind as K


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
