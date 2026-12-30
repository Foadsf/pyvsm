"""Wires drawn with two clicks go around what is there and join only the two ends."""
from __future__ import annotations

import random
import time

import pytest
from PySide6.QtWidgets import QApplication

from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.netlist import extract_netlist
from pyvsm.ui.canvas_scene import CircuitScene


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def nets(circuit) -> set[frozenset[str]]:
    groups: dict[str, set[str]] = {}
    for pin, node in extract_netlist(circuit).pin_to_node.items():
        groups.setdefault(node, set()).add(pin)
    return {frozenset(g) for g in groups.values()}


def draw(scene, circuit, one: str, two: str) -> list:
    """What the second click does; returns the way."""
    def at(name):
        ref, pin = name.split(".", 1)
        return circuit.components[ref].pin_world(pin)
    scene._cancel_wiring()
    scene._wire_start = at(one)
    path = scene._route(at(one), at(two))
    scene._extend_wire(at(two))
    return path


def test_a_wire_back_to_ground_does_not_short_the_circuit(app):
    c = CircuitGraph()
    for kind, at, ref in ((K.V_SOURCE, (4, 10), "V1"), (K.RESISTOR, (10, 6), "R1"), (K.LED, (18, 6), "D1"), (K.GND, (4, 18), "G")):
        c.add_component(kind, at, ref=ref)
    scene = CircuitScene(c)
    for one, two in (("V1.+", "R1.A"), ("R1.B", "D1.A"), ("D1.K", "G.G"), ("V1.-", "G.G")):
        draw(scene, c, one, two)
    assert nets(c) == {frozenset(g) for g in (("V1.+", "R1.A"), ("R1.B", "D1.A"), ("D1.K", "V1.-", "G.G"))}


def test_a_free_way_stays_the_simple_one(app):
    c = CircuitGraph()
    c.add_component(K.RESISTOR, (4, 4), ref="R1")
    c.add_component(K.RESISTOR, (12, 8), ref="R2")
    assert draw(CircuitScene(c), c, "R1.B", "R2.A") == [(6, 4), (10, 4), (10, 8)]
    c.add_component(K.RESISTOR, (20, 8), ref="R3")
    assert draw(CircuitScene(c), c, "R2.B", "R3.A") == [(14, 8), (18, 8)]


def test_wires_cross_but_do_not_run_along_each_other(app):
    c = CircuitGraph()
    c.add_component(K.RESISTOR, (0, 0), ref="R1")
    c.add_component(K.RESISTOR, (20, 0), ref="R2")
    c.add_wire((10, -8), (10, 8))                           # crossed
    c.add_wire((4, 0), (16, 0))                             # in the way
    before = nets(c)
    path = draw(CircuitScene(c), c, "R1.B", "R2.A")
    assert len(path) > 2 and nets(c) == before - {frozenset({"R1.B"}), frozenset({"R2.A"})} | {frozenset({"R1.B", "R2.A"})}


@pytest.mark.parametrize("seed", range(12))
def test_random_sheets_join_only_what_was_clicked(app, seed):
    rnd = random.Random(seed)
    c = CircuitGraph()
    kinds = [(K.RESISTOR, {}), (K.LED, {}), (K.NPN, {}), (K.LOGIC_IC, {"device": "74HC00"}), (K.CAPACITOR, {}), (K.OPAMP, {}), (K.V_SOURCE, {})]
    for k in range(14):
        kind, params = rnd.choice(kinds)
        c.add_component(kind, (k % 5 * 16 + rnd.randrange(3), k // 5 * 22 + rnd.randrange(3)), rnd.choice((0, 90, 180, 270)), params)
    scene = CircuitScene(c)
    pins = [f"{x.ref}.{p.name}" for x in c.components.values() for p in x.pins]
    for _ in range(14):
        one, two = rnd.sample(pins, 2)
        before = nets(c)
        a, b = (next(g for g in before if pin in g) for pin in (one, two))
        draw(scene, c, one, two)
        assert nets(c) == before - {a, b} | {a | b}, (one, two)


def test_the_preview_follows_the_mouse_on_a_large_sheet(app):
    c = CircuitGraph()
    for k in range(600):
        c.add_component(K.RESISTOR, (k % 30 * 8, k // 30 * 6))
    scene = CircuitScene(c)
    scene._wire_start = c.components["R1"].pin_world("A")
    goal = c.components["R330"].pin_world("B")
    scene._route(scene._wire_start, goal)
    start = time.perf_counter()
    for k in range(5):
        scene._route(scene._wire_start, (goal[0] - k, goal[1]))
    assert (time.perf_counter() - start) / 5 < 0.5