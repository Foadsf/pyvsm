"""Unexpected errors are shown, and outlines of parts do not change without the scene knowing."""
from __future__ import annotations

import sys
import threading

import numpy as np
import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from pyvsm.model import CircuitGraph
from pyvsm.model import ComponentKind as K
from pyvsm.ui.canvas_scene import CircuitScene
from pyvsm.ui.errors import ErrorReport
from pyvsm.ui.graph_dock import compute_bode_margins
from pyvsm.ui.main_window import MainWindow


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def report(app, monkeypatch):
    printed = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, tb: printed.append(str(exc)))
    window = MainWindow()
    made = ErrorReport(window)
    made.install()
    made.printed = printed
    yield made
    window.close()


def run(app, milliseconds=60):
    """As the program does; processEvents() called by hand would raise the error here instead."""
    loop = QEventLoop()             # app.quit() would close the message as well
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def fail(text="broken part"):
    raise RuntimeError(text)


def test_an_error_in_a_slot_is_shown_with_its_place(app, report):
    QTimer.singleShot(0, fail)
    run(app)
    assert report.printed == ["broken part"]            # still on the console
    assert "RuntimeError: broken part" in report.box.informativeText()
    assert "in fail" in report.box.detailedText()
    assert not report.box.isModal()


def test_an_error_that_repeats_is_shown_once(app, report):
    for _ in range(5):
        QTimer.singleShot(0, fail)
        run(app)
    assert len(report.printed) == 5 and report.box.detailedText().count("Traceback") == 1
    report.box.close()
    app.processEvents()
    QTimer.singleShot(0, fail)
    run(app)
    assert report.box is None


def test_an_error_of_another_thread_is_shown_by_the_window(app, report):
    def work():
        try:
            fail("in a thread")
        except RuntimeError:
            sys.excepthook(*sys.exc_info())
    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    assert report.box is None                           # nothing drawn from outside the window's thread
    app.processEvents()
    assert "in a thread" in report.box.informativeText()


@pytest.mark.parametrize("kind", [K.RESISTOR, K.LOGIC_STATE, K.NET_LABEL, K.SHEET_SYMBOL, K.V_SOURCE])
def test_an_outline_changes_only_with_the_scene(app, kind):
    circuit = CircuitGraph()
    scene = CircuitScene(circuit)
    ref = circuit.add_component(kind, (10, 10))
    item, part = scene._items[ref], circuit.components[ref]
    before = item.boundingRect()
    part.rotation_deg = 90                              # what Rotate does before the scene is told
    part.params = {**part.params, "name": "A_MUCH_LONGER_NAME_THAN_BEFORE", "circuit": "a_long_circuit_name_" * 3}
    assert item.boundingRect() == before
    circuit._notify() if hasattr(circuit, "_notify") else scene.refresh()
    assert scene._items[ref].boundingRect() != before


@pytest.mark.parametrize("name", ["bad.pdsprj", "bad.json", "bad.kicad_sch", "missing.json"])
def test_a_file_that_cannot_be_opened_gets_a_message(app, monkeypatch, tmp_path, name):
    told = []
    monkeypatch.setattr("pyvsm.ui.main_window.QMessageBox.warning", lambda _w, title, text: told.append((title, text)))
    if "missing" not in name:
        (tmp_path / name).write_text("not a project", encoding="utf-8")
    window = MainWindow()
    before = window.circuit.to_dict()
    window.open_or_tell(tmp_path / name)
    assert len(told) == 1 and name in told[0][1]
    assert window.circuit.to_dict() == before
    window.close()


def test_a_corner_below_the_sweep_is_not_reported():
    freqs = np.logspace(1, 6, 126)
    corner = {fc: compute_bode_margins(freqs, -10 * np.log10(1 + (freqs / fc) ** 2), -np.degrees(np.arctan(freqs / fc)))["fc_hz"]
              for fc in (0.01, 1.0, 100.0, 1e4)}
    assert np.isnan(corner[0.01]) and np.isnan(corner[1.0])
    assert corner[100.0] == pytest.approx(100, rel=0.02) and corner[1e4] == pytest.approx(1e4, rel=0.02)


def test_the_frequency_axis_of_a_bode_plot_is_in_hertz(app):
    window = MainWindow()
    axis = window.graph.plot.getAxis("bottom")
    window.graph._set_log(x=True, y=False)
    window.graph.plot.setLabel("bottom", "frequency", units="Hz")
    window.graph.plot.setXRange(1, 6)
    app.processEvents()
    assert "(Hz)" in axis.labelString()
    window.graph._set_log(x=False, y=False)
    window.graph.plot.setXRange(0, 1e6)
    assert "(MHz)" in axis.labelString()
    window.close()
