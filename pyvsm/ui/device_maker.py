"""Dialogs for drawn devices: the maker, the list of the user's devices, and the properties of a text and a pin."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QPlainTextEdit,
                               QPushButton, QScrollArea, QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ..model import SPECS, ComponentKind as K, pins_of, user_devices
from ..model.drawing import PIN_TYPES, bounds
from .shapes_paint import GRID, paint_shape
from .themes import theme_color

_DIRECTIONS = (("Right", 0), ("Down", 90), ("Left", 180), ("Up", 270))


class SymbolPreview(QWidget):
    """The drawing and pins of a device, as large as fits."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.shapes: list[dict] = []
        self.setMinimumSize(280, 240)

    def show_shapes(self, shapes: list[dict]) -> None:
        self.shapes = shapes
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        p.fillRect(self.rect(), theme_color("canvas_bg"))
        box = bounds(self.shapes)
        if not box:
            return
        area = QRectF(box[0] * GRID, box[1] * GRID, (box[2] - box[0]) * GRID, (box[3] - box[1]) * GRID)
        area = area.adjusted(-30, -30, 30, 30)
        scale = min(self.width() / area.width(), self.height() / area.height(), 2.0)
        p.translate(self.width() / 2, self.height() / 2)
        p.scale(scale, scale)
        p.translate(-area.center())
        for shape in self.shapes:
            paint_shape(p, shape)


def _buttons(dialog: QDialog, accept=None) -> QDialogButtonBox:
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.accepted.connect(accept or dialog.accept)
    box.rejected.connect(dialog.reject)
    return box


