"""Proteus-style four-channel virtual oscilloscope.

The instrument only displays nets of the user's schematic: each channel is the
captured native node voltage at the OSCILLOSCOPE part's A-D pin (measured
against ground). Unconnected channels are shown as OFF, never synthesised.
"""

from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDockWidget, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QSlider, QVBoxLayout, QWidget)

from ..model import format_si

CHANNELS = "ABCD"
CHANNEL_COLORS = {"A": "#f5e400", "B": "#3aa0ff", "C": "#ff4d6d", "D": "#3ddc84"}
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


def _frequency(t: np.ndarray, y: np.ndarray) -> float:
    """Mean frequency from rising crossings of the mid level; NaN if under two crossings."""
    if len(y) < 3 or np.ptp(y) <= 1e-9:
        return math.nan
    mid = (y.max() + y.min()) / 2
    above = y > mid
    index = np.flatnonzero(~above[:-1] & above[1:])
    if len(index) < 2:
        return math.nan
    # Interpolate each crossing instant, then average the whole periods.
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
        self.readout = QLabel("")
        self.readout.setObjectName("scopeReadout")
        self.readout.setStyleSheet("font-family:Consolas; padding:3px;")
        self.readout.setWordWrap(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.screen, 1)
        layout.addLayout(timebase_row)
        layout.addLayout(controls)
        layout.addWidget(self.readout)
        self.setWidget(body)
        self.setMinimumWidth(380)
        self.clear()

    # ------------------------------------------------------------------ data
    def set_capture(self, ref: str, t, channels: dict[str, list[float] | None],
                    nets: dict[str, str | None] | None = None) -> None:
        """Show one capture. `channels[c]` is None for an unconnected input."""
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
        self.auto_setup()

    def clear(self) -> None:
        self._t = np.array([])
        self._raw = {c: None for c in CHANNELS}
        for curve in self.curves.values():
            curve.setData([], [])
        self.readout.setText("Run the simulation (F12) to capture the scope inputs A-D.")

    def auto_setup(self) -> None:
        """Pick knob detents that fit each active channel and the whole capture."""
        if len(self._t) < 2:
            return
        widgets = [*self.volts.values(), *self.position.values(), self.timebase, self.horizontal]
        for widget in widgets:
            widget.blockSignals(True)
        duration = self._t[-1] - self._t[0]
        self.timebase.setCurrentIndex(SECONDS_PER_DIV.index(_fit(SECONDS_PER_DIV, duration / DIVISIONS_X)))
        self.horizontal.setValue(0)
        active = [c for c in CHANNELS if self._raw[c] is not None]
        # Stack the active traces so they do not cover one another, as one would on a bench scope.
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

    def volts_per_div(self, c: str) -> float:
        return VOLTS_PER_DIV[self.volts[c].currentIndex()]

    def seconds_per_div(self) -> float:
        return SECONDS_PER_DIV[self.timebase.currentIndex()]

    def window(self) -> tuple[float, float]:
        if len(self._t) < 2:
            return (0.0, DIVISIONS_X * self.seconds_per_div())
        span = DIVISIONS_X * self.seconds_per_div()
        slack = max(0.0, (self._t[-1] - self._t[0]) - span)
        start = self._t[0] + slack * self.horizontal.value() / 1000
        return (start, start + span)

    def _display(self, c: str) -> np.ndarray:
        y = self._raw[c]
        coupling = self.coupling[c].currentText()
        if coupling == "GND":
            return np.zeros_like(y)
        if coupling == "AC":
            return y - np.mean(y)
        return y

    def _timebase_changed(self) -> None:
        self._redraw()

    def _redraw(self) -> None:
        start, end = self.window()
        visible = (self._t >= start) & (self._t <= end) if len(self._t) else np.array([], bool)
        lines = [f"Timebase {format_si(self.seconds_per_div(), 's')}/div  window {format_si(start, 's')} .. {format_si(end, 's')}"]
        for c in CHANNELS:
            if self._raw[c] is None or self.coupling[c].currentText() == "OFF" or not visible.any():
                self.curves[c].setData([], [])
                if self._raw[c] is None:
                    lines.append(f"{c}: not connected")
                continue
            y = self._display(c)
            x = (self._t[visible] - start) / self.seconds_per_div()
            self.curves[c].setData(x, y[visible] / self.volts_per_div(c) + self.position[c].value())
            raw = self._raw[c][visible]
            frequency = _frequency(self._t[visible], raw)
            lines.append(f"{c} [{self._nets[c] or 'net'}] {format_si(self.volts_per_div(c), 'V')}/div "
                         f"{self.coupling[c].currentText()}  Vpp={format_si(float(np.ptp(raw)), 'V')}  "
                         f"Vmean={format_si(float(np.mean(raw)), 'V')}"
                         + (f"  f={format_si(frequency, 'Hz')}" if math.isfinite(frequency) else ""))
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
            out[c] = {"vpp": float(np.ptp(raw)), "vmean": float(np.mean(raw)),
                      "frequency": _frequency(self._t[visible], raw)}
        return out


__all__ = ["OscilloscopeDock", "CHANNELS", "VOLTS_PER_DIV", "SECONDS_PER_DIV"]
