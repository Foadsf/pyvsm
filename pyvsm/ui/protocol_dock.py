"""Dedicated I2C & SPI Bus Protocol Debugger dock driven by I2C_DEBUGGER / SPI_DEBUGGER parts."""

from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtWidgets import (QDockWidget, QFileDialog, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from .flow import FlowLayout
from ..model import format_si
from .protocol_decoders import decode_i2c, decode_spi


def format_i2c_event(ev: dict) -> str:
    kind = ev.get("event", "")
    if kind == "ADDR":
        ack = "ACK" if ev.get("ack") else "NACK"
        return f"ADDR 0x{ev['addr']:02X} {ev['rw']} [{ack}]"
    if kind == "DATA":
        ack = "ACK" if ev.get("ack") else "NACK"
        return f"DATA 0x{ev['data']:02X} [{ack}]"
    return str(kind)


def format_spi_frame(ev: dict) -> str:
    s = f"MOSI=0x{ev['mosi']:02X}"
    if ev.get("miso") is not None:
        s += f" MISO=0x{ev['miso']:02X}"
    return s


class ProtocolDebuggerDock(QDockWidget):
    """Live I2C / SPI protocol transaction monitor with search and CSV export."""

    def __init__(self, parent=None) -> None:
        super().__init__("I2C / SPI PROTOCOL DEBUGGER", parent)
        self.setObjectName("ProtocolDebuggerDock")
        self._rows: list[tuple[str, float, str, str]] = []

        self.filter_edit = QLineEdit()
        self.filter_edit.setObjectName("protoFilter")
        self.filter_edit.setPlaceholderText("Filter by bus, address, byte, ACK/NACK...")
        self.filter_edit.setAccessibleName("Filter bus messages")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)

        self.export_btn = QPushButton("Export CSV...")
        self.export_btn.setObjectName("protoExportCsv")
        self.export_btn.clicked.connect(self._export_dialog)

        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear)

        top = FlowLayout()
        top.addWidget(self.filter_edit, 1)
        top.addWidget(self.export_btn)
        top.addWidget(self.clear_btn)

        self.table = QTableWidget(0, 4)
        self.table.setObjectName("protoTable")
        self.table.setHorizontalHeaderLabels(["Bus / Ref", "Time", "Protocol", "Decoded Transaction"])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)

        self.summary = QLabel("Place an I2C_DEBUGGER or SPI_DEBUGGER part and run simulation.")
        self.summary.setStyleSheet("font-family:Consolas; padding:3px;")

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(top)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.summary)
        self.setWidget(body)

    def set_events(self, rows: list[tuple[str, float, str, str]]) -> None:
        self._rows = list(rows)
        self.table.setRowCount(len(self._rows))
        for r, (ref, ts, proto, text) in enumerate(self._rows):
            self.table.setItem(r, 0, QTableWidgetItem(ref))
            self.table.setItem(r, 1, QTableWidgetItem(format_si(ts, "s")))
            self.table.setItem(r, 2, QTableWidgetItem(proto))
            self.table.setItem(r, 3, QTableWidgetItem(text))
        self.summary.setText(f"{len(self._rows)} decoded bus event(s)")
        self._apply_filter(self.filter_edit.text())

    def decode_i2c_capture(self, ref: str, t, scl, sda, threshold: float = 2.5) -> list[dict]:
        events = decode_i2c(t, scl, sda, threshold=threshold)
        self.set_events([(ref, float(ev["time_s"]), "I2C", format_i2c_event(ev)) for ev in events])
        return events

    def decode_spi_capture(self, ref: str, t, sck, mosi, miso=None, cs=None,
                           threshold: float = 2.5, cpol: int = 0, cpha: int = 0) -> list[dict]:
        frames = decode_spi(t, sck, mosi, miso_v=miso, cs_v=cs, threshold=threshold, cpol=cpol, cpha=cpha)
        self.set_events([(ref, float(ev["time_s"]), "SPI", format_spi_frame(ev)) for ev in frames])
        return frames

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().casefold()
        for r in range(self.table.rowCount()):
            joined = " ".join(
                self.table.item(r, c).text() for c in range(self.table.columnCount()) if self.table.item(r, c)
            ).casefold()
            self.table.setRowHidden(r, bool(needle) and needle not in joined)

    def export_csv(self, path: str | Path) -> None:
        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["Ref", "Time_s", "Protocol", "Summary"])
            for ref, ts, proto, text in self._rows:
                w.writerow([ref, f"{ts:.12g}", proto, text])

    def _export_dialog(self) -> None:
        if not self._rows:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Export Protocol Log", "protocol_log.csv", "CSV files (*.csv)")
        if fn:
            self.export_csv(fn)

    def clear(self) -> None:
        self._rows.clear()
        self.table.setRowCount(0)
        self.summary.setText("Place an I2C_DEBUGGER or SPI_DEBUGGER part and run simulation.")
