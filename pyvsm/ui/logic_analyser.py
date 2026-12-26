"""Clean-room 8-channel virtual Logic Analyser with edge trigger, hex bus decode, and cursors."""

from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDockWidget, QDoubleSpinBox, QFileDialog, QHBoxLayout,
                               QLabel, QPushButton, QVBoxLayout, QWidget)

from ..model import LOGIC_ANALYSER_CHANNELS, format_si
from .protocol_decoders import decode_i2c, decode_spi, decode_uart

CHANNELS = LOGIC_ANALYSER_CHANNELS
LANE_COLORS = {
    "D0": "#f5e400", "D1": "#3aa0ff", "D2": "#ff4d6d", "D3": "#3ddc84",
    "D4": "#c792ea", "D5": "#ff9e64", "D6": "#73daca", "D7": "#f7768e",
}
LANE_STEP = 1.6
HIGH_HEIGHT = 0.85


class LogicAnalyserDock(QDockWidget):
    def __init__(self, parent=None) -> None:
        super().__init__("LOGIC ANALYSER", parent)
        self.setObjectName("LogicAnalyserDock")
        self.instrument_ref: str | None = None
        self._t = np.array([], dtype=float)
        self._raw: dict[str, np.ndarray | None] = {c: None for c in CHANNELS}
        self._nets: dict[str, str | None] = {c: None for c in CHANNELS}

        self.plot = pg.PlotWidget(background="#0c1118")
        self.plot.showGrid(x=True, y=False, alpha=0.25)
        self.plot.setLabel("bottom", "time", units="s")
        self.plot.getAxis("left").setWidth(52)
        self.curves = {
            c: self.plot.plot([], [], pen=pg.mkPen(LANE_COLORS[c], width=2))
            for c in CHANNELS
        }
        self.trigger_line = pg.InfiniteLine(angle=90, movable=False,
                                            pen=pg.mkPen("#ff9e64", width=1, style=Qt.DashLine))
        self.trigger_line.setVisible(False)
        self.cursor1 = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#73daca", width=1.5))
        self.cursor2 = pg.InfiniteLine(angle=90, movable=True, pen=pg.mkPen("#f7768e", width=1.5))
        self.cursor1.setVisible(False)
        self.cursor2.setVisible(False)
        for item in (self.trigger_line, self.cursor1, self.cursor2):
            self.plot.addItem(item)
        self.cursor1.sigPositionChanged.connect(self._update_readout)
        self.cursor2.sigPositionChanged.connect(self._update_readout)
        self.plot.scene().sigMouseClicked.connect(self._on_click)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        bar.addWidget(QLabel("Threshold:"))
        self.threshold = QDoubleSpinBox()
        self.threshold.setObjectName("laThreshold")
        self.threshold.setRange(0.1, 20.0)
        self.threshold.setDecimals(2)
        self.threshold.setSingleStep(0.1)
        self.threshold.setValue(2.5)
        self.threshold.setSuffix(" V")
        self.threshold.valueChanged.connect(self._redraw)
        bar.addWidget(self.threshold)

        bar.addWidget(QLabel("Trigger:"))
        self.trigger_channel = QComboBox()
        self.trigger_channel.setObjectName("laTriggerChannel")
        self.trigger_channel.addItems(["Free", *CHANNELS])
        self.trigger_channel.currentIndexChanged.connect(self._redraw)
        bar.addWidget(self.trigger_channel)

        self.trigger_edge = QComboBox()
        self.trigger_edge.setObjectName("laTriggerEdge")
        self.trigger_edge.addItems(["Rising", "Falling"])
        self.trigger_edge.currentIndexChanged.connect(self._redraw)
        bar.addWidget(self.trigger_edge)

        bar.addWidget(QLabel("Decode:"))
        self.protocol_box = QComboBox()
        self.protocol_box.setObjectName("laProtocol")
        self.protocol_box.addItems([
            "Hex Bus",
            "I2C (D0=SCL, D1=SDA)",
            "SPI (D0=SCK, D1=MOSI, D2=MISO, D3=CS)",
            "UART (D0=RX, 9600)",
        ])
        self.protocol_box.currentIndexChanged.connect(self._update_readout)
        bar.addWidget(self.protocol_box)

        self.clear_cursors_btn = QPushButton("Clear Cursors")
        self.clear_cursors_btn.setObjectName("laClearCursors")
        self.clear_cursors_btn.clicked.connect(self.clear_cursors)
        bar.addWidget(self.clear_cursors_btn)

        self.export_btn = QPushButton("Export CSV...")
        self.export_btn.setObjectName("laExportCsv")
        self.export_btn.clicked.connect(self._export_dialog)
        bar.addWidget(self.export_btn)
        bar.addStretch(1)

        self.readout = QLabel("")
        self.readout.setObjectName("laReadout")
        self.readout.setStyleSheet("font-family:Consolas; padding:4px; color:#27363e;")
        self.readout.setWordWrap(True)

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(bar)
        lay.addWidget(self.plot, 1)
        lay.addWidget(self.readout)
        self.setWidget(box)
        self.setMinimumHeight(210)
        self.clear()

    def set_capture(self, ref: str, t, channels: dict[str, list[float] | None],
                    nets: dict[str, str | None] | None = None,
                    threshold_v: float | None = None) -> None:
        self.instrument_ref = ref
        self.setWindowTitle(f"LOGIC ANALYSER - {ref}")
        self._t = np.asarray(t, dtype=float)
        self._raw = {c: None if channels.get(c) is None else np.asarray(channels[c], dtype=float)
                     for c in CHANNELS}
        if any(v is not None and len(v) != len(self._t) for v in self._raw.values()):
            raise ValueError("logic analyser channels need the capture's sample count")
        self._nets = {c: (nets or {}).get(c) for c in CHANNELS}
        if threshold_v is not None and math.isfinite(threshold_v) and threshold_v > 0:
            self.threshold.blockSignals(True)
            self.threshold.setValue(threshold_v)
            self.threshold.blockSignals(False)
        self._redraw()

    def clear(self) -> None:
        self._t = np.array([], dtype=float)
        self._raw = {c: None for c in CHANNELS}
        for curve in self.curves.values():
            curve.setData([], [])
        self.trigger_line.setVisible(False)
        self.clear_cursors()
        self.readout.setText("Run the simulation (F12) to capture digital channels D0-D7. "
                             "Left-click: Cursor 1 | Ctrl+click: Cursor 2")

    def clear_cursors(self) -> None:
        self.cursor1.setVisible(False)
        self.cursor2.setVisible(False)
        self._update_readout()

    def logic_levels(self) -> dict[str, np.ndarray]:
        """Return 0/1 uint8 arrays for every connected channel using the current threshold."""
        thr = self.threshold.value()
        return {c: (v >= thr).astype(np.uint8) for c, v in self._raw.items() if v is not None}

    def bus_values(self) -> np.ndarray:
        """Decode connected D0..D7 channels as an 8-bit unsigned integer bus (D0 = LSB)."""
        if not len(self._t):
            return np.array([], dtype=np.uint8)
        thr = self.threshold.value()
        bus = np.zeros(len(self._t), dtype=np.uint8)
        for bit, c in enumerate(CHANNELS):
            if self._raw[c] is not None:
                bus |= ((self._raw[c] >= thr).astype(np.uint8) << bit)
        return bus

    def trigger_time(self) -> float | None:
        ch = self.trigger_channel.currentText()
        if ch == "Free" or self._raw.get(ch) is None or len(self._t) < 2:
            return None
        bits = (self._raw[ch] >= self.threshold.value()).astype(np.int8)
        diff = np.diff(bits)
        want = 1 if self.trigger_edge.currentText() == "Rising" else -1
        hits = np.flatnonzero(diff == want)
        if not len(hits):
            return None
        return float(self._t[hits[0] + 1])

    def _redraw(self) -> None:
        levels = self.logic_levels()
        ticks = []
        active = [c for c in CHANNELS if c in levels]
        for idx, c in enumerate(CHANNELS):
            if c not in levels or not len(self._t):
                self.curves[c].setData([], [])
                continue
            lane = (len(active) - 1) - active.index(c)
            base = lane * LANE_STEP
            y = base + levels[c].astype(float) * HIGH_HEIGHT
            # Step-like square waveform display
            xs = np.repeat(self._t, 2)[1:]
            ys = np.repeat(y, 2)[:-1]
            self.curves[c].setData(xs, ys)
            ticks.append((base + HIGH_HEIGHT / 2, c))
        self.plot.getAxis("left").setTicks([ticks])
        if active:
            self.plot.setYRange(-0.4, len(active) * LANE_STEP + 0.1, padding=0)
        trig = self.trigger_time()
        self.trigger_line.setVisible(trig is not None)
        if trig is not None:
            self.trigger_line.setPos(trig)
            span = max((self._t[-1] - self._t[0]) * 0.5, 1e-9)
            self.plot.setXRange(max(self._t[0], trig - span * 0.2), min(self._t[-1], trig + span * 0.8), padding=0)
        elif len(self._t) >= 2:
            self.plot.setXRange(float(self._t[0]), float(self._t[-1]), padding=0.02)
        self._update_readout()

    def _on_click(self, ev) -> None:
        if ev.button() != Qt.LeftButton or not len(self._t):
            return
        if not self.plot.sceneBoundingRect().contains(ev.scenePos()):
            return
        x = self.plot.getPlotItem().vb.mapSceneToView(ev.scenePos()).x()
        line = self.cursor2 if ev.modifiers() & Qt.ControlModifier else self.cursor1
        line.setPos(x)
        line.setVisible(True)
        self._update_readout()

    def _bus_at(self, t_val: float) -> int:
        bus = self.bus_values()
        if not len(bus):
            return 0
        idx = int(np.clip(np.searchsorted(self._t, t_val, side="right") - 1, 0, len(bus) - 1))
        return int(bus[idx])

    def _update_readout(self) -> None:
        active = [c for c in CHANNELS if self._raw[c] is not None]
        if not active or not len(self._t):
            return
        bus = self.bus_values()
        transitions = int(np.count_nonzero(np.diff(bus))) if len(bus) > 1 else 0
        parts = [f"Active: {', '.join(active)}", f"BUS[7:0]: 0x{int(bus[-1]):02X} ({transitions} changes)"]
        trig = self.trigger_time()
        if self.trigger_channel.currentText() != "Free":
            parts.append(f"TRIG@{format_si(trig, 's')}" if trig is not None else "NO TRIG")
        if self.cursor1.isVisible():
            t1 = self.cursor1.value()
            parts.append(f"C1={format_si(t1, 's')} (0x{self._bus_at(t1):02X})")
        if self.cursor2.isVisible():
            t2 = self.cursor2.value()
            parts.append(f"C2={format_si(t2, 's')} (0x{self._bus_at(t2):02X})")
        if self.cursor1.isVisible() and self.cursor2.isVisible():
            dt = self.cursor1.value() - self.cursor2.value()
            freq = f"  f={format_si(1.0 / abs(dt), 'Hz')}" if abs(dt) > 1e-15 else ""
            parts.append(f"\u0394t={format_si(dt, 's')}{freq}")
        decoded = self.decoded_protocol_summary()
        if decoded:
            parts.append(decoded)
        self.readout.setText("   |   ".join(parts))

    def decoded_protocol_frames(self) -> list[dict]:
        mode = self.protocol_box.currentText()
        thr = self.threshold.value()
        if not len(self._t):
            return []
        if mode.startswith("I2C"):
            if self._raw["D0"] is None or self._raw["D1"] is None:
                return []
            return decode_i2c(self._t, self._raw["D0"], self._raw["D1"], threshold=thr)
        if mode.startswith("SPI"):
            if self._raw["D0"] is None or self._raw["D1"] is None:
                return []
            return decode_spi(self._t, self._raw["D0"], self._raw["D1"],
                              self._raw["D2"], self._raw["D3"], threshold=thr)
        if mode.startswith("UART"):
            if self._raw["D0"] is None:
                return []
            return decode_uart(self._t, self._raw["D0"], baud=9600.0, threshold=thr)
        return []

    def decoded_protocol_summary(self) -> str:
        mode = self.protocol_box.currentText()
        if mode == "Hex Bus":
            return ""
        frames = self.decoded_protocol_frames()
        if mode.startswith("I2C"):
            if not frames:
                return "I2C: no frames"
            toks = []
            for f in frames[:12]:
                ev = f["event"]
                if ev == "ADDR":
                    toks.append(f"0x{f['addr']:02X}:{f['rw']}:{'ACK' if f['ack'] else 'NACK'}")
                elif ev == "DATA":
                    toks.append(f"0x{f['data']:02X}:{'ACK' if f['ack'] else 'NACK'}")
                else:
                    toks.append(ev)
            return "I2C: " + " ".join(toks)
        if mode.startswith("SPI"):
            if not frames:
                return "SPI: no frames"
            toks = [f"0x{f['mosi']:02X}" + (f"/0x{f['miso']:02X}" if f["miso"] is not None else "")
                    for f in frames[:10]]
            return "SPI: " + " ".join(toks)
        if mode.startswith("UART"):
            if not frames:
                return "UART: no frames"
            text = "".join(f["char"] for f in frames[:32])
            return f"UART ({len(frames)}B): {text!r}"
        return ""

    def cursor_delta(self) -> tuple[float, int, int] | None:
        if not (self.cursor1.isVisible() and self.cursor2.isVisible() and len(self._t)):
            return None
        t1, t2 = self.cursor1.value(), self.cursor2.value()
        return (t1 - t2, self._bus_at(t1), self._bus_at(t2))

    def export_csv(self, path: str | Path) -> None:
        levels = self.logic_levels()
        bus = self.bus_values()
        active = [c for c in CHANNELS if c in levels]
        with Path(path).open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["time_s", *active, "bus_hex"])
            for i, t_val in enumerate(self._t):
                writer.writerow([f"{t_val:.12g}", *[int(levels[c][i]) for c in active], f"0x{int(bus[i]):02X}"])

    def _export_dialog(self) -> None:
        if not len(self._t):
            return
        filename, _ = QFileDialog.getSaveFileName(self, "Export Logic Analyser CSV", "logic_capture.csv",
                                                  "CSV files (*.csv)")
        if filename:
            self.export_csv(filename)


__all__ = ["LogicAnalyserDock", "CHANNELS"]
