"""Choose a real digital backend, or open the separate PIC12 analog testbench."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QPlainTextEdit, QSpinBox, QVBoxLayout)

from ..backends import backend_status, run_firmware
from ..backends.examples import build_example


class _BackendWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, target, firmware, breakpoint, parent=None):
        super().__init__(parent)
        self.target, self.firmware, self.breakpoint = target, firmware, breakpoint

    def run(self):
        try:
            self.completed.emit(run_firmware(self.target, self.firmware, breakpoint=self.breakpoint))
        except Exception as exc:
            self.failed.emit(str(exc))


class BackendDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("MCU target and firmware debugger")
        self.resize(780, 620)
        self.worker = None
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.target = QComboBox()
        self.target.addItems(["ATmega328P — simavr", "PIC18F452 — gpsim", "PIC12F629 — analog co-simulation"])
        form.addRow("Target", self.target)
        self.scope = QLabel("Standalone digital execution. GPIO/register inspection and instruction-address breakpoints.")
        self.scope.setWordWrap(True)
        layout.addWidget(self.scope)
        self.firmware = QLineEdit()
        row = QHBoxLayout()
        row.addWidget(self.firmware)
        self.browse = QPushButton("Choose firmware…")
        self.browse.clicked.connect(self._browse)
        row.addWidget(self.browse)
        form.addRow("Firmware image", row)
        self.breakpoint = QSpinBox()
        self.breakpoint.setRange(0, 0x7FFE)
        self.breakpoint.setSingleStep(2)
        self.breakpoint.setDisplayIntegerBase(16)
        self.breakpoint.setPrefix("0x")
        self.breakpoint.setValue(10)
        form.addRow("Stop at flash byte address", self.breakpoint)
        layout.addLayout(form)
        note = QLabel("HEX files contain no source symbols. Select an address your firmware reaches.\n"
                      "Digital targets run independently of the schematic SPICE engine.")
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        self.check = QPushButton("Check backend")
        self.check.clicked.connect(self._check)
        actions.addWidget(self.check)
        self.example_button = QPushButton("Build GPIO-high example")
        self.example_button.clicked.connect(self._example)
        actions.addWidget(self.example_button)
        self.run_button = QPushButton("Run to breakpoint")
        self.run_button.clicked.connect(self._run)
        actions.addWidget(self.run_button)
        layout.addLayout(actions)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        layout.addWidget(self.output)
        self.target.currentIndexChanged.connect(self._selection)

    def _target(self):
        return ("ATmega328P", "PIC18F452", "PIC12F629")[self.target.currentIndex()]

    def _selection(self):
        analog = self._target() == "PIC12F629"
        self.scope.setText("PIC12F629 runs in a fixed ngspice analog testbench." if analog else
            "Standalone digital execution. GPIO/register inspection and instruction-address breakpoints.")
        self.run_button.setText("Open analog testbench" if analog else "Run to breakpoint")
        self.firmware.setEnabled(not analog)
        self.browse.setEnabled(not analog)
        self.breakpoint.setEnabled(not analog)
        self.example_button.setEnabled(not analog)

    def _example(self):
        try:
            example = build_example(self._target())
            self.firmware.setText(str(example.path))
            self.breakpoint.setValue(example.breakpoint)
            self.output.setPlainText(f"Example built with the real toolchain.\nEditable source: {example.source}\n"
                "Press Run to breakpoint. Expected PORTB=0x20; output direction DDRB=0x20 (AVR) or TRISB=0x00 (PIC18).")
        except Exception as exc:
            self._failure(str(exc))

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose MCU firmware", str(Path.home()),
                                            "Firmware (*.hex *.elf *.cod)")
        if path:
            self.firmware.setText(path)

    def _check(self):
        if self._target() == "PIC12F629":
            self.output.setPlainText("Use the analog testbench's backend check and fixed circuit controls.")
            return
        status = backend_status(self._target())
        self.output.setPlainText(f"{status.target}: {'available' if status.available else 'unavailable'}\n{status.detail}")

    def _run(self):
        if self._target() == "PIC12F629":
            from .firmware_dialog import FirmwareDialog
            FirmwareDialog(self).exec()
            return
        if self.worker and self.worker.isRunning():
            return
        self.output.setPlainText("Running firmware and waiting for the requested breakpoint…")
        self.run_button.setEnabled(False)
        self.check.setEnabled(False)
        self.target.setEnabled(False)
        self.example_button.setEnabled(False)
        self.worker = _BackendWorker(self._target(), self.firmware.text(), self.breakpoint.value(), self)
        self.worker.completed.connect(self._result)
        self.worker.failed.connect(self._failure)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _result(self, result):
        registers = "\n".join(f"{name} = 0x{value:x}" for name, value in result.registers.items())
        self.output.setPlainText(f"{result.target}\n{result.scope}\n"
            f"Breakpoint acknowledged: {result.breakpoint_acknowledged}\nStop observed: {result.stopped}\n"
            f"{registers}\n\nDebugger transcript:\n{result.raw_log}")

    def _failure(self, detail):
        self.output.setPlainText("Firmware execution unavailable or failed:\n" + detail)

    def _finished(self):
        self.run_button.setEnabled(True)
        self.check.setEnabled(True)
        self.target.setEnabled(True)
        self._selection()

    def reject(self):
        if self.worker and self.worker.isRunning():
            self.output.appendPlainText("Waiting for the bounded backend run to finish before closing.")
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            event.ignore()
            self.output.appendPlainText("Waiting for the bounded backend run to finish before closing.")
        else:
            super().closeEvent(event)
