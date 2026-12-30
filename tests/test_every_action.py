"""Every entry of the menus and toolbars is used once: none may end in an unexpected error."""
from __future__ import annotations

import sys
import traceback

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QFileDialog, QToolButton

from pyvsm.model import ComponentKind as K
from pyvsm.model.demos import SHEET_DEMOS
from pyvsm.ui.main_window import MainWindow

SKIP = {"Quit"}


@pytest.fixture
def app(monkeypatch):
    app = QApplication.instance() or QApplication([])
    for name in ("getOpenFileName", "getSaveFileName", "getOpenFileNames"):
        monkeypatch.setattr(QFileDialog, name, lambda *_a, **_k: ("", ""))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_a, **_k: "")
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda *_a: True)
    return app


def actions(window):
    seen, out = set(), []

    def walk(menu, path):
        for action in menu.actions():
            if action.menu():
                walk(action.menu(), f"{path} > {action.text()}")
            elif not action.isSeparator() and action.text().replace("&", "") not in SKIP and id(action) not in seen:
                seen.add(id(action))
                out.append((f"{path} > {action.text()}", action))
    walk(window.menuBar(), "")
    for button in window.findChildren(QToolButton):
        if (action := button.defaultAction()) and id(action) not in seen and action.text() not in SKIP and not action.menu():
            seen.add(id(action))
            out.append((f"button {action.text()}", action))
    return out


@pytest.mark.parametrize("state", ["empty", "part selected", "sheets"])
def test_every_action_works(app, monkeypatch, state):
    window, errors, running = MainWindow(), [], [""]
    monkeypatch.setattr(window, "_may_replace", lambda: True)
    monkeypatch.setattr(window, "_confirm_discard", lambda: True)
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, tb: errors.append(
        f"{running[0]}: {kind.__name__}: {exc}\n{''.join(traceback.format_tb(tb)[-2:])}"))
    closer = QTimer()
    closer.setInterval(30)

    def close_dialogs():
        for widget in (app.activeModalWidget(), app.activePopupWidget()):
            if widget is not None:
                widget.reject() if hasattr(widget, "reject") else widget.close()
    closer.timeout.connect(close_dialogs)
    closer.start()
    window.show()

    def prepare():
        window.live.stop() if hasattr(window.live, "stop") else None
        if state == "sheets":
            window._adopt(next(iter(SHEET_DEMOS.values()))(), "sheets")
        else:
            window.new_project()
            if state != "empty":
                ref = window.circuit.add_component(K.RESISTOR, (10, 6))
                window.scene._items[ref].setSelected(True)
    entries = [name for name, _ in actions(window)]
    assert len(entries) > 100
    for name in entries:
        prepare()
        running[0] = name
        action = dict(actions(window)).get(name)            # some entries are made anew
        if action is not None and action.isEnabled():
            try:
                action.trigger()
            except Exception as exc:  # noqa: BLE001 -- PySide passes some through
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
            app.processEvents()
    closer.stop()
    prepare()
    window.circuit._undo.clear()
    window.close()
    assert not errors, "\n".join(errors)