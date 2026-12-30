"""Keyboard shortcuts that the user can change; only the changed ones are stored."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHeaderView, QKeySequenceEdit, QLabel, QLineEdit,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..model.user_devices import data_dir


def settings_file() -> Path:
    return data_dir() / "shortcuts.json"


def commands(window) -> dict:
    """The commands of the window by a name that stays when their title changes."""
    named = {}
    for attr, value in vars(window).items():
        if attr.startswith("act_"):
            for index, action in enumerate(value if isinstance(value, list) else [value]):
                named[action] = attr[4:] if not isinstance(value, list) else f"{attr[4:]}_{index}"
    return {named[a]: a for a in window.actions() if a in named}


def text_of(action) -> str:
    return action.shortcut().toString()


def apply(window, keys: dict[str, str]) -> None:
    """Give every command its default shortcut, or the one in `keys`."""
    for name, action in commands(window).items():
        before = text_of(action)
        after = keys.get(name, window._default_keys.get(name, ""))
        action.setShortcut(QKeySequence(after))
        tip = action.toolTip().removesuffix(f" ({before})") if before else action.toolTip()
        action.setToolTip(f"{tip} ({text_of(action)})" if text_of(action) else tip)


def load() -> dict[str, str]:
    try:
        data = json.loads(settings_file().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def save(window, keys: dict[str, str]) -> None:
    changed = {name: key for name, key in keys.items() if key != window._default_keys.get(name, "")}
    settings_file().parent.mkdir(parents=True, exist_ok=True)
    settings_file().write_text(json.dumps(changed, indent=1), encoding="utf-8")


def conflicts(keys: dict[str, str]) -> dict[str, list[str]]:
    used: dict[str, list[str]] = {}
    for name, key in keys.items():
        if key:
            used.setdefault(QKeySequence(key).toString(), []).append(name)
    return {key: names for key, names in used.items() if len(names) > 1}


class ShortcutDialog(QDialog):
    def __init__(self, window) -> None:
        super().__init__(window)
        self.window_ = window
        self.setWindowTitle("Keyboard Shortcuts")
        self.resize(560, 620)
        self.commands = commands(window)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter by command or key...")
        self.search.setAccessibleName("Filter commands")
        self.search.textChanged.connect(self._filter)
        self.table = QTableWidget(len(self.commands), 2)
        self.table.setObjectName("shortcutTable")
        self.table.setHorizontalHeaderLabels(["Command", "Shortcut (click, then press the keys)"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.edits: dict[str, QKeySequenceEdit] = {}
        for row, (name, action) in enumerate(self.commands.items()):
            item = QTableWidgetItem(action.text().rstrip("."))
            item.setData(Qt.UserRole, name)
            self.table.setItem(row, 0, item)
            edit = QKeySequenceEdit(action.shortcut())
            edit.setClearButtonEnabled(True)
            edit.keySequenceChanged.connect(lambda _key: self._check())
            self.table.setCellWidget(row, 1, edit)
            self.edits[name] = edit
        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet("color:#d0453d;")
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel | QDialogButtonBox.RestoreDefaults)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.RestoreDefaults).clicked.connect(self.restore_defaults)
        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.warning)
        layout.addWidget(self.buttons)
        self._check()

    def keys(self) -> dict[str, str]:
        return {name: edit.keySequence().toString() for name, edit in self.edits.items()}

    def set_key(self, name: str, key: str) -> None:
        self.edits[name].setKeySequence(QKeySequence(key))
        self._check()

    def restore_defaults(self) -> None:
        for name, edit in self.edits.items():
            edit.setKeySequence(QKeySequence(self.window_._default_keys.get(name, "")))
        self._check()

    def _check(self) -> None:
        found = conflicts(self.keys())
        clashing = {name for names in found.values() for name in names}
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            item.setForeground(QColor("#d0453d") if item.data(Qt.UserRole) in clashing else self.palette().text())
        self.warning.setText("\n".join(
            f"{key} is used by {' and '.join(self.commands[n].text().rstrip('.') for n in names)}."
            for key, names in found.items()))
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(not found)

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for row in range(self.table.rowCount()):
            name = self.table.item(row, 0).data(Qt.UserRole)
            hay = f"{self.table.item(row, 0).text()} {self.keys()[name]}".casefold()
            self.table.setRowHidden(row, needle not in hay)

    def accept(self) -> None:
        if conflicts(self.keys()):
            return
        apply(self.window_, self.keys())
        if self.window_._keep_preferences:
            save(self.window_, self.keys())
        super().accept()
