"""Clean-room workbench dialogs: Simulation Log, BOM / Design Explorer, and AC Frequency Sweep."""

from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout)

from ..model import CircuitGraph, ComponentKind, parse_spice_value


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
        summary.setStyleSheet("color:#455761; padding:3px;")

        buttons = QHBoxLayout()
        export_btn = QPushButton("Export BOM CSV...")
        export_btn.setObjectName("bomExportCsv")
        export_btn.clicked.connect(self._export_dialog)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(export_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.table, 1)
        layout.addWidget(summary)
        layout.addLayout(buttons)

    def _collect_rows(self) -> list[tuple[str, str, str, str, str]]:
        rows = []
        pin_to_node = self.extracted.pin_to_node if self.extracted is not None else {}
        for ref in sorted(self.circuit.components):
            comp = self.circuit.components[ref]
            params = ", ".join(f"{k}={v}" for k, v in comp.params.items() if str(v) != "")
            nets = sorted({pin_to_node[f"{ref}.{p.name}"] for p in comp.pins
                           if f"{ref}.{p.name}" in pin_to_node})
            rows.append((ref, comp.kind.value, params, ", ".join(nets), str(len(comp.pins))))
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
            self.component_selected.emit(item.text())

    def export_csv(self, path: str | Path) -> None:
        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["Reference", "Kind", "Parameters", "Connected Nets", "Pin Count"])
            writer.writerows(self._rows)

    def _export_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Bill of Materials", "bom.csv", "CSV files (*.csv)")
        if filename:
            self.export_csv(filename)


class ACSweepDialog(QDialog):
    """Configure an ngspice AC small-signal frequency response sweep (Bode plot)."""

    def __init__(self, circuit: CircuitGraph, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("AC Frequency Sweep (Bode Analysis)")
        sources = [c.ref for c in circuit.components.values() if c.kind == ComponentKind.V_SOURCE]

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


__all__ = ["SimulationLogDialog", "BomExplorerDialog", "ACSweepDialog"]
