"""pyqtgraph waveform dock with Transient, FFT Spectrum, and AC Bode views, cursors, and CSV/PNG export."""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel, QPushButton,
                               QVBoxLayout, QWidget)

from ..model import format_si

TRACE_COLORS = ["#89b4fa", "#f9e2af", "#a6e3a1", "#f38ba8", "#cba6f7", "#89dceb", "#fab387"]


class GraphDock(QDockWidget):
    ac_sweep_requested = Signal()
    dc_sweep_requested = Signal()
    noise_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("ANALOGUE GRAPH - voltage probes", parent)
        self.setObjectName("GraphDock")
        pg.setConfigOptions(antialias=True)
        self.plot = pg.PlotWidget(background="#11111b")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("bottom", "time", units="s")
        self.plot.setLabel("left", "voltage", units="V")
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

        header = QHBoxLayout()
        header.setContentsMargins(4, 2, 4, 2)
        header.setSpacing(6)
        self.capture_status = QLabel("Ready - Run (F12) or Step (F10) to capture probe voltages")
        self.capture_status.setStyleSheet("padding:2px; color:#455761;")
        header.addWidget(self.capture_status, 1)
        header.addWidget(QLabel("View:"))
        self.view_mode = QComboBox()
        self.view_mode.setObjectName("graphViewMode")
        self.view_mode.addItems([
            "Transient",
            "FFT Spectrum (dB)",
            "AC Bode (dB / deg)",
            "DC Sweep",
            "Noise (V/sqrt(Hz))",
        ])
        self.view_mode.currentIndexChanged.connect(self._render_mode)
        header.addWidget(self.view_mode)
        self.ac_button = QPushButton("AC Sweep...")
        self.ac_button.setObjectName("graphAcSweep")
        self.ac_button.clicked.connect(self.ac_sweep_requested.emit)
        header.addWidget(self.ac_button)
        self.dc_button = QPushButton("DC Sweep...")
        self.dc_button.setObjectName("graphDcSweep")
        self.dc_button.clicked.connect(self.dc_sweep_requested.emit)
        header.addWidget(self.dc_button)
        self.noise_button = QPushButton("Noise...")
        self.noise_button.setObjectName("graphNoise")
        self.noise_button.clicked.connect(self.noise_requested.emit)
        header.addWidget(self.noise_button)
        self.export_csv_btn = QPushButton("Export CSV...")
        self.export_csv_btn.setObjectName("graphExportCsv")
        self.export_csv_btn.clicked.connect(self._export_csv_dialog)
        header.addWidget(self.export_csv_btn)
        self.export_png_btn = QPushButton("Export PNG...")
        self.export_png_btn.setObjectName("graphExportPng")
        self.export_png_btn.clicked.connect(self._export_png_dialog)
        header.addWidget(self.export_png_btn)

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(header)
        lay.addWidget(self.plot)
        lay.addWidget(self.readout)
        self.setWidget(box)

        self._t = np.array([])
        self._traces: dict[str, np.ndarray] = {}
        self._curves: dict[str, pg.PlotDataItem] = {}
        self._units: dict[str, str] = {}
        self._x_active = np.array([])
        self._y_active: dict[str, np.ndarray] = {}
        self._active_units: dict[str, str] = {}
        self._ac_freq = np.array([])
        self._ac_mag_db: dict[str, np.ndarray] = {}
        self._ac_phase_deg: dict[str, np.ndarray] = {}
        self._dc_x = np.array([])
        self._dc_label = "V"
        self._dc_series: dict[str, np.ndarray] = {}
        self._noise_freq = np.array([])
        self._noise_series: dict[str, np.ndarray] = {}
        self.setMinimumHeight(215)

    # ------------------------------------------------------------------ data
    def _align_current_view(self):
        self.current_view.setGeometry(self.plot.getViewBox().sceneBoundingRect())
        self.current_view.linkedViewChanged(self.plot.getViewBox(), self.current_view.XAxis)

    def _clear_curves(self) -> None:
        for name in list(self._curves):
            curve = self._curves.pop(name)
            for container in (self.plot, self.current_view):
                try:
                    container.removeItem(curve)
                except Exception:
                    pass
            self.legend.removeItem(name)

    def set_data(self, t: list[float], series: dict[str, list[float]], currents=None) -> None:
        currents = currents or {}
        if series.keys() & currents.keys():
            raise ValueError("voltage and current traces need distinct labels")
        self.capture_status.setText(f"{len(t)} samples | {len(series)} voltage probes" if t else
                                    "Ready - Run (F12) or Step (F10) to capture probe voltages")
        self._t = np.asarray(t, dtype=float)
        self._traces = {k: np.asarray(v, dtype=float) for k, v in {**series, **currents}.items() if len(v) == len(t)}
        self._units = {k: "A" if k in currents else "V" for k in self._traces}
        if currents:
            self.capture_status.setText(f"{len(t)} samples | {len(series)} voltage probes | {len(currents)} current probes")
        if self.view_mode.currentText() in ("AC Bode (dB / deg)", "DC Sweep", "Noise (V/sqrt(Hz))"):
            self.view_mode.blockSignals(True)
            self.view_mode.setCurrentText("Transient")
            self.view_mode.blockSignals(False)
        self._render_mode()

    def set_ac_data(self, freq_hz: list[float], mag_db: dict[str, list[float]],
                    phase_deg: dict[str, list[float]]) -> None:
        self._ac_freq = np.asarray(freq_hz, dtype=float)
        self._ac_mag_db = {k: np.asarray(v, dtype=float) for k, v in mag_db.items()}
        self._ac_phase_deg = {k: np.asarray(v, dtype=float) for k, v in phase_deg.items()}
        self.capture_status.setText(f"AC Sweep | {len(freq_hz)} freq points | {len(mag_db)} probes")
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentText("AC Bode (dB / deg)")
        self.view_mode.blockSignals(False)
        self._render_mode()

    def set_dc_sweep_data(self, sweep_name: str, sweep_vals: list[float],
                          series: dict[str, list[float]]) -> None:
        self._dc_label = sweep_name
        self._dc_x = np.asarray(sweep_vals, dtype=float)
        self._dc_series = {k: np.asarray(v, dtype=float) for k, v in series.items()}
        self.capture_status.setText(f"DC Sweep ({sweep_name}) | {len(sweep_vals)} points | {len(series)} traces")
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentText("DC Sweep")
        self.view_mode.blockSignals(False)
        self._render_mode()

    def set_noise_data(self, freq_hz: list[float], onoise: list[float],
                       inoise: list[float] | None = None) -> None:
        self._noise_freq = np.asarray(freq_hz, dtype=float)
        self._noise_series = {"onoise": np.asarray(onoise, dtype=float)}
        if inoise and len(inoise) == len(freq_hz):
            self._noise_series["inoise"] = np.asarray(inoise, dtype=float)
        self.capture_status.setText(f"Noise Analysis | {len(freq_hz)} freq points")
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentText("Noise (V/sqrt(Hz))")
        self.view_mode.blockSignals(False)
        self._render_mode()

    def _render_mode(self) -> None:
        mode = self.view_mode.currentText()
        self._clear_curves()
        self.plot.setLogMode(x=False, y=False)
        if mode == "Transient":
            self.plot.setLabel("bottom", "time", units="s")
            self.plot.setLabel("left", "voltage", units="V")
            self.plot.getAxis("right").setLabel("current", units="A")
            has_curr = any(u == "A" for u in self._units.values())
            for i, (name, y) in enumerate(self._traces.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(TRACE_COLORS[i % len(TRACE_COLORS)], width=2))
                self._curves[name] = curve
                if self._units[name] == "A":
                    self.current_view.addItem(curve)
                    self.legend.addItem(curve, name)
                else:
                    self.plot.addItem(curve)
                curve.setData(self._t, y)
            self.plot.showAxis("right", has_curr)
            self._x_active = self._t
            self._y_active = dict(self._traces)
            self._active_units = dict(self._units)
        elif mode == "FFT Spectrum (dB)":
            self.plot.setLabel("bottom", "frequency", units="Hz")
            self.plot.setLabel("left", "magnitude", units="dB")
            self.plot.showAxis("right", False)
            self._x_active = np.array([])
            self._y_active = {}
            self._active_units = {}
            if len(self._t) >= 4:
                dt = float(np.median(np.diff(self._t)))
                if dt > 0:
                    freqs = np.fft.rfftfreq(len(self._t), d=dt)
                    win = np.hanning(len(self._t))
                    norm = max(float(np.sum(win)) / 2.0, 1e-12)
                    self._x_active = freqs
                    for i, (name, y) in enumerate(self._traces.items()):
                        spec = np.abs(np.fft.rfft((y - np.mean(y)) * win)) / norm
                        mag_db = 20.0 * np.log10(np.maximum(spec, 1e-12))
                        curve = pg.PlotDataItem(name=f"{name} (dB)",
                                                pen=pg.mkPen(TRACE_COLORS[i % len(TRACE_COLORS)], width=2))
                        self._curves[name] = curve
                        self.plot.addItem(curve)
                        curve.setData(freqs, mag_db)
                        self._y_active[name] = mag_db
                        self._active_units[name] = "dB"
        elif mode == "AC Bode (dB / deg)":
            self.plot.setLabel("bottom", "frequency", units="Hz")
            self.plot.setLabel("left", "magnitude", units="dB")
            self.plot.getAxis("right").setLabel("phase", units="deg")
            self.plot.setLogMode(x=True, y=False)
            self._x_active = self._ac_freq
            self._y_active = {}
            self._active_units = {}
            has_phase = bool(self._ac_phase_deg)
            for i, (name, mag) in enumerate(self._ac_mag_db.items()):
                col = TRACE_COLORS[i % len(TRACE_COLORS)]
                c_mag = pg.PlotDataItem(name=f"{name} |dB|", pen=pg.mkPen(col, width=2))
                self._curves[f"{name}_mag"] = c_mag
                self.plot.addItem(c_mag)
                c_mag.setData(self._ac_freq, mag)
                self._y_active[f"{name} (dB)"] = mag
                self._active_units[f"{name} (dB)"] = "dB"
                if name in self._ac_phase_deg:
                    ph = self._ac_phase_deg[name]
                    c_ph = pg.PlotDataItem(name=f"{name} phase", pen=pg.mkPen(col, width=1.5, style=Qt.DashLine))
                    self._curves[f"{name}_ph"] = c_ph
                    self.current_view.addItem(c_ph)
                    self.legend.addItem(c_ph, f"{name} phase")
                    c_ph.setData(self._ac_freq, ph)
                    self._y_active[f"{name} (deg)"] = ph
                    self._active_units[f"{name} (deg)"] = "deg"
            self.plot.showAxis("right", has_phase)
        elif mode == "DC Sweep":
            self.plot.setLabel("bottom", self._dc_label, units="V")
            self.plot.setLabel("left", "voltage", units="V")
            self.plot.showAxis("right", False)
            self._x_active = self._dc_x
            self._y_active = dict(self._dc_series)
            self._active_units = {k: "V" for k in self._dc_series}
            for i, (name, y) in enumerate(self._dc_series.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(TRACE_COLORS[i % len(TRACE_COLORS)], width=2))
                self._curves[name] = curve
                self.plot.addItem(curve)
                curve.setData(self._dc_x, y)
        else:  # Noise (V/sqrt(Hz))
            self.plot.setLabel("bottom", "frequency", units="Hz")
            self.plot.setLabel("left", "noise spectral density", units="V/sqrt(Hz)")
            self.plot.setLogMode(x=True, y=True)
            self.plot.showAxis("right", False)
            self._x_active = self._noise_freq
            self._y_active = dict(self._noise_series)
            self._active_units = {k: "V/rtHz" for k in self._noise_series}
            for i, (name, y) in enumerate(self._noise_series.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(TRACE_COLORS[i % len(TRACE_COLORS)], width=2))
                self._curves[name] = curve
                self.plot.addItem(curve)
                curve.setData(self._noise_freq, np.maximum(y, 1e-20))
        self._align_current_view()
        self._update_readout()

    def set_playhead(self, t: float | None) -> None:
        self.playhead.setVisible(t is not None and self.view_mode.currentText() == "Transient")
        if t is not None:
            self.playhead.setPos(t)

    def clear(self) -> None:
        self._ac_freq = np.array([])
        self._ac_mag_db = {}
        self._ac_phase_deg = {}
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

    def _x_value_from_cursor(self, x_pos: float) -> float:
        return 10.0 ** x_pos if self.view_mode.currentText() in ("AC Bode (dB / deg)", "Noise (V/sqrt(Hz))") else x_pos

    def _sample(self, name: str, x: float) -> float:
        if not len(self._x_active) or name not in self._y_active:
            return float("nan")
        return float(np.interp(x, self._x_active, self._y_active[name]))

    @staticmethod
    def _voltage(value: float) -> str:
        return format_si(value, "V") if np.isfinite(value) else "--"

    def _update_readout(self) -> None:
        if not self.primary.isVisible() and not self.reference.isVisible():
            return
        mode = self.view_mode.currentText()
        x_unit = "s" if mode == "Transient" else "Hz"
        x_sym = "t" if mode == "Transient" else "f"
        parts = []
        xp = self._x_value_from_cursor(self.primary.value())
        xr = self._x_value_from_cursor(self.reference.value())
        if self.primary.isVisible():
            parts.append(f"Primary {x_sym}={format_si(xp, x_unit)}")
        if self.reference.isVisible():
            parts.append(f"Reference {x_sym}={format_si(xr, x_unit)}")
        both = self.primary.isVisible() and self.reference.isVisible()
        if both:
            parts.append(f"\u0394{x_sym}={format_si(xp - xr, x_unit)}")
        for name in self._y_active:
            unit = self._active_units[name]
            seg = [name + ":"]
            def fmt(val):
                if not np.isfinite(val):
                    return "--"
                return f"{val:.2f} {unit}" if unit in ("dB", "deg") else format_si(val, unit)
            if self.primary.isVisible():
                seg.append(fmt(self._sample(name, xp)))
            if self.reference.isVisible():
                seg.append("/ " + fmt(self._sample(name, xr)))
            if both:
                diff = self._sample(name, xp) - self._sample(name, xr)
                delta_lbl = "\u0394I" if unit == "A" else ("\u0394" if unit in ("dB", "deg") else "\u0394V")
                seg.append(f"{delta_lbl}={fmt(diff)}")
            parts.append(" ".join(seg))
        self.readout.setText("   |   ".join(parts))

    def delta(self) -> tuple[float, dict[str, float]] | None:
        """(Δx, {trace: ΔY}) for tests / scripting; None unless both cursors are placed."""
        if not (self.primary.isVisible() and self.reference.isVisible()):
            return None
        xp = self._x_value_from_cursor(self.primary.value())
        xr = self._x_value_from_cursor(self.reference.value())
        return xp - xr, {n: self._sample(n, xp) - self._sample(n, xr) for n in self._y_active}

    # --------------------------------------------------------------- export
    def export_csv(self, path: str | Path) -> None:
        x_col = "time_s" if self.view_mode.currentText() == "Transient" else "freq_hz"
        cols = list(self._y_active)
        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow([x_col, *cols])
            for i, x_val in enumerate(self._x_active):
                writer.writerow([f"{x_val:.12g}", *[f"{self._y_active[c][i]:.12g}" for c in cols]])

    def _export_csv_dialog(self) -> None:
        if not len(self._x_active):
            return
        filename, _ = QFileDialog.getSaveFileName(self, "Export Graph Data", "graph_data.csv", "CSV files (*.csv)")
        if filename:
            self.export_csv(filename)

    def _export_png_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export Graph Image", "graph.png", "PNG image (*.png)")
        if filename:
            self.plot.grab().save(filename)
