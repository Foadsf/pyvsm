"""Proteus-style four-channel virtual oscilloscope.

The instrument only displays nets of the user's schematic: each channel is the
captured native node voltage at the OSCILLOSCOPE part's A-D pin (measured
against ground). Unconnected channels are shown as OFF, never synthesised.

Includes edge triggering (source, slope, level), X-Y Lissajous mode (A vs B),
A+B and C+D math traces, and interactive dual cursors.
"""

from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox, QGridLayout,
                               QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget)

from ..model import format_si
from .flow import FlowLayout
from .graph_dock import decimate

CHANNELS = "ABCD"
CHANNEL_COLORS = {"A": "#f5e400", "B": "#3aa0ff", "C": "#ff4d6d", "D": "#3ddc84"}
MATH_COLORS = {"A+B": "#ff9e64", "C+D": "#c792ea", "XY": "#73daca"}
COUPLINGS = ("DC", "AC", "GND", "OFF")
DIVISIONS_X, DIVISIONS_Y = 10, 8


def _ladder(lo: float, hi: float) -> list[float]:
    """1-2-5 sequence from lo to hi inclusive (oscilloscope knob detents)."""
    out, decade = [], 10 ** math.floor(math.log10(lo))
    while decade <= hi:
        for mantissa in (1, 2, 5):
            value = mantissa * decade
            if lo * (1 - 1e-9) <= value <= hi * (1 + 1e-9):
                out.append(round(value, 15))
        decade *= 10
    return out


VOLTS_PER_DIV = _ladder(1e-3, 20)
SECONDS_PER_DIV = _ladder(1e-6, 1)


def _fit(ladder: list[float], needed: float) -> float:
    return next((v for v in ladder if v >= needed), ladder[-1])


def _weights(t: np.ndarray) -> np.ndarray:
    """Share of each interval. The solver takes many small steps at an edge, so samples do not count equally."""
    span = float(t[-1] - t[0])
    return np.diff(t) / span if span > 0 else np.full(len(t) - 1, 1.0 / (len(t) - 1))


def _time_mean(t: np.ndarray, y: np.ndarray) -> float:
    return float(np.dot(_weights(t), y[:-1] + y[1:]) / 2) if len(y) > 1 else float(np.mean(y))


def _waveform_stats(t: np.ndarray, y: np.ndarray) -> dict[str, float]:
    """Compute Vpp, Vrms, Vmean, Vmin, Vmax, frequency, duty cycle, rise time (10-90%), fall time (90-10%)."""
    if len(y) < 2:
        return {"vpp": math.nan, "vrms": math.nan, "vmean": math.nan, "vmin": math.nan, "vmax": math.nan,
                "frequency": math.nan, "duty_pct": math.nan, "rise_s": math.nan, "fall_s": math.nan}
    vmin, vmax = float(np.min(y)), float(np.max(y))
    vpp = vmax - vmin
    vmean = _time_mean(t, y)
    y0, y1 = y[:-1], y[1:]
    vrms = float(np.sqrt(np.dot(_weights(t), y0 * y0 + y0 * y1 + y1 * y1) / 3))
    freq = _frequency(t, y)
    duty = math.nan
    rise_s = math.nan
    fall_s = math.nan
    if vpp > 1e-9:
        mid = (vmin + vmax) * 0.5
        duty = 100.0 * _time_mean(t, (y >= mid).astype(float))
        lo = vmin + 0.1 * vpp
        hi = vmin + 0.9 * vpp
        # First rising transition from 10% to 90%
        r10 = np.flatnonzero((y[:-1] < lo) & (y[1:] >= lo))
        r90 = np.flatnonzero((y[:-1] < hi) & (y[1:] >= hi))
        if len(r10) and len(r90):
            t10 = float(t[r10[0]])
            nxt = [float(t[i]) for i in r90 if float(t[i]) > t10]
            if nxt:
                rise_s = nxt[0] - t10
        f90 = np.flatnonzero((y[:-1] > hi) & (y[1:] <= hi))
        f10 = np.flatnonzero((y[:-1] > lo) & (y[1:] <= lo))
        if len(f90) and len(f10):
            t90 = float(t[f90[0]])
            nxt = [float(t[i]) for i in f10 if float(t[i]) > t90]
            if nxt:
                fall_s = nxt[0] - t90
    return {"vpp": vpp, "vrms": vrms, "vmean": vmean, "vmin": vmin, "vmax": vmax,
            "frequency": freq, "duty_pct": duty, "rise_s": rise_s, "fall_s": fall_s}


