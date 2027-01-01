"""Editable MCU symbols and actual schematic firmware capture through Qt."""

import json
import os
import time
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QPushButton

from pyvsm.model import MCU_KINDS, SPECS, CircuitGraph, ComponentKind as K, load_project, save_project
from pyvsm.ui.graphics_items import GRID
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.palette_dock import PropertyDialog


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    # Match the production entry point's Windows offscreen font fallback.
    if os.name == "nt" and not QFontDatabase.families():
        for name in ("segoeui.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name))
    return application


@pytest.fixture
def win(app):
    window = MainWindow(circuit=CircuitGraph())
    window.suppress_dialogs = True
    window.show()
    app.processEvents()
    yield window
    window.stop()
    wait_capture(window, app)
    window.close()
    app.processEvents()


def click_grid(window, point):
    pixel = window.view.mapFromScene(QPointF(point[0] * GRID, point[1] * GRID))
    QTest.mouseClick(window.view.viewport(), Qt.LeftButton, pos=pixel)


def wait_capture(window, app, timeout=60):
    deadline = time.monotonic() + timeout
    while window._capture_worker is not None and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(10)
    assert window._capture_worker is None, "firmware capture did not finish"


def save_render(window, name):
    directory = Path(__file__).resolve().parents[1] / "docs" / "renders"
    directory.mkdir(exist_ok=True)
    window.view.fit_all()
    assert window.grab().save(str(directory / name))


@pytest.mark.parametrize("kind,count,clock", [(K.PIC12F629, 8, "4e6"),
                                              (K.ATMEGA328P, 25, "16e6"),
                                              (K.PIC18F452, 35, "4e6")])
def test_editable_symbols_and_clock_validation(win, kind, count, clock):
    assert kind in MCU_KINDS
    win.palette.search.setText(kind.value)
    QTest.keyClick(win.palette.search, Qt.Key_Return)
    click_grid(win, (10, 10))
    win.select_mode()
    component = win.circuit.components["U1"]
    assert component.kind == kind
    assert len(component.pins) == count
    assert len(set(component.world_pins().values())) == count
    choices = {K.ATMEGA328P: {"core": "built-in", "pwm": "exact", "chip": "ATmega328P"}, K.PIC12F629: {"chip": "PIC12F629"},
               K.PIC18F452: {"chip": "PIC18F452", "core": "built-in"}}[kind]
    assert component.params == {"firmware": "", "clock_hz": clock, **choices}
    assert win.act_step.isEnabled()
    assert not win.act_pause.isEnabled()
    for invalid in ("0", "-1", "nan", "inf"):
        with pytest.raises(ValueError):
            win.circuit.set_param("U1", "clock_hz", invalid)
    assert component.params["clock_hz"] == clock
    win.circuit.set_param("U1", "clock_hz", "8Meg")
    assert component.params["clock_hz"] == "8Meg"
    win.view.fit_all()
    assert not win.grab().isNull()


def test_hex_browse_and_relative_project_roundtrip(win, app, tmp_path, monkeypatch):
    firmware = tmp_path / "firmware" / "blink.hex"
    firmware.parent.mkdir()
    firmware.write_text(":00000001FF\n")
    win.circuit.add_component(K.PIC12F629, (10, 10))
    dialog = PropertyDialog(win.circuit, "U1", win)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(firmware), ""))
    QTest.mouseClick(dialog.findChild(QPushButton, "browseFirmware"), Qt.LeftButton)
    assert dialog.findChild(QLineEdit, "firmwarePath").text() == str(firmware)
    dialog._accept()
    target = tmp_path / "project.json"
    save_project(win.circuit, target)
    serialized = json.loads(target.read_text())
    assert serialized["components"][0]["params"]["firmware"] == "firmware/blink.hex"
    loaded = load_project(target)
    assert loaded.components["U1"].params["firmware"] == str(firmware.resolve())
    assert win.circuit.components["U1"].params["firmware"] == str(firmware)


