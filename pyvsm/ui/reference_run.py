"""Saving and checking the reference results of a project from the window, in the background."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from ..model import CircuitGraph, reference


class ReferenceRun(QThread):
    """Simulates a copy of the project; `done` carries a title and the text to show."""

    done = Signal(str, str)

    def __init__(self, path, circuit: CircuitGraph, save: bool, parent=None) -> None:
        super().__init__(parent)
        self.path, self.save = path, save
        self.circuit = CircuitGraph()
        self.circuit.load_dict(circuit.to_dict())

    def run(self) -> None:
        try:
            if self.save:
                made = reference.save_reference(self.path, circuit=self.circuit)
                names = ", ".join(entry["name"] for entry in made.get("signals", [])) or "no waveforms"
                self.done.emit("Reference saved", f"Stored in {self.path.name}: {names}")
            else:
                report = reference.check_reference(self.path, circuit=self.circuit)
                self.done.emit("Same as the reference" if report["passed"] else "Different from the reference",
                               reference.report_text(report))
        except Exception as exc:        # the thread must end with a message, whatever the simulation did
            self.done.emit("Reference results", f"Not possible: {exc}")
