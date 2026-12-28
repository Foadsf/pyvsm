"""Component palette + property inspector."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDockWidget, QFormLayout,
                               QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QVBoxLayout,
                               QWidget)

from ..model import SPECS, CircuitGraph, ParamSpec, validate_param
from .canvas_scene import PROBE
from .overview import Overview


class PaletteDock(QDockWidget):
    kind_selected = Signal(object)   # ComponentKind | PROBE | None

    def __init__(self, parent=None, view=None) -> None:
        super().__init__("DEVICES", parent)
        self.setObjectName("PaletteDock")
        self.setMinimumWidth(218)
        self.setMaximumWidth(310)
        self.setFeatures(QDockWidget.DockWidgetClosable)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search devices...")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Filter by device name or category; Enter selects the first match")
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._pick_first)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.headings: list[QListWidgetItem] = []
        category = None
        order = list(dict.fromkeys(spec.category for spec in SPECS.values()))
        for kind, spec in sorted(SPECS.items(), key=lambda item: order.index(item[1].category)):
            if spec.category != category:
                category = spec.category
                heading = QListWidgetItem(category.upper())
                heading.setFlags(Qt.NoItemFlags)
                font = heading.font()
                font.setBold(True)
                heading.setFont(font)
                self.headings.append(heading)
                self.list.addItem(heading)
            it = QListWidgetItem(f"{spec.title}")
            it.setData(Qt.UserRole + 1, spec.category)
            it.setData(Qt.UserRole, kind)
            it.setToolTip("Manual digital pin levels only; no firmware execution" if kind.name == "MCU_PLACEHOLDER"
                          else f"{spec.title}: select, then click the sheet to place")
            self.list.addItem(it)
        probe = QListWidgetItem("Voltage Probe")
        probe.setData(Qt.UserRole, PROBE)
        self.list.addItem(probe)
        self.list.itemClicked.connect(lambda it: None if it in self.headings else self.kind_selected.emit(it.data(Qt.UserRole)))
        hint = QLabel("Select a device, then click to place.\nClick a pin to wire. Esc returns to select.\nR: rotate   Del: delete   Middle-drag: pan")
        hint.setWordWrap(True)
        hint.setStyleSheet("padding:6px; font-size:9pt;")
        self.count = QLabel("")
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(5, 5, 5, 5)
        if view is not None:
            lay.addWidget(QLabel("OVERVIEW"))
            self.overview = Overview(view, box)
            lay.addWidget(self.overview)
        lay.addWidget(self.search)
        lay.addWidget(self.count)
        lay.addWidget(self.list)
        lay.addWidget(hint)
        self.setWidget(box)
        self._filter("")

    def _filter(self, text: str) -> None:
        count = 0
        text = text.strip().casefold()
        for heading in self.headings:
            heading.setHidden(bool(text))
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item in self.headings:
                continue
            match = text in item.text().casefold() or text in str(item.data(Qt.UserRole + 1)).casefold()
            item.setHidden(not match)
            count += match
        self.count.setText(f"{count} devices" if count else "No matching devices")

    def _pick_first(self) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not item.isHidden() and item not in self.headings:
                self.list.setCurrentItem(item)
                self.kind_selected.emit(item.data(Qt.UserRole))
                break

    def clear_selection(self) -> None:
        self.list.clearSelection()
        self.list.setCurrentItem(None)


def _editor_for(spec: ParamSpec, value):
    if spec.kind == "bool":
        w = QCheckBox()
        w.setChecked(bool(value))
        return w, w.isChecked
    if spec.kind == "choice":
        w = QComboBox()
        w.addItems(spec.choices)
        w.setCurrentText(str(value))
        return w, w.currentText
    w = QLineEdit(str(value))
    if spec.kind == "file":
        w.setObjectName("firmwarePath")
        box = QWidget()
        layout = QHBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        browse = QPushButton("Browse...")
        browse.setObjectName("browseFirmware")
        def select_file():
            filename, _ = QFileDialog.getOpenFileName(box, spec.label, w.text(),
                                                     "Firmware (*.hex *.ihx *.elf *.axf *.bin *.txt);;All files (*)" if spec.name == "firmware"
                                                     else "All files (*)")
            if filename:
                w.setText(filename)
        browse.clicked.connect(select_file)
        layout.addWidget(w)
        layout.addWidget(browse)
        return box, w.text
    return w, w.text


class PropertyDialog(QDialog):
    """Modal editor for one component; validates with the same rules the model enforces."""

    def __init__(self, circuit: CircuitGraph, ref: str, parent=None) -> None:
        super().__init__(parent)
        self.circuit, self.ref = circuit, ref
        comp = circuit.components[ref]
        self.setWindowTitle(f"{ref} - {SPECS[comp.kind].title}")
        form = QFormLayout(self)
        self._getters: dict[str, tuple[ParamSpec, object]] = {}
        for spec in SPECS[comp.kind].params:
            widget, getter = _editor_for(spec, comp.params.get(spec.name, spec.default))
            form.addRow(spec.label, widget)
            self._getters[spec.name] = (spec, getter)
        if not self._getters:
            form.addRow(QLabel("This part has no editable parameters."))
        self.error = QLabel("")
        self.error.setStyleSheet("color:#f38ba8;")
        form.addRow(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _accept(self) -> None:
        cleaned = {}
        try:
            for name, (spec, getter) in self._getters.items():
                cleaned[name] = validate_param(spec, getter())
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        for name, value in cleaned.items():
            self.circuit.set_param(self.ref, name, value)
        self.accept()


def edit_component(circuit: CircuitGraph, ref: str, parent=None) -> bool:
    if ref not in circuit.components:
        return False
    if not SPECS[circuit.components[ref].kind].params:
        QMessageBox.information(parent, ref, "This part has no editable parameters.")
        return False
    return PropertyDialog(circuit, ref, parent).exec() == QDialog.Accepted