@pytest.mark.parametrize("kind", [K.PIC12F629, K.ATMEGA328P, K.PIC18F452])
def test_packaged_mcu_demo_menu_loads_editable_copy(win, kind):
    action = next(a for a in win.findChildren(__import__('PySide6.QtGui', fromlist=['QAction']).QAction)
                  if a.text() == f"{kind.value} firmware + LED")
    action.trigger()
    assert win.circuit.components["U1"].kind == kind
    assert Path(win.circuit.components["U1"].params["firmware"]).is_file()
    assert win.project_path is None  # Save prompts for a user copy of the template.
    ext = win.compiler.extract(win.circuit)
    assert ext.pin_to_node["R1.A"] != ext.pin_to_node["R1.B"]


def test_worker_snapshot_and_stop_event(win, app, monkeypatch):
    from pyvsm.mcu.circuit_runner import CircuitFirmwareRunner
    entered, stopped = Event(), Event()
    captured_snapshot = []
    def run(self, circuit, **kwargs):
        captured_snapshot.append(circuit.to_dict())
        entered.set()
        while not kwargs["cancelled"]():
            stopped.wait(.005)
        stopped.set()
        raise RuntimeError("cancelled by user")
    monkeypatch.setattr(CircuitFirmwareRunner, "run", run)
    win.circuit.add_component(K.PIC12F629, (10, 10))
    before = win.circuit.to_dict()
    win.act_capture.trigger()
    assert entered.wait(2)
    assert not win.view.isEnabled() and not win.act_delete.isEnabled()
    assert not win.act_pause.isEnabled() and win.act_stop.isEnabled()
    assert captured_snapshot == [before]
    win.act_stop.trigger()
    wait_capture(win, app)
    assert stopped.is_set() and win.view.isEnabled()
    assert win.last_capture is None and not win.graph._traces
    assert "CANCELLED" in win.sim_label.text()


def build_pic12_by_viewport(win, firmware):
    win.palette.search.setText("PIC12F629")
    QTest.keyClick(win.palette.search, Qt.Key_Return)
    click_grid(win, (10, 10))
    win.select_mode()
    win.circuit.set_param("U1", "firmware", str(firmware))
    for kind, position in ((K.V_SOURCE, (-6, 9)), (K.LED, (20, 9)),
                           (K.RESISTOR, (26, 9)), (K.GND, (28, 17)),
                           (K.RESISTOR, (3, 11)), (K.RESISTOR, (3, 13))):
        win.view.centerOn(position[0] * GRID, position[1] * GRID)
        win._on_palette(kind)
        click_grid(win, position)
        win.select_mode()
    win.circuit.set_param("R1", "value", "330")
    win.circuit.set_param("V1", "dc", "3")
    for start, end in (((-6, 7), (7, 7)), ((13, 9), (18, 9)), ((22, 9), (24, 9)),
                       ((28, 9), (28, 17)), ((13, 7), (30, 7)), ((30, 7), (30, 17)),
                       ((30, 17), (28, 17)), ((-6, 11), (-6, 17)), ((-6, 17), (28, 17)),
                       ((5, 11), (7, 11)), ((1, 11), (1, 7)),
                       ((5, 13), (7, 13)), ((1, 13), (-1, 13)), ((-1, 13), (-1, 7)),
                       ((7, 9), (-4, 9)), ((-4, 9), (-4, 17))):
        win.view.centerOn((start[0] + end[0]) * GRID / 2, (start[1] + end[1]) * GRID / 2)
        click_grid(win, start)
        click_grid(win, end)
        win.select_mode()
    win.circuit.add_probe((18, 9), "GP0")
    win.view.fit_all()


