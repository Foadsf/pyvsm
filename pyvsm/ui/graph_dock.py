"""pyqtgraph waveform dock with Transient, FFT Spectrum, and AC Bode views, cursors, and CSV/PNG export."""

from __future__ import annotations

import csv
import math
import tempfile
import wave
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtSvg import QSvgGenerator
from PySide6.QtWidgets import (QComboBox, QDockWidget, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
                               QMenu, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from ..model import format_si
from . import listen

# On a dark and on a light background, in the same order of hues.
TRACE_COLORS = ["#89b4fa", "#f9e2af", "#a6e3a1", "#f38ba8", "#cba6f7", "#89dceb", "#fab387"]
LIGHT_TRACE_COLORS = ["#1f6fd0", "#b07400", "#1f8a3b", "#cf2f55", "#7a45c4", "#0b8a9c", "#c4590f"]


def compute_bode_margins(freqs: np.ndarray, mag_db: np.ndarray, phase_deg: np.ndarray) -> dict[str, float]:
    """Compute peak gain (dB), -3 dB cutoff frequency (Hz), gain margin (dB), and phase margin (deg)."""
    if len(freqs) < 2 or len(mag_db) != len(freqs):
        return {"peak_db": math.nan, "fc_hz": math.nan, "pm_deg": math.nan, "gm_db": math.nan}
    peak_db = float(np.max(mag_db))
    target = peak_db - 3.0
    fc = math.nan
    below = np.flatnonzero((mag_db[:-1] >= target) & (mag_db[1:] < target))
    # A curve that falls from its first point on has its corner, if any, below the sweep.
    octave = min(int(np.searchsorted(freqs, 2 * freqs[0])), len(freqs) - 1)
    if len(below) and not (int(np.argmax(mag_db)) == 0 and mag_db[0] - mag_db[octave] > 1.0):
        i = int(below[0])
        frac = (target - mag_db[i]) / (mag_db[i + 1] - mag_db[i])
        fc = float(freqs[i] * (freqs[i + 1] / max(freqs[i], 1e-12)) ** frac)
    pm = math.nan
    ug = np.flatnonzero((mag_db[:-1] >= 0.0) & (mag_db[1:] < 0.0))
    if len(ug) and len(phase_deg) == len(freqs):
        i = int(ug[0])
        frac = (0.0 - mag_db[i]) / (mag_db[i + 1] - mag_db[i])
        ph = float(phase_deg[i] + frac * (phase_deg[i + 1] - phase_deg[i]))
        pm = 180.0 + ph
    gm = math.nan
    if len(phase_deg) == len(freqs):
        pc = np.flatnonzero((phase_deg[:-1] > -180.0) & (phase_deg[1:] <= -180.0))
        if len(pc):
            i = int(pc[0])
            frac = (-180.0 - phase_deg[i]) / (phase_deg[i + 1] - phase_deg[i])
            gm = -float(mag_db[i] + frac * (mag_db[i + 1] - mag_db[i]))
    return {"peak_db": peak_db, "fc_hz": fc, "pm_deg": pm, "gm_db": gm}


def compute_thd(freqs: np.ndarray, mag_lin: np.ndarray) -> tuple[float, float]:
    """Return (fundamental_hz, thd_percent) from one-sided linear FFT magnitudes."""
    if len(freqs) < 6 or len(mag_lin) != len(freqs):
        return (math.nan, math.nan)
    ac_mag = mag_lin[1:]
    ac_f = freqs[1:]
    fund_idx = int(np.argmax(ac_mag))
    f0 = float(ac_f[fund_idx])
    v1 = float(ac_mag[fund_idx])
    if f0 <= 0 or v1 <= 1e-12:
        return (math.nan, math.nan)
    harm_sq = 0.0
    df = float(freqs[1] - freqs[0]) if len(freqs) > 1 else 1.0
    for h in range(2, 11):
        fh = h * f0
        if fh >= float(freqs[-1]):
            break
        band = np.abs(freqs - fh) <= max(df * 1.5, f0 * 0.03)
        if np.any(band):
            vh = float(np.max(mag_lin[band]))
            harm_sq += vh * vh
    return (f0, 100.0 * math.sqrt(harm_sq) / v1)


def export_trace_wav(path: str | Path, t: np.ndarray, y: np.ndarray, sample_rate: int = 44100) -> Path:
    """Resample a transient trace to uniform 16-bit PCM WAV audio."""
    out = Path(path)
    if len(t) < 2 or len(y) != len(t) or t[-1] <= t[0]:
        raise ValueError("need at least 2 valid transient samples to export WAV audio")
    duration = float(t[-1] - t[0])
    n_out = max(2, min(sample_rate * 30, int(round(duration * sample_rate))))
    t_uni = np.linspace(float(t[0]), float(t[-1]), n_out)
    y_uni = np.interp(t_uni, t, y)
    y_uni = y_uni - float(np.mean(y_uni))
    peak = max(float(np.max(np.abs(y_uni))), 1e-12)
    pcm = np.clip(np.round((y_uni / peak) * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return out


GRAPH_MENU_TEXT = {"Param Sweep...": "Parametric sweep...", "Temp...": "Temperature sweep...",
                   "TF...": "Transfer function...", "Envelope...": "Check against limits...", "Math...": "Add math trace...", "Listen": "Listen to a trace"}
# Name: (weights, sum of the weights of a full-scale sine). A window trades sharp lines for true heights.
WINDOWS = {"Hann": np.hanning, "Flat top (true heights)": lambda n: flat_top(n), "Blackman": np.blackman, "None": np.ones}


def flat_top(count: int) -> np.ndarray:
    angle = 2 * np.pi * np.arange(count) / max(count - 1, 1)
    return sum(sign * part * np.cos(k * angle) for k, (sign, part) in enumerate(
        ((1, 0.21557895), (-1, 0.41663158), (1, 0.277263158), (-1, 0.083578947), (1, 0.006947368))))


def decimate(t: np.ndarray, y: np.ndarray, buckets: int = 800) -> tuple[np.ndarray, np.ndarray]:
    """Smallest and largest sample of each bucket: the same picture with few enough points to draw."""
    if len(t) <= 4 * buckets:
        return t, y
    size = len(t) // buckets
    body = y[-size * buckets:].reshape(buckets, size)
    first = len(t) - size * buckets + np.arange(buckets) * size
    picks = np.sort(np.stack((first + body.argmin(1), first + body.argmax(1)), 1), 1).ravel()
    return t[picks], y[picks]


class GraphDock(QDockWidget):
    ac_sweep_requested = Signal()
    dc_sweep_requested = Signal()
    noise_requested = Signal()
    parametric_requested = Signal()
    monte_carlo_requested = Signal()
    temp_sweep_requested = Signal()
    tf_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("ANALOGUE GRAPH - voltage probes", parent)
        self.setObjectName("GraphDock")
        # Qt draws a wide polyline 16 times slower than the same line in segments.
        pg.setConfigOptions(antialias=True, segmentedLineMode="on")
        self.plot = pg.PlotWidget(background="#11111b")
        self.plot.showGrid(x=True, y=True, alpha=0.25)
        self.plot.setLabel("bottom", "time", units="s")
        self.plot.setLabel("left", "voltage", units="V")
        # Above the curves in a row of its own: on top of them it hides what one wants to see.
        item = self.plot.getPlotItem()
        self.legend = item.legend = pg.LegendItem(horSpacing=16, verSpacing=-4, colCount=8, labelTextSize="9pt")
        item.layout.addItem(self.legend, 0, 1)
        item.layout.setAlignment(self.legend, Qt.AlignLeft)
        self.legend.layout.setContentsMargins(4, 0, 4, 0)
        self.legend.setFixedHeight(20)
        self.dark = True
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
        self.readout.setStyleSheet("font-family:Consolas; padding:4px;")
        self.readout.setWordWrap(True)
        self.readout.hide()                         # until there is a cursor; its hint stands in the tooltip
        self.plot.setToolTip("Click: green cursor.  Ctrl+click: red cursor for differences.  Wheel: zoom.")

        header = QHBoxLayout()
        header.setContentsMargins(4, 2, 4, 2)
        header.setSpacing(6)
        self.capture_status = QLabel("Ready - Run (F12) or Step (F10) to capture probe voltages")
        self.capture_status.setStyleSheet("padding:2px;")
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
            "Parametric / Monte Carlo",
        ])
        self.view_mode.currentIndexChanged.connect(self._render_mode)
        header.addWidget(self.view_mode)
        self.window_box = QComboBox()
        self.window_box.setObjectName("graphFftWindow")
        self.window_box.setAccessibleName("Window of the spectrum")
        self.window_box.setToolTip("Window of the spectrum: Hann separates neighbouring lines, flat top shows their true heights")
        self.window_box.addItems(list(WINDOWS))
        self.window_box.currentIndexChanged.connect(self._render_mode)
        self.window_box.hide()
        header.addWidget(self.window_box)
        self.ac_button = QPushButton("AC Sweep...")
        self.ac_button.setObjectName("graphAcSweep")
        self.ac_button.clicked.connect(self.ac_sweep_requested.emit)
        self.dc_button = QPushButton("DC Sweep...")
        self.dc_button.setObjectName("graphDcSweep")
        self.dc_button.clicked.connect(self.dc_sweep_requested.emit)
        self.noise_button = QPushButton("Noise...")
        self.noise_button.setObjectName("graphNoise")
        self.noise_button.clicked.connect(self.noise_requested.emit)
        self.param_button = QPushButton("Param Sweep...")
        self.param_button.setObjectName("graphParamSweep")
        self.param_button.clicked.connect(self.parametric_requested.emit)
        self.mc_button = QPushButton("Monte Carlo...")
        self.mc_button.setObjectName("graphMonteCarlo")
        self.mc_button.clicked.connect(self.monte_carlo_requested.emit)
        self.temp_button = QPushButton("Temp...")
        self.temp_button.setObjectName("graphTempSweep")
        self.temp_button.clicked.connect(self.temp_sweep_requested.emit)
        self.tf_button = QPushButton("TF...")
        self.tf_button.setObjectName("graphTransferFn")
        self.tf_button.clicked.connect(self.tf_requested.emit)
        self.env_button = QPushButton("Envelope...")
        self.env_button.setObjectName("graphConformance")
        self.env_button.clicked.connect(self._conformance_dialog)
        self.math_button = QPushButton("Math...")
        self.math_button.setObjectName("graphMathTrace")
        self.math_button.clicked.connect(self._add_math_trace_dialog)
        self.export_csv_btn = QPushButton("CSV...")
        self.export_csv_btn.setObjectName("graphExportCsv")
        self.export_csv_btn.clicked.connect(self._export_csv_dialog)
        self.export_png_btn = QPushButton("PNG/SVG/PDF...")
        self.export_png_btn.setObjectName("graphExportPng")
        self.export_png_btn.clicked.connect(self._export_image_dialog)
        self.export_wav_btn = QPushButton("WAV...")
        self.export_wav_btn.setObjectName("graphExportWav")
        self.export_wav_btn.clicked.connect(self._export_wav_dialog)

        self.listen_btn = QPushButton("Listen")
        self.listen_btn.setObjectName("graphListen")
        self.listen_btn.clicked.connect(lambda: self.listen())

        box = QWidget()
        # Twelve buttons in a row need 2800 pixels. They live in two menus; the buttons stay for scripts.
        self.analyse_menu, self.export_menu = QMenu(self), QMenu(self)
        for menu, buttons in (
                (self.analyse_menu, (self.ac_button, self.dc_button, self.noise_button, self.param_button, self.mc_button,
                                     self.temp_button, self.tf_button, self.env_button, self.math_button)),
                (self.export_menu, (self.listen_btn, self.export_csv_btn, self.export_png_btn, self.export_wav_btn))):
            for button in buttons:
                button.setParent(box)
                button.hide()
                menu.addAction(GRAPH_MENU_TEXT.get(button.text(), button.text())).triggered.connect(button.clicked)
        self.analyse_menu.addAction("Remove math traces").triggered.connect(lambda: self.remove_math_traces())
        for text, menu in (("Analyse", self.analyse_menu), ("Export", self.export_menu)):
            opener = QToolButton()
            opener.setText(text)
            opener.setPopupMode(QToolButton.InstantPopup)
            opener.setMenu(menu)
            opener.setAccessibleName(f"Graph {text.lower()} menu")
            header.addWidget(opener)
        self.capture_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.readout.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(header)
        lay.addWidget(self.plot)
        lay.addWidget(self.readout)
        self.setWidget(box)

        self._t = np.array([])
        self._traces: dict[str, np.ndarray] = {}
        self._formulas: dict[str, str] = {}         # calculated traces: they follow the measured ones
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
        self._family_x = np.array([])
        self._family_x_label = "time"
        self._family_x_unit = "s"
        self._family_log_x = False
        self._family_y_label = "voltage"
        self._family_y_unit = "V"
        self._family_curves: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self._last_thd: dict[str, tuple[float, float]] = {}
        self.setMinimumHeight(215)

    # ---------------------------------------------------------------- colours
    def _color(self, index: int) -> str:
        colors = TRACE_COLORS if self.dark else LIGHT_TRACE_COLORS
        return colors[index % len(colors)]

    def set_theme(self, theme) -> None:
        self.dark = theme.dark
        self.plot.setBackground(theme.panel)
        for side in ("bottom", "left", "right"):
            axis = self.plot.getAxis(side)
            axis.setPen(theme.border)
            axis.setTextPen(theme.text)
        self.legend.setLabelTextColor(theme.text)
        self.primary.setPen(pg.mkPen("#a6e3a1" if self.dark else "#1f8a3b", width=2))
        self.reference.setPen(pg.mkPen("#f38ba8" if self.dark else "#cf2f55", width=2))
        self.playhead.setPen(pg.mkPen("#f9e2af" if self.dark else "#b07400", width=1, style=Qt.DashLine))
        self._render_mode()

    # ------------------------------------------------------------------ data
    def _set_log(self, x: bool, y: bool) -> None:
        """Logarithmic axes keep the plain unit: 10 Hz to 1 MHz would be labelled 0.00001 to 1 MHz."""
        self.plot.setLogMode(x=x, y=y)
        self.plot.getAxis("bottom").enableAutoSIPrefix(not x)
        self.plot.getAxis("left").enableAutoSIPrefix(not y)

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

    def set_data(self, t, series: dict, currents=None) -> None:
        currents = currents or {}
        if series.keys() & currents.keys():
            raise ValueError("voltage and current traces need distinct labels")
        self.capture_status.setText(f"{len(t)} samples | {len(series)} voltage probes" if len(t) else
                                    "Ready - Run (F12) or Step (F10) to capture probe voltages")
        self._t = np.asarray(t, dtype=float)
        self._traces = {k: np.asarray(v, dtype=float) for k, v in {**series, **currents}.items() if len(v) == len(t)}
        self._units = {k: "A" if k in currents else "V" for k in self._traces}
        self._traces |= self._calculated(self._t, self._traces)
        self._units |= {k: "V" for k in self._formulas if k in self._traces}
        if currents:
            self.capture_status.setText(f"{len(t)} samples | {len(series)} voltage probes | {len(currents)} current probes")
        if self.view_mode.currentText() in ("AC Bode (dB / deg)", "DC Sweep", "Noise (V/sqrt(Hz))"):
            self.view_mode.blockSignals(True)
            self.view_mode.setCurrentText("Transient")
            self.view_mode.blockSignals(False)
        self._render_mode()

    def update_live(self, t: np.ndarray, series: dict[str, np.ndarray], currents: dict[str, np.ndarray]) -> None:
        """Refresh a running simulation. The curves stay, so zoom, cursors and legend stay too."""
        traces = {**series, **currents}
        traces |= self._calculated(t, traces)
        same = list(traces) == list(self._traces) and set(self._curves) == set(traces)
        if self.view_mode.currentText() != "Transient" or not same:
            if self.view_mode.currentText() in ("Transient", "FFT Spectrum (dB)"):
                self.set_data(t, series, currents)
            return
        self._t, self._traces = t, traces
        self._limit_zoom()
        self._x_active, self._y_active = t, dict(traces)
        for name, y in traces.items():
            self._curves[name].setData(*decimate(t, y))
        if self.primary.isVisible() or self.reference.isVisible():
            self._update_readout()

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

    def set_family_data(self, title: str, curves: dict[str, tuple[list[float], list[float]]],
                        x_label: str = "time", x_unit: str = "s",
                        y_label: str = "voltage", y_unit: str = "V",
                        log_x: bool = False) -> None:
        self._family_curves = {
            k: (np.asarray(xv, dtype=float), np.asarray(yv, dtype=float))
            for k, (xv, yv) in curves.items()
        }
        self._family_x_label, self._family_x_unit = x_label, x_unit
        self._family_y_label, self._family_y_unit = y_label, y_unit
        self._family_log_x = log_x
        self.capture_status.setText(f"{title} | {len(curves)} run(s)")
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentText("Parametric / Monte Carlo")
        self.view_mode.blockSignals(False)
        self._render_mode()

    def _limit_zoom(self) -> None:
        """A constant voltage is a straight line, not the rounding noise of the solver blown up to full height."""
        for box, unit in ((self.plot.getViewBox(), "V"), (self.current_view, "A")):
            peaks = [float(np.nanmax(np.abs(y))) for name, y in self._traces.items()
                     if self._units.get(name) == unit and len(y) and not np.all(np.isnan(y))]
            box.setLimits(minYRange=max(1e-4 * max(peaks, default=0.0), 1e-12)
                          if self.view_mode.currentText() == "Transient" else None)

    def _render_mode(self) -> None:
        mode = self.view_mode.currentText()
        self._clear_curves()
        self._limit_zoom()
        self._set_log(x=False, y=False)
        self.window_box.setVisible(mode == "FFT Spectrum (dB)")
        if mode == "Transient":
            self.plot.setLabel("bottom", "time", units="s")
            self.plot.setLabel("left", "voltage", units="V")
            self.plot.getAxis("right").setLabel("current", units="A")
            has_curr = any(u == "A" for u in self._units.values())
            for i, (name, y) in enumerate(self._traces.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(self._color(i), width=2))
                self._curves[name] = curve
                if self._units[name] == "A":
                    self.current_view.addItem(curve)
                    self.legend.addItem(curve, name)
                else:
                    self.plot.addItem(curve)
                curve.setData(*decimate(self._t, y))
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
                # The solver chooses its own time steps; a spectrum needs equal ones.
                count = min(len(self._t), 65536)
                grid = np.linspace(self._t[0], self._t[-1], count)
                dt = float(grid[1] - grid[0])
                if dt > 0:
                    freqs = np.fft.rfftfreq(count, d=dt)
                    win = WINDOWS[self.window_box.currentText()](count)
                    norm = max(float(np.sum(win)) / 2.0, 1e-12)
                    self._x_active = freqs
                    self._last_thd = {}
                    thd_parts = []
                    for i, (name, y) in enumerate(self._traces.items()):
                        y = np.interp(grid, self._t, y)
                        spec = np.abs(np.fft.rfft((y - np.mean(y)) * win)) / norm
                        mag_db = 20.0 * np.log10(np.maximum(spec, 1e-12))
                        f0, thd_pct = compute_thd(freqs, spec)
                        self._last_thd[name] = (f0, thd_pct)
                        if math.isfinite(f0) and math.isfinite(thd_pct):
                            thd_parts.append(f"{name}: f0={format_si(f0, 'Hz')}, THD={thd_pct:.2f}%")
                        curve = pg.PlotDataItem(name=f"{name} (dB)",
                                                pen=pg.mkPen(self._color(i), width=2))
                        self._curves[name] = curve
                        self.plot.addItem(curve)
                        curve.setData(freqs, mag_db)
                        self._y_active[name] = mag_db
                        self._active_units[name] = "dB"
                    if thd_parts:
                        self.capture_status.setText("FFT Spectrum | " + " | ".join(thd_parts))
        elif mode == "AC Bode (dB / deg)":
            self.plot.setLabel("bottom", "frequency", units="Hz")
            self.plot.setLabel("left", "magnitude", units="dB")
            self.plot.getAxis("right").setLabel("phase", units="deg")
            self._set_log(x=True, y=False)
            self._x_active = self._ac_freq
            self._y_active = {}
            self._active_units = {}
            has_phase = bool(self._ac_phase_deg)
            margin_notes = []
            for i, (name, mag) in enumerate(self._ac_mag_db.items()):
                col = self._color(i)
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
                    m = compute_bode_margins(self._ac_freq, mag, ph)
                    bits = [f"peak={m['peak_db']:.1f}dB"]
                    if math.isfinite(m["fc_hz"]):
                        bits.append(f"fc={format_si(m['fc_hz'], 'Hz')}")
                    if math.isfinite(m["pm_deg"]):
                        bits.append(f"PM={m['pm_deg']:.1f}deg")
                    if math.isfinite(m["gm_db"]):
                        bits.append(f"GM={m['gm_db']:.1f}dB")
                    margin_notes.append(f"{name}({', '.join(bits)})")
            if margin_notes:
                self.capture_status.setText("AC Bode | " + " | ".join(margin_notes))
            self.plot.showAxis("right", has_phase)
        elif mode == "DC Sweep":
            self.plot.setLabel("bottom", self._dc_label, units="V")
            self.plot.setLabel("left", "voltage", units="V")
            self.plot.showAxis("right", False)
            self._x_active = self._dc_x
            self._y_active = dict(self._dc_series)
            self._active_units = {k: "V" for k in self._dc_series}
            for i, (name, y) in enumerate(self._dc_series.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(self._color(i), width=2))
                self._curves[name] = curve
                self.plot.addItem(curve)
                curve.setData(self._dc_x, y)
        elif mode == "Noise (V/sqrt(Hz))":
            self.plot.setLabel("bottom", "frequency", units="Hz")
            self.plot.setLabel("left", "noise spectral density", units="V/sqrt(Hz)")
            self._set_log(x=True, y=True)
            self.plot.showAxis("right", False)
            self._x_active = self._noise_freq
            self._y_active = dict(self._noise_series)
            self._active_units = {k: "V/rtHz" for k in self._noise_series}
            for i, (name, y) in enumerate(self._noise_series.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(self._color(i), width=2))
                self._curves[name] = curve
                self.plot.addItem(curve)
                curve.setData(self._noise_freq, np.maximum(y, 1e-20))
        else:  # Parametric / Monte Carlo family curves
            self.plot.setLabel("bottom", self._family_x_label, units=self._family_x_unit)
            self.plot.setLabel("left", self._family_y_label, units=self._family_y_unit)
            self._set_log(x=self._family_log_x, y=False)
            self.plot.showAxis("right", False)
            self._y_active = {}
            self._active_units = {}
            self._x_active = np.array([])
            for i, (name, (xv, yv)) in enumerate(self._family_curves.items()):
                curve = pg.PlotDataItem(name=name, pen=pg.mkPen(self._color(i), width=1.8))
                self._curves[name] = curve
                self.plot.addItem(curve)
                curve.setData(xv, yv)
                if not len(self._x_active):
                    self._x_active = xv
                if len(xv) == len(self._x_active):
                    self._y_active[name] = yv
                    self._active_units[name] = self._family_y_unit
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
        self.readout.hide()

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
        self.readout.setVisible(self.primary.isVisible() or self.reference.isVisible())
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

    def export_image(self, path: str | Path) -> None:
        out = Path(path)
        ext = out.suffix.lower()
        if ext == ".svg":
            gen = QSvgGenerator()
            gen.setFileName(str(out))
            gen.setSize(self.plot.size())
            gen.setViewBox(self.plot.rect())
            painter = QPainter(gen)
            try:
                self.plot.render(painter)
            finally:
                painter.end()
        elif ext == ".pdf":
            printer = QPrinter(QPrinter.HighResolution)
            printer.setOutputFormat(QPrinter.PdfFormat)
            printer.setOutputFileName(str(out))
            painter = QPainter(printer)
            try:
                self.plot.render(painter)
            finally:
                painter.end()
        else:
            self.plot.grab().save(str(out))

    def _export_image_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export Graph", "graph.png",
            "PNG image (*.png);;SVG vector (*.svg);;PDF document (*.pdf)"
        )
        if filename:
            self.export_image(filename)

    def export_audio_wav(self, path: str | Path, trace_name: str | None = None, sample_rate: int = 44100) -> Path:
        if not len(self._t) or not self._traces:
            raise ValueError("no transient waveform available for audio export")
        name = trace_name if trace_name in self._traces else next(iter(self._traces))
        return export_trace_wav(path, self._t, self._traces[name], sample_rate=sample_rate)

    def add_math_trace(self, expr: str, label: str | None = None) -> str:
        """Plot an expression over the transient traces (e.g. 'VOUT - VIN'). It is calculated anew with every result."""
        if not len(self._t) or not self._traces:
            raise ValueError("no transient traces available for math expression")
        result, name = self._evaluate(expr, self._t, self._traces), label or f"={expr}"
        self._formulas[name] = expr
        self._traces[name] = result
        self._units[name] = "V"
        self.view_mode.blockSignals(True)
        self.view_mode.setCurrentText("Transient")
        self.view_mode.blockSignals(False)
        self._render_mode()
        return name

    def remove_math_traces(self) -> None:
        for name in self._formulas:
            self._traces.pop(name, None)
            self._units.pop(name, None)
        self._formulas.clear()
        self._render_mode()

    def _calculated(self, t: np.ndarray, traces: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
        out = {}
        for name, expr in self._formulas.items():
            try:
                out[name] = self._evaluate(expr, t, {**traces, **out})
            except Exception:                       # a trace it needs is gone for now, for example with its probe
                continue
        return out

    @staticmethod
    def _evaluate(expr: str, t: np.ndarray, traces: dict[str, np.ndarray]) -> np.ndarray:
        env = {"__builtins__": {}, "np": np, "abs": np.abs, "sqrt": np.sqrt,
               "sin": np.sin, "cos": np.cos, "log10": np.log10, "t": t}
        for name, arr in traces.items():
            safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in name)
            env[safe] = arr
        result = np.asarray(eval(expr, env, env), dtype=float)
        if result.ndim == 0:
            result = np.full_like(t, float(result))
        if len(result) != len(t):
            raise ValueError("expression must evaluate to a trace matching time length")
        return result

    def listen(self, trace_name: str | None = None) -> str:
        """Play a trace. With several of them the user chooses; its loudest moment gets full volume."""
        if len(self._t) < 2 or not self._traces:
            self.capture_status.setText("There is nothing to listen to yet: run the simulation first")
            return ""
        names = list(self._traces)
        if trace_name is None and len(names) > 1:
            trace_name, ok = QInputDialog.getItem(self, "Listen", "Trace:", names, 0, False)
            if not ok:
                return ""
        name = trace_name or names[0]
        path = Path(tempfile.gettempdir()) / "pyvsm-listen.wav"
        listen.stop()                               # Windows keeps the file open while it plays
        self.export_audio_wav(path, name)
        length = float(self._t[-1] - self._t[0])
        self.capture_status.setText(listen.play(path) or f"Playing {name}, {min(length, 30.0):.3g} s"
                                    + ("" if length >= 0.05 else "; that is too short to hear a tone"))
        return name

    def _add_math_trace_dialog(self) -> None:
        if not self._traces:
            return
        names = ", ".join(self._traces)
        expr, ok = QInputDialog.getText(
            self, "Add Math Expression Trace",
            f"Available traces: {names}\nExpression (e.g. VOUT - VIN or abs(VOUT)):"
        )
        if ok and expr.strip():
            try:
                self.add_math_trace(expr.strip())
            except Exception as exc:
                self.capture_status.setText(f"Math error: {exc}")

    def _export_wav_dialog(self) -> None:
        if not len(self._t) or not self._traces:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "Export Audio Waveform", "trace.wav", "WAV audio (*.wav)")
        if filename:
            self.export_audio_wav(filename)

    def apply_conformance(self, lower: float, upper: float, trace_name: str | None = None):
        """Overlay pass/fail tolerance envelope lines on the active trace and report status."""
        from ..engine import check_conformance
        src_map = self._y_active if self._y_active else self._traces
        x_arr = self._x_active if len(self._x_active) else self._t
        if not src_map or not len(x_arr):
            raise ValueError("no active trace available for conformance check")
        name = trace_name if trace_name in src_map else next(iter(src_map))
        res = check_conformance(x_arr, src_map[name], lower, upper)
        for attr in ("_env_lo_line", "_env_hi_line"):
            old = getattr(self, attr, None)
            if old is not None:
                self.plot.removeItem(old)
        pen = pg.mkPen("#22c55e" if res.passed else "#ef4444", width=1.6, style=Qt.DashLine)
        self._env_lo_line = pg.InfiniteLine(pos=lower, angle=0, movable=False, pen=pen)
        self._env_hi_line = pg.InfiniteLine(pos=upper, angle=0, movable=False, pen=pen)
        self.plot.addItem(self._env_lo_line)
        self.plot.addItem(self._env_hi_line)
        verdict = "PASS" if res.passed else f"FAIL ({res.violation_count}/{res.total_points} pts, max dev {res.max_deviation:.4g})"
        self.capture_status.setText(f"CONFORMANCE {verdict} [{name} within {lower:g}..{upper:g}]")
        return res

    def _conformance_dialog(self) -> None:
        if not self._y_active and not self._traces:
            return
        bounds, ok = QInputDialog.getText(
            self, "Conformance Tolerance Envelope",
            "Enter lower,upper bounds (e.g. 2.4, 2.6):"
        )
        if ok and "," in bounds:
            try:
                lo_s, hi_s = bounds.split(",", 1)
                self.apply_conformance(float(lo_s.strip()), float(hi_s.strip()))
            except Exception as exc:
                self.capture_status.setText(f"Conformance error: {exc}")
