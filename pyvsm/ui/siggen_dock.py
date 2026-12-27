"""Virtual Signal / Function Generator dock synchronized with SIGNAL_GEN schematic parts."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QComboBox, QDockWidget, QFormLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout, QWidget)

from .flow import scrollable
from ..model import CircuitGraph, ComponentKind


WAVEFORMS = ("SINE", "SQUARE", "TRIANGLE", "SAWTOOTH", "EXP", "SFFM")


class SignalGeneratorDock(QDockWidget):
    """Interactive Proteus-style Signal Generator panel controlling SIGNAL_GEN parts."""

    parameters_applied = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__("SIGNAL GENERATOR", parent)
        self.setObjectName("SignalGeneratorDock")
        self._circuit: CircuitGraph | None = None

        self.target_box = QComboBox()
        self.target_box.setObjectName("siggenTarget")
        self.target_box.currentTextChanged.connect(self._load_selected)

        self.waveform = QComboBox()
        self.waveform.setObjectName("siggenWaveform")
        self.waveform.addItems(WAVEFORMS)

        self.frequency = QLineEdit("1k")
        self.frequency.setObjectName("siggenFreq")
        self.amplitude = QLineEdit("5")
        self.amplitude.setObjectName("siggenAmp")
        self.offset = QLineEdit("0")
        self.offset.setObjectName("siggenOffset")
        self.duty = QLineEdit("50")
        self.duty.setObjectName("siggenDuty")
        self.damping = QLineEdit("0")
        self.damping.setObjectName("siggenDamping")
        self.mod_freq = QLineEdit("100")
        self.mod_freq.setObjectName("siggenModFreq")
        self.mod_index = QLineEdit("2")
        self.mod_index.setObjectName("siggenModIndex")

        self.apply_btn = QPushButton("Apply to Generator")
        self.apply_btn.setObjectName("siggenApply")
        self.apply_btn.clicked.connect(self.apply_to_circuit)

        self.status = QLabel("Place a SIGNAL_GEN part to control it live here.")
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-family:Consolas; padding:3px;")

        form = QFormLayout()
        form.addRow("Generator:", self.target_box)
        form.addRow("Waveform:", self.waveform)
        form.addRow("Frequency (Hz):", self.frequency)
        form.addRow("Amplitude (V):", self.amplitude)
        form.addRow("DC Offset (V):", self.offset)
        form.addRow("Duty Cycle (%):", self.duty)
        form.addRow("Damping (1/s):", self.damping)
        form.addRow("FM Mod Freq (Hz):", self.mod_freq)
        form.addRow("FM Mod Index:", self.mod_index)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addLayout(form)
        lay.addWidget(self.apply_btn)
        lay.addWidget(self.status)
        lay.addStretch(1)
        self.setWidget(scrollable(body))

    def bind_circuit(self, circuit: CircuitGraph) -> None:
        self._circuit = circuit
        current = self.target_box.currentText()
        refs = sorted(c.ref for c in circuit.components.values() if c.kind == ComponentKind.SIGNAL_GEN)
        self.target_box.blockSignals(True)
        self.target_box.clear()
        self.target_box.addItems(refs)
        if current in refs:
            self.target_box.setCurrentText(current)
        self.target_box.blockSignals(False)
        self.apply_btn.setEnabled(bool(refs))
        if refs:
            self._load_selected(self.target_box.currentText())
        else:
            self.status.setText("Place a SIGNAL_GEN part to control it live here.")

    def _load_selected(self, ref: str) -> None:
        if not self._circuit or ref not in self._circuit.components:
            return
        p = self._circuit.components[ref].params
        self.waveform.setCurrentText(str(p.get("waveform", "SINE")))
        self.frequency.setText(str(p.get("frequency", "1k")))
        self.amplitude.setText(str(p.get("amplitude", "5")))
        self.offset.setText(str(p.get("offset", "0")))
        self.duty.setText(str(p.get("duty", "50")))
        self.damping.setText(str(p.get("damping", "0")))
        self.mod_freq.setText(str(p.get("mod_freq", "100")))
        self.mod_index.setText(str(p.get("mod_index", "2")))
        self.status.setText(f"Controlling {ref}: {p.get('waveform')} {p.get('amplitude')}V @ {p.get('frequency')} Hz")

    def apply_to_circuit(self) -> bool:
        ref = self.target_box.currentText()
        if not self._circuit or ref not in self._circuit.components:
            return False
        updates = {
            "waveform": self.waveform.currentText(),
            "frequency": self.frequency.text().strip(),
            "amplitude": self.amplitude.text().strip(),
            "offset": self.offset.text().strip(),
            "duty": self.duty.text().strip(),
            "damping": self.damping.text().strip(),
            "mod_freq": self.mod_freq.text().strip(),
            "mod_index": self.mod_index.text().strip(),
        }
        try:
            for k, v in updates.items():
                self._circuit.set_param(ref, k, v, record=False)
        except ValueError as exc:
            self.status.setText(f"Error: {exc}")
            return False
        self.status.setText(f"Applied to {ref}: {updates['waveform']} {updates['amplitude']}V @ {updates['frequency']} Hz")
        self.parameters_applied.emit(ref)
        return True
