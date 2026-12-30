"""The window during a live simulation, and the project handling around it."""
from __future__ import annotations

import json
import time

import pytest
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.model.types import ComponentKind as K
from pyvsm.ui.main_window import MainWindow, lcd_screen

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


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


def pause(ms):
    # A real event loop, as app.exec() is. QTest.qWait keeps Python's interpreter lock, so threads crawl:
    # finding ngspice for a capture took 20 s instead of 0.1 s.
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait(condition, timeout_s=20.0):
    end = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < end, "timeout"
        pause(10)


def sheet_text(win):
    return win.statusBar().currentMessage()


def test_window_fits_a_laptop_screen(win):
    assert (win.width(), win.height()) == (1366, 768)
    for dock in (win.scope, win.inspector, win.terminal, win.logic_analyser):
        dock.show()
    pause(50)
    assert win.minimumSizeHint().width() <= 1366 and win.minimumSizeHint().height() <= 768
    # The drawing stays fitted when panels take room, until the user zooms.
    rect = win.scene.itemsBoundingRect()
    assert win.view.mapToScene(win.view.viewport().rect()).boundingRect().contains(rect)
    win.view.zoom_in()
    scale = win.view.transform().m11()
    win.scope.hide()
    pause(50)
    assert win.view.transform().m11() == scale


@needs_ngspice
def test_run_edit_pause_resume_stop(win):
    win.load_demo("RC Filter + Switch")
    win.act_play.trigger()
    co = win.coordinator
    wait(lambda: win.live.store.time > 0.1)
    assert win.sim_state == "running" and "RUNNING" in win.sim_label.text()
    probe = next(p.probe_id for p in win.circuit.probes.values() if p.label == "VC")
    assert abs(co.probe_voltage(win.circuit, probe)) < 0.1
    win.circuit.set_param("SW1", "closed", True)
    at = win.live.store.time
    wait(lambda: win.live.store.time > at + 0.6)
    assert co.probe_voltage(win.circuit, probe) > 4.8            # charged without a restart of time
    win.act_pause.trigger()
    pause(150)
    held = win.live.store.time
    pause(150)
    assert win.live.store.time == held and win.timeline.isEnabled()
    win.timeline.setValue(5)
    win.act_play.trigger()
    wait(lambda: win.live.store.time > held + 0.05)
    process = win.live.client._process
    assert win.statusBar().currentMessage().startswith("Running")
    win.act_stop.trigger()
    assert win.sim_state == "stopped" and not win.live.active
    assert win.statusBar().currentMessage().startswith("Stopped")
    wait(lambda: process.poll() is not None, 5)


@needs_ngspice
def test_structure_edit_during_a_run_keeps_time_and_reports_broken_edits(win):
    win.load_demo("Voltage Divider")
    win.act_play.trigger()
    wait(lambda: win.live.store.time > 0.05)
    at = win.live.store.time
    ref = win.circuit.add_component(K.RESISTOR, (30, 30), params={"value": "1k"})
    mid = win.circuit.components["R1"].pin_world("B")
    part = win.circuit.components[ref]
    win.circuit.add_component(K.NET_LABEL, mid, params={"label": "M"})
    win.circuit.add_component(K.NET_LABEL, part.pin_world("A"), params={"label": "M"})
    win.circuit.add_component(K.GND, part.pin_world("B"))
    probe = next(p.probe_id for p in win.circuit.probes.values() if p.label == "MID")
    wait(lambda: win.coordinator.probe_voltage(win.circuit, probe) == pytest.approx(5 / 3, rel=1e-3))
    assert win.live.store.time >= at and win.sim_state == "running"
    grounds = [r for r, c in win.circuit.components.items() if c.kind == K.GND]
    for g in grounds:
        win.circuit.remove_component(g)
    wait(lambda: "not applied" in sheet_text(win))
    assert win.live.active
    for _ in grounds:
        win.undo()
    now = win.live.store.time
    wait(lambda: win.live.store.time > now)


