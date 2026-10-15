"""Phases 4-6: headless Qt smoke tests (offscreen platform)."""

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine
from pyvsm.model import MCU_KINDS, CircuitGraph, ComponentKind as K
from pyvsm.model.demos import DEMOS
from pyvsm.ui.canvas_scene import PROBE
from pyvsm.ui.graphics_items import GRID, ComponentItem, voltage_color
from pyvsm.ui.main_window import MainWindow, install_instructions


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow(engine=best_engine(), circuit=CircuitGraph())
    w.suppress_dialogs = True
    yield w
    w.stop()
    w.close()


def _click(scene, grid_pt, button=Qt.LeftButton):
    """Drive the scene through its real mouse handlers."""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QPoint
    pos = QPointF(grid_pt[0] * GRID, grid_pt[1] * GRID)
    for kind in (QEvent.GraphicsSceneMousePress, QEvent.GraphicsSceneMouseRelease):
        from PySide6.QtWidgets import QGraphicsSceneMouseEvent
        ev = QGraphicsSceneMouseEvent(kind)
        ev.setScenePos(pos)
        ev.setScreenPos(QPoint(0, 0))
        ev.setButton(button)
        ev.setButtons(button if kind == QEvent.GraphicsSceneMousePress else Qt.NoButton)
        if kind == QEvent.GraphicsSceneMousePress:
            scene.mousePressEvent(ev)
        else:
            scene.mouseReleaseEvent(ev)


def test_place_rotate_delete_undo_redo(win):
    s, c = win.scene, win.circuit
    s.begin_placement(K.RESISTOR)
    _click(s, (10, 10))
    assert "R1" in c.components and c.components["R1"].grid_pos == (10, 10)
    s.begin_placement(None)
    s._items["R1"].setSelected(True)
    s.rotate_selection()
    assert c.components["R1"].rotation_deg == 90
    s._items["R1"].setSelected(True)
    s.delete_selection()
    assert "R1" not in c.components
    win.undo(); assert "R1" in c.components
    win.undo(); assert c.components["R1"].rotation_deg == 0
    win.redo(); assert c.components["R1"].rotation_deg == 90


def test_modeless_wiring_between_pins(win):
    s, c = win.scene, win.circuit
    a = c.add_component(K.RESISTOR, (4, 4))     # pins (2,4) (6,4)
    b = c.add_component(K.RESISTOR, (12, 8))    # pins (10,8) (14,8)
    _click(s, (6, 4))                           # press on a pin -> wiring starts, no tool switch needed
    assert s._wire_start == (6, 4)
    _click(s, (10, 8))                          # click other pin -> L-route added, wiring ends
    assert len(c.wires) == 2
    ends = {(w.start, w.end) for w in c.wires.values()}
    assert ((6, 4), (10, 4)) in ends and ((10, 4), (10, 8)) in ends
    from pyvsm.netlist import extract_netlist
    ext = extract_netlist(c)
    assert ext.pin_to_node["R1.B"] == ext.pin_to_node["R2.A"]
    assert s._wire_start is None


def test_wiring_escape_cancels(win):
    s, c = win.scene, win.circuit
    c.add_component(K.RESISTOR, (4, 4))
    _click(s, (6, 4))
    assert s._wire_start is not None
    s.begin_placement(None); s._cancel_wiring()
    assert s._wire_start is None and not c.wires


def test_place_probe(win):
    win.scene.begin_placement(PROBE)
    _click(win.scene, (3, 3))
    assert win.circuit.probes["P1"].grid_pos == (3, 3)


def test_save_load_export(win, tmp_path):
    win.load_demo("Voltage Divider")
    p = tmp_path / "a.json"
    win.save_project(p)
    win.new_project()
    assert not win.circuit.components
    win.open_project(p)
    assert len(win.circuit.components) == 4
    cir = tmp_path / "a.cir"
    win.export_spice(cir)
    text = cir.read_text()
    assert "V1 n1 0 DC 5" in text and ".op" in text and text.rstrip().endswith(".end")


def test_zoom_shortcuts(win):
    z0 = win.view.transform().m11()
    win.view.zoom_in(); assert win.view.transform().m11() > z0
    win.view.zoom_out(); win.view.zoom_out(); assert win.view.transform().m11() < z0
    win.view.fit_all()


def test_missing_engine_keeps_editor_alive(app, monkeypatch):
    import pyvsm.ui.main_window as mw
    monkeypatch.setattr(mw, "best_engine", lambda: None)
    w = MainWindow(engine=None)
    w.suppress_dialogs = True
    w.load_demo("Voltage Divider")
    w.play()
    assert w.sim_state == "stopped" and w.engine is None
    w.circuit.add_component(K.RESISTOR, (30, 30))   # still editable
    assert "R3" in w.circuit.components
    assert "ngspice" in install_instructions().lower()


