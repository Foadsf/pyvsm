"""Virtual UART serial terminal dock (ASCII/HEX display, interactive TX, and waveform RX decoding)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QCheckBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from .flow import FlowLayout
from .protocol_decoders import decode_uart


class VirtualTerminalDock(QDockWidget):
    tx_submitted = Signal(bytes)
    MAX_BYTES = 65536           # a running firmware can print for hours

    def __init__(self, parent=None) -> None:
        super().__init__("VIRTUAL TERMINAL", parent)
        self.setObjectName("VirtualTerminalDock")
        self._buffer = bytearray()

        self.output = QPlainTextEdit()
        self.output.setObjectName("terminalOutput")
        self.output.setReadOnly(True)
        self.output.setStyleSheet(
            "background:#08120c; color:#3ddc84; font-family:Consolas; font-size:9.5pt; padding:4px;"
        )

        self.hex_mode = QCheckBox("HEX")
        self.hex_mode.setObjectName("terminalHexMode")
        self.hex_mode.toggled.connect(self._render)
        self.echo_check = QCheckBox("Echo TX")
        self.echo_check.setObjectName("terminalEcho")
        self.crlf_check = QCheckBox("Append \\r\\n")
        self.crlf_check.setChecked(True)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.setObjectName("terminalPause")
        self.pause_btn.setCheckable(True)
        self.pause_btn.toggled.connect(lambda _c: self._render())
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(self.clear_buffer)
        self.save_btn = QPushButton("Save Log...")
        self.save_btn.clicked.connect(self._save_dialog)

        top = FlowLayout()
        self.status_label = QLabel("UART ready (0 bytes)")
        self.status_label.setStyleSheet("")
        top.addWidget(self.status_label, 1)
        top.addWidget(self.hex_mode)
        top.addWidget(self.echo_check)
        top.addWidget(self.crlf_check)
        top.addWidget(self.pause_btn)
        top.addWidget(self.clear_btn)
        top.addWidget(self.save_btn)

        self.input_edit = QLineEdit()
        self.input_edit.setObjectName("terminalInput")
        self.input_edit.setPlaceholderText("Type serial TX text and press Enter...")
        self.input_edit.setAccessibleName("Serial text to send")
        self.input_edit.returnPressed.connect(self._send_tx)
        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("terminalSend")
        self.send_btn.clicked.connect(self._send_tx)

        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("TX:"))
        bottom.addWidget(self.input_edit, 1)
        bottom.addWidget(self.send_btn)

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(top)
        lay.addWidget(self.output, 1)
        lay.addLayout(bottom)
        self.setWidget(box)
        self.setMinimumHeight(180)

    def append_rx(self, data: bytes) -> None:
        if not data:
            return
        self._buffer.extend(data)
        del self._buffer[:-self.MAX_BYTES]
        self._render()

    def set_rx(self, data: bytes) -> None:
        self._buffer = bytearray(data)
        self._render()

    def clear_buffer(self) -> None:
        self._buffer.clear()
        self._render()

    def decode_waveform(self, t, rx_v, baud: float = 9600.0, threshold: float = 2.5) -> bytes:
        frames = decode_uart(t, rx_v, baud=baud, threshold=threshold)
        payload = bytes(f["byte"] for f in frames)
        self.set_rx(payload)
        self.status_label.setText(f"Decoded {len(frames)} UART frame(s) @ {baud:g} baud")
        return payload

    def _render(self) -> None:
        if self.pause_btn.isChecked():
            self.status_label.setText(f"UART PAUSED ({len(self._buffer)} bytes buffered)")
            return
        if self.hex_mode.isChecked():
            text = " ".join(f"{b:02X}" for b in self._buffer)
        else:
            text = self._buffer.decode("latin1", errors="replace")
        self.output.setPlainText(text)
        self.output.verticalScrollBar().setValue(self.output.verticalScrollBar().maximum())
        self.status_label.setText(f"UART ({len(self._buffer)} bytes)")

    def _send_tx(self) -> None:
        raw = self.input_edit.text()
        if not raw and not self.crlf_check.isChecked():
            return
        payload = (raw + ("\r\n" if self.crlf_check.isChecked() else "")).encode("ascii", errors="replace")
        self.input_edit.clear()
        if self.echo_check.isChecked():
            self.append_rx(payload)
        self.tx_submitted.emit(payload)

    def _save_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Save Terminal Log", "terminal.log", "Log files (*.log *.txt)")
        if filename:
            Path(filename).write_bytes(bytes(self._buffer))


__all__ = ["VirtualTerminalDock"]
