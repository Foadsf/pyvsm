"""Independent real-Qt acceptance of editable PDF exercises and native captures."""
import os
import time
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtGui import QAction, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QApplication, QDialogButtonBox, QInputDialog,
                               QLineEdit, QFormLayout)

from pyvsm.model import CircuitGraph
from pyvsm.model.pdf_mwes import PDF_MWES
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.palette_dock import PropertyDialog
from test_pdf_mwes import DIGITS


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    if os.name == "nt" and not QFontDatabase.families():
        for name in ("segoeui.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name))
    return app


@pytest.fixture
def win(app):
    w = MainWindow(circuit=CircuitGraph())
    w.suppress_dialogs = True
    w.resize(1500, 1050)
    w.show()
    app.processEvents()
    yield w
    w.stop()
    wait_capture(w, app)
    w.close()
    app.processEvents()


def wait_capture(w, app, timeout_s=120):
    # Wait in a real Qt event loop, as app.exec() does. A Python processEvents/qWait
    # polling loop keeps the GIL busy and slowed a 2 s gpsim capture from 22 s to 327 s.
    worker = w._capture_worker
    if worker is not None:
        loop = QEventLoop()
        worker.finished.connect(loop.quit)
        QTimer.singleShot(int(timeout_s * 1000), loop.quit)
        if w._capture_worker is not None and not worker.isFinished():
            loop.exec()
    app.processEvents()
    assert w._capture_worker is None, f"native Qt capture did not finish in {timeout_s} seconds"


def load_menu(w, name):
    actions = [a for a in w.findChildren(QAction) if a.text() == name]
    assert len(actions) == 1
    actions[0].trigger()
    assert not w.act_pause.isEnabled() and w.act_step.isEnabled() and w.act_play.isEnabled()
    assert w.project_path is None


def run(w, app):
    w.act_capture.trigger()
    assert w._capture_worker is not None
    assert w.act_stop.isEnabled() and not w.act_step.isEnabled() and not w.act_pause.isEnabled()
    wait_capture(w, app)
    assert w.last_capture is not None, w.sim_label.text() + " | " + w.statusBar().currentMessage()
    mcu = w._has_real_mcu()
    backend = w.last_capture.backend.lower()
    assert ("gpsim" in backend and "sampled gpio" in backend) if mcu else "native transient" in backend
    assert "fallback" not in backend
    assert ("MCU transient capture" in w.sim_label.text()) if mcu else (
        "Transient" in w.sim_label.text() and "MCU" not in w.sim_label.text())
    n = len(w.last_capture.simulation.time_s)
    # A firmware capture has one sample per coupling interval (the CPU clock decides the last instant).
    minimum = w.capture_duration.value() * 1000 / w.capture_step.value()
    assert len(w.graph._t) == n and (n == pytest.approx(minimum, abs=1) if mcu else n >= minimum)
    assert w.graph._t[-1] == pytest.approx(w.capture_duration.value() / 1000, rel=1e-3)
    assert all(len(v) == n and np.isfinite(v).all() for v in w.graph._traces.values())
    expected = {p.label: "V" for p in w.circuit.probes.values()}
    expected.update({p.label: "A" for p in w.circuit.current_probes.values()})
    assert w.graph._units == expected
    assert w.graph.plot.getAxis("right").isVisible() == bool(w.circuit.current_probes)
    labels = [label.text for _, label in w.graph.legend.items]
    assert sorted(labels) == sorted(expected), f"duplicate or missing legend items: {labels}"
    return {k: v.copy() for k, v in w.graph._traces.items()}, w.graph._t.copy()


def edit(w, ref, parameter, value):
    """Use the actual parameter form, keyboard and OK button signal."""
    dialog = PropertyDialog(w.circuit, ref, w)
    dialog.show()
    form = dialog.layout()
    names = list(dialog._getters)
    widget = form.itemAt(names.index(parameter), QFormLayout.FieldRole).widget()
    assert isinstance(widget, QLineEdit)
    widget.selectAll()
    QTest.keyClicks(widget, value)
    buttons = dialog.findChild(QDialogButtonBox)
    QTest.mouseClick(buttons.button(QDialogButtonBox.Ok), Qt.LeftButton)
    assert dialog.result() == 1, dialog.error.text()
    assert w.circuit.components[ref].params[parameter] == value


@pytest.mark.ngspice
@pytest.mark.parametrize("name", list(PDF_MWES))
def test_pdf_menu_native_capture_edit_save_reopen(win, app, tmp_path, name):
    load_menu(win, name)
    settings = win.circuit.simulation
    assert win.capture_duration.value() == pytest.approx(settings["duration_s"] * 1000)
    assert win.capture_step.value() == pytest.approx(settings["max_step_s"] * 1e6)
    original = win.circuit.to_dict()
    target = tmp_path / "editable.json"
    win.save_project(target)
    win.new_project()
    win.open_project(target)
    assert win.circuit.to_dict() == original
    traces, t = run(win, app)
    filename = PDF_MWES[name].__name__
    win.view.fit_all()
    app.processEvents()
    directory = Path(__file__).resolve().parents[1] / "docs" / "renders"
    directory.mkdir(exist_ok=True)
    assert win.grab().save(str(directory / f"pdf_mwe_{filename}.png"))
    if "Oscilloscope" in name:
        # The instrument window opens on Run and shows only the nets wired to A-D.
        assert win.scope.isVisible() and win.scope.instrument_ref == "OSC1"
        assert win.scope._raw["C"] is None and win.scope._raw["D"] is None
        assert "C: not connected" in win.scope.readout.text()
        np.testing.assert_allclose(win.scope._raw["A"], traces["GEN"], atol=1e-12)
        np.testing.assert_allclose(win.scope._raw["B"], traces["DIVIDER"], atol=1e-12)
        before = win.scope.measurements()
        assert before["A"]["vpp"] == pytest.approx(2.0, rel=.01)
        assert before["B"]["vpp"] / before["A"]["vpp"] == pytest.approx(2 / 12, rel=1e-3)
        assert before["A"]["frequency"] == pytest.approx(1000, rel=.01)
        from pyvsm.ui.oscilloscope import SECONDS_PER_DIV
        win.scope.timebase.setCurrentIndex(SECONDS_PER_DIV.index(2e-4))
        assert win.scope.window()[1] - win.scope.window()[0] == pytest.approx(2e-3)
        edit(win, "R2", "value", "10k")
        assert not win.graph._traces and win.last_capture is None and win.scope._raw["A"] is None
        run(win, app)
        after = win.scope.measurements()
        assert after["B"]["vpp"] / after["A"]["vpp"] == pytest.approx(10 / 20, rel=1e-3)
        print(f"MEASURE scope A={before['A']['vpp']:.6g}Vpp f={before['A']['frequency']:.6g}Hz "
              f"B/A={before['B']['vpp'] / before['A']['vpp']:.6g}; R2=10k B/A={after['B']['vpp'] / after['A']['vpp']:.6g}")
    elif "PIC16F84A" in name:
        def edges(values, times):
            rising_or_falling = np.flatnonzero(np.diff((values > 2.5).astype(int)))
            return times[1:][rising_or_falling]
        first = edges(traces["RB0"], t)
        # LED.asm: three nested 3/256/256 decfsz loops = about 591k instruction cycles per half period.
        assert len(first) == 3 and np.diff(first) == pytest.approx([.592, .592], abs=.004)
        assert traces["LED"].max() > .002 and traces["LED"][traces["RB0"] < .5].max() < 1e-6
        # Capture timeline: the schematic LED glows only at instants where RB0 drives it.
        led_item = win.scene._items["D1"]
        on_index, off_index = int(np.argmax(traces["RB0"])), int(np.argmin(traces["RB0"][10:]) + 10)
        win.timeline.setValue(on_index)
        assert led_item.led_level > .1 and win.graph.playhead.value() == pytest.approx(t[on_index])
        win.timeline.setValue(off_index)
        assert led_item.led_level == 0
        win.timeline.setValue(0)
        win.act_animate.trigger()
        QTest.qWait(400)
        assert win.act_animate.isChecked() and 0 < win.timeline.value() < len(t) - 1
        win.act_animate.trigger()
        assert not win.act_animate.isChecked()
        edit(win, "U1", "clock_hz", "8e6")
        assert not win.timeline.isEnabled() and not win.act_animate.isEnabled()
        assert not win.graph._traces and win.last_capture is None
        after, t_after = run(win, app)
        doubled = edges(after["RB0"], t_after)
        assert np.diff(doubled) == pytest.approx([.296] * (len(doubled) - 1), abs=.004) and len(doubled) >= 6
        print(f"MEASURE pic16f84a samples={len(t)} edges={np.round(first, 4)} LEDmax={traces['LED'].max():.4g}A; "
              f"8MHz edges={np.round(doubled, 4)}")
    elif "Counter" in name:
        def displayed(times, frequency):
            # Read both schematic displays at mid-period instants by moving the capture timeline.
            values = []
            for k in range(int(times[-1] * frequency + .5)):
                index = int(np.argmin(abs(times - k / frequency)))
                win.timeline.setValue(index)
                lit = [frozenset(s.lower() for s, on in win.scene._items[ref].segments.items() if on)
                       for ref in ("DS1", "DS2")]
                values.append(None if None in (DIGITS.get(lit[0]), DIGITS.get(lit[1]))
                              else 10 * DIGITS[lit[0]] + DIGITS[lit[1]])
            return values
        # The CARRY probe (Q1 collector) falls while the units show 8 or 9, then rises at each wrap.
        assert traces["CARRY"].max() > 4.5 and traces["CARRY"].min() < .5
        first = displayed(t, 10)
        # 10 Hz, first edge at 0.05 s: at k / 10 s the displays show k mod 100.
        assert first == [k % 100 for k in range(105)]
        win.timeline.setValue(int(np.argmin(abs(t - 4.2))))
        assert win.scene._items["DS1"].segments == dict(zip("ABCDEFG", [False, True, True, False, False, True, True]))
        win.timeline.setValue(0)
        win.act_animate.trigger()
        QTest.qWait(1200)
        assert win.act_animate.isChecked() and 0 < win.timeline.value() < len(t) - 1
        win.act_animate.trigger()
        assert not win.act_animate.isChecked()
        edit(win, "CLK", "frequency", "20")
        assert not win.graph._traces and win.last_capture is None
        after, t_after = run(win, app)
        doubled = displayed(t_after, 20)
        assert doubled == [k % 100 for k in range(210)]
        # Falsifier: cut the Q1 collector -> tens CLK wire; the tens display never leaves 0.
        key = next(k for k, w in win.circuit.wires.items() if (w.start, w.end) == ((2, 7), (26, 7)))
        win.circuit.remove_wire(key)
        _, t_cut = run(win, app)
        cut = displayed(t_cut, 20)
        assert cut == [k % 10 for k in range(210)]
        print(f"MEASURE counter samples={len(t)} 10 Hz readings {first[:3]}..{first[98:103]}; "
              f"20 Hz wraps at k=100; cut carry -> {cut[8:13]}")
    elif "555" in name:
        assert traces["OUT"].min() < .5 and traces["OUT"].max() > 3
        assert traces["LED_SOURCE"].max() > .001 and traces["LED_SINK"].max() > .001
        def period(values, times):
            # Regular astable: every high/low interval is long, and the mean rising-edge spacing is the period.
            edges = times[1:][np.diff(values > 2.5)]
            rising = times[1:][np.diff((values > 2.5).astype(int)) == 1]
            assert np.diff(edges).min() > .1, f"OUT chatters: {np.round(edges, 4)}"
            return float(np.mean(np.diff(rising[rising > 1])))
        before = period(traces["OUT"], t)
        assert before == pytest.approx(np.log(2) * 175e3 * 10e-6, rel=.03)
        edit(win, "C1", "value", "5u")
        assert not win.graph._traces and win.last_capture is None
        after, t_after = run(win, app)
        halved = period(after["OUT"], t_after)
        assert halved / before == pytest.approx(.5, rel=.03)
        print(f"MEASURE timer samples={len(t)}, period={before:.6g}s, half-C period={halved:.6g}s")
    elif "Bridge" in name:
        assert traces["VOUT"].min() > -.05 and traces["VOUT"].max() > 7
        assert np.allclose(traces["LOAD"], traces["VOUT"] / 24, atol=1e-8)
        before = np.count_nonzero(np.diff(traces["AC_TOP"] > 0))
        edit(win, "V1", "frequency", "100")
        edit(win, "V2", "frequency", "100")
        assert not win.graph._traces and win.last_capture is None
        after, _ = run(win, app)
        assert np.count_nonzero(np.diff(after["AC_TOP"] > 0)) > before * 1.7
        print(f"MEASURE bridge samples={len(t)}, VOUTmax={traces['VOUT'].max():.6g}, source crossings={before}")
    else:
        tail = t > .001
        before = np.ptp(traces["VOUT"][tail])
        assert .08 < before < .15 and 1.5 < np.mean(traces["VOUT"][tail]) < 3.5
        edit(win, "R4", "value", "4.7k")
        assert not win.graph._traces and win.last_capture is None
        after, _ = run(win, app)
        changed = np.ptp(after["VOUT"][win.graph._t > .001])
        assert .35 < changed / before < .7
        print(f"MEASURE amplifier samples={len(t)}, swing={before:.6g}, edited swing={changed:.6g}")
    # Native invalid-probe falsifier: real worker must refuse rather than show stale curves.
    win.circuit.add_probe((999, 999), "UNCONNECTED_CONTROL")
    win.act_capture.trigger()
    wait_capture(win, app)
    assert win.last_capture is None and not win.graph._traces
    assert "FAILED" in win.sim_label.text()
    assert "error:" in win.statusBar().currentMessage()
    print("CONTROL invalid voltage probe rejected; graph and capture cleared")


@pytest.mark.ngspice
def test_probe_dialog_direction_floating_return_and_cursor_units(win, app, monkeypatch):
    name = next(n for n in PDF_MWES if "Bridge" in n)
    load_menu(win, name)
    ext = win.compiler.extract(win.circuit)
    before = dict(ext.pin_to_node)
    answers = iter([("V1", True), ("Reverse", True), ("RLOAD.A", True), ("RLOAD.B", True)])
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a, **k: next(answers))
    win.act_current_probe.trigger()
    added_current = list(win.circuit.current_probes.values())[-1]
    assert added_current.component_ref == "V1" and added_current.direction == -1
    win.act_differential_probe.trigger()
    added_voltage = list(win.circuit.probes.values())[-1]
    ext = win.compiler.extract(win.circuit)
    assert ext.pin_to_node == before
    assert ext.point_to_node[added_voltage.reference] != "0"
    traces, t = run(win, app)
    assert np.allclose(traces[added_voltage.label], traces["VOUT"], atol=1e-8)
    branch = win.last_capture.simulation.branch_currents["i(v1)"]
    assert np.allclose(traces[added_current.label], -np.asarray(branch))
    win.graph.primary.setPos(float(t[len(t)//2]))
    win.graph.primary.setVisible(True)
    win.graph.reference.setPos(float(t[len(t)//3]))
    win.graph.reference.setVisible(True)
    win.graph._update_readout()
    assert "ΔI=" in win.graph.readout.text() and "A" in win.graph.readout.text()
    print("MEASURE reverse voltage-source current equals -native branch current; floating differential equals VOUT; cursor ΔI uses A")


@pytest.mark.ngspice
def test_animate_starts_from_mouse_click_and_accessibility_toggle(win, app):
    from PySide6.QtGui import QAccessible
    from PySide6.QtWidgets import QToolBar
    load_menu(win, next(n for n in PDF_MWES if "Oscilloscope" in n))
    run(win, app)
    end = win.timeline.maximum()
    assert win.timeline.value() == end and win.act_animate.isEnabled()
    button = win.findChild(QToolBar, "SimToolbar").widgetForAction(win.act_animate)
    QTest.mouseClick(button, Qt.LeftButton)
    QTest.qWait(600)
    assert win.act_animate.isChecked() and 0 < win.timeline.value() < end
    QTest.mouseClick(button, Qt.LeftButton)
    assert not win.act_animate.isChecked()
    win.timeline.setValue(end)
    # Keyboard / UI Automation path: toggling the button must also start playback.
    QAccessible.queryAccessibleInterface(button).actionInterface().doAction("Toggle")
    QTest.qWait(600)
    assert win.act_animate.isChecked() and 0 < win.timeline.value() < end
    print("CONTROL Animate starts from a mouse click and from the accessibility Toggle action")


def test_stop_signal_cancels_real_qt_worker(win, app, monkeypatch):
    from pyvsm.engine.capture import TransientRunner
    entered = Event()
    snapshots = []
    def controlled(self, circuit, **kwargs):
        snapshots.append(circuit.to_dict())
        entered.set()
        while not kwargs["cancelled"]():
            time.sleep(.005)
        raise RuntimeError("cancelled by UI stop control")
    monkeypatch.setattr(TransientRunner, "run", controlled)
    load_menu(win, next(n for n in PDF_MWES if "555" in n))
    win.act_capture.trigger()
    assert entered.wait(2)
    assert snapshots == [win.circuit.to_dict()]
    win.act_stop.trigger()
    wait_capture(win, app)
    assert "CANCELLED" in win.sim_label.text()
    assert win.last_capture is None and not win.graph._traces and win.view.isEnabled()
    print("CONTROL Stop QAction cancelled running Qt worker and discarded results")


def test_property_dialog_rejects_nonpositive_value(win):
    load_menu(win, next(n for n in PDF_MWES if "555" in n))
    before = win.circuit.components["C1"].params["value"]
    dialog = PropertyDialog(win.circuit, "C1", win)
    dialog.show()
    field = dialog.findChild(QLineEdit)
    field.selectAll()
    QTest.keyClicks(field, "-5u")
    QTest.mouseClick(dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok), Qt.LeftButton)
    assert dialog.error.text() and dialog.result() == 0
    assert win.circuit.components["C1"].params["value"] == before
    dialog.reject()
    print("CONTROL parameter dialog rejected negative capacitance and preserved value")