@needs_ngspice
def test_closed_instrument_stays_closed_and_scope_keeps_its_knobs(win):
    win.load_demo("Signal Gen + RC Filter + Scope & Counter")
    win.act_play.trigger()
    wait(lambda: win.scope.isVisible() and win.live.store.time > 0.4)
    assert win.scope.trigger_source.currentText() == "A"
    stats = win.scope.measurements()["A"]
    assert stats["frequency"] == pytest.approx(1000, rel=0.02)
    assert stats["vrms"] == pytest.approx(5 / 2 ** .5, rel=0.03)
    win.scope.timebase.setCurrentIndex(3)
    win.counter.close()
    at = win.live.store.time
    wait(lambda: win.live.store.time > at + 0.5)
    assert win.scope.timebase.currentIndex() == 3
    assert not win.counter.isVisible()


@needs_ngspice
def test_a_crashed_simulation_leaves_a_usable_window(win):
    win.load_demo("Voltage Divider")
    win.act_play.trigger()
    wait(lambda: win.live.store.time > 0.02)
    win.live.client._process.kill()
    wait(lambda: not win.live.active)
    assert win.sim_state == "stopped" and "ended unexpectedly" in sheet_text(win)
    win.act_play.trigger()
    wait(lambda: win.live.store.time > 0.02)


@needs_ngspice
def test_speed_box_slows_the_simulation_down(win):
    win.load_demo("Voltage Divider")
    win.speed_box.setCurrentIndex(win.speed_box.findText("1/10 speed"))
    win.act_play.trigger()
    wait(lambda: win.live.store.time > 0.005)
    begin, wall = win.live.store.time, time.monotonic()
    pause(1000)
    # Never faster than asked for; a busy computer may make it slower.
    advanced, allowed = win.live.store.time - begin, (time.monotonic() - wall) / 10
    assert 0.2 * allowed < advanced < allowed + 0.015


@needs_ngspice
def test_sheets_run_as_one_circuit_and_switching_does_not_stop(win):
    win.new_project()
    source = win.circuit.components[win.circuit.add_component(K.V_SOURCE, (4, 9), params={"dc": "10"})]
    win.circuit.add_component(K.NET_LABEL, source.pin_world("+"), params={"label": "BUS"})
    win.circuit.add_component(K.GND, source.pin_world("-"))
    win.add_sheet("Load")
    r1 = win.circuit.components[win.circuit.add_component(K.RESISTOR, (4, 9))]
    r2 = win.circuit.components[win.circuit.add_component(K.RESISTOR, (8, 9))]
    win.circuit.add_component(K.NET_LABEL, r1.pin_world("A"), params={"label": "BUS"})
    ground = win.circuit.add_component(K.GND, r2.pin_world("B"))
    assert ground == "GND2"                                     # GND1 is on the other sheet
    probe = win.circuit.add_probe(r2.pin_world("A"), "MID")
    win.act_play.trigger()
    wait(lambda: win.live.store.time > 0.02)
    assert win.coordinator.probe_voltage(win.circuit, probe) == pytest.approx(5, rel=1e-3)
    win.sheet_tabs.setCurrentIndex(0)
    at = win.live.store.time
    wait(lambda: win.live.store.time > at + 0.05)
    assert win.sim_state == "running"
    wire_nodes = win.coordinator.extracted.point_to_node
    assert wire_nodes[source.pin_world("+")] in win.coordinator.latest_node_voltages
    win.stop()
    win.capture()
    wait(lambda: win._capture_worker is None)
    assert win.last_capture is not None, sheet_text(win)
    win.sheet_tabs.setCurrentIndex(1)
    assert win.last_capture is not None
    assert win.coordinator.probe_voltage(win.circuit, probe) == pytest.approx(5, rel=1e-3)


def test_unsaved_marker_knows_every_sheet(win, tmp_path):
    win.load_demo("Voltage Divider")
    assert not win.is_dirty
    win.add_sheet("Two")
    assert win.is_dirty
    win.circuit.add_component(K.RESISTOR, (4, 4))
    path = tmp_path / "two.json"
    win.save_project(path)
    assert not win.is_dirty
    win.sheet_tabs.setCurrentIndex(0)
    assert not win.is_dirty                                     # looking is not editing
    win.sheet_tabs.setCurrentIndex(1)
    win.circuit.add_component(K.RESISTOR, (4, 14))
    win.sheet_tabs.setCurrentIndex(0)
    assert win.is_dirty                                         # the change is on the hidden sheet
    win.sheet_tabs.setCurrentIndex(1)
    win.undo()
    assert not win.is_dirty
    win.load_demo("RC Filter + Switch")
    assert win.sheet_tabs.count() == 1
    win.save_project(tmp_path / "one.json")
    assert "sheets" not in json.loads((tmp_path / "one.json").read_text())


