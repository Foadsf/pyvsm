"""Virtual Counter / Timer / Frequency Meter dock driven by COUNTER_TIMER parts."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QDockWidget, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..model import format_si


@dataclass(frozen=True)
class CounterMeasurement:
    frequency_hz: float
    period_s: float
    duty_pct: float
    pulse_width_s: float
    rising_edges: int
    falling_edges: int
    v_min: float
    v_max: float


def measure_counter_waveform(t: list[float] | np.ndarray, y: list[float] | np.ndarray,
                             threshold: float = 2.5) -> CounterMeasurement:
    """Measure frequency, period, duty cycle, pulse width, and edge counts from a waveform."""
    ta = np.asarray(t, dtype=float)
    ya = np.asarray(y, dtype=float)
    if len(ta) < 2 or len(ya) != len(ta):
        return CounterMeasurement(math.nan, math.nan, math.nan, math.nan, 0, 0, math.nan, math.nan)
    hi = ya >= threshold
    r_idx = np.flatnonzero(~hi[:-1] & hi[1:])
    f_idx = np.flatnonzero(hi[:-1] & ~hi[1:])

    def crossings(idx):
        y0, rise = ya[idx], ya[idx + 1] - ya[idx]
        steep = np.abs(rise) > 1e-15
        frac = np.divide(threshold - y0, rise, out=np.zeros(len(idx)), where=steep)
        return ta[idx] + frac * (ta[idx + 1] - ta[idx])

    r_times, f_times = crossings(r_idx), crossings(f_idx)
    freq = math.nan
    period = math.nan
    if len(r_times) >= 2 and r_times[-1] > r_times[0]:
        period = float(r_times[-1] - r_times[0]) / (len(r_times) - 1)
        freq = 1.0 / period if period > 0 else math.nan

    # Each rising edge ends at the next falling one. This runs at every refresh of a live
    # simulation, over thousands of edges, so it must not search the list again for each.
    ends = np.searchsorted(f_times, r_times, side="right")
    ended = ends < len(f_times)
    pw = float(np.mean(f_times[ends[ended]] - r_times[ended])) if ended.any() else math.nan
    duty = (100.0 * pw / period) if (math.isfinite(pw) and math.isfinite(period) and period > 0) else (
        100.0 * float(np.mean(hi))
    )
    return CounterMeasurement(
        frequency_hz=freq,
        period_s=period,
        duty_pct=duty,
        pulse_width_s=pw,
        rising_edges=len(r_times),
        falling_edges=len(f_times),
        v_min=float(np.min(ya)),
        v_max=float(np.max(ya)),
    )


class CounterTimerDock(QDockWidget):
    """Proteus-style digital Counter / Timer / Frequency Meter display."""

    MODES = ("Frequency (Hz)", "Period (s)", "Pulse Width (s)", "Duty Cycle (%)", "Rising Edge Count")

    def __init__(self, parent=None) -> None:
        super().__init__("COUNTER / TIMER", parent)
        self.setObjectName("CounterTimerDock")
        self._last: CounterMeasurement | None = None
        self._ref: str = ""

        self.mode_box = QComboBox()
        self.mode_box.setObjectName("counterMode")
        self.mode_box.addItems(self.MODES)
        self.mode_box.currentIndexChanged.connect(self._refresh_display)

        self.display = QLabel("-- Hz")
        self.display.setObjectName("counterDisplay")
        self.display.setAlignment(Qt.AlignCenter)
        self.display.setStyleSheet(
            "background:#09140f; color:#3ddc84; font-family:Consolas; font-size:20pt; "
            "font-weight:bold; border:2px solid #2c5a3a; padding:12px;"
        )

        self.details = QLabel("Place a COUNTER_TIMER part and run simulation.")
        self.details.setObjectName("counterDetails")
        self.details.setWordWrap(True)
        self.details.setStyleSheet("font-family:Consolas; padding:4px;")

        top = QHBoxLayout()
        top.addWidget(QLabel("Mode:"))
        top.addWidget(self.mode_box, 1)

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.addLayout(top)
        lay.addWidget(self.display)
        lay.addWidget(self.details)
        lay.addStretch(1)
        self.setWidget(body)

    def set_capture(self, ref: str, t, y, threshold: float = 2.5) -> CounterMeasurement:
        self._ref = ref
        self.setWindowTitle(f"COUNTER / TIMER - {ref}")
        self._last = measure_counter_waveform(t, y, threshold=threshold)
        self._refresh_display()
        return self._last

    def summary_text(self) -> str:
        if self._last is None:
            return "-- Hz"
        m = self._last
        mode = self.mode_box.currentText()
        if mode == "Frequency (Hz)":
            return format_si(m.frequency_hz, "Hz") if math.isfinite(m.frequency_hz) else f"{m.rising_edges} edges"
        if mode == "Period (s)":
            return format_si(m.period_s, "s") if math.isfinite(m.period_s) else "-- s"
        if mode == "Pulse Width (s)":
            return format_si(m.pulse_width_s, "s") if math.isfinite(m.pulse_width_s) else "-- s"
        if mode == "Duty Cycle (%)":
            return f"{m.duty_pct:.1f} %" if math.isfinite(m.duty_pct) else "-- %"
        return f"{m.rising_edges} cnt"

    def _refresh_display(self) -> None:
        text = self.summary_text()
        self.display.setText(text)
        if self._last is None:
            return
        m = self._last
        freq_s = format_si(m.frequency_hz, "Hz") if math.isfinite(m.frequency_hz) else "--"
        per_s = format_si(m.period_s, "s") if math.isfinite(m.period_s) else "--"
        pw_s = format_si(m.pulse_width_s, "s") if math.isfinite(m.pulse_width_s) else "--"
        duty_s = f"{m.duty_pct:.1f}%" if math.isfinite(m.duty_pct) else "--"
        self.details.setText(
            f"Freq: {freq_s}  |  Period: {per_s}\n"
            f"Pulse Width: {pw_s}  |  Duty: {duty_s}\n"
            f"Edges: {m.rising_edges} rising, {m.falling_edges} falling  |  "
            f"Vmin={format_si(m.v_min, 'V')}  Vmax={format_si(m.v_max, 'V')}"
        )

    def clear(self) -> None:
        self._last = None
        self.display.setText("-- Hz")
        self.details.setText("Place a COUNTER_TIMER part and run simulation.")
