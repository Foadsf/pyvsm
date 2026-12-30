"""Finding parts, changing one property of many parts at once, and the messages of the circuit check."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QCompleter, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout)

from ..model import SPECS, CircuitGraph, parse_spice_value, validate_param
from ..model.catalog import shown_specs
from .icons import tool_icon

REFERENCE, KIND = "Reference", "Device"
CONDITIONS = ("contains", "equals", "begins with", "is greater than", "is less than")


def matching(circuit: CircuitGraph, prop: str, condition: str, wanted: str) -> list[str]:
    """References of the parts whose property fits. Numbers are compared by value: 1k equals 1000."""
    def number(text):
        try:
            return parse_spice_value(str(text))
        except (ValueError, TypeError):
            return None

    found, wanted = [], wanted.strip()
    for ref, comp in circuit.components.items():
        if prop == REFERENCE:
            value = ref
        elif prop == KIND:
            value = SPECS[comp.kind].title
        elif prop in comp.params:
            value = comp.params[prop]
        else:
            continue
        a, b = number(value), number(wanted)
        text, low = str(value).casefold(), wanted.casefold()
        if (condition == "contains" and low in text or condition == "begins with" and text.startswith(low)
                or condition == "equals" and (text == low or a is not None and b is not None
                                              and abs(a - b) <= 1e-9 * max(abs(a), abs(b)))
                or condition == "is greater than" and a is not None and b is not None and a > b
                or condition == "is less than" and a is not None and b is not None and a < b):
            found.append(ref)
    return found


def assign(circuit: CircuitGraph, refs, prop: str, value: str) -> list[str]:
    """Set `prop` in every part that has it, as one undo step. Nothing changes if one part refuses the value."""
    changes = []
    for ref in refs:
        spec = next((p for p in SPECS[circuit.components[ref].kind].params if p.name == prop), None)
        if spec is not None:
            try:
                changes.append((ref, validate_param(spec, value)))
            except ValueError as exc:
                raise ValueError(f"{ref}: {exc}") from exc
    before = circuit.to_dict()
    with circuit.edit(f"assign {prop}"):
        for ref, clean in changes:
            try:
                circuit.set_param(ref, prop, clean)
            except ValueError as exc:
                circuit.load_dict(before)
                raise ValueError(f"{ref}: {exc}") from exc
    return [ref for ref, _clean in changes]


class FindDialog(QDialog):
    """Type a reference, a value or a device name; the choice is selected and centred on the sheet."""

    def __init__(self, circuit: CircuitGraph, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Find Component")
        self.resize(420, 360)
        self.chosen: str | None = None
        self.search = QLineEdit()
        self.search.setPlaceholderText("Reference, value or device, for example R12 or BME280")
        self.search.setAccessibleName("Find part")
        self.list = QListWidget()
        for ref, comp in circuit.components.items():
            values = ", ".join(str(v) for v in list(comp.params.values())[:2] if v not in ("", None))
            item = QListWidgetItem(f"{ref}    {SPECS[comp.kind].title}" + (f"    {values}" if values else ""))
            item.setData(Qt.UserRole, ref)
            self.list.addItem(item)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._take)
        buttons.rejected.connect(self.reject)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._take)
        self.list.itemDoubleClicked.connect(lambda _it: self._take())
        lay = QVBoxLayout(self)
        for widget in (self.search, self.list, buttons):
            lay.addWidget(widget)
        self._filter("")

    def _filter(self, text: str) -> None:
        text, first = text.strip().casefold(), None
        for i in range(self.list.count()):
            item = self.list.item(i)
            item.setHidden(text not in item.text().casefold())
            if not item.isHidden() and (first is None or item.data(Qt.UserRole).casefold() == text):
                first = item
        self.list.setCurrentItem(first)

    def _take(self) -> None:
        item = self.list.currentItem()
        if item is not None and not item.isHidden():
            self.chosen = item.data(Qt.UserRole)
            self.accept()


class MessagesDialog(QDialog):
    """The findings of the circuit check. A click on one shows its part; the list stays open beside the sheet."""

    def __init__(self, window, diagnostics) -> None:
        super().__init__(window)
        self.setWindowTitle("Circuit Check")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(520, 300)
        self.window_ = window
        self.list = QListWidget()
        self.list.setWordWrap(True)
        for d in sorted(diagnostics, key=lambda d: d.severity.lower() != "error"):
            error = d.severity.lower() == "error"
            item = QListWidgetItem(tool_icon("message_error" if error else "message_warning"), d.message)
            item.setData(Qt.UserRole, d.involved_refs[0] if d.involved_refs else None)
            if d.involved_refs:
                item.setToolTip(f"Show {d.involved_refs[0]}")
            self.list.addItem(item)
        self.list.itemClicked.connect(self._show)
        self.list.itemActivated.connect(self._show)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.close)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Errors prevent a simulation, the other messages do not. Click one to see its part."))
        lay.addWidget(self.list)
        lay.addWidget(buttons)

    def _show(self, item) -> None:
        ref = item.data(Qt.UserRole)
        if ref:
            self.window_._locate_component(ref)


class PropertyTool(QDialog):
    """Select parts by a property, then set a property in all selected parts. It stays open beside the sheet."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self.window_ = window
        self.setWindowTitle("Search and Assign Properties")
        self.setMinimumWidth(440)
        names = sorted({p.name for c in window.circuit.components.values() for p in shown_specs(c)})
        self.prop = QComboBox()
        self.prop.addItems([REFERENCE, KIND, *names])
        self.condition = QComboBox()
        self.condition.addItems(CONDITIONS)
        self.wanted = QLineEdit()
        find = QPushButton("Select Matching")
        find.clicked.connect(self.select)
        self.target = QComboBox()
        self.target.setEditable(True)
        self.target.addItems(names)
        self.target.completer().setCompletionMode(QCompleter.PopupCompletion)
        self.value = QLineEdit()
        change = QPushButton("Assign to Selection")
        change.clicked.connect(self.assign)
        self.result = QLabel("Search selects parts on the sheet; without a search, the present selection is used.")
        self.result.setObjectName("Hint")
        self.result.setWordWrap(True)
        row = QHBoxLayout()
        for widget in (self.prop, self.condition, self.wanted):
            row.addWidget(widget)
        row2 = QHBoxLayout()
        for widget in (self.target, QLabel("="), self.value):
            row2.addWidget(widget)
        form = QFormLayout()
        form.addRow("Where", row)
        form.addRow("", find)
        form.addRow("Set", row2)
        form.addRow("", change)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(self.result)
        lay.addWidget(close)

    def select(self) -> None:
        refs = matching(self.window_.circuit, self.prop.currentText(), self.condition.currentText(), self.wanted.text())
        self.window_.scene.select_refs(refs)
        shown = ", ".join(refs[:12]) + (" ..." if len(refs) > 12 else "")
        self.result.setText(f"{len(refs)} parts selected: {shown}" if refs else "No part fits.")

    def assign(self) -> None:
        circuit = self.window_.circuit
        refs = [r for r in self.window_.scene.selected_refs() if r in circuit.components]
        prop = self.target.currentText().strip()
        try:
            changed = assign(circuit, refs, prop, self.value.text())
        except ValueError as exc:
            self.result.setText(f"Nothing changed. {exc}")
            return
        self.result.setText(f"{prop} = {self.value.text()} in {len(changed)} of {len(refs)} selected parts. "
                            "One undo takes it back." if changed else f"No selected part has a property {prop!r}.")