def _frequency(t: np.ndarray, y: np.ndarray) -> float:
    """Mean frequency from rising crossings of the mid level; NaN if under two crossings."""
    if len(y) < 3 or np.ptp(y) <= 1e-9:
        return math.nan
    mid = (y.max() + y.min()) / 2
    above = y > mid
    index = np.flatnonzero(~above[:-1] & above[1:])
    if len(index) < 2:
        return math.nan
    t0, t1, y0, y1 = t[index], t[index + 1], y[index], y[index + 1]
    crossings = t0 + (mid - y0) * (t1 - t0) / (y1 - y0)
    return (len(crossings) - 1) / (crossings[-1] - crossings[0])


class OscilloscopeDock(QDockWidget):
    def __init__(self, parent=None) -> None:
        super().__init__("DIGITAL OSCILLOSCOPE", parent)
        self.setObjectName("OscilloscopeDock")
        self.instrument_ref: str | None = None
        self._t = np.array([])
        self._raw: dict[str, np.ndarray | None] = {c: None for c in CHANNELS}
        self._nets: dict[str, str | None] = {c: None for c in CHANNELS}
        self._live = False
        self._touched = False
        self._setups = 0
        self.screen = pg.PlotWidget(background="#06150c")
        self.screen.setMouseEnabled(False, False)
        self.screen.hideButtons()
        self.screen.setMenuEnabled(False)
        for axis in ("left", "bottom"):
            self.screen.hideAxis(axis)
        self.screen.setXRange(0, DIVISIONS_X, padding=0)
        self.screen.setYRange(-DIVISIONS_Y / 2, DIVISIONS_Y / 2, padding=0)
        grid = pg.mkPen("#2c5a3a", width=1, style=Qt.DotLine)
        for x in range(DIVISIONS_X + 1):
            self.screen.addItem(pg.InfiniteLine(x, angle=90, pen=pg.mkPen("#3f7a52", width=1) if x == 5 else grid))
        for y in range(-DIVISIONS_Y // 2, DIVISIONS_Y // 2 + 1):
            self.screen.addItem(pg.InfiniteLine(y, angle=0, pen=pg.mkPen("#3f7a52", width=1) if y == 0 else grid))
        self.curves = {c: self.screen.plot([], [], pen=pg.mkPen(CHANNEL_COLORS[c], width=2)) for c in CHANNELS}
        self.math_ab_curve = self.screen.plot([], [], pen=pg.mkPen(MATH_COLORS["A+B"], width=1.8, style=Qt.DashLine))
        self.math_cd_curve = self.screen.plot([], [], pen=pg.mkPen(MATH_COLORS["C+D"], width=1.8, style=Qt.DashLine))
        self.xy_curve = self.screen.plot([], [], pen=pg.mkPen(MATH_COLORS["XY"], width=2))
        self.trigger_marker = pg.InfiniteLine(0, angle=0, movable=False,
                                              pen=pg.mkPen("#f5e400", width=1, style=Qt.DashDotLine))
        self.trigger_marker.setVisible(False)
        self.cursor1 = pg.InfiniteLine(2.0, angle=90, movable=True, pen=pg.mkPen("#73daca", width=1.5))
        self.cursor2 = pg.InfiniteLine(7.0, angle=90, movable=True, pen=pg.mkPen("#f7768e", width=1.5))
        self.cursor1.setVisible(False)
        self.cursor2.setVisible(False)
        for item in (self.trigger_marker, self.cursor1, self.cursor2):
            self.screen.addItem(item)
        self.cursor1.sigPositionChanged.connect(self._redraw)
        self.cursor2.sigPositionChanged.connect(self._redraw)
        self.screen.scene().sigMouseClicked.connect(self._on_screen_click)

        controls = QGridLayout()
        controls.setHorizontalSpacing(6)
        self.volts: dict[str, QComboBox] = {}
        self.position: dict[str, QDoubleSpinBox] = {}
        self.coupling: dict[str, QComboBox] = {}
        self.channel_label: dict[str, QLabel] = {}
        for row, c in enumerate(CHANNELS):
            label = QLabel(f"Channel {c}")
            label.setStyleSheet(f"color:#111; background:{CHANNEL_COLORS[c]}; padding:2px 6px; font-weight:bold;")
            self.channel_label[c] = label
            volts = QComboBox()
            volts.setObjectName(f"scopeVolts{c}")
            volts.addItems([f"{format_si(v, 'V')}/div" for v in VOLTS_PER_DIV])
            position = QDoubleSpinBox()
            position.setObjectName(f"scopePosition{c}")
            position.setRange(-4, 4)
            position.setSingleStep(0.5)
            position.setSuffix(" div")
            coupling = QComboBox()
            coupling.setObjectName(f"scopeCoupling{c}")
            coupling.addItems(COUPLINGS)
            for widget in (volts, coupling):
                widget.currentIndexChanged.connect(self._redraw)
            position.valueChanged.connect(self._redraw)
            volts.setAccessibleName(f"Channel {c} volts per division")
            position.setAccessibleName(f"Channel {c} position")
            coupling.setAccessibleName(f"Channel {c} coupling")
            self.volts[c], self.position[c], self.coupling[c] = volts, position, coupling
            for column, widget in enumerate((label, volts, position, coupling)):
                controls.addWidget(widget, row, column)

        self.timebase = QComboBox()
        self.timebase.setObjectName("scopeTimebase")
        self.timebase.addItems([f"{format_si(v, 's')}/div" for v in SECONDS_PER_DIV])
        self.timebase.currentIndexChanged.connect(self._timebase_changed)
        self.horizontal = QSlider(Qt.Horizontal)
        self.horizontal.setObjectName("scopeHorizontal")
        self.horizontal.setRange(0, 1000)
        self.horizontal.setToolTip("Horizontal position within the captured transient")
        self.horizontal.setAccessibleName("Oscilloscope horizontal position")
        self.timebase.setAccessibleName("Oscilloscope timebase")
        self.horizontal.valueChanged.connect(self._redraw)
        self.auto_button = QPushButton("Auto Setup")
        self.auto_button.setObjectName("scopeAuto")
        self.auto_button.clicked.connect(self.auto_setup)
        timebase_row = QHBoxLayout()
        timebase_row.addWidget(QLabel("Timebase"))
        timebase_row.addWidget(self.timebase)
        timebase_row.addWidget(self.horizontal, 1)
        timebase_row.addWidget(self.auto_button)

        # Trigger & Mode / Math / Cursor controls
        trigger_row = FlowLayout()
        trigger_row.addWidget(QLabel("Trigger:"))
        self.trigger_source = QComboBox()
        self.trigger_source.setObjectName("scopeTriggerSource")
        self.trigger_source.addItems(["Free", *CHANNELS])
        self.trigger_source.currentIndexChanged.connect(self._redraw)
        trigger_row.addWidget(self.trigger_source)
        self.trigger_slope = QComboBox()
        self.trigger_slope.setObjectName("scopeTriggerSlope")
        self.trigger_slope.addItems(["Rising", "Falling"])
        self.trigger_slope.currentIndexChanged.connect(self._redraw)
        trigger_row.addWidget(self.trigger_slope)
        self.trigger_level = QDoubleSpinBox()
        self.trigger_level.setObjectName("scopeTriggerLevel")
        self.trigger_level.setRange(-100.0, 100.0)
        self.trigger_level.setDecimals(2)
        self.trigger_level.setSingleStep(0.25)
        self.trigger_level.setSuffix(" V")
        self.trigger_level.valueChanged.connect(self._redraw)
        trigger_row.addWidget(self.trigger_level)

        mode_row = FlowLayout()
        mode_row.addWidget(QLabel("Mode:"))
        self.display_mode = QComboBox()
        self.display_mode.setObjectName("scopeDisplayMode")
        self.display_mode.addItems(["Y-T", "X-Y (A vs B)"])
        self.display_mode.currentIndexChanged.connect(self._redraw)
        mode_row.addWidget(self.display_mode)
        self.add_ab = QCheckBox("A+B")
        self.add_ab.setObjectName("scopeAddAB")
        self.add_ab.toggled.connect(self._redraw)
        mode_row.addWidget(self.add_ab)
        self.add_cd = QCheckBox("C+D")
        self.add_cd.setObjectName("scopeAddCD")
        self.add_cd.toggled.connect(self._redraw)
        mode_row.addWidget(self.add_cd)
        self.cursors_check = QCheckBox("Cursors")
        self.cursors_check.setObjectName("scopeCursors")
        self.cursors_check.toggled.connect(self._toggle_cursors)
        mode_row.addWidget(self.cursors_check)
        self.clear_cursors_btn = QPushButton("Clear")
        self.clear_cursors_btn.setObjectName("scopeClearCursors")
        self.clear_cursors_btn.clicked.connect(self.clear_cursors)
        mode_row.addWidget(self.clear_cursors_btn)
        mode_row.addStretch(1)

        self.readout = QLabel("")
        self.readout.setObjectName("scopeReadout")
        self.readout.setStyleSheet("font-family:Consolas; padding:3px;")
        self.readout.setWordWrap(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.screen, 1)
        layout.addLayout(timebase_row)
        layout.addLayout(trigger_row)
        layout.addLayout(mode_row)
        layout.addLayout(controls)
        layout.addWidget(self.readout)
        self.setWidget(body)
        for combo in (*self.volts.values(), *self.coupling.values(), self.timebase, self.trigger_source,
                      self.trigger_slope, self.display_mode):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
        for combo in (*self.volts.values(), *self.coupling.values(), self.timebase, self.trigger_source, self.trigger_slope):
            combo.currentIndexChanged.connect(self._user_changed)
        for spin in (*self.position.values(), self.trigger_level):
            spin.valueChanged.connect(self._user_changed)
        self.clear()

    # ------------------------------------------------------------------ data
    def set_capture(self, ref: str, t, channels: dict[str, list[float] | None],
                    nets: dict[str, str | None] | None = None, live: bool = False) -> None:
        """Show one capture. `channels[c]` is None for an unconnected input.

        With `live` the screen follows the latest samples and the knobs stay as the user set them."""
        started, self._live = live and not self._live, live
        if started:
            self._touched, self._setups = False, 0
        self.instrument_ref = ref
        self.setWindowTitle(f"DIGITAL OSCILLOSCOPE - {ref}")
        self._t = np.asarray(t, dtype=float)
        self._raw = {c: None if channels.get(c) is None else np.asarray(channels[c], dtype=float)
                     for c in CHANNELS}
        if any(v is not None and len(v) != len(self._t) for v in self._raw.values()):
            raise ValueError("oscilloscope channels need the capture's sample count")
        self._nets = {c: (nets or {}).get(c) for c in CHANNELS}
        for c in CHANNELS:
            self.coupling[c].blockSignals(True)
            if self._raw[c] is None:
                self.coupling[c].setCurrentText("OFF")
            elif self.coupling[c].currentText() == "OFF":
                self.coupling[c].setCurrentText("DC")
            self.coupling[c].blockSignals(False)
        if not live:
            self.auto_setup()
        elif not self._touched and len(self._t) > 1 and self._setups < 3 and \
                self._t[-1] - self._t[0] > (0.02, 0.3, 1.5)[self._setups]:
            self._setups += 1               # early for a quick picture, again once slow signals have shown up
            self.auto_setup()
        else:
            self._redraw()

    def _user_changed(self, *_args) -> None:
        self._touched = True

    def clear(self) -> None:
        self._live = False
        self._t = np.array([])
        self._raw = {c: None for c in CHANNELS}
        for curve in (*self.curves.values(), self.math_ab_curve, self.math_cd_curve, self.xy_curve):
            curve.setData([], [])
        self.trigger_marker.setVisible(False)
        self.readout.setText("Run the simulation (F12) to capture the scope inputs A-D.")

    def auto_setup(self) -> None:
        """Pick knob detents that fit each active channel and the whole capture."""
        if len(self._t) < 2:
            return
        widgets = [*self.volts.values(), *self.position.values(), self.timebase, self.horizontal,
                   self.trigger_source, self.trigger_slope, self.trigger_level]
        for widget in widgets:
            widget.blockSignals(True)
        duration = self._t[-1] - self._t[0]
        if self._live:
            duration = self._setup_live_trigger(duration)
        self.timebase.setCurrentIndex(SECONDS_PER_DIV.index(_fit(SECONDS_PER_DIV, duration / DIVISIONS_X)))
        self.horizontal.setValue(0)
        active = [c for c in CHANNELS if self._raw[c] is not None]
        lanes = {c: (len(active) - 1) / 2 - i for i, c in enumerate(active)}
        lane_height = DIVISIONS_Y / max(1, len(active))
        for c in active:
            y = self._display(c)
            span = max(np.max(np.abs(y - np.mean(y))) * 2, 1e-3)
            self.volts[c].setCurrentIndex(VOLTS_PER_DIV.index(_fit(VOLTS_PER_DIV, span / (0.8 * lane_height))))
            self.position[c].setValue(round((lanes[c] * lane_height - np.mean(y) / self.volts_per_div(c)) * 2) / 2)
        for widget in widgets:
            widget.blockSignals(False)
        self._redraw()

    def _setup_live_trigger(self, duration: float) -> float:
        """Stand still on a periodic signal, roll otherwise. Returns the time span to show."""
        for c in CHANNELS:
            if self._raw[c] is None or np.ptp(self._raw[c]) < 1e-3:
                continue
            frequency = _frequency(self._t, self._raw[c])
            if math.isfinite(frequency) and frequency * duration > 3:
                y = self._display(c)
                self.trigger_source.setCurrentText(c)
                self.trigger_slope.setCurrentText("Rising")
                self.trigger_level.setValue(float(np.max(y) + np.min(y)) / 2)
                return min(4 / frequency, duration)
        self.trigger_source.setCurrentText("Free")
        return 2.0

    def volts_per_div(self, c: str) -> float:
        return VOLTS_PER_DIV[self.volts[c].currentIndex()]

    def seconds_per_div(self) -> float:
        return SECONDS_PER_DIV[self.timebase.currentIndex()]

    def trigger_time(self) -> float | None:
        """Return the first interpolated crossing matching Trigger Source / Slope / Level, or None."""
        src = self.trigger_source.currentText()
        if src == "Free" or self._raw.get(src) is None or self.coupling[src].currentText() == "OFF":
            return None
        if len(self._t) < 2:
            return None
        y = self._display(src)
        lvl = self.trigger_level.value()
        if self.trigger_slope.currentText() == "Rising":
            hits = np.flatnonzero((y[:-1] < lvl) & (y[1:] >= lvl))
        else:
            hits = np.flatnonzero((y[:-1] > lvl) & (y[1:] <= lvl))
        if self._live:                      # the latest crossing with a full screen behind it
            hits = hits[self._t[hits] <= self._t[-1] - 9 * self.seconds_per_div()][-1:]
        if not len(hits):
            return None
        idx = int(hits[0])
        y0, y1 = float(y[idx]), float(y[idx + 1])
        t0, t1 = float(self._t[idx]), float(self._t[idx + 1])
        if abs(y1 - y0) <= 1e-15:
            return t1
        return t0 + (lvl - y0) * (t1 - t0) / (y1 - y0)

    def window(self) -> tuple[float, float]:
        if len(self._t) < 2:
            return (0.0, DIVISIONS_X * self.seconds_per_div())
        span = DIVISIONS_X * self.seconds_per_div()
        trig = self.trigger_time()
        if self._live:
            start = trig - self.seconds_per_div() if trig is not None else max(0.0, self._t[-1] - span)
            return (start, start + span)
        if trig is not None:
            # Place trigger at 1 division from left, shiftable by horizontal slider around that origin.
            offset = (self.horizontal.value() / 1000.0) * max(0.0, (self._t[-1] - self._t[0]) - span)
            start = max(float(self._t[0]), trig - self.seconds_per_div() + offset)
            return (start, start + span)
        slack = max(0.0, (self._t[-1] - self._t[0]) - span)
        start = self._t[0] + slack * self.horizontal.value() / 1000
        return (start, start + span)

    def _display(self, c: str) -> np.ndarray:
        y = self._raw[c]
        coupling = self.coupling[c].currentText()
        if coupling == "GND":
            return np.zeros_like(y)
        if coupling == "AC":
            return y - _time_mean(self._t, y)
        return y

    def _timebase_changed(self) -> None:
        self._redraw()

    def _toggle_cursors(self, checked: bool) -> None:
        self.cursor1.setVisible(checked and self.display_mode.currentText() == "Y-T")
        self.cursor2.setVisible(checked and self.display_mode.currentText() == "Y-T")
        self._redraw()

    def clear_cursors(self) -> None:
        self.cursors_check.setChecked(False)
        self.cursor1.setVisible(False)
        self.cursor2.setVisible(False)
        self._redraw()

    def _on_screen_click(self, ev) -> None:
        if ev.button() != Qt.LeftButton or not self.cursors_check.isChecked():
            return
        if self.display_mode.currentText() != "Y-T":
            return
        if not self.screen.sceneBoundingRect().contains(ev.scenePos()):
            return
        x = float(np.clip(self.screen.getPlotItem().vb.mapSceneToView(ev.scenePos()).x(), 0.0, DIVISIONS_X))
        line = self.cursor2 if ev.modifiers() & Qt.ControlModifier else self.cursor1
        line.setPos(x)
        line.setVisible(True)
        self._redraw()

    def cursor_delta(self) -> tuple[float, dict[str, float]] | None:
        """Return (dt_s, {ch: dV}) when scope cursors are active in Y-T mode, else None."""
        if not (self.cursors_check.isChecked() and self.display_mode.currentText() == "Y-T" and len(self._t) >= 2):
            return None
        start, _end = self.window()
        t1 = start + self.cursor1.value() * self.seconds_per_div()
        t2 = start + self.cursor2.value() * self.seconds_per_div()
        dv = {}
        for c in CHANNELS:
            if self._raw[c] is not None and self.coupling[c].currentText() != "OFF":
                y = self._display(c)
                dv[c] = float(np.interp(t1, self._t, y) - np.interp(t2, self._t, y))
        return (t1 - t2, dv)

    def _redraw(self) -> None:
        start, end = self.window()
        visible = (self._t >= start) & (self._t <= end) if len(self._t) else np.array([], bool)
        xy_mode = self.display_mode.currentText() != "Y-T"

        if xy_mode:
            for curve in (*self.curves.values(), self.math_ab_curve, self.math_cd_curve):
                curve.setData([], [])
            self.trigger_marker.setVisible(False)
            self.cursor1.setVisible(False)
            self.cursor2.setVisible(False)
            if self._raw["A"] is not None and self._raw["B"] is not None and visible.any():
                xa = self._display("A")[visible] / self.volts_per_div("A") + DIVISIONS_X / 2.0
                yb = self._display("B")[visible] / self.volts_per_div("B") + self.position["B"].value()
                self.xy_curve.setData(xa, yb)
                self.readout.setText(
                    f"X-Y Mode: X = A ({format_si(self.volts_per_div('A'), 'V')}/div), "
                    f"Y = B ({format_si(self.volts_per_div('B'), 'V')}/div)  |  window {format_si(start, 's')} .. {format_si(end, 's')}"
                )
            else:
                self.xy_curve.setData([], [])
                self.readout.setText("X-Y Mode requires both Channel A and Channel B connected.")
            return

        self.xy_curve.setData([], [])
        trig = self.trigger_time()
        src = self.trigger_source.currentText()
        if src != "Free" and self._raw.get(src) is not None and self.coupling[src].currentText() != "OFF":
            y_trig = self.trigger_level.value() / self.volts_per_div(src) + self.position[src].value()
            self.trigger_marker.setPos(y_trig)
            self.trigger_marker.setVisible(True)
            trig_text = f"  TRIG {src} {self.trigger_slope.currentText()} @ {format_si(trig, 's')}" if trig is not None else f"  AUTO (no {src} trig)"
        else:
            self.trigger_marker.setVisible(False)
            trig_text = ""

        lines = [f"Timebase {format_si(self.seconds_per_div(), 's')}/div  window {format_si(start, 's')} .. {format_si(end, 's')}{trig_text}"]
        for c in CHANNELS:
            if self._raw[c] is None or self.coupling[c].currentText() == "OFF" or not visible.any():
                self.curves[c].setData([], [])
                if self._raw[c] is None:
                    lines.append(f"{c}: not connected")
                continue
            y = self._display(c)
            x, shown = decimate(self._t[visible], y[visible])
            self.curves[c].setData((x - start) / self.seconds_per_div(),
                                   shown / self.volts_per_div(c) + self.position[c].value())
            raw = self._raw[c][visible]
            st = _waveform_stats(self._t[visible], raw)
            extras = []
            if math.isfinite(st["frequency"]):
                extras.append(f"f={format_si(st['frequency'], 'Hz')}")
            if math.isfinite(st["duty_pct"]):
                extras.append(f"Duty={st['duty_pct']:.1f}%")
            if math.isfinite(st["rise_s"]):
                extras.append(f"tr={format_si(st['rise_s'], 's')}")
            lines.append(
                f"{c} [{self._nets[c] or 'net'}] {format_si(self.volts_per_div(c), 'V')}/div "
                f"{self.coupling[c].currentText()}  Vpp={format_si(st['vpp'], 'V')}  "
                f"Vrms={format_si(st['vrms'], 'V')}  Vmean={format_si(st['vmean'], 'V')}"
                + ("  " + "  ".join(extras) if extras else "")
            )

        # Math traces A+B and C+D
        for enabled, curve, p1, p2 in (
            (self.add_ab.isChecked(), self.math_ab_curve, "A", "B"),
            (self.add_cd.isChecked(), self.math_cd_curve, "C", "D"),
        ):
            if enabled and self._raw[p1] is not None and self._raw[p2] is not None and visible.any():
                ysum = self._display(p1)[visible] + self._display(p2)[visible]
                x = (self._t[visible] - start) / self.seconds_per_div()
                curve.setData(x, ysum / self.volts_per_div(p1) + self.position[p1].value())
                lines.append(f"{p1}+{p2}: Vpp={format_si(float(np.ptp(ysum)), 'V')}  Vmean={format_si(float(np.mean(ysum)), 'V')}")
            else:
                curve.setData([], [])

        # Scope cursor readout
        delta = self.cursor_delta()
        if delta is not None:
            dt, dv = delta
            freq = f"  1/|\u0394t|={format_si(1.0 / abs(dt), 'Hz')}" if abs(dt) > 1e-15 else ""
            dv_str = "  ".join(f"\u0394{ch}={format_si(val, 'V')}" for ch, val in dv.items())
            lines.append(f"Cursors: \u0394t={format_si(dt, 's')}{freq}  {dv_str}")

        self.readout.setText("\n".join(lines))

    def measurements(self) -> dict[str, dict[str, float]]:
        """Measured values of the visible window, for scripting and tests."""
        start, end = self.window()
        visible = (self._t >= start) & (self._t <= end)
        out = {}
        for c in CHANNELS:
            if self._raw[c] is None or not visible.any():
                continue
            raw = self._raw[c][visible]
            out[c] = _waveform_stats(self._t[visible], raw)
        return out


__all__ = ["OscilloscopeDock", "CHANNELS", "VOLTS_PER_DIV", "SECONDS_PER_DIV"]
