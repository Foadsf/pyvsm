"""Component palette + property inspector."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDockWidget, QFormLayout,
                               QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPushButton, QStyledItemDelegate, QStyleOptionViewItem, QVBoxLayout,
                               QWidget)

from ..model import SPECS, CircuitGraph, ParamSpec, packages, user_devices, validate_param
from ..model.catalog import shown_specs, shown_value
from ..model.circuit import ALWAYS_USED
from ..model.library_index import entry_of, part_entries
from ..model.types import ComponentKind as K
from .canvas_scene import PROBE
from .overview import Overview, symbol_pixmap


# What the object selector offers in each mode of the tool column: title, and the kinds it lists. `None` lists
# every part by category. Entries of a tuple are (text, what), where `what` is a kind, PROBE, a preset or an action.
GENERATORS = (("DC", ("preset", K.V_SOURCE, {"waveform": "DC"})),
              ("SINE", ("preset", K.V_SOURCE, {"waveform": "SIN"})),
              ("PULSE", ("preset", K.V_SOURCE, {"waveform": "PULSE"})),
              ("CURRENT SOURCE", K.I_SOURCE), ("DCLOCK (digital clock)", K.DCLOCK),
              ("DPATTERN (4-bit pattern)", K.PATTERN_GEN), ("SIGNAL GENERATOR", K.SIGNAL_GEN),
              ("RANDOM (noise)", ("preset", K.WAVE_SOURCE, {"source": "NOISE"})), ("AUDIO (WAV file)", ("preset", K.WAVE_SOURCE, {"source": "WAV"})),
              ("FILE (CSV data)", ("preset", K.WAVE_SOURCE, {"source": "CSV"})))
MODES: dict[str, tuple[str, tuple | None]] = {
    "device": ("DEVICES", None),
    "terminal": ("TERMINALS", (("GROUND", K.GND), ("POWER", K.POWER_RAIL), ("DEFAULT (net label)", K.NET_LABEL),
                               ("LOGIC STATE (input)", K.LOGIC_STATE), ("LOGIC PROBE (output)", K.LOGIC_PROBE))),
    "graph": ("GRAPHS", (("ANALOGUE (transient)", ("action", "graph")), ("DIGITAL (logic)", ("action", "digital")),
                         ("FREQUENCY (Bode)", ("action", "ac")), ("TRANSFER (DC sweep)", ("action", "dc")),
                         ("NOISE", ("action", "noise")), ("PARAMETRIC", ("action", "parametric")),
                         ("MONTE CARLO", ("action", "monte_carlo")), ("TEMPERATURE", ("action", "temperature")),
                         ("OPERATING POINT", ("action", "op")))),
    "generator": ("GENERATORS", GENERATORS),
    "probe": ("PROBES", (("VOLTAGE", PROBE), ("VOLTAGE, differential", ("action", "differential_probe")),
                         ("CURRENT", ("action", "current_probe")))),
    "instrument": ("INSTRUMENTS", (("OSCILLOSCOPE", K.OSCILLOSCOPE), ("LOGIC ANALYSER", K.LOGIC_ANALYSER),
                                   ("COUNTER TIMER", K.COUNTER_TIMER), ("VIRTUAL TERMINAL", K.VIRTUAL_TERMINAL),
                                   ("SPI DEBUGGER", K.SPI_DEBUGGER), ("I2C DEBUGGER", K.I2C_DEBUGGER),
                                   ("CAN TRANSCEIVER", K.CAN_TRANSCEIVER), ("SIGNAL GENERATOR", K.SIGNAL_GEN),
                                   ("PATTERN GENERATOR", K.PATTERN_GEN), ("DC VOLTMETER", K.VOLTMETER),
                                   ("DC AMMETER", K.AMMETER), ("WATTMETER", K.WATTMETER))),
}
_WHAT = Qt.UserRole


class _SymbolDelegate(QStyledItemDelegate):
    """Draws the symbol of a part in front of its name, and only for rows that are on the screen."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        kind = kind_of(index.data(_WHAT))
        if kind is not None:
            option.features |= QStyleOptionViewItem.HasDecoration
            option.decorationSize = QSize(40, 30)
            option.icon = QIcon(symbol_pixmap(kind, 40, 30, device=device_of(index.data(_WHAT))))


