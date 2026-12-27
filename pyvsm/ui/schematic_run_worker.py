"""Isolated batch firmware capture; Qt widgets are only touched by the window."""

from __future__ import annotations

from threading import Event

from PySide6.QtCore import QThread, Signal

from ..model import CircuitGraph


class SchematicRunWorker(QThread):
    captured = Signal(object)
    failed = Signal(str)
    progress_message = Signal(str)

    def __init__(self, circuit: CircuitGraph, duration_s: float, parent=None, max_step_s=1e-3):
        super().__init__(parent)
        self.snapshot = circuit.to_dict()
        self.duration_s = duration_s
        self.max_step_s = max_step_s
        self.cancel_event = Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        try:
            from ..live.capture import capture_runner
            circuit = CircuitGraph()
            circuit.load_dict(self.snapshot)
            runner = capture_runner(circuit)
            result = runner.run(
                circuit, duration_s=self.duration_s, max_step_s=self.max_step_s,
                progress=lambda *message: self.progress_message.emit(" ".join(map(str, message))),
                cancelled=self.cancel_event.is_set)
            if not self.cancel_event.is_set():
                self.captured.emit(result)
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.failed.emit(str(exc))
