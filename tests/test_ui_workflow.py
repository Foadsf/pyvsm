"""User workflow checks using real Qt widgets and viewport mouse events."""
import math

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QToolBar

from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.ui.graphics_items import GRID, led_level_from_current
from pyvsm.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow(circuit=CircuitGraph())
    w.suppress_dialogs = True
    w.show()
    app.processEvents()
    yield w
    w.close()
    app.processEvents()


def click_grid(win, pos):
    point = win.view.mapFromScene(QPointF(pos[0] * GRID, pos[1] * GRID))
    QTest.mouseClick(win.view.viewport(), Qt.LeftButton, pos=point)


def test_default_useful_schematic(app):
    w = MainWindow()
    w.suppress_dialogs = True
    assert len(w.circuit.components) == 4
    assert len(w.circuit.probes) == 2
    assert not w.is_dirty
    assert "Voltage Divider" in w.windowTitle()
    assert w.toolBarArea(w.findChild(QToolBar, "SimToolbar")) == Qt.BottomToolBarArea
    w.close()


def test_palette_mouse_edit_save_roundtrip(win, tmp_path, app):
    win.palette.search.setText("resistor")
    visible = [win.palette.list.item(i) for i in range(win.palette.list.count())
               if not win.palette.list.item(i).isHidden()]
    assert len(visible) == 1
    QTest.keyClick(win.palette.search, Qt.Key_Return)
    assert win.scene.placing == K.RESISTOR
    click_grid(win, (10, 8))
    assert win.circuit.components["R1"].grid_pos == (10, 8)
    assert win.is_dirty
    win.act_select.trigger()
    click_grid(win, (10, 8))
    assert win.scene.selected_refs() == ["R1"]
    win.act_rotate.trigger()
    assert win.circuit.components["R1"].rotation_deg == 90
    win.act_delete.trigger()
    assert "R1" not in win.circuit.components
    win.act_undo.trigger()
    assert "R1" in win.circuit.components
    win.act_redo.trigger()
    assert "R1" not in win.circuit.components
    win.act_undo.trigger()
    target = tmp_path / "roundtrip.json"
    win.save_project(target)
    assert not win.is_dirty
    win.new_project()
    assert not win.circuit.components
    win.open_project(target)
    assert win.circuit.components["R1"].rotation_deg == 90
    assert not win.is_dirty
    win.circuit.set_param("R1", "value", "4.7k")
    assert win.is_dirty
    win.undo()
    assert not win.is_dirty


def test_wiring_via_viewport_and_undo(win):
    win.circuit.add_component(K.RESISTOR, (4, 4))
    win.circuit.add_component(K.RESISTOR, (12, 8))
    click_grid(win, (6, 4))
    assert win.scene._wire_start == (6, 4)
    click_grid(win, (10, 8))
    assert len(win.circuit.wires) == 2
    win.undo()
    assert not win.circuit.wires


def test_no_match_does_not_place(win):
    win.palette.search.setText("no-such-device")
    QTest.keyClick(win.palette.search, Qt.Key_Return)
    assert win.scene.placing is None
    assert win.palette.count.text() == "No matching devices"


def test_placement_preview_and_cancel(win):
    win._on_palette(K.CAPACITOR)
    win.scene._update_ghost((10, 8))
    assert win.scene._ghost.comp.kind == K.CAPACITOR
    assert not win.circuit.components
    QTest.mouseClick(win.view.viewport(), Qt.RightButton, pos=QPoint(150, 100))
    assert win.scene.placing is None and win.scene._ghost is None
    assert win.act_select.isChecked() and not win.act_device.isChecked()


def test_dirty_cancel_preserves_work(win, monkeypatch):
    win.circuit.add_component(K.RESISTOR, (4, 4))
    before = win.circuit.to_dict()
    win.suppress_dialogs = False
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Cancel)
    win.new_project()
    assert win.circuit.to_dict() == before and win.is_dirty
    assert not win.close()
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
    win.new_project()
    assert not win.circuit.components and not win.is_dirty
    win.suppress_dialogs = True


def test_dirty_save_cancellation_preserves_work(win, monkeypatch):
    win.circuit.add_component(K.RESISTOR, (4, 4))
    win.suppress_dialogs = False
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Save)
    monkeypatch.setattr(win, "save_dialog", lambda: False)
    win.new_project()
    assert "R1" in win.circuit.components and win.is_dirty
    win.suppress_dialogs = True


def test_invalid_project_preserves_current_circuit(win, tmp_path):
    win.circuit.add_component(K.RESISTOR, (4, 4))
    before = win.circuit.to_dict()
    path = tmp_path / "invalid.json"
    path.write_text("invalid JSON")
    with pytest.raises(ValueError):
        win.open_project(path)
    assert win.circuit.to_dict() == before


def test_overview_navigation(win, app):
    win.load_demo("Voltage Divider")
    win.palette.overview.repaint()
    app.processEvents()
    center = win.view.mapToScene(win.view.viewport().rect().center())
    QTest.mouseClick(win.palette.overview, Qt.LeftButton, pos=QPoint(25, 25))
    app.processEvents()
    moved = win.view.mapToScene(win.view.viewport().rect().center())
    assert (moved - center).manhattanLength() > 20


def test_unavailable_measurement_is_not_zero(win):
    win.circuit.add_probe((4, 4), "FLOAT")
    probe = win.scene._probes["P1"]
    probe.set_reading(math.nan)
    assert probe.reading is None
    assert led_level_from_current(math.nan) == 0
    win.graph.set_data([0, 1], {"FLOAT": [math.nan, math.nan]})
    win.graph.primary.setPos(.5)
    win.graph.primary.setVisible(True)
    win.graph._update_readout()
    assert "--" in win.graph.readout.text()
    win.graph.set_data([0, 1], {"LIVE": [1., 3.]})
    win.graph._update_readout()
    assert "2 V" in win.graph.readout.text()