def kind_of(what) -> K | None:
    if isinstance(what, (tuple, list)):
        what = what[1] if what[0] == "preset" else None
    return None if what is None or what == PROBE else K(what)


def used_entry(kind, params: dict):
    """How the list of the design names a part: its drawn device, its part number, or its kind."""
    if params.get("@device"):
        return "preset", kind, {"@device": params["@device"]}
    number = entry_of(kind, params)
    return ("preset", kind, number.params) if number else kind


def device_of(what) -> str:
    """The drawn device of an entry ("preset", kind, {"@device": key}), or an empty string."""
    return what[2].get("@device", "") if isinstance(what, (tuple, list)) and what[0] == "preset" else ""


class PaletteDock(QDockWidget):
    """Overview, and the object selector: a list whose content follows the mode chosen in the tool column."""

    kind_selected = Signal(object)      # ComponentKind | PROBE | None
    preset_selected = Signal(object, dict)
    action_selected = Signal(str)
    pick_requested = Signal()
    library_requested = Signal()

    def __init__(self, parent=None, view=None) -> None:
        super().__init__("OBJECTS", parent)
        self.setObjectName("PaletteDock")
        self.setMinimumWidth(218)
        self.setMaximumWidth(340)
        self.setFeatures(QDockWidget.DockWidgetClosable)
        self.mode = "device"
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search devices...")
        self.search.setAccessibleName("Search devices")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Filter by device name or category; Enter selects the first match")
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._pick_first)
        self.list = self._make_list()
        self.headings: list[QListWidgetItem] = []
        self._numbers: list[QListWidgetItem] = []      # part numbers that the present search found
        category = None
        order = list(dict.fromkeys(spec.category for spec in SPECS.values()))
        for kind, spec in sorted(SPECS.items(), key=lambda item: order.index(item[1].category)):
            if kind == K.SHEET_SYMBOL:      # drawn in subcircuit mode
                continue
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
            it.setData(_WHAT, kind)
            it.setToolTip("Manual digital pin levels only; no firmware execution" if kind.name == "MCU_PLACEHOLDER"
                          else f"{spec.title}: select, then click the sheet to place")
            self.list.addItem(it)
        probe = QListWidgetItem("Voltage Probe")
        probe.setData(_WHAT, PROBE)
        self.list.addItem(probe)
        self.used = self._make_list()           # the parts of this design, as in a pick list
        self.used.setSizeAdjustPolicy(QListWidget.AdjustToContents)
        self.used.setMaximumHeight(132)
        self.others = self._make_list()         # every mode but the device mode
        self.others.hide()

        self.title = QLabel("DEVICES")
        self.title.setObjectName("SelectorTitle")
        self.pick_button = self._button("P", "Pick devices: search the whole library with a preview (Ctrl+P)",
                                        self.pick_requested)
        self.library_button = self._button("L", "Library manager (Ctrl+Shift+L)", self.library_requested)
        head = QHBoxLayout()
        head.setContentsMargins(2, 2, 2, 0)
        head.addWidget(self.pick_button)
        head.addWidget(self.library_button)
        head.addSpacing(4)
        head.addWidget(self.title, 1)
        self.used_label = QLabel("In this design")
        self.used_label.setObjectName("Hint")
        self.hint = QLabel("")
        self.hint.setObjectName("Hint")
        self.hint.setWordWrap(True)
        self.count = QLabel("")
        self.count.setObjectName("Hint")
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(5)
        if view is not None:
            self.overview = Overview(view, box)
            lay.addWidget(self.overview)
        lay.addLayout(head)
        lay.addWidget(self.used_label)
        lay.addWidget(self.used)
        lay.addWidget(self.search)
        lay.addWidget(self.count)
        lay.addWidget(self.list, 1)
        lay.addWidget(self.others, 1)
        lay.addWidget(self.hint)
        self.setWidget(box)
        self._box = lay
        self.panel = None                       # tools and styles of the 2D graphics
        self._device_items: list = []
        self._used_kinds: tuple = ()
        self._picked: list = []
        self.show_used(())
        self._filter("")
        self.set_mode("device")

    def _make_list(self) -> QListWidget:
        made = QListWidget()
        made.setWordWrap(True)
        made.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        made.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        made.setItemDelegate(_SymbolDelegate(made))
        made.itemClicked.connect(self._clicked)
        made.currentItemChanged.connect(lambda it, _old: self._preview(it))
        return made

    def _button(self, text: str, tip: str, signal) -> QPushButton:
        made = QPushButton(text)
        made.setObjectName("selectorButton")
        made.setToolTip(tip)
        made.setAccessibleName(tip.split(":")[0].split(" (")[0])
        made.clicked.connect(lambda: signal.emit())
        return made

    def _clicked(self, item: QListWidgetItem) -> None:
        if item not in self.headings:
            self._emit(item.data(_WHAT))

    def _emit(self, what) -> None:
        if isinstance(what, (tuple, list)):
            if what[0] == "preset":
                self.preset_selected.emit(K(what[1]), dict(what[2]))
            else:
                self.action_selected.emit(what[1])
        else:
            self.kind_selected.emit(what)

    def _preview(self, item: QListWidgetItem | None) -> None:
        """The overview shows the selected part instead of the sheet until it is placed or dropped."""
        if hasattr(self, "overview"):
            what = item.data(_WHAT) if item is not None else None
            self.overview.show_part(kind_of(what), device_of(what))

    def set_mode(self, mode: str) -> None:
        title, entries = MODES[mode]
        self.mode = mode
        if self.panel is not None:
            self.panel.hide()
        self.title.setText(title)
        whole = entries is None
        for widget in (self.search, self.count, self.list):
            widget.setVisible(whole)
        self.others.setVisible(not whole)
        self.used.setVisible(whole and bool(self._used_kinds))
        self.used_label.setVisible(whole and bool(self._used_kinds))
        self.hint.setText({"graph": "Choose a graph to calculate it from the circuit on the sheet.",
                           "probe": "Click a wire or a pin to measure there.",
                           "instrument": "Place an instrument and wire it. Its panel opens with the run."}
                          .get(mode, "Click the sheet to place. R rotates, Esc returns to selection."))
        if not whole:
            self.others.clear()
            for text, what in entries:
                item = QListWidgetItem(text)
                item.setData(_WHAT, what)
                self.others.addItem(item)

    # ------------------------------------------------------------- panel of the 2D graphics
    def set_drawing_panel(self, panel) -> None:
        self.panel = panel
        self._box.insertWidget(self._box.count() - 1, panel, 1)
        panel.hide()

    def drawing_panel_shown(self) -> bool:
        return self.panel is not None and not self.panel.isHidden()

    def show_drawing_panel(self) -> None:
        for widget in (self.search, self.count, self.list, self.others, self.used, self.used_label):
            widget.hide()
        self.title.setText("2D GRAPHICS")
        self.hint.setText("Draw, then select graphics and pins to make a device.")
        self.panel.show()

    # ------------------------------------------------------------- drawn devices and the parts in use
    def set_user_devices(self, entries) -> None:
        """`entries` of the user's library: name, kind, key of the definition."""
        for item in self._device_items:
            if item in self.headings:
                self.headings.remove(item)
            self.list.takeItem(self.list.row(item))
        self._device_items = []
        if entries:
            heading = QListWidgetItem("MY DEVICES")
            heading.setFlags(Qt.NoItemFlags)
            font = heading.font()
            font.setBold(True)
            heading.setFont(font)
            self.headings.append(heading)
            self._device_items.append(heading)
            for name, kind, key in entries:
                item = QListWidgetItem(name)
                item.setData(Qt.UserRole + 1, "my devices")
                item.setData(_WHAT, ("preset", kind, {"@device": key}))
                item.setToolTip(f"{name}: select, then click the sheet to place")
                self._device_items.append(item)
            for row, item in enumerate(self._device_items):
                self.list.insertItem(row, item)
        self._filter(self.search.text())

    def pick(self, kind, params: dict | None = None) -> None:
        """Keep a picked part in the list of the design, placed or not."""
        self.show_used((used_entry(kind, params or {}),))

    def forget_picks(self) -> None:
        self._picked = []
        self.show_used(())

    def tidy(self, used) -> int:
        before = len(self._picked)
        self._picked = []
        self.show_used(used)
        return before - len(self._picked)

    def show_used(self, entries) -> None:
        """Add parts to the list of the design; it keeps them until `tidy`, in the order in which they came."""
        for entry in entries:
            if entry not in self._picked:
                self._picked.append(entry)
        kinds = tuple((kind_of(e), str(e)) for e in self._picked)
        if kinds == self._used_kinds and self.used.count() == len(kinds):
            return
        self._used_kinds = kinds
        self.used.clear()
        for entry in self._picked:
            device, number = device_of(entry), entry_of(entry[1], entry[2]) if isinstance(entry, tuple) else None
            item = QListWidgetItem(user_devices.definition(device)["name"] if device else number.label if number else SPECS[entry].title)
            item.setData(_WHAT, entry)
            self.used.addItem(item)
        shown = self.mode == "device" and bool(kinds) and not self.drawing_panel_shown()
        self.used.setVisible(shown)
        self.used_label.setVisible(shown)

    def _list_part_numbers(self, text: str) -> int:
        """Part numbers join the list only while a search finds them; there are far too many to scroll through."""
        for item in self._numbers:
            self.list.takeItem(self.list.row(item))
        self._numbers = []
        needles = text.split()
        if len(text) < 2:
            return 0
        found = [entry for entry in part_entries() if entry.matches(needles)][:60]
        for entry in found:
            item = QListWidgetItem(entry.label)
            item.setData(_WHAT, ("preset", entry.kind, entry.params))
            item.setData(Qt.UserRole + 1, entry.category)
            item.setToolTip(entry.label)
            self.list.addItem(item)
            self._numbers.append(item)
        return len(found)

    def _filter(self, text: str) -> None:
        text = text.strip().casefold()
        count = self._list_part_numbers(text)
        for heading in self.headings:
            heading.setHidden(bool(text))
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item in self.headings or item in self._numbers:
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
                self._emit(item.data(_WHAT))
                break

    def clear_selection(self) -> None:
        for made in (self.list, self.used, self.others):
            made.clearSelection()
            made.setCurrentItem(None)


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
        title = user_devices.definition(comp.device)["name"] if comp.device else SPECS[comp.kind].title
        self.setWindowTitle(f"{ref} - {title}")
        form = QFormLayout(self)
        self._getters: dict[str, tuple[ParamSpec, object]] = {}
        self.package, self.unit = None, None
        if ":" in ref:                  # which unit of which package: changing either swaps or moves it
            base, letter = packages.split(ref)
            self.package, self.unit = QLineEdit(base), QComboBox()
            self.package.setObjectName("unitPackage")
            self.unit.setObjectName("unitLetter")
            self.unit.addItems(list(packages.LETTERS[:packages.unit_count(comp.kind, comp.params)]))
            self.unit.setCurrentText(letter)
            form.addRow("Package (reference)", self.package)
            form.addRow("Unit", self.unit)
            form.addRow(QLabel("All units of a package share the values below."))
        for spec in shown_specs(comp):
            widget, getter = _editor_for(spec, shown_value(comp, spec))
            form.addRow(spec.label, widget)
            self._getters[spec.name] = (spec, getter)
        if not self._getters:
            form.addRow(QLabel("This part has no editable parameters."))
        self.unsimulated, self.unlisted = QCheckBox("Exclude from simulation"), QCheckBox("Exclude from parts list")
        self.unsimulated.setObjectName("excludeSimulation")
        self.unlisted.setObjectName("excludeParts")
        self.unsimulated.setChecked(not comp.simulated)
        self.unlisted.setChecked(not comp.listed)
        if comp.kind not in ALWAYS_USED:
            form.addRow(self.unsimulated)
            form.addRow(self.unlisted)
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
        try:
            with self.circuit.edit(f"properties of {self.ref}"):
                self.circuit.set_params(self.ref, cleaned)
                self.circuit.set_use([self.ref], not self.unsimulated.isChecked(), not self.unlisted.isChecked())
                if self.package is not None:
                    self.ref = self.circuit.set_unit(self.ref, f"{self.package.text().strip()}:{self.unit.currentText()}")
        except ValueError as exc:
            self.error.setText(str(exc))
            return
        self.accept()


def edit_component(circuit: CircuitGraph, ref: str, parent=None) -> bool:
    if ref not in circuit.components:
        return False
    if not SPECS[circuit.components[ref].kind].params:
        QMessageBox.information(parent, ref, "This part has no editable parameters.")
        return False
    return PropertyDialog(circuit, ref, parent).exec() == QDialog.Accepted
