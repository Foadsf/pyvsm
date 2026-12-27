"""Live docked CAN 2.0A/B & FD / LIN Bus Analyzer with frame TX, fault injection, and Vector ASC export."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time

from PySide6.QtWidgets import (QCheckBox, QDockWidget, QFileDialog, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from .flow import FlowLayout


@dataclass(frozen=True)
class BusFrameRow:
    timestamp_s: float
    channel: str
    arb_id: int
    extended: bool
    data: bytes
    note: str = ""


class CanAnalyzerDock(QDockWidget):
    """Interactive CAN 2.0A/B, CAN-FD, and LIN bus traffic analyzer and frame injector."""

    def __init__(self, parent=None) -> None:
        super().__init__("CAN / LIN BUS ANALYZER", parent)
        self.setObjectName("CanAnalyzerDock")
        self._frames: list[BusFrameRow] = []
        self._t0 = time.monotonic()
        self._tec = 0

        self.id_edit = QLineEdit("0x123")
        self.id_edit.setObjectName("canTxId")
        self.id_edit.setMaximumWidth(86)
        self.data_edit = QLineEdit("DE AD BE EF")
        self.data_edit.setObjectName("canTxData")
        self.ext_chk = QCheckBox("Ext 29-bit")
        self.ext_chk.setObjectName("canTxExt")
        self.send_btn = QPushButton("Send Frame")
        self.send_btn.setObjectName("canSendBtn")
        self.send_btn.clicked.connect(self.send_from_inputs)
        self.fault_btn = QPushButton("Inject Error")
        self.fault_btn.setObjectName("canFaultBtn")
        self.fault_btn.clicked.connect(self.inject_error)
        self.export_btn = QPushButton("Export ASC...")
        self.export_btn.setObjectName("canExportAsc")
        self.export_btn.clicked.connect(self._export_dialog)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear)

        top = FlowLayout()
        top.addWidget(QLabel("ID:"))
        top.addWidget(self.id_edit)
        top.addWidget(QLabel("Data (hex):"))
        top.addWidget(self.data_edit, 1)
        top.addWidget(self.ext_chk)
        top.addWidget(self.send_btn)
        top.addWidget(self.fault_btn)
        top.addWidget(self.export_btn)
        top.addWidget(self.clear_btn)

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("canTable")
        self.table.setHorizontalHeaderLabels(["Time (s)", "Bus", "Arb ID", "DLC", "Payload / Status"])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)

        self.summary = QLabel("CAN 500 kbps | TEC=0 | 0 frames")
        self.summary.setStyleSheet("font-family:Consolas; padding:3px;")

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(top)
        lay.addWidget(self.table, 1)
        lay.addWidget(self.summary)
        self.setWidget(body)

    def add_frame(self, arb_id: int, data: bytes, channel: str = "CAN1",
                  extended: bool = False, note: str = "") -> BusFrameRow:
        row = BusFrameRow(time.monotonic() - self._t0, channel, arb_id, extended, bytes(data), note)
        self._frames.append(row)
        r = self.table.rowCount()
        self.table.insertRow(r)
        id_str = f"0x{arb_id:08X}" if extended else f"0x{arb_id:03X}"
        hex_str = " ".join(f"{b:02X}" for b in data)
        payload = f"{hex_str}  {note}".strip()
        for c, txt in enumerate((f"{row.timestamp_s:.6f}", channel, id_str, str(len(data)), payload)):
            self.table.setItem(r, c, QTableWidgetItem(txt))
        self.table.scrollToBottom()
        state = "BUS-OFF" if self._tec >= 256 else f"TEC={self._tec}"
        self.summary.setText(f"CAN 500 kbps | {state} | {len(self._frames)} frame(s)")
        return row

    def send_from_inputs(self) -> BusFrameRow | None:
        try:
            arb_id = int(self.id_edit.text().strip(), 0)
            toks = self.data_edit.text().replace(",", " ").split()
            data = bytes(int(t, 16) for t in toks)
        except ValueError as exc:
            self.summary.setText(f"Invalid hex input: {exc}")
            return None
        return self.add_frame(arb_id, data, extended=self.ext_chk.isChecked())

    def inject_error(self) -> None:
        self._tec += 8
        self.add_frame(0x000, b"", channel="ERR", note=f"ERROR FRAME (TEC={self._tec})")

    def export_asc(self, path: str | Path) -> Path:
        lines = ["date Sun Dec 27 00:00:00 2026", "base hex  timestamps absolute"]
        for f in self._frames:
            if f.channel == "ERR":
                continue
            id_s = f"{f.arb_id:X}{'x' if f.extended else ''}"
            data_s = " ".join(f"{b:02X}" for b in f.data)
            lines.append(f"{f.timestamp_s:10.6f} 1  {id_s:<10} Rx   d {len(f.data)} {data_s}")
        out = Path(path)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return out

    def _export_dialog(self) -> None:
        fn, _ = QFileDialog.getSaveFileName(self, "Export Vector ASC Log", "can_log.asc", "ASC logs (*.asc)")
        if fn:
            self.export_asc(fn)

    def clear(self) -> None:
        self._frames.clear()
        self._tec = 0
        self.table.setRowCount(0)
        self.summary.setText("CAN 500 kbps | TEC=0 | 0 frames")
