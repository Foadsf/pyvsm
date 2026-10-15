"""pyqtgraph waveform dock with Primary (green, left-click) and Reference (red, Ctrl+click) cursors."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QLabel, QVBoxLayout, QWidget

from ..model import format_si

TRACE_COLORS = ["#89b4fa", "#f9e2af", "#a6e3a1", "#f38ba8", "#cba6f7", "#89dceb", "#fab387"]


class GraphDock(QDockWidget):
    def __init__(self, parent=None) -> None:
        super().__init__("ANALOGUE GRAPH - voltage probes", parent)
        self.setObjectName("GraphDock")
        pg.setConfigOptions(antialias=True)
        self.plot = pg.PlotWidget(background="#11111b")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("bottom", "time", units="s")
        self.plot.setLabel("left", "voltage", units="V")
        # Opaque legend panel: traces pass under it instead of through the names.
        self.legend = self.plot.addLegend(offset=(10, 10), brush=pg.mkBrush(17, 17, 27, 215),
                                          pen=pg.mkPen("#45475a"))
        self.current_view = pg.ViewBox()
        self.plot.scene().addItem(self.current_view)
        self.plot.getAxis("right").linkToView(self.current_view)
        self.plot.getAxis("right").setLabel("current", units="A")
        self.plot.getAxis("right").setWidth(85)
        self.plot.getPlotItem().layout.setContentsMargins(5, 5, 16, 5)
        self.current_view.setXLink(self.plot.getViewBox())
        self.plot.getViewBox().sigResized.connect(self._align_current_view)
        self.plot.showAxis("right", False)
        self.primary = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#a6e3a1", width=2))
        self.reference = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#f38ba8", width=2))
        self.primary.setVisible(False)
        self.reference.setVisible(False)
        # Capture-timeline playhead: shows which instant the schematic is animating.
        self.playhead = pg.InfiniteLine(angle=90, movable=False,
                                        pen=pg.mkPen("#f9e2af", width=1, style=Qt.DashLine))
        self.playhead.setVisible(False)
        self.plot.addItem(self.playhead)
        self.plot.addItem(self.primary)
        self.plot.addItem(self.reference)
        self.primary.sigPositionChanged.connect(self._update_readout)
        self.reference.sigPositionChanged.connect(self._update_readout)
        self.plot.scene().sigMouseClicked.connect(self._on_click)
        self.readout = QLabel("Left-click: primary (green) cursor | Ctrl+click: reference (red) cursor")
        self.readout.setStyleSheet("color:#27363e; font-family:Consolas; padding:4px;")
        self.readout.setWordWrap(True)
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        self.capture_status = QLabel("Ready - Run (F12) or Step (F10) to capture probe voltages")
        self.capture_status.setStyleSheet("padding:4px; color:#455761;")
        lay.addWidget(self.capture_status)
        lay.addWidget(self.plot)
        lay.addWidget(self.readout)
        self.setWidget(box)
        self._t = np.array([])
        self._traces: dict[str, np.ndarray] = {}
        self._curves: dict[str, pg.PlotDataItem] = {}
        self._units: dict[str, str] = {}
        self.setMinimumHeight(205)

    # ------------------------------------------------------------------ data
    def _align_current_view(self):
        self.current_view.setGeometry(self.plot.getViewBox().sceneBoundingRect())
        self.current_view.linkedViewChanged(self.plot.getViewBox(), self.current_view.XAxis)

    def set_data(self, t: list[float], series: dict[str, list[float]], currents=None) -> None:
        currents = currents or {}
        if series.keys() & currents.keys():
            raise ValueError("voltage and current traces need distinct labels")
        self.capture_status.setText(f"{len(t)} samples | {len(series)} voltage probes" if t else
                                    "Ready - Run (F12) or Step (F10) to capture probe voltages")
        self._t = np.asarray(t, dtype=float)
        self._traces = {k: np.asarray(v, dtype=float) for k, v in {**series, **currents}.items() if len(v) == len(t)}
        units = {k: "A" if k in currents else "V" for k in self._traces}
        for name in list(self._curves):
            if name not in self._traces or self._units.get(name) != units[name]:
                view = self.current_view if self._units.get(name) == "A" else self.plot
                view.removeItem(self._curves.pop(name))
                self.legend.removeItem(name)
        self._units = units
        for i, (name, y) in enumerate(self._traces.items()):
            if name not in self._curves:
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(TRACE_COLORS[i % len(TRACE_COLORS)], width=2))
                self._curves[name] = curve
                if units[name] == "A":
                    self.current_view.addItem(curve)
                    self.legend.addItem(curve, name)
                else:
                    self.plot.addItem(curve)
            self._curves[name].setData(self._t, y)
        self.plot.showAxis("right", bool(currents))
        self._align_current_view()
        if currents:
            self.capture_status.setText(f"{len(t)} samples | {len(series)} voltage probes | {len(currents)} current probes")
        self._update_readout()

    def set_playhead(self, t: float | None) -> None:
        self.playhead.setVisible(t is not None)
        if t is not None:
            self.playhead.setPos(t)

    def clear(self) -> None:
        self.set_data([], {})
        self.set_playhead(None)
        self.primary.setVisible(False)
        self.reference.setVisible(False)
        self.readout.setText("Left-click: primary (green) cursor | Ctrl+click: reference (red) cursor")

    # --------------------------------------------------------------- cursors
    def _on_click(self, ev) -> None:
        if ev.button() != Qt.LeftButton or not self.plot.sceneBoundingRect().contains(ev.scenePos()):
            return
        x = self.plot.getPlotItem().vb.mapSceneToView(ev.scenePos()).x()
        line = self.reference if ev.modifiers() & Qt.ControlModifier else self.primary
        line.setPos(x)
        line.setVisible(True)
        self._update_readout()

    def _sample(self, name: str, x: float) -> float:
        return float(np.interp(x, self._t, self._traces[name])) if len(self._t) else float("nan")

    @staticmethod
    def _voltage(value: float) -> str:
        return format_si(value, "V") if np.isfinite(value) else "--"

    def _update_readout(self) -> None:
        if not self.primary.isVisible() and not self.reference.isVisible():
            return
        parts = []
        xp, xr = self.primary.value(), self.reference.value()
        if self.primary.isVisible():
            parts.append(f"Primary t={format_si(xp, 's')}")
        if self.reference.isVisible():
            parts.append(f"Reference t={format_si(xr, 's')}")
        both = self.primary.isVisible() and self.reference.isVisible()
        if both:
            parts.append(f"\u0394t={format_si(xp - xr, 's')}")
        for name in self._traces:
            seg = [name + ":"]
            def value(x):
                y = self._sample(name, x)
                return format_si(y, self._units[name]) if np.isfinite(y) else "--"
            if self.primary.isVisible():
                seg.append(value(xp))
            if self.reference.isVisible():
                seg.append("/ " + value(xr))
            if both:
                difference = self._sample(name, xp) - self._sample(name, xr)
                seg.append(f"\u0394{'I' if self._units[name] == 'A' else 'V'}={format_si(difference, self._units[name])}")
            parts.append(" ".join(seg))
        self.readout.setText("   |   ".join(parts))

    def delta(self) -> tuple[float, dict[str, float]] | None:
        """(Δt, {trace: ΔV}) for tests / scripting; None unless both cursors are placed."""
        if not (self.primary.isVisible() and self.reference.isVisible()):
            return None
        xp, xr = self.primary.value(), self.reference.value()
        return xp - xr, {n: self._sample(n, xp) - self._sample(n, xr) for n in self._traces}