class TextDialog(QDialog):
    def __init__(self, shape: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Graphic text")
        shape = shape or {}
        self.text = QPlainTextEdit(shape.get("text", ""))
        self.text.setTabChangesFocus(True)
        self.size_box = QSpinBox()
        self.size_box.setRange(4, 200)
        self.size_box.setValue(int(shape.get("size", 10)))
        self.bold = QCheckBox("Bold")
        self.bold.setChecked(bool(shape.get("bold")))
        self.italic = QCheckBox("Italic")
        self.italic.setChecked(bool(shape.get("italic")))
        self.align = QComboBox()
        self.align.addItems(["left", "center", "right"])
        self.align.setCurrentText(shape.get("align", "left"))
        styles = QHBoxLayout()
        styles.addWidget(self.bold)
        styles.addWidget(self.italic)
        styles.addStretch(1)
        form = QFormLayout(self)
        form.addRow("Text", self.text)
        form.addRow("Size", self.size_box)
        form.addRow("Style", styles)
        form.addRow("Alignment", self.align)
        form.addRow(_buttons(self))
        self.resize(360, 260)
        self.text.setFocus()

    def values(self) -> dict | None:
        text = self.text.toPlainText().strip("\n")
        if not text.strip():
            return None
        return {"text": text, "size": self.size_box.value(), "bold": self.bold.isChecked(),
                "italic": self.italic.isChecked(), "align": self.align.currentText()}


class PinDialog(QDialog):
    def __init__(self, shape: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Device pin")
        self.name = QLineEdit(shape["name"])
        self.number = QLineEdit(shape["number"])
        self.etype = QComboBox()
        self.etype.addItems(PIN_TYPES)
        self.etype.setCurrentText(shape["etype"])
        self.direction = QComboBox()
        for title, angle in _DIRECTIONS:
            self.direction.addItem(title, angle)
        self.direction.setCurrentIndex(self.direction.findData(shape["dir"]))
        self.length = QSpinBox()
        self.length.setRange(0, 20)
        self.length.setValue(shape["length"])
        self.inverted = QCheckBox("Inverted (bubble)")
        self.inverted.setChecked(shape["inverted"])
        self.clock = QCheckBox("Clock input (triangle)")
        self.clock.setChecked(shape["clock"])
        form = QFormLayout(self)
        form.addRow("Name", self.name)
        form.addRow("Number", self.number)
        form.addRow("Electrical type", self.etype)
        form.addRow("Points to", self.direction)
        form.addRow("Length (grid)", self.length)
        form.addRow(self.inverted)
        form.addRow(self.clock)
        form.addRow(_buttons(self))

    def values(self) -> dict:
        return {"name": self.name.text().strip(), "number": self.number.text().strip(),
                "etype": self.etype.currentText(), "dir": self.direction.currentData(), "length": self.length.value(),
                "inverted": self.inverted.isChecked(), "clock": self.clock.isChecked()}


class DeviceMakerDialog(QDialog):
    """Name, texts and model of a device whose drawing and pins are given."""

    def __init__(self, shapes: list[dict], existing: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Make Device")
        self.shapes = shapes
        self.pins = [s for s in shapes if s["type"] == "pin"]
        self.keys = user_devices.pin_keys(self.pins)
        self.definition: dict | None = None
        existing = existing or {}
        self.name = QLineEdit(existing.get("name", ""))
        self.name.setPlaceholderText("e.g. LM358 board")
        self.prefix = QLineEdit(existing.get("prefix", "U"))
        self.value = QLineEdit(existing.get("value", ""))
        self.value.setPlaceholderText("shown under the part")
        self.package = QLineEdit(existing.get("package", ""))
        self.package.setPlaceholderText("e.g. DIL08")
        form = QFormLayout()
        form.addRow("Device name", self.name)
        form.addRow("Reference prefix", self.prefix)
        form.addRow("Value text", self.value)
        form.addRow("Package", self.package)
        self.model = QComboBox()
        self.model.setObjectName("deviceModel")
        self.model.addItem("No simulation model (connector, drawing)", "none")
        self.model.addItem("SPICE subcircuit", "spice")
        self.model.addItem("Behaves like a built-in part", "kind")
        form.addRow("Model", self.model)
        self.pages = QStackedWidget()
        note = QLabel(f"{len(self.pins)} pins. The part connects nets but has no electrical behaviour.")
        note.setWordWrap(True)
        note.setAlignment(Qt.AlignTop)
        self.pages.addWidget(note)
        self.pages.addWidget(self._spice_page())
        self.pages.addWidget(self._kind_page())
        self.model.currentIndexChanged.connect(self.pages.setCurrentIndex)
        self.error = QLabel("")
        self.error.setObjectName("deviceError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color:#d0453d;")
        preview = SymbolPreview()
        preview.show_shapes(shapes)
        left = QVBoxLayout()
        left.addLayout(form)
        left.addWidget(self.pages, 1)
        columns = QHBoxLayout()
        columns.addLayout(left, 3)
        columns.addWidget(preview, 2)
        layout = QVBoxLayout(self)
        layout.addLayout(columns, 1)
        layout.addWidget(self.error)
        layout.addWidget(_buttons(self, self._accept))
        self.resize(820, 620)
        self._fill(existing.get("model", {}))

    # ------------------------------------------------------------- pages
    def _table(self, first: str) -> QTableWidget:
        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels([first, "Pin of the symbol"])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(30)
        table.setSelectionMode(QAbstractItemView.NoSelection)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        return table

    def _spice_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.spice = QPlainTextEdit()
        self.spice.setObjectName("deviceSpice")
        self.spice.setPlaceholderText(".subckt NAME in out gnd\n...\n.ends NAME")
        self.spice.setStyleSheet("font-family:Consolas;")
        self.spice.textChanged.connect(self._read_subcircuits)
        load = QPushButton("From file...")
        load.clicked.connect(self._load_spice)
        self.subckt = QComboBox()
        self.subckt.setObjectName("deviceSubckt")
        self.subckt.currentIndexChanged.connect(self._fill_ports)
        row = QHBoxLayout()
        row.addWidget(QLabel("Subcircuit"))
        row.addWidget(self.subckt, 1)
        row.addWidget(load)
        self.ports = self._table("Connection of the subcircuit")
        layout.addLayout(row)
        layout.addWidget(self.spice, 1)
        layout.addWidget(self.ports, 1)
        self._found: list = []
        return page

    def _load_spice(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "SPICE model", "",
                                              "SPICE files (*.lib *.cir *.sub *.sp *.mod *.spice *.txt);;All files (*)")
        if name:
            try:
                self.set_spice(Path(name).read_text(encoding="utf-8", errors="replace")[:user_devices.MAX_SPICE + 1])
            except OSError as exc:
                self.error.setText(str(exc))

    def set_spice(self, text: str) -> None:
        self.spice.setPlainText(text)

    def _read_subcircuits(self) -> None:
        found = user_devices.subcircuits(self.spice.toPlainText())
        if found == self._found:
            return
        chosen = self.subckt.currentText()
        self._found = found
        self.subckt.blockSignals(True)
        self.subckt.clear()
        self.subckt.addItems([name for name, _ports in found])
        self.subckt.setCurrentIndex(max(0, self.subckt.findText(chosen)) if found else -1)
        self.subckt.blockSignals(False)
        self._fill_ports()

    def _pin_box(self, chosen: str) -> QComboBox:
        box = QComboBox()
        box.addItem("(not connected)", "")
        for key, pin in zip(self.keys, self.pins):
            box.addItem(f"{key}  (number {pin['number']})" if pin["number"] else key, key)
        box.setCurrentIndex(max(0, box.findData(chosen)))
        return box

    def _match(self, names: list[str]) -> list[str]:
        """A first guess: the pin of the same name, else the one with the number of the position, else in order."""
        by_name = {k.lower(): k for k in self.keys}
        by_number = {p["number"]: k for k, p in zip(self.keys, self.pins)}
        chosen: list[str] = [by_name.get(n.lower(), "") for n in names]
        for index, key in enumerate(chosen):
            if not key:
                guess = by_number.get(str(index + 1)) or (self.keys[index] if index < len(self.keys) else "")
                chosen[index] = guess if guess not in chosen else ""
        return chosen

    def _fill_table(self, table: QTableWidget, names: list[str], chosen: list[str]) -> None:
        table.setRowCount(0)                # takes the boxes of an earlier filling away
        table.setRowCount(len(names))
        for row, (name, key) in enumerate(zip(names, chosen)):
            table.setItem(row, 0, QTableWidgetItem(name))
            table.setCellWidget(row, 1, self._pin_box(key))

    def _fill_ports(self) -> None:
        index = self.subckt.currentIndex()
        names = self._found[index][1] if 0 <= index < len(self._found) else []
        self._fill_table(self.ports, names, self._match(names))

    def _kind_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.kind = QComboBox()
        self.kind.setObjectName("deviceKind")
        for kind in sorted(user_devices.base_kinds(), key=lambda k: SPECS[k].title.lower()):
            self.kind.addItem(SPECS[kind].title, kind.value)
        self.kind.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.kind.currentIndexChanged.connect(self._fill_kind)
        self.map = self._table("Connection of the part")
        self.values_box = QWidget()
        self.values_form = QFormLayout(self.values_box)
        self.values_form.setContentsMargins(0, 0, 0, 0)
        self._getters: dict = {}
        layout.addWidget(self.kind)
        layout.addWidget(self.map, 2)
        layout.addWidget(QLabel("Values of a new part"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.values_box)
        scroll.viewport().setAutoFillBackground(False)      # else a box of another shade stands in the dialog
        self.values_box.setAutoFillBackground(False)
        layout.addWidget(scroll, 1)
        return page

    def _fill_kind(self) -> None:
        from .palette_dock import _editor_for
        kind = K(self.kind.currentData())
        while self.values_form.rowCount():
            self.values_form.removeRow(0)
        self._getters = {}
        for spec in SPECS[kind].params:
            if spec.kind != "file":
                widget, getter = _editor_for(spec, spec.default)
                self.values_form.addRow(spec.label, widget)
                self._getters[spec.name] = (spec, getter, widget)
                if SPECS[kind].shape and spec.kind == "choice":
                    widget.currentTextChanged.connect(self._fill_map)
        self._fill_map()

    def _fill_map(self, *_text) -> None:
        """The connections of the part, which may depend on its number."""
        kind = K(self.kind.currentData())
        chosen = {name: getter() for name, (_spec, getter, _w) in self._getters.items() if name in ("device", "part")}
        names = [p.name for p in pins_of(kind, chosen)]
        self._fill_table(self.map, names, self._match(names))

    def _fill(self, model: dict) -> None:
        kind = model.get("type", "none")
        self._fill_kind()
        if kind == "kind":
            self.kind.setCurrentIndex(self.kind.findData(model["kind"]))
            for name, value in model["params"].items():
                spec, _getter, widget = self._getters[name]
                if spec.kind == "bool":
                    widget.setChecked(bool(value))
                elif spec.kind == "choice":
                    widget.setCurrentText(str(value))
                else:
                    widget.setText(str(value))
            names = [self.map.item(row, 0).text() for row in range(self.map.rowCount())]
            self._fill_table(self.map, names, [model["map"].get(n, "") for n in names])
        elif kind == "spice":
            self.set_spice(model["text"])
            self.subckt.setCurrentIndex(self.subckt.findText(model["subckt"]))
            names = self._found[self.subckt.currentIndex()][1]
            self._fill_table(self.ports, names, list(model["ports"]))
        self.model.setCurrentIndex(max(0, self.model.findData(kind)))

    # ------------------------------------------------------------- result
    def _chosen(self, table: QTableWidget) -> list[str]:
        return [table.cellWidget(row, 1).currentData() for row in range(table.rowCount())]

    def model_data(self) -> dict:
        kind = self.model.currentData()
        if kind == "spice":
            return {"type": "spice", "subckt": self.subckt.currentText(), "text": self.spice.toPlainText(),
                    "ports": self._chosen(self.ports)}
        if kind == "kind":
            names = [self.map.item(row, 0).text() for row in range(self.map.rowCount())]
            defaults = {s.name: s.default for s in SPECS[K(self.kind.currentData())].params}
            values = {name: getter() for name, (_spec, getter, _w) in self._getters.items()}
            return {"type": "kind", "kind": self.kind.currentData(),
                    "map": {n: key for n, key in zip(names, self._chosen(self.map)) if key},
                    "params": {n: v for n, v in values.items() if str(v).strip() != str(defaults[n]).strip()}}
        return {"type": "none"}

    def _accept(self) -> None:
        try:
            if not self.name.text().strip():
                raise ValueError("Give the device a name.")
            self.definition = user_devices.make_definition(
                self.name.text(), self.shapes, self.model_data(), self.prefix.text(), self.value.text(),
                self.package.text())
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()


class MyDevicesDialog(QDialog):
    """Devices and symbols of the user library."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self.window_ = window
        self.setWindowTitle("My Devices and Symbols")
        self.list = QListWidget()
        self.list.setObjectName("userDevices")
        self.preview = SymbolPreview()
        self.details = QLabel("")
        self.details.setWordWrap(True)
        self.list.currentTextChanged.connect(self._show)
        self.list.itemDoubleClicked.connect(lambda _item: self._run(window.place_user_entry, True))
        columns = QHBoxLayout()
        columns.addWidget(self.list, 1)
        right = QVBoxLayout()
        right.addWidget(self.preview, 1)
        right.addWidget(self.details)
        columns.addLayout(right, 2)
        buttons = QHBoxLayout()
        for text, run in (("Place", lambda: self._run(window.place_user_entry, True)),
                          ("Edit...", lambda: self._run(window.edit_user_device)),
                          ("Draw on Sheet", lambda: self._run(window.draw_user_entry, True)),
                          ("Export...", lambda: self._run(window.export_user_device)),
                          ("Import...", self._import), ("Delete", lambda: self._run(window.delete_user_device))):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, f=run: f())
            buttons.addWidget(button)
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addLayout(columns, 1)
        layout.addLayout(buttons)
        self.resize(760, 440)
        self.refresh()

    def refresh(self) -> None:
        self.library = user_devices.library()
        current = self.list.currentItem().text() if self.list.currentItem() else ""
        self.list.clear()
        self.list.addItems(list(self.library))
        if self.library:
            self.list.setCurrentRow(list(self.library).index(current) if current in self.library else 0)
        else:
            self.preview.show_shapes([])
            self.details.setText("No devices yet. Draw a symbol with pins, select it and use Library > Make Device.")

    def _show(self, name: str) -> None:
        made = self.library.get(name)
        if not made:
            return
        self.preview.show_shapes(user_devices.shapes_of(made))
        model = made["model"]
        what = {"symbol": "Symbol without pins", "none": "Device without simulation model",
                "spice": f"SPICE subcircuit {model.get('subckt')}", "kind": f"Behaves like {model.get('kind')}"}
        self.details.setText(f"{what[model['type']]}; {len(made['pins'])} pins"
                             + (f"; package {made['package']}" if made["package"] else ""))

    def _run(self, action, close: bool = False) -> None:
        if self.list.currentItem() is None:
            return
        name = self.list.currentItem().text()
        if close:
            self.accept()
        action(name)
        if not close:
            self.refresh()

    def _import(self) -> None:
        self.window_.import_device_dialog()
        self.refresh()
