"""Optional firmware workbench: genuine PIC12F629 batch transient results."""

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                              QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                              QPlainTextEdit, QProgressBar, QPushButton, QSplitter,
                              QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
                              QWidget)
import pyqtgraph as pg

from ..firmware import FirmwareRunner, FirmwareSettings, PinStimulus
from ..firmware.runner import sample_firmware


class FirmwareWorker(QThread):
    """All native work runs here; widget updates belong to the dialog slots."""
    progress = Signal(str)
    result_ready = Signal(object)
    failed = Signal(str)

    def __init__(self, path, settings, runner, parent=None):
        super().__init__(parent)
        self.path, self.settings, self.runner = path, settings, runner

    def run(self):
        try:
            self.result_ready.emit(self.runner.run(self.path, self.settings, self.progress.emit))
        except Exception as exc:
            self.failed.emit(str(exc))


class FirmwareDialog(QDialog):
    """Select a real HEX and inspect reference-circuit pin waveforms/event trace."""
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, parent=None, runner=None):
        super().__init__(parent)
        self.runner = runner or FirmwareRunner()
        self.worker = None
        self.last_result = None
        self.setWindowTitle("Firmware workbench - PIC12F629 reference circuit")
        self.resize(1050, 780)
        layout = QVBoxLayout(self)
        intro = QLabel("PIC12F629 • Real Intel HEX • Batch transient at 4 MHz / 3 V\n"
                       "Fixed testbench: GP0-2 drive LEDs; GP3-5 use 1 kΩ stimulus resistors. "
                       "This runs separately from the schematic editor.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.controls = QGroupBox("Firmware and testbench")
        form = QFormLayout(self.controls)
        self.hex_path = QLineEdit()
        self.hex_path.setPlaceholderText("Select a PIC12F629 HEX with internal oscillator config")
        browse = QPushButton("Browse HEX…")
        browse.clicked.connect(self._browse)
        sample = QPushButton("Use installed tester")
        sample.clicked.connect(self._sample)
        row = QHBoxLayout()
        row.addWidget(self.hex_path, 1)
        row.addWidget(browse)
        row.addWidget(sample)
        form.addRow("HEX file", row)
        self.duration = self._spin(0.001, 2000, 150, " ms", 3)
        self.ballast = self._spin(10, 1e6, 330, " Ω", 0)
        form.addRow("Duration", self.duration)
        form.addRow("LED ballast (each)", self.ballast)
        self.inputs = {}
        for number, default in ((3, 1), (4, 1), (5, 0)):
            combo = QComboBox()
            combo.addItems(["LOW (0 V)", "HIGH (3 V)", "LOW → HIGH", "HIGH → LOW"])
            combo.setCurrentIndex(default)
            transition = self._spin(0.001, 1999, 100, " ms", 3)
            transition.setEnabled(False)
            combo.currentIndexChanged.connect(lambda index, spin=transition: spin.setEnabled(index >= 2))
            input_row = QHBoxLayout()
            input_row.addWidget(combo)
            input_row.addWidget(QLabel("Transition time"))
            input_row.addWidget(transition)
            form.addRow(f"GP{number}", input_row)
            self.inputs[number] = (combo, transition)
        layout.addWidget(self.controls)
        action_row = QHBoxLayout()
        self.run_button = QPushButton("Run firmware transient")
        self.run_button.clicked.connect(self.start_run)
        action_row.addWidget(self.run_button)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        action_row.addWidget(self.progress, 1)
        layout.addLayout(action_row)
        self.status = QLabel("Ready - external PIC14 runtime required")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.led_readout = QLabel("LED currents: no capture")
        layout.addWidget(self.led_readout)
        tabs = QTabWidget()
        waves = QSplitter()
        self.pin_plot = pg.PlotWidget(background="#18232b")
        self.pin_plot.setLabel("left", "Pin voltage", units="V")
        self.pin_plot.setLabel("bottom", "Time", units="s")
        self.pin_plot.addLegend()
        self.pin_plot.showGrid(x=True, y=True, alpha=0.2)
        self.current_plot = pg.PlotWidget(background="#18232b")
        self.current_plot.setLabel("left", "LED current", units="A")
        self.current_plot.setLabel("bottom", "Time", units="s")
        self.current_plot.addLegend()
        self.current_plot.showGrid(x=True, y=True, alpha=0.2)
        waves.addWidget(self.pin_plot)
        waves.addWidget(self.current_plot)
        tabs.addTab(waves, "Measured waveforms")
        trace_box = QWidget()
        trace_layout = QVBoxLayout(trace_box)
        note = QLabel("GPIO change events from native core. PC/cycles are sampled at those events; "
                      "this is not an instruction debugger or source-line mapping.")
        note.setWordWrap(True)
        trace_layout.addWidget(note)
        self.event_table = QTableWidget(0, 7)
        self.event_table.setHorizontalHeaderLabels(["Time (s)", "PC", "Cycles", "Latch", "Drive", "Pull-up", "Inputs"])
        trace_layout.addWidget(self.event_table)
        tabs.addTab(trace_box, "PC / cycle event trace")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        tabs.addTab(self.log, "Native log / provenance")
        layout.addWidget(tabs, 1)

    @staticmethod
    def _spin(low, high, value, suffix, decimals):
        spin = QDoubleSpinBox()
        spin.setDecimals(decimals)
        spin.setRange(low, high)
        spin.setValue(value)
        spin.setSuffix(suffix)
        return spin

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "PIC12F629 firmware", "", "Intel HEX (*.hex);;All files (*)")
        if path:
            self.hex_path.setText(path)

    def _sample(self):
        path = sample_firmware()
        if path:
            self.hex_path.setText(str(path))
        else:
            self.status.setText("Installed tester HEX unavailable; browse to your assembled firmware")

    def _settings(self):
        pins = {}
        for number, (combo, transition) in self.inputs.items():
            index = combo.currentIndex()
            pins[f"gp{number}"] = PinStimulus(index in (1, 3), transition.value() / 1000 if index >= 2 else None)
        return FirmwareSettings(duration_s=self.duration.value() / 1000,
                                led_resistance_ohm=self.ballast.value(), **pins)

    def start_run(self):
        if self.worker and self.worker.isRunning():
            return
        self.last_result = None
        self.pin_plot.clear()
        self.current_plot.clear()
        self.event_table.setRowCount(0)
        self.led_readout.setText("LED currents: running")
        self.log.clear()
        self.controls.setEnabled(False)
        self.run_button.setEnabled(False)
        self.progress.setRange(0, 0)
        self.status.setText("Starting native firmware transient")
        self.worker = FirmwareWorker(self.hex_path.text(), self._settings(), self.runner, self)
        self.worker.progress.connect(self.status.setText)
        self.worker.result_ready.connect(self._result)
        self.worker.failed.connect(self._failure)
        self.worker.finished.connect(self._idle)
        self.worker.start()

    def _result(self, result):
        self.last_result = result
        colors = ["#96e072", "#f6dc76", "#ff8d86", "#b09df6", "#69cde5", "#eab788"]
        for i, (name, values) in enumerate(result.voltages.items()):
            self.pin_plot.plot(result.time_s, values, name=name, pen=pg.mkPen(colors[i], width=2))
        for i, (name, values) in enumerate(result.led_currents_a.items()):
            self.current_plot.plot(result.time_s, values, name=name, pen=pg.mkPen(colors[i], width=2))
        self.led_readout.setText("Final LED currents: " + " | ".join(
            f"GP{i}: {result.led_currents_a[f'LED_GP{i}'][-1] * 1000:.4f} mA" for i in range(3)))
        self.event_table.setRowCount(len(result.events))
        for row, event in enumerate(result.events):
            values = [f"{event.time_s:.9f}", f"0x{event.pc:03X}", str(event.cycles),
                      *(f"0x{v:02X}" for v in (event.latch, event.drive, event.pullup, event.pins))]
            for column, value in enumerate(values):
                self.event_table.setItem(row, column, QTableWidgetItem(value))
        self.event_table.resizeColumnsToContents()
        self.status.setText(f"Complete: {result.source_hex} | {len(result.time_s)} samples | {len(result.events)} GPIO events")
        self.log.setPlainText(f"Original HEX: {result.source_hex}\nHEX SHA256: {result.firmware_sha256}\n"
                              f"Native runtime: {result.runtime_dll}\nRuntime SHA256: {result.runtime_sha256}\n\n"
                              f"{result.trace_text}\n{result.engine_log}")
        self.completed.emit(result)

    def _failure(self, message):
        self.status.setText("Failed: " + message.splitlines()[0])
        self.led_readout.setText("LED currents: capture failed")
        self.log.setPlainText(message)
        self.failed.emit(message)

    def _idle(self):
        self.controls.setEnabled(True)
        self.run_button.setEnabled(True)
        self.progress.setRange(0, 1)
        self.progress.setValue(1 if self.last_result else 0)

    def reject(self):
        if self.worker and self.worker.isRunning():
            self.status.setText("Native batch still running; close is available after it finishes (45 s timeout)")
            return
        super().reject()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            event.ignore()
            self.status.setText("Native batch still running; close is available after it finishes (45 s timeout)")
        else:
            super().closeEvent(event)