@pytest.mark.ngspice
def test_real_pic12_viewport_run_and_invalid_firmware(win, app, tmp_path):
    firmware = Path("C:/dev/scripts/ngspice_cosim/build/tester.hex")
    assert firmware.is_file(), "installed PIC12 fixture is required"
    build_pic12_by_viewport(win, firmware)
    win.act_capture.trigger()            # Run is live on the built-in core; Capture is the gpsim batch
    wait_capture(win, app)
    assert win.last_capture is not None, win.statusBar().currentMessage()
    assert "xspice" in win.last_capture.backend.lower()
    assert win.coordinator.current_time_s == pytest.approx(.15)
    measured = {pin.name: win.last_capture.simulation.v(win.last_capture.extracted.pin_to_node[f"U1.{pin.name}"])
                for pin in win.circuit.components["U1"].pins}
    assert max(win.graph._traces["GP0"]) > 2.5, f"pins={measured}; trace={win.last_capture.raw_trace[-1000:]}"
    assert min(win.graph._traces["GP0"]) < 1
    assert win.scene._results is not None
    assert "MCU transient capture" in win.sim_label.text()
    assert "ROOT SHEET" in win.sheet_header.text()
    assert win.act_step.isEnabled()
    save_render(win, "schematic_pic12_capture.png")
    win.circuit.set_param("U1", "firmware", str(tmp_path / "missing.hex"))
    assert win.last_capture is None and not win.graph._traces
    win.act_capture.trigger()            # Run is live on the built-in core; Capture is the gpsim batch
    wait_capture(win, app)
    assert win.last_capture is None and "FAILED" in win.sim_label.text()
    assert "existing firmware" in win.statusBar().currentMessage().lower()


@pytest.mark.ngspice
@pytest.mark.parametrize("kind,pin,backend", [(K.ATMEGA328P, "PB5", "simavr"),
                                            (K.PIC18F452, "RB5", "gpsim")])
def test_real_avr_pic18_edit_wire_run_firmware_control(win, app, tmp_path, kind, pin, backend):
    from pyvsm.backends.examples import build_example
    high = build_example(SPECS[kind].title, tmp_path / "high", high=True)
    low = build_example(SPECS[kind].title, tmp_path / "low", high=False)
    win.palette.search.setText(kind.value)
    QTest.keyClick(win.palette.search, Qt.Key_Return)
    click_grid(win, (20, 22))
    win.select_mode()
    mcu = win.circuit.components["U1"]
    win.circuit.set_param("U1", "firmware", str(high.path))
    positive, negative = ("VCC", "GND") if kind == K.ATMEGA328P else ("VDD", "VSS")
    vcc, gnd, output = (mcu.pin_world(name) for name in (positive, negative, pin))
    bottom = max(point[1] for point in mcu.world_pins().values()) + 4
    for component_kind, position, rotation in (
            (K.V_SOURCE, (2, vcc[1] - 2), 0), (K.LED, (8, output[1]), 180),
            (K.RESISTOR, (12, output[1]), 0), (K.GND, (6, bottom), 0)):
        win.view.centerOn(position[0] * GRID, position[1] * GRID)
        win._on_palette(component_kind)
        win.scene.place_rotation = rotation
        click_grid(win, position)
        win.select_mode()
    assert len(win.circuit.components) == 5
    win.circuit.set_param("R1", "value", "330")
    paths = ((vcc, (4, vcc[1]), (4, vcc[1] - 4), (2, vcc[1] - 4)),
             (gnd, (0, gnd[1]), (0, bottom), (6, bottom)),
             ((2, vcc[1]), (2, gnd[1])), (output, (14, output[1])),
             ((6, output[1]), (6, bottom)))
    for path in paths:
        for start, end in zip(path, path[1:]):
            win.view.centerOn((start[0] + end[0]) * GRID / 2, (start[1] + end[1]) * GRID / 2)
            click_grid(win, start)
            click_grid(win, end)
            win.select_mode()
    win.circuit.add_probe(output, pin)
    win.capture_duration.setValue(10)
    win.act_capture.trigger()
    wait_capture(win, app)
    assert win.last_capture is not None, win.statusBar().currentMessage()
    assert backend in win.last_capture.backend.lower()
    high_voltage = win.coordinator.probe_voltage(win.circuit, "P1")
    assert high_voltage > 4
    assert win.scene._items["LED1"].led_level > .1
    save_render(win, f"schematic_{kind.value.lower()}_capture.png")
    win.circuit.set_param("U1", "firmware", str(low.path))
    assert win.last_capture is None and not win.graph._traces
    win.act_capture.trigger()
    wait_capture(win, app)
    assert win.last_capture is not None, win.statusBar().currentMessage()
    assert win.coordinator.probe_voltage(win.circuit, "P1") < 1
    assert win.scene._items["LED1"].led_level < .01
