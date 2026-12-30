"""Dialogs for what a run measures and how it calculates: a voltage probe, and the options of the solver."""

from __future__ import annotations

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from ..model import parse_spice_value
from ..model.circuit import SOLVER
from ..model.types import VoltageProbe
from .source_view import KINDS


def _number(text: str, what: str) -> float:
    try:
        return parse_spice_value(text.strip() or "0")
    except ValueError as exc:
        raise ValueError(f"{what}: {text!r} is not a number") from exc


def _finish(dialog: QDialog, *parts) -> QDialogButtonBox:
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout = QVBoxLayout(dialog)
    for part in parts:
        layout.addLayout(part) if isinstance(part, QFormLayout) else layout.addWidget(part)
    layout.addWidget(buttons)
    return buttons


class ProbeDialog(QDialog):
    def __init__(self, probe: VoltageProbe, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Voltage Probe {probe.label}")
        self.label = QLineEdit(probe.label)
        self.label.setObjectName("probeLabel")
        self.pause = QComboBox()
        self.pause.setObjectName("probePause")
        self.pause.addItem("never", "")
        for kind, text in KINDS.items():
            self.pause.addItem(f"it {text}" if kind in ("above", "below") else f"it has a {text}", kind)
        self.pause.setCurrentIndex(self.pause.findData(probe.pause))
        self.level, self.arm, self.load = (QLineEdit(f"{value:g}") for value in (probe.level, probe.arm, probe.load))
        for edit, name in ((self.level, "probeLevel"), (self.arm, "probeArm"), (self.load, "probeLoad")):
            edit.setObjectName(name)
        self.arm.setToolTip("Conditions that are met earlier do not pause the run, for example while a supply starts")
        self.load.setToolTip("A resistor from here to ground, as an instrument would have; 0 means none")
        self.form = QFormLayout()
        self.form.addRow("&Name:", self.label)
        self.form.addRow("&Pause the run when", self.pause)
        self.form.addRow("&Level (V):", self.level)
        self.form.addRow("Not &before (s):", self.arm)
        self.form.addRow("L&oad to ground (ohm):", self.load)
        self.pause.currentIndexChanged.connect(self._explain)
        self._explain()
        _finish(self, self.form)

    def _explain(self) -> None:
        kind = self.pause.currentData()
        self.level.setEnabled(bool(kind))
        self.arm.setEnabled(bool(kind))
        self.form.labelForField(self.level).setText("Logic supp&ly (V):" if kind in ("rising", "falling", "edge") else "&Level (V):")

    def values(self) -> dict:
        return {"label": self.label.text(), "pause": self.pause.currentData(), "level": _number(self.level.text(), "Level"),
                "arm": _number(self.arm.text(), "Not before"), "load": _number(self.load.text(), "Load")}


class SolverDialog(QDialog):
    """An empty field leaves the choice to ngspice."""

    def __init__(self, settings: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Simulation Options")
        self.setMinimumWidth(440)
        self.fields: dict[str, QLineEdit | QComboBox] = {}
        form = QFormLayout()
        for key, (default, _low, _high, text) in SOLVER.items():
            if key == "method":
                field = QComboBox()
                for name, value in (("automatic", None), ("Gear (damps ringing)", "gear"), ("trapezoidal (keeps oscillations)", "trap")):
                    field.addItem(name, value)
                field.setCurrentIndex(max(0, field.findData(settings.get(key))))
            else:
                field = QLineEdit(f"{settings[key]:g}" if key in settings else "")
                field.setPlaceholderText(f"{default:g}")
            field.setObjectName(f"solver_{key}")
            self.fields[key] = field
            form.addRow(f"{text}:", field)
        note = QLabel("Empty fields keep the usual values. Smaller errors make a run slower; a circuit that does not start "
                      "often needs more iterations or a larger smallest conductance.")
        note.setWordWrap(True)
        buttons = _finish(self, form, note)
        reset = QPushButton("Usual Values")
        reset.clicked.connect(self.reset)
        buttons.addButton(reset, QDialogButtonBox.ResetRole)

    def reset(self) -> None:
        for field in self.fields.values():
            field.setCurrentIndex(0) if isinstance(field, QComboBox) else field.clear()

    def values(self) -> dict:
        """None for what goes back to the usual value."""
        out: dict = {}
        for key, field in self.fields.items():
            if isinstance(field, QComboBox):
                out[key] = field.currentData()
            else:
                value = _number(field.text(), SOLVER[key][3]) if field.text().strip() else None
                out[key] = int(value) if value is not None and key.startswith("itl") else value
        return out


__all__ = ["ProbeDialog", "SolverDialog"]
