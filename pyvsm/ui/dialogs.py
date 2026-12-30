"""Clean-room workbench dialogs: Simulation Log, BOM / Design Explorer, and AC Frequency Sweep."""

from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QPainter
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from .themes import theme_color
from ..model import SPECS, CircuitGraph, ComponentKind, create_component, packages, parse_spice_value, user_devices
from ..model.library_index import Entry, kind_entries, part_entries


class SimulationLogDialog(QDialog):
    """Displays the generated SPICE netlist, extracted node map/ERC, and ngspice log."""

    def __init__(self, deck: str, log: str, erc_text: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Simulation Log & SPICE Netlist")
        self.resize(760, 520)
        self._deck = deck
        self._log = log

        tabs = QTabWidget()
        for title, text, obj in (
            ("ngspice Log", log or "(No simulation output captured yet. Run a simulation first.)", "simLogText"),
            ("SPICE Netlist", deck or "(No SPICE deck generated yet.)", "simDeckText"),
            ("ERC & Node Map", erc_text or "(No connectivity data.)", "simErcText"),
        ):
            edit = QPlainTextEdit()
            edit.setObjectName(obj)
            edit.setReadOnly(True)
            edit.setStyleSheet("font-family:Consolas; font-size:9pt;")
            edit.setPlainText(text)
            tabs.addTab(edit, title)

        buttons = QHBoxLayout()
        save_btn = QPushButton("Save Log...")
        save_btn.clicked.connect(self._save_log)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(save_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(tabs, 1)
        layout.addLayout(buttons)

    def _save_log(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Save Simulation Log", "simulation.log",
                                                  "Log files (*.log *.txt)")
        if filename:
            Path(filename).write_text(
                "=== SPICE NETLIST ===\n" + self._deck + "\n=== ENGINE LOG ===\n" + self._log,
                encoding="utf-8",
            )


class BomExplorerDialog(QDialog):
    """Bill of Materials and Design Explorer with search, CSV export, and locate-on-sheet."""

    component_selected = Signal(str)

    def __init__(self, circuit: CircuitGraph, extracted=None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Bill of Materials & Design Explorer")
        self.resize(780, 480)
        self.circuit = circuit
        self.extracted = extracted

        self.search = QLineEdit()
        self.search.setObjectName("bomSearch")
        self.search.setPlaceholderText("Filter by reference, part type, value, or net...")
        self.search.setAccessibleName("Filter parts")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("bomTable")
        self.table.setHorizontalHeaderLabels(["Ref", "Kind", "Value / Parameters", "Connected Nets", "Pins"])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.cellClicked.connect(self._on_row_clicked)

        self._rows = self._collect_rows()
        self._populate(self._rows)

        summary = QLabel(f"{len(self._rows)} components  |  {len(circuit.wires)} wire segments  |  "
                         f"{len(circuit.probes)} voltage probes  |  {len(circuit.current_probes)} current probes")
        summary.setStyleSheet(" padding:3px;")

        buttons = QHBoxLayout()
        export_btn = QPushButton("Export BOM CSV...")
        export_btn.setObjectName("bomExportCsv")
        export_btn.clicked.connect(self._export_dialog)
        export_html_btn = QPushButton("Export HTML...")
        export_html_btn.setObjectName("bomExportHtml")
        export_html_btn.clicked.connect(self._export_html_dialog)
        export_md_btn = QPushButton("Export Markdown...")
        export_md_btn.setObjectName("bomExportMd")
        export_md_btn.clicked.connect(self._export_md_dialog)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(export_btn)
        buttons.addWidget(export_html_btn)
        buttons.addWidget(export_md_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.table, 1)
        layout.addWidget(summary)
        layout.addLayout(buttons)

    def _collect_rows(self) -> list[tuple[str, str, str, str, str]]:
        """One row for each part; the units of a package are one part."""
        rows, self._first = [], {}
        pin_to_node = self.extracted.pin_to_node if self.extracted is not None else {}
        together: dict[str, list] = {}
        for ref in sorted(self.circuit.components):
            together.setdefault(packages.base_of(ref), []).append(self.circuit.components[ref])
        for base, parts in together.items():
            comp = parts[0]
            units = [packages.split(c.ref)[1] for c in parts if ":" in c.ref]
            label = f"{base} ({', '.join(units)})" if units else base
            params = ", ".join(f"{k}={v}" for k, v in comp.params.items() if str(v) != "")
            keys = {f"{c.ref}.{p.name}" for c in parts for p in c.pins}
            keys |= {f"{c.ref}.{pin}" for c in parts if ":" in c.ref for pin in packages.supply_pin_names(c.kind, c.params)}
            nets = sorted({pin_to_node[key] for key in keys if key in pin_to_node})
            self._first[label] = comp.ref
            rows.append((label, comp.kind.value, params, ", ".join(nets), str(sum(len(c.pins) for c in parts))))
        return rows

    def _populate(self, rows: list[tuple[str, str, str, str, str]]) -> None:
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                item = QTableWidgetItem(val)
                if c == 4:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for r in range(self.table.rowCount()):
            joined = " ".join(self.table.item(r, c).text() for c in range(self.table.columnCount())).casefold()
            self.table.setRowHidden(r, needle not in joined)

    def _on_row_clicked(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item is not None:
            self.component_selected.emit(self._first.get(item.text(), item.text()))

    def export_csv(self, path: str | Path) -> None:
        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Reference", "Kind", "Parameters", "Connected Nets", "Pin Count"])
            writer.writerows(self._rows)

    def _export_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Bill of Materials", "bom.csv", "CSV files (*.csv)")
        if filename:
            self.export_csv(filename)

    def _export_html_dialog(self) -> None:
        from ..model.engineering_tools import export_bom_html
        filename, _ = QFileDialog.getSaveFileName(self, "Export BOM HTML Report", "bom.html", "HTML files (*.html)")
        if filename:
            export_bom_html(self.circuit, filename)

    def _export_md_dialog(self) -> None:
        from ..model.engineering_tools import export_bom_markdown
        filename, _ = QFileDialog.getSaveFileName(self, "Export BOM Markdown", "bom.md", "Markdown files (*.md)")
        if filename:
            Path(filename).write_text(export_bom_markdown(self.circuit), encoding="utf-8")


class ACSweepDialog(QDialog):
    """Configure an ngspice AC small-signal frequency response sweep (Bode plot)."""

    def __init__(self, circuit: CircuitGraph, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("AC Frequency Sweep (Bode Analysis)")
        sources = [c.ref for c in circuit.for_simulation().components.values()
                   if c.kind in (ComponentKind.V_SOURCE, ComponentKind.SIGNAL_GEN, ComponentKind.WAVE_SOURCE)]

        form = QFormLayout()
        self.source_box = QComboBox()
        self.source_box.setObjectName("acSource")
        self.source_box.addItems(sources or ["auto"])
        form.addRow("AC Excitation Source:", self.source_box)

        self.mode_box = QComboBox()
        self.mode_box.setObjectName("acMode")
        self.mode_box.addItems(["DECADES", "OCTAVES", "LINEAR"])
        form.addRow("Step Mode:", self.mode_box)

        self.points_spin = QSpinBox()
        self.points_spin.setObjectName("acPoints")
        self.points_spin.setRange(2, 2000)
        self.points_spin.setValue(25)
        form.addRow("Points (per dec/oct or total):", self.points_spin)

        self.start_edit = QLineEdit("10")
        self.start_edit.setObjectName("acStartHz")
        form.addRow("Start Frequency (Hz):", self.start_edit)

        self.stop_edit = QLineEdit("1Meg")
        self.stop_edit.setObjectName("acStopHz")
        form.addRow("Stop Frequency (Hz):", self.stop_edit)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def parameters(self) -> dict:
        return {
            "ac_source": self.source_box.currentText(),
            "sweep_mode": self.mode_box.currentText().lower(),
            "points": self.points_spin.value(),
            "f_start": parse_spice_value(self.start_edit.text()),
            "f_stop": parse_spice_value(self.stop_edit.text()),
        }


class PickDeviceDialog(QDialog):
    """Categorized Pick Devices modal with live keyword filter and symbol preview."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pick Devices")
        self.resize(720, 460)
        self.selected_kind: ComponentKind | None = None
        library = user_devices.library()
        mine = [(n, m) for n, m in library.items() if m["model"]["type"] != "symbol"]

        categories = ["All", *sorted({spec.category for spec in SPECS.values()} - {"Sheets"}), *(["My Devices"] if mine else [])]
        self.category_box = QComboBox()
        self.category_box.setObjectName("pickCategory")
        self.category_box.addItems(categories)
        self.category_box.currentIndexChanged.connect(self._filter)

        self.search = QLineEdit()
        self.search.setObjectName("pickSearch")
        self.search.setPlaceholderText("Part number or words (74HC138, rail to rail, mosfet 60 V, zener)...")
        self.search.setAccessibleName("Search devices")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)

        top = QHBoxLayout()
        top.addWidget(QLabel("Category:"))
        top.addWidget(self.category_box)
        top.addWidget(self.search, 1)

        self.list = QListWidget()
        self.list.setObjectName("pickList")
        self.list.currentItemChanged.connect(self._preview_current)
        self.list.itemDoubleClicked.connect(lambda _it: self._accept_current())

        self._preview_scene = QGraphicsScene(-200, -200, 400, 400)
        self._preview_scene.setBackgroundBrush(QBrush(theme_color("canvas_bg")))
        self.preview = QGraphicsView(self._preview_scene)
        self.preview.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.preview.setMinimumWidth(260)
        self.details = QLabel("")
        self.details.setWordWrap(True)
        self.details.setStyleSheet("font-family:Consolas; padding:4px;")

        right = QVBoxLayout()
        right.addWidget(QLabel("Symbol Preview"))
        right.addWidget(self.preview, 1)
        right.addWidget(self.details)

        mid = QHBoxLayout()
        mid.addWidget(self.list, 1)
        mid.addLayout(right, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept_current)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addLayout(mid, 1)
        layout.addWidget(buttons)

        self.selected_params: dict = {}
        self._entries = [*kind_entries(), *part_entries(), *(
            Entry(name, made["value"], "My Devices", user_devices.kind_of(made), {"@device": user_devices.register(made)}) for name, made in mine)]
        for entry in self._entries:
            it = QListWidgetItem(f"{entry.label}  [{entry.category}]")
            it.setData(Qt.UserRole, entry.kind)
            self.list.addItem(it)
        self._filter()

    def _filter(self) -> None:
        cat = self.category_box.currentText()
        needles = self.search.text().casefold().split()
        first = None
        for i, entry in enumerate(self._entries):
            item = self.list.item(i)
            ok = (cat == "All" or entry.category == cat) and entry.matches(needles)
            item.setHidden(not ok)
            if ok and first is None:
                first = item
        if first is not None:
            self.list.setCurrentItem(first)

    def _entry(self, item: QListWidgetItem):
        return self._entries[self.list.row(item)]

    def _preview_current(self, current, _prev=None) -> None:
        self._preview_scene.clear()
        if current is None:
            self.details.setText("")
            return
        entry = self._entry(current)
        spec = SPECS[entry.kind]
        from .graphics_items import ComponentItem

        class _DummyScene:
            interactive = False

        comp = create_component(entry.kind, f"{spec.prefix}1", (0, 0), params=dict(entry.params))
        item = ComponentItem(comp, _DummyScene())
        self._preview_scene.addItem(item)
        rect = item.boundingRect().adjusted(-20, -20, 20, 20)
        self._preview_scene.setSceneRect(rect)
        self.preview.fitInView(rect, Qt.KeepAspectRatio)
        lines = [f"{entry.name} ({entry.category})", entry.text,
                 f"Pins ({len(comp.pins)}): {', '.join(p.name for p in comp.pins)}"]
        if comp.params:
            shown = [f"{p.label}: {comp.params[p.name]}" for p in spec.params if p.kind != "file" and len(str(comp.params[p.name])) < 30]
            lines.append("; ".join(shown))
        if entry.figures:
            lines.append(f"Typical figures: {entry.figures}")
        self.details.setText("\n".join(line for line in lines if line))

    def _accept_current(self) -> None:
        item = self.list.currentItem()
        if item is not None and not item.isHidden():
            entry = self._entry(item)
            self.selected_kind, self.selected_params = entry.kind, dict(entry.params)
            self.accept()


class DCSweepDialog(QDialog):
    """Configure an ngspice DC transfer sweep (.dc)."""

    def __init__(self, circuit: CircuitGraph, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DC Transfer Sweep")
        sources = [c.ref for c in circuit.for_simulation().components.values()
                   if c.kind in (ComponentKind.V_SOURCE, ComponentKind.I_SOURCE)]
        form = QFormLayout()
        self.source_box = QComboBox()
        self.source_box.setObjectName("dcSource")
        self.source_box.addItems(sources or ["V1"])
        form.addRow("Sweep Source:", self.source_box)
        self.start_edit = QLineEdit("0")
        self.start_edit.setObjectName("dcStart")
        form.addRow("Start Value:", self.start_edit)
        self.stop_edit = QLineEdit("5")
        self.stop_edit.setObjectName("dcStop")
        form.addRow("Stop Value:", self.stop_edit)
        self.step_edit = QLineEdit("0.1")
        self.step_edit.setObjectName("dcStep")
        form.addRow("Step Size:", self.step_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def parameters(self) -> dict:
        return {
            "source": self.source_box.currentText(),
            "v_start": parse_spice_value(self.start_edit.text()),
            "v_stop": parse_spice_value(self.stop_edit.text()),
            "v_step": parse_spice_value(self.step_edit.text()),
        }


class NoiseDialog(QDialog):
    """Configure an ngspice spectral noise analysis (.noise)."""

    def __init__(self, circuit: CircuitGraph, nodes: list[str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Spectral Noise Analysis")
        sources = [c.ref for c in circuit.for_simulation().components.values() if c.kind == ComponentKind.V_SOURCE]
        non_gnd = [n for n in nodes if n != "0"]
        form = QFormLayout()
        self.node_box = QComboBox()
        self.node_box.setObjectName("noiseNode")
        self.node_box.addItems(non_gnd or ["n1"])
        form.addRow("Output Node:", self.node_box)
        self.source_box = QComboBox()
        self.source_box.setObjectName("noiseSource")
        self.source_box.addItems(sources or ["V1"])
        form.addRow("Input Reference Source:", self.source_box)
        self.mode_box = QComboBox()
        self.mode_box.addItems(["DECADES", "OCTAVES", "LINEAR"])
        form.addRow("Step Mode:", self.mode_box)
        self.points_spin = QSpinBox()
        self.points_spin.setRange(2, 1000)
        self.points_spin.setValue(20)
        form.addRow("Points:", self.points_spin)
        self.start_edit = QLineEdit("10")
        form.addRow("Start Frequency (Hz):", self.start_edit)
        self.stop_edit = QLineEdit("1Meg")
        form.addRow("Stop Frequency (Hz):", self.stop_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def parameters(self) -> dict:
        return {
            "out_node": self.node_box.currentText(),
            "source": self.source_box.currentText(),
            "sweep_mode": self.mode_box.currentText().lower(),
            "points": self.points_spin.value(),
            "f_start": parse_spice_value(self.start_edit.text()),
            "f_stop": parse_spice_value(self.stop_edit.text()),
        }


class OperatingPointDialog(QDialog):
    """Displays all DC operating-point (.op) node voltages and branch currents."""

    def __init__(self, node_voltages: dict[str, float], branch_currents: dict[str, float], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("DC Operating Point (.op)")
        self.resize(560, 440)
        from ..model import format_si

        tabs = QTabWidget()
        v_table = QTableWidget(len(node_voltages), 2)
        v_table.setObjectName("opVoltageTable")
        v_table.setHorizontalHeaderLabels(["Node", "Voltage"])
        v_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        v_table.setEditTriggers(QTableWidget.NoEditTriggers)
        for r, (node, val) in enumerate(sorted(node_voltages.items())):
            v_table.setItem(r, 0, QTableWidgetItem(node))
            v_table.setItem(r, 1, QTableWidgetItem(format_si(val, "V")))
        tabs.addTab(v_table, f"Node Voltages ({len(node_voltages)})")

        i_table = QTableWidget(len(branch_currents), 2)
        i_table.setObjectName("opCurrentTable")
        i_table.setHorizontalHeaderLabels(["Branch", "Current"])
        i_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        i_table.setEditTriggers(QTableWidget.NoEditTriggers)
        for r, (br, val) in enumerate(sorted(branch_currents.items())):
            i_table.setItem(r, 0, QTableWidgetItem(br))
            i_table.setItem(r, 1, QTableWidgetItem(format_si(val, "A")))
        tabs.addTab(i_table, f"Branch Currents ({len(branch_currents)})")

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs, 1)
        lay.addWidget(close_btn, alignment=Qt.AlignRight)


class ParametricSweepDialog(QDialog):
    """Configure a multi-run ngspice Parametric Sweep over any passive component value."""

    def __init__(self, circuit: CircuitGraph, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Parametric Sweep")
        refs = sorted(
            c.ref for c in circuit.for_simulation().components.values()
            if c.kind in (ComponentKind.RESISTOR, ComponentKind.CAPACITOR,
                          ComponentKind.INDUCTOR, ComponentKind.POTENTIOMETER)
        )
        form = QFormLayout()
        self.ref_box = QComboBox()
        self.ref_box.setObjectName("paramRef")
        self.ref_box.addItems(refs or ["R1"])
        form.addRow("Component:", self.ref_box)
        self.values_edit = QLineEdit("500, 1k, 2k, 5k")
        self.values_edit.setObjectName("paramValues")
        form.addRow("Values (comma-separated):", self.values_edit)
        self.analysis_box = QComboBox()
        self.analysis_box.setObjectName("paramAnalysis")
        self.analysis_box.addItems(["ac", "tran"])
        form.addRow("Analysis:", self.analysis_box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def parameters(self) -> dict:
        vals = [v.strip() for v in self.values_edit.text().split(",") if v.strip()]
        return {
            "ref": self.ref_box.currentText(),
            "param_name": "value",
            "values": vals,
            "analysis": self.analysis_box.currentText(),
        }


class MonteCarloDialog(QDialog):
    """Configure a real ngspice Monte Carlo tolerance analysis."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Monte Carlo Tolerance Analysis")
        form = QFormLayout()
        self.tol_edit = QLineEdit("5")
        self.tol_edit.setObjectName("mcTolerance")
        form.addRow("Passive Tolerance (+/- %):", self.tol_edit)
        self.runs_spin = QSpinBox()
        self.runs_spin.setObjectName("mcRuns")
        self.runs_spin.setRange(2, 50)
        self.runs_spin.setValue(8)
        form.addRow("Number of Runs:", self.runs_spin)
        self.analysis_box = QComboBox()
        self.analysis_box.setObjectName("mcAnalysis")
        self.analysis_box.addItems(["ac", "tran"])
        form.addRow("Analysis:", self.analysis_box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def parameters(self) -> dict:
        return {
            "tolerance_pct": float(self.tol_edit.text()),
            "runs": self.runs_spin.value(),
            "analysis": self.analysis_box.currentText(),
        }


class TemperatureSweepDialog(QDialog):
    """Configure a real ngspice multi-temperature sweep (.option temp=T)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Temperature Sweep (.temp)")
        form = QFormLayout()
        self.temps_edit = QLineEdit("-40, 0, 25, 85, 125")
        self.temps_edit.setObjectName("tempList")
        form.addRow("Temperatures in C (comma-separated):", self.temps_edit)
        self.analysis_box = QComboBox()
        self.analysis_box.setObjectName("tempAnalysis")
        self.analysis_box.addItems(["dc", "ac", "tran"])
        form.addRow("Analysis:", self.analysis_box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def parameters(self) -> dict:
        temps = [float(x.strip()) for x in self.temps_edit.text().split(",") if x.strip()]
        return {"temps_c": temps, "analysis": self.analysis_box.currentText()}


class SheetInfoDialog(QDialog):
    """Edit schematic Engineering Title Block metadata."""

    def __init__(self, info: dict[str, str], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sheet Title Block Properties")
        form = QFormLayout()
        self.fields: dict[str, QLineEdit] = {}
        for key, lbl in (("title", "Design Title"), ("author", "Author"),
                         ("revision", "Revision"), ("date", "Date"), ("size", "Sheet Size")):
            ed = QLineEdit(str(info.get(key, "")))
            ed.setObjectName(f"sheet_{key}")
            form.addRow(lbl + ":", ed)
            self.fields[key] = ed
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def values(self) -> dict[str, str]:
        return {k: ed.text().strip() for k, ed in self.fields.items()}


class LibraryManagerDialog(QDialog):
    """Unified 3-tab Library Manager: Schematic Parts, Open SPICE Model Library, and Behavioral IC/Silicon Catalog."""

    insert_spice_model = Signal(str, str)  # (model_name, spice_text)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Unified Device, SPICE & Peripheral Library Manager")
        self.resize(880, 540)
        self.search = QLineEdit()
        self.search.setObjectName("libSearch")
        self.search.setPlaceholderText("Filter across schematic parts, SPICE models (1N4733A, IRLZ44N, 12AX7...), and ICs...")
        self.search.setAccessibleName("Filter model library")
        self.search.textChanged.connect(self._filter)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("libTabs")

        # Tab 1: Built-in schematic parts
        self.table = QTableWidget(len(SPECS), 5)
        self.table.setObjectName("libTable")
        self.table.setHorizontalHeaderLabels(["Kind", "Category", "Prefix", "Pins", "Description"])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        for r, (kind, spec) in enumerate(SPECS.items()):
            self.table.setItem(r, 0, QTableWidgetItem(kind.value))
            self.table.setItem(r, 1, QTableWidgetItem(spec.category))
            self.table.setItem(r, 2, QTableWidgetItem(spec.prefix))
            self.table.setItem(r, 3, QTableWidgetItem(", ".join(p.name for p in spec.pins)))
            self.table.setItem(r, 4, QTableWidgetItem(spec.title))
        self.tabs.addTab(self.table, f"Schematic Parts ({len(SPECS)})")

        # Tab 2: Open SPICE Model Library (auto-discovers pyvsm.spice_models when installed)
        self._spice_entries = []
        try:
            from ..spice_models import SPICE_LIBRARY
            self._spice_entries = list(SPICE_LIBRARY.values())
        except ImportError:
            self._spice_entries = []
        self.spice_table = QTableWidget(len(self._spice_entries), 4)
        self.spice_table.setObjectName("libSpiceTable")
        self.spice_table.setHorizontalHeaderLabels(["Model", "Category", "Type", "Description"])
        self.spice_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.spice_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.spice_table.setSelectionBehavior(QTableWidget.SelectRows)
        for r, entry in enumerate(self._spice_entries):
            self.spice_table.setItem(r, 0, QTableWidgetItem(entry.name))
            self.spice_table.setItem(r, 1, QTableWidgetItem(entry.category))
            self.spice_table.setItem(r, 2, QTableWidgetItem(entry.kind))
            self.spice_table.setItem(r, 3, QTableWidgetItem(entry.description))
        self.tabs.addTab(self.spice_table, f"Open SPICE Models ({len(self._spice_entries)})")

        # Tab 3: Behavioral IC & Silicon Catalog (auto-discovers pyvsm.catalog + pyvsm.silicon)
        cat_rows: list[tuple[str, str, str]] = []
        try:
            from ..silicon import SILICON_REGISTRY
            for name in sorted(SILICON_REGISTRY):
                cat_rows.append((name, "Silicon MCU Core", "pyvsm.silicon"))
        except ImportError:
            pass
        try:
            from ..catalog import CATALOG_REGISTRY
            for name, cls in sorted(CATALOG_REGISTRY.items()):
                cat_rows.append((name, "Behavioral IC / Bus", cls.__name__))
        except ImportError:
            pass
        self.catalog_table = QTableWidget(len(cat_rows), 3)
        self.catalog_table.setObjectName("libCatalogTable")
        self.catalog_table.setHorizontalHeaderLabels(["Part / Alias", "Family", "Implementation"])
        self.catalog_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.catalog_table.setEditTriggers(QTableWidget.NoEditTriggers)
        for r, (name, fam, impl) in enumerate(cat_rows):
            self.catalog_table.setItem(r, 0, QTableWidgetItem(name))
            self.catalog_table.setItem(r, 1, QTableWidgetItem(fam))
            self.catalog_table.setItem(r, 2, QTableWidgetItem(impl))
        self.tabs.addTab(self.catalog_table, f"Silicon & IC Catalog ({len(cat_rows)})")

        insert_btn = QPushButton("Insert Selected SPICE Subckt")
        insert_btn.setObjectName("libInsertSpice")
        insert_btn.clicked.connect(self._emit_selected_spice)
        export_btn = QPushButton("Export Library CSV...")
        export_btn.clicked.connect(self._export_csv)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btns = QHBoxLayout()
        btns.addWidget(QLabel(f"Parts: {len(SPECS)} | SPICE: {len(self._spice_entries)} | Catalog: {len(cat_rows)}"))
        btns.addStretch(1)
        btns.addWidget(insert_btn)
        btns.addWidget(export_btn)
        btns.addWidget(close_btn)

        lay = QVBoxLayout(self)
        lay.addWidget(self.search)
        lay.addWidget(self.tabs, 1)
        lay.addLayout(btns)

    def _emit_selected_spice(self) -> None:
        row = self.spice_table.currentRow()
        if 0 <= row < len(self._spice_entries):
            entry = self._spice_entries[row]
            self.insert_spice_model.emit(entry.name, entry.spice)
            self.accept()

    def _filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for tbl in (self.table, self.spice_table, self.catalog_table):
            for r in range(tbl.rowCount()):
                joined = " ".join(
                    tbl.item(r, c).text() for c in range(tbl.columnCount()) if tbl.item(r, c)
                ).casefold()
                tbl.setRowHidden(r, bool(needle) and needle not in joined)

    def _export_csv(self) -> None:
        fn, _ = QFileDialog.getSaveFileName(self, "Export Device Library", "pyvsm_library.csv", "CSV files (*.csv)")
        if fn:
            with Path(fn).open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["Kind", "Category", "Prefix", "Pins", "Description"])
                for kind, spec in SPECS.items():
                    w.writerow([kind.value, spec.category, spec.prefix, " ".join(p.name for p in spec.pins), spec.title])


class PluginManagerDialog(QDialog):
    """Browse and dynamically load community/user VSM Python plugins via pyvsm.sdk.PluginRegistry."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("VSM Plugin Manager (Open SDK)")
        self.resize(620, 400)
        self._registry = None
        try:
            from ..sdk import PluginRegistry
            self._registry = PluginRegistry()
        except ImportError:
            self._registry = None

        self.table = QTableWidget(0, 3)
        self.table.setObjectName("pluginTable")
        self.table.setHorizontalHeaderLabels(["Part ID", "Category", "Model Type"])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)

        self.status = QLabel("Load a folder containing *.py VSM plugins implementing register_plugins(registry).")
        load_btn = QPushButton("Load Plugin Folder...")
        load_btn.setObjectName("pluginLoadFolder")
        load_btn.clicked.connect(self._load_folder)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)

        btns = QHBoxLayout()
        btns.addWidget(load_btn)
        btns.addStretch(1)
        btns.addWidget(close_btn)

        lay = QVBoxLayout(self)
        lay.addWidget(self.status)
        lay.addWidget(self.table, 1)
        lay.addLayout(btns)

    def load_directory(self, folder: str | Path) -> list[str]:
        if self._registry is None:
            self.status.setText("pyvsm.sdk is not installed in this environment.")
            return []
        loaded = self._registry.load_directory(folder)
        self._refresh()
        self.status.setText(f"Loaded {len(loaded)} plugin(s) from {folder}")
        return loaded

    def _load_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select VSM Plugin Directory")
        if folder:
            self.load_directory(folder)

    def _refresh(self) -> None:
        if self._registry is None:
            return
        parts = self._registry.list_parts()
        self.table.setRowCount(len(parts))
        for r, pid in enumerate(parts):
            cls = self._registry._plugins[pid]
            self.table.setItem(r, 0, QTableWidgetItem(pid))
            self.table.setItem(r, 1, QTableWidgetItem(cls.metadata.category))
            self.table.setItem(r, 2, QTableWidgetItem(cls.metadata.model_type))


class KeyboardShortcutsDialog(QDialog):
    """View and customize MainWindow keyboard shortcuts (with JSON export/import)."""

    def __init__(self, actions: list, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard Shortcuts")
        self.resize(560, 440)
        self._actions = [a for a in actions if a.text()]

        self.table = QTableWidget(len(self._actions), 2)
        self.table.setObjectName("shortcutsTable")
        self.table.setHorizontalHeaderLabels(["Command", "Shortcut"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for r, act in enumerate(self._actions):
            name_it = QTableWidgetItem(act.text().replace("&", ""))
            name_it.setFlags(name_it.flags() & ~Qt.ItemIsEditable)
            sc_it = QTableWidgetItem(act.shortcut().toString())
            self.table.setItem(r, 0, name_it)
            self.table.setItem(r, 1, sc_it)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._apply)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Double-click a shortcut cell to customize (e.g. Ctrl+Shift+R)."))
        lay.addWidget(self.table, 1)
        lay.addWidget(buttons)

    def _apply(self) -> None:
        from PySide6.QtGui import QKeySequence
        for r, act in enumerate(self._actions):
            text = self.table.item(r, 1).text().strip()
            act.setShortcut(QKeySequence(text))
        self.accept()


class CircuitDiffDialog(QDialog):
    """Displays a semantic schematic diff summary and unified JSON diff between two projects."""

    def __init__(self, diff, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Schematic / Project Comparison")
        self.resize(720, 500)
        from ..model.engineering_tools import format_circuit_diff
        summary = QPlainTextEdit(format_circuit_diff(diff))
        summary.setObjectName("diffSummary")
        summary.setReadOnly(True)
        summary.setMaximumHeight(160)
        summary.setStyleSheet("font-family:Consolas; font-size:9pt;")
        unified = QPlainTextEdit(diff.unified_json_diff or "(No JSON differences)")
        unified.setObjectName("diffUnified")
        unified.setReadOnly(True)
        unified.setStyleSheet("font-family:Consolas; font-size:8.5pt;")
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Semantic Differences:"))
        lay.addWidget(summary)
        lay.addWidget(QLabel("Unified Project Diff:"))
        lay.addWidget(unified, 1)
        lay.addWidget(close_btn, alignment=Qt.AlignRight)


class ProjectNotesDialog(QDialog):
    """Persistent engineering design notes editor stored inside the project JSON."""

    def __init__(self, initial_text: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Project Engineering Notes")
        self.resize(620, 420)
        self.editor = QPlainTextEdit(initial_text)
        self.editor.setObjectName("projectNotesEditor")
        self.editor.setPlaceholderText("Write design rationale, test conditions, revision notes, or BOM comments...")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(self.editor, 1)
        lay.addWidget(buttons)

    def notes_text(self) -> str:
        return self.editor.toPlainText()


__all__ = ["SimulationLogDialog", "BomExplorerDialog", "ACSweepDialog", "DCSweepDialog",
           "NoiseDialog", "PickDeviceDialog", "OperatingPointDialog",
           "ParametricSweepDialog", "MonteCarloDialog", "TemperatureSweepDialog",
           "SheetInfoDialog", "LibraryManagerDialog", "PluginManagerDialog", "KeyboardShortcutsDialog",
           "CircuitDiffDialog", "ProjectNotesDialog"]
