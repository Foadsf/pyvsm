"""Buttons and keys under a hand: no press of a live run is lost, however short it is."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import LiveClient, LiveStore
from pyvsm.live.contacts import HOLD_S, QUEUE, Contacts
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.ui.canvas_scene import CircuitScene
from pyvsm.ui.canvas_view import CircuitView
from pyvsm.ui.graphics_items import OPERATED
from test_analog_live import wired

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def button_circuit() -> CircuitGraph:
    """5 V through a button onto 10 kohm."""
    circuit, (_, button, load) = wired((K.V_SOURCE, {"dc": "5"}, {"+": "v", "-": "0"}), (K.PUSHBUTTON, {}, {"A": "v", "B": "p"}),
                                       (K.RESISTOR, {"value": "10k"}, {"A": "p", "B": "0"}))
    assert (button, load) == ("PB1", "R1")
    return circuit


def rises(store: LiveStore, node: str) -> list[tuple[float, float]]:
    """(begin, length) of every time above 2.5 V that has ended."""
    t, v = store.times(), store.series("v")[node]
    out, begin = [], None
    for at, level in zip(t, v > 2.5):
        if level and begin is None:
            begin = at
        elif not level and begin is not None:
            out.append((begin, at - begin))
            begin = None
    return out


def position(circuit, ref="PB1"):
    return circuit.components[ref].params["pressed"]


def test_every_position_lasts_and_presses_follow_each_other():
    contacts, now = Contacts(0.05), 1.0
    c = CircuitGraph()
    c.add_component(K.PUSHBUTTON, (0, 0), ref="PB1")
    contacts.adopt(c, now)
    for pressed in (True, False, True, False):
        c.set_param("PB1", "pressed", pressed)
        given = CircuitGraph()
        given.load_dict(c.to_dict())
        contacts.adopt(given, now)
        assert position(given) is True                      # at once, and still
    seen = []
    while contacts.due() < 10:
        now = contacts.due()
        contacts.move(given, now)
        seen.append((round(now, 6), position(given)))
    assert seen == [(1.05, False), (1.1, True), (1.15, False)]


def test_a_long_press_is_released_without_delay():
    contacts, c = Contacts(0.05), CircuitGraph()
    c.add_component(K.PUSHBUTTON, (0, 0), ref="PB1")
    contacts.adopt(c, 0.0)
    for now, pressed in ((1.0, True), (1.2, False), (1.3, True)):
        c.set_param("PB1", "pressed", pressed)
        contacts.adopt(c, now)
        assert position(c) is pressed


def test_a_hopeless_queue_ends_in_the_last_position_and_parts_may_go():
    contacts, c = Contacts(0.05), CircuitGraph()
    c.add_component(K.PUSHBUTTON, (0, 0), ref="PB1")
    contacts.adopt(c, 0.0)
    wanted = False
    for _ in range(5 * QUEUE + 1):
        wanted = not wanted
        given = CircuitGraph()
        given.load_dict(c.to_dict())
        given.components["PB1"].params["pressed"] = wanted
        contacts.adopt(given, 0.0)
    now = 0.0
    for _ in range(QUEUE + 2):
        now += 0.05
        contacts.move(given, now)
    assert position(given) is wanted and contacts.due() == float("inf")
    given.components["PB1"].params["pressed"] = not wanted
    contacts.adopt(given, now)
    given.components["PB1"].params["pressed"] = wanted
    contacts.adopt(given, now)
    contacts.move(CircuitGraph(), now + 1)                  # the edit that removed the part was refused or is not here yet
    contacts.adopt(CircuitGraph(), now + 1)
    assert contacts.due() == float("inf")


@needs_ngspice
def test_clicks_without_any_length_reach_the_circuit():
    circuit = button_circuit()
    client, store = LiveClient(circuit, run=False, contact_s=HOLD_S), LiveStore()
    try:
        for message in client.wait_frame():
            if message[0] == "frame":
                store.add(message[1])
        for _ in range(3):
            circuit.set_param("PB1", "pressed", True, record=False)
            client.update(circuit)
            circuit.set_param("PB1", "pressed", False, record=False)
            client.update(circuit)
        circuit.set_param("R1", "value", "20k", record=False)   # other edits are not held back
        client.update(circuit)
        client.step(0.4)
        for message in client.wait_frame(steps=1):
            assert message[0] == "frame", message
            store.add(message[1])
        assert store.time == pytest.approx(0.4, abs=1e-6)
        found = rises(store, store.extracted.pin_to_node["R1.A"])
        assert len(found) == 3
        assert [length for _, length in found] == pytest.approx([HOLD_S] * 3, abs=2e-3)
        # Without the option, as scripts and agents use it, an edit takes effect at once.
        client.close()
        client = LiveClient(circuit, run=False)
        circuit.set_param("PB1", "pressed", True, record=False)
        client.update(circuit)
        circuit.set_param("PB1", "pressed", False, record=False)
        client.update(circuit)
        client.step(0.02)
        frame = [m[1] for m in client.wait_frame(steps=1) if m[0] == "frame"][-1]
        assert abs(frame["volts"][frame["extracted"].pin_to_node["R1.A"]]) < 0.1
    finally:
        client.close()


# ------------------------------------------------------------------ the mouse
@pytest.fixture
def sheet():
    app = QApplication.instance() or QApplication([])
    circuit = CircuitGraph()
    scene = CircuitScene(circuit)
    view = CircuitView(scene)
    view.resize(900, 700)
    view.show()
    app.processEvents()
    yield circuit, scene, view
    view.close()


def spot(view, item, x=0.0, y=0.0):
    return view.mapFromScene(item.mapToScene(QPointF(x, y)))


def test_a_second_quick_click_presses_again_instead_of_opening_the_properties(sheet):
    circuit, scene, view = sheet
    ref = circuit.add_component(K.PUSHBUTTON, (0, 0))
    opened, changes = [], []
    scene.edit_properties_requested.connect(opened.append)
    scene.set_interactive(True)
    item = scene._items[ref]
    at = spot(view, item)
    circuit.add_listener(lambda: changes.append(circuit.components[ref].params["pressed"]))
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    QTest.mouseDClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)     # Qt's second press; the test function sends no release
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    assert opened == [] and changes == [True, False, True, False]
    assert not circuit.components[ref].params["pressed"]
    scene.set_interactive(False)
    QTest.mouseDClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    assert opened == [ref]


@pytest.mark.parametrize("kind", sorted(OPERATED, key=str))
def test_what_is_drawn_of_an_operated_part_can_be_clicked(kind):
    """Found in the window: a click on the cap of a button did nothing, only one between its contacts."""
    app = QApplication.instance() or QApplication([])
    circuit = CircuitGraph()
    scene = CircuitScene(circuit)
    item = scene._items[circuit.add_component(kind, (0, 0))]
    image = QImage(600, 600, QImage.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    painter.translate(300, 300)
    item.paint_symbol(painter)
    painter.end()
    drawn = [(x - 300, y - 300) for x in range(0, 600, 2) for y in range(0, 600, 2) if image.pixelColor(x, y).alpha()]
    shape = item.shape()
    reach = shape.boundingRect().adjusted(-15, -15, 15, 15)     # the border of a module is not where it is operated
    assert drawn and all(reach.contains(QPointF(*at)) for at in drawn)
    if kind in (K.PUSHBUTTON, K.SWITCH, K.LOGIC_STATE):
        assert all(shape.contains(QPointF(*at)) for at in drawn if abs(at[0]) < 38)
    assert item.boundingRect().contains(shape.boundingRect())
    del app


def test_a_label_over_a_button_lets_the_click_through_during_a_run(sheet):
    """The label of a pin is as long as the button itself and lies over it."""
    circuit, scene, view = sheet
    ref = circuit.add_component(K.PUSHBUTTON, (0, 0))
    first = next(iter(circuit.components[ref].world_pins().values()))
    label = circuit.add_component(K.NET_LABEL, first, params={"label": "KEY"})
    knob = circuit.add_component(K.POTENTIOMETER, (16, 0))
    other = circuit.add_component(K.NET_LABEL, (16, 0), params={"label": "WIPER"})
    at = next(spot(view, scene._items[ref], x, y) for y in range(0, -20, -2) for x in range(-20, 20, 2)
              if view.itemAt(spot(view, scene._items[ref], x, y)) is scene._items[label]
              and scene._items[ref].contains(QPointF(x, y)))
    opened, changes = [], []
    scene.edit_properties_requested.connect(opened.append)
    circuit.add_listener(lambda: changes.append(circuit.components[ref].params["pressed"]))
    scene.set_interactive(True)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    QTest.mouseDClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    assert changes == [True, False, True, False] and opened == []
    over = next(spot(view, scene._items[knob], x, y) for y in range(-20, 20, 2) for x in range(-20, 20, 2)
                if view.itemAt(spot(view, scene._items[knob], x, y)) is scene._items[other] and scene._items[knob].contains(QPointF(x, y)))
    before, scale = circuit.components[knob].params["alpha"], view.transform().m11()
    QApplication.sendEvent(view.viewport(), QWheelEvent(QPointF(over), QPointF(view.viewport().mapToGlobal(over)), QPoint(), QPoint(0, 120),
                                                        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    assert circuit.components[knob].params["alpha"] > before and view.transform().m11() == scale
    scene.set_interactive(False)
    assert scene.operated_under(view.mapToScene(at), scene._items[label]) is None       # while editing it is the label that is meant


def test_keypad_keys_spring_back_and_control_holds_them(sheet):
    circuit, scene, view = sheet
    ref = circuit.add_component(K.KEYPAD_4X4, (0, 0))
    scene.set_interactive(True)
    item, active = scene._items[ref], lambda: circuit.components[ref].params["pressed_key"]
    five = spot(view, item, -80 + 39 + 16, -66 + 39 + 16)
    QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, five)
    assert active() == "5"
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, five)
    assert active() == "NONE"
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier, five)
    assert active() == "5"
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier, five)
    assert active() == "NONE"


def test_control_holds_a_button_until_the_next_click(sheet):
    circuit, scene, view = sheet
    ref = circuit.add_component(K.PUSHBUTTON, (0, 0))
    scene.set_interactive(True)
    at, pressed = spot(view, scene._items[ref]), lambda: circuit.components[ref].params["pressed"]
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier, at)
    assert pressed()
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, at)
    assert not pressed()


def test_encoder_joystick_and_motion_sensor_under_the_mouse(sheet):
    circuit, scene, view = sheet
    knob, stick, motion = (circuit.add_component(kind, (16 * k, 0)) for k, kind in enumerate((K.ROTARY_ENCODER, K.JOYSTICK, K.PIR_SENSOR)))
    scene.set_interactive(True)
    view.fitInView(scene.itemsBoundingRect(), Qt.KeepAspectRatio)
    of = lambda ref, *names: [circuit.components[ref].params[name] for name in names]
    seen = []
    circuit.add_listener(lambda: seen.append((*of(knob, "pressed"), *of(stick, "x", "y", "pressed"))))

    def wheel(ref, notches):
        at = view.viewport().mapToGlobal(spot(view, scene._items[ref]))
        event = QWheelEvent(QPointF(spot(view, scene._items[ref])), QPointF(at), QPoint(), QPoint(0, 120 * notches), Qt.NoButton, Qt.NoModifier,
                            Qt.NoScrollPhase, False)
        QApplication.sendEvent(view.viewport(), event)
    wheel(knob, 1), wheel(knob, 1), wheel(knob, -1), wheel(knob, -1), wheel(knob, -1)
    assert of(knob, "position") == ["-1"]
    sensor, scale = circuit.add_component(K.TMP36, (0, 16)), view.transform().m11()
    wheel(sensor, 1)
    assert [float(v) for v in of(sensor, "temp_c")] == [30] and view.transform().m11() == scale
    scene.set_interactive(False)
    wheel(knob, 1)
    assert of(knob, "position") == ["-1"] and view.transform().m11() > scale        # while editing the wheel zooms, over a part as well
    view.fitInView(scene.itemsBoundingRect(), Qt.KeepAspectRatio)
    scene.set_interactive(True)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, spot(view, scene._items[knob]))
    assert [pressed for pressed, *_ in seen][-2:] == [True, False]

    item = scene._items[stick]
    QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, spot(view, item))
    QTest.mouseMove(view.viewport(), spot(view, item, 20, -60))
    assert [int(v) for v in of(stick, "x", "y")] == pytest.approx([50, 100], abs=4)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, spot(view, item, 20, -60))
    assert of(stick, "x", "y", "pressed") == ["0", "0", False] and not any(entry[3] for entry in seen)
    QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier, spot(view, item))
    QTest.mouseMove(view.viewport(), spot(view, item) + QPoint(2, 1))               # a hand trembles
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, spot(view, item) + QPoint(2, 1))
    assert [entry[3] for entry in seen][-2:] == [True, False] and of(stick, "x", "y") == ["0", "0"]
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, spot(view, scene._items[motion]))
    assert of(motion, "motion") == [True]