@pytest.mark.parametrize("load", [lambda w: w.load_chc102_demo(), lambda w: w.load_mcu_demo(K.ATMEGA328P),
                                  lambda w: w.load_pdf_mwe("PDF: 555 Astable (exp-6 p9)")])
def test_examples_replace_all_sheets_and_are_not_overwritten_by_save(win, load):
    win.add_sheet("stale")
    load(win)
    assert win.sheet_tabs.count() == 1 and win.project_path is None and not win.is_dirty


def test_firmware_on_any_sheet_moves_with_the_project(win, tmp_path):
    (tmp_path / "a").mkdir()
    firmware = tmp_path / "a" / "x.hex"
    firmware.write_text(":00000001FF")
    win.new_project()
    win.add_sheet("CPU")
    ref = win.circuit.add_component(K.AT89C51, (10, 10), params={"firmware": str(firmware)})
    win.save_project(tmp_path / "a" / "p.json")
    data = json.loads((tmp_path / "a" / "p.json").read_text())
    assert data["sheets"][1]["circuit"]["components"][0]["params"]["firmware"] == "x.hex"
    (tmp_path / "a").rename(tmp_path / "b")
    win.open_project(tmp_path / "b" / "p.json")
    win.sheet_tabs.setCurrentIndex(1)
    assert win.circuit.components[ref].params["firmware"] == str(tmp_path / "b" / "x.hex")


def test_sheet_can_be_renamed_and_removed(win):
    win.new_project()
    win.circuit.add_component(K.RESISTOR, (4, 4))
    win.add_sheet("Two")
    win.circuit.add_component(K.RESISTOR, (4, 4))
    win.rename_sheet(1, "Power")
    assert win.sheet_tabs.tabText(1) == "Power"
    win.remove_sheet(0)
    assert win.sheet_tabs.count() == 1 and list(win.circuit.components) == ["R2"]
    assert win.circuit.add_component(K.RESISTOR, (4, 14)) == "R1"


def test_lcd_screen_shows_two_lines():
    assert lcd_screen(b"Hello\nWorld") == ("Hello", "World")
    assert lcd_screen(b"a\r\nb\r\nc") == ("c", "b")
    assert lcd_screen(b"old\n\x0cnew") == ("new", "")


def test_run_shortcuts_are_distinct(win):
    keys = [a.shortcut().toString() for a in win.actions() if not a.shortcut().isEmpty()]
    assert len(set(keys)) == len(keys)
    assert Qt.Key_F12 in [k.key() for k in win.act_play.shortcut()]


@needs_ngspice
def test_python_of_an_opened_file_needs_permission_once(win, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    win.new_project()
    board = win.circuit.components[win.circuit.add_component(K.PYBOARD, (20, 20), params={"script": "pins['D0'] = 1"})]
    win.circuit.add_component(K.GND, board.pin_world("GND"))
    win.circuit.add_component(K.POWER_RAIL, board.pin_world("VCC"), params={"drive_dc": True, "voltage": "3.3"})
    win.save_project(tmp_path / "py.json")
    win.open_project(tmp_path / "py.json")
    asked, answer = [], [QMessageBox.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or answer[0])
    win.suppress_dialogs = False
    try:
        win.act_play.trigger()
        assert len(asked) == 1 and not win.live.active and win.sim_state == "stopped"
        answer[0] = QMessageBox.Yes
        win.act_play.trigger()
        wait(lambda: win.live.active and win.live.store.time > 0.02)
        win.stop()
        win.act_play.trigger()
        assert len(asked) == 2
    finally:
        win.suppress_dialogs = True


@needs_ngspice
def test_no_step_is_lost_when_the_timer_takes_its_frame(win):
    win.load_demo("Voltage Divider")
    win.step()
    begin = time.monotonic()
    for _ in range(100):
        win.step()
    assert win.coordinator.current_time_s == pytest.approx(0.101, abs=1e-6)
    assert time.monotonic() - begin < 15