@pytest.mark.ngspice
def test_live_wire_colours_on_divider(win):
    if win.engine is None:
        pytest.fail("no ngspice engine")
    win.load_demo("Voltage Divider")
    win.step()
    s = win.scene
    ext = win.coordinator.extracted
    col = {wid: s._wires[wid].pen().color() for wid in s._wires}
    top, mid, gnd = (ext.wire_to_node[w] for w in ("W1", "W3", "W5"))   # W1..: path wires
    v = win.coordinator.latest_node_voltages
    assert v[top] == pytest.approx(5.0, abs=1e-3)
    assert v[mid] == pytest.approx(2.5, abs=1e-3)
    assert col["W1"].red() > col["W1"].blue()                        # 5 V -> red
    assert col["W3"].green() > col["W3"].red() and col["W3"].green() > col["W3"].blue()   # 2.5 V -> green
    assert col["W5"].blue() > col["W5"].red()                        # 0 V -> blue
    assert win.scene._probes["P1"].reading == pytest.approx(2.5, abs=1e-3)


@pytest.mark.ngspice
def test_pot_led_interactive(win):
    if win.engine is None:
        pytest.fail("no ngspice engine")
    win.load_demo("Potentiometer + LED Dimmer")
    win.circuit.set_param("POT1", "alpha", 1.0, record=False)
    win.step()
    bright = win.scene._items["LED1"].led_level
    assert bright > 0.2
    pot = win.scene._items["POT1"]
    pot._set_alpha_from(QPointF(0, 24))         # drag wiper to the bottom (B)
    win.step()
    assert win.scene._items["LED1"].led_level < bright
    assert win.circuit.components["POT1"].params["alpha"] == 0.0


@pytest.mark.ngspice
def test_switch_click_in_simulation(win):
    if win.engine is None:
        pytest.fail("no ngspice engine")
    win.load_demo("RC Filter + Switch")
    win.step()
    sw = win.scene._items["SW1"]
    from PySide6.QtWidgets import QGraphicsSceneMouseEvent
    from PySide6.QtCore import QEvent
    ev = QGraphicsSceneMouseEvent(QEvent.GraphicsSceneMousePress)
    ev.setButton(Qt.LeftButton)
    sw.mousePressEvent(ev)
    assert win.circuit.components["SW1"].params["closed"] is True
    for _ in range(40):
        win.step()
    assert win.coordinator.probe_voltage(win.circuit, "P1") > 1.0


@pytest.mark.ngspice
def test_graph_dual_cursors(win):
    if win.engine is None:
        pytest.fail("no ngspice engine")
    win.load_demo("RC Filter + Switch")
    win.circuit.set_param("SW1", "closed", True, record=False)
    for _ in range(30):
        win.step()
    g = win.graph
    g.primary.setPos(0.025); g.primary.setVisible(True)
    g.reference.setPos(0.005); g.reference.setVisible(True)
    g._update_readout()
    dt, dv = g.delta()
    assert dt == pytest.approx(0.02)
    assert dv["VC"] > 0.5                    # capacitor kept charging between the cursors
    assert "\u0394t" in g.readout.text()


@pytest.mark.ngspice
def test_all_analog_demos_simulate(win):
    if win.engine is None:
        pytest.fail("no ngspice engine")
    for name in DEMOS:
        if any(comp.kind in MCU_KINDS for comp in DEMOS[name]().components.values()):
            continue  # Firmware demos use the asynchronous capture tested in test_schematic_ui.
        win.stop()
        win.load_demo(name)
        win.step()
        assert win.sim_state == "paused", name


def test_double_click_dialog_validation(win):
    from pyvsm.ui.palette_dock import PropertyDialog
    win.circuit.add_component(K.RESISTOR, (4, 4))
    dlg = PropertyDialog(win.circuit, "R1")
    getter = dlg._getters["value"][1]
    dlg._getters["value"] = (dlg._getters["value"][0], lambda: "10kOhm")
    dlg._accept()
    assert dlg.error.text() and win.circuit.components["R1"].params["value"] == "1k"
    dlg._getters["value"] = (dlg._getters["value"][0], lambda: "4.7k")
    dlg._accept()
    assert win.circuit.components["R1"].params["value"] == "4.7k"


def test_voltage_colour_scale():
    assert voltage_color(5, 5).red() > voltage_color(5, 5).blue()
    assert voltage_color(0, 5).blue() > voltage_color(0, 5).red()
