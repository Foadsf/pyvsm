"""Live docked Property Inspector for instant component editing and simulation node readouts."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDockWidget, QFormLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from .flow import scrollable
from ..model import SPECS, CircuitGraph, ParamSpec, format_si, validate_param
from ..model.catalog import shown_specs, shown_value


class PropertyInspectorDock(QDockWidget):
    """Docked live inspector showing the selected part's parameters and pin voltages."""

    component_edited = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__("PROPERTY INSPECTOR", parent)
        self.setObjectName("PropertyInspectorDock")
        self._circuit: CircuitGraph | None = None
        self._ref: str | None = None
        self._editors: dict[str, tuple[ParamSpec, object]] = {}

        self.header = QLabel("Select a component on the schematic to inspect or edit.")
        self.header.setObjectName("inspectorHeader")
        self.header.setWordWrap(True)
        self.header.setStyleSheet("font-weight:bold; padding:4px;")

        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setContentsMargins(2, 2, 2, 2)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet("color:#d93829; font-size:8.5pt;")

        self.apply_btn = QPushButton("Apply Changes")
        self.apply_btn.setObjectName("inspectorApply")
        self.apply_btn.clicked.connect(self.apply_edits)
        self.apply_btn.setEnabled(False)

        self.pin_table = QTableWidget(0, 3)
        self.pin_table.setObjectName("inspectorPinTable")
        self.pin_table.setHorizontalHeaderLabels(["Pin", "Net", "Live Voltage"])
        self.pin_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.pin_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.pin_table.setMaximumHeight(180)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addWidget(self.header)
        lay.addWidget(self.form_host)
        lay.addWidget(self.error_label)
        lay.addWidget(self.apply_btn)
        lay.addWidget(QLabel("Pin Connectivity & Live Operating Point"))
        lay.addWidget(self.pin_table)
        lay.addStretch(1)
        self.setWidget(scrollable(body))

    def _clear_form(self) -> None:
        self._editors.clear()
        while self.form.rowCount():
            self.form.removeRow(0)

    def inspect(self, circuit: CircuitGraph, ref: str | None, extracted=None,
                volts: dict[str, float] | None = None) -> None:
        self._circuit = circuit
        self._ref = ref if ref in circuit.components else None
        self._clear_form()
        self.error_label.setText("")
        if self._ref is None:
            self.header.setText("Select a component on the schematic to inspect or edit.")
            self.apply_btn.setEnabled(False)
            self.pin_table.setRowCount(0)
            return
        comp = circuit.components[self._ref]
        spec = SPECS[comp.kind]
        self.header.setText(
            f"{comp.ref}  |  {spec.title}\n"
            f"Pos: {comp.grid_pos}  Rot: {comp.rotation_deg} deg  "
            f"Mirror: ({'X' if comp.mirror_x else '-'},{'Y' if comp.mirror_y else '-'})"
            + ("" if comp.simulated else "\nExcluded from the simulation") + ("" if comp.listed else "\nExcluded from the parts list")
        )
        for pspec in shown_specs(comp):
            val = shown_value(comp, pspec)
            if pspec.kind == "bool":
                w = QCheckBox()
                w.setChecked(bool(val))
                getter = w.isChecked
            elif pspec.kind == "choice":
                w = QComboBox()
                w.addItems(pspec.choices)
                w.setCurrentText(str(val))
                getter = w.currentText
            else:
                w = QLineEdit(str(val))
                w.returnPressed.connect(self.apply_edits)
                getter = w.text
            w.setObjectName(f"insp_{pspec.name}")
            self.form.addRow(pspec.label + ":", w)
            self._editors[pspec.name] = (pspec, getter)
        self.apply_btn.setEnabled(bool(self._editors))
        self.update_live_pins(extracted, volts)

    def update_live_pins(self, extracted=None, volts: dict[str, float] | None = None) -> None:
        if not self._circuit or not self._ref or self._ref not in self._circuit.components:
            return
        comp = self._circuit.components[self._ref]
        self.pin_table.setRowCount(len(comp.pins))
        pin_to_node = extracted.pin_to_node if extracted is not None else {}
        volts = volts or {}
        for row, pin in enumerate(comp.pins):
            node = pin_to_node.get(f"{comp.ref}.{pin.name}", "--")
            v_str = format_si(volts[node], "V") if node in volts else "--"
            self.pin_table.setItem(row, 0, QTableWidgetItem(pin.name))
            self.pin_table.setItem(row, 1, QTableWidgetItem(node))
            it = QTableWidgetItem(v_str)
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.pin_table.setItem(row, 2, it)

    def apply_edits(self) -> bool:
        if not self._circuit or not self._ref or self._ref not in self._circuit.components:
            return False
        cleaned = {}
        try:
            for name, (spec, getter) in self._editors.items():
                cleaned[name] = validate_param(spec, getter())
        except ValueError as exc:
            self.error_label.setText(str(exc))
            return False
        try:
            self._circuit.set_params(self._ref, cleaned)
        except ValueError as exc:
            self.error_label.setText(str(exc))
            return False
        self.error_label.setText("")
        self.component_edited.emit(self._ref)
        return True
