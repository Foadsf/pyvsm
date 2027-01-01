"""Virtual logic analyser with eight channels: triggers on edges, patterns, pulse lengths and decoded bytes, a held
picture during a live run, bus and serial decoding, cursors, CSV and VCD files."""

from __future__ import annotations

import csv
import math
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDockWidget, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton,
                               QVBoxLayout, QWidget)

from .flow import FlowLayout
from .logic_trigger import RATES, Pattern, estimate_baud
from ..model import LOGIC_ANALYSER_CHANNELS, format_si, parse_spice_value
from .protocol_decoders import decode_i2c, decode_spi, decode_uart

CHANNELS = LOGIC_ANALYSER_CHANNELS
LANE_COLORS = {
    "D0": "#f5e400", "D1": "#3aa0ff", "D2": "#ff4d6d", "D3": "#3ddc84",
    "D4": "#c792ea", "D5": "#ff9e64", "D6": "#73daca", "D7": "#f7768e",
}
LANE_STEP = 1.6
HIGH_HEIGHT = 0.85
# Name in the list -> its lines with the usual channels; the last ones may be left out.
PROTOCOLS = {"Hex Bus": (), "I2C": (("SCL", "D0"), ("SDA", "D1")),
             "SPI": (("SCK", "D0"), ("MOSI", "D1"), ("MISO", "D2"), ("CS", "D3")), "UART": (("RX", "D0"),)}
OPTIONAL = {"MISO", "CS"}
PRE = 0.2               # part of the window before the trigger
MAX_LABELS = 120        # decoded bytes written into the picture; more would be unreadable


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

        bar = FlowLayout()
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
        self.trigger_channel.addItems(["Free", *CHANNELS, "Pattern", "Byte"])
        self.trigger_channel.currentIndexChanged.connect(self._trigger_changed)
        bar.addWidget(self.trigger_channel)

        self.trigger_edge = QComboBox()
        self.trigger_edge.setObjectName("laTriggerEdge")
        self.trigger_edge.addItems(["Rising", "Falling"])
        self.trigger_edge.currentIndexChanged.connect(self._trigger_changed)
        bar.addWidget(self.trigger_edge)

        self.pattern = self._field("laPattern", "XXXXXXX1", 92, "D7 first: 0, 1, X any, / rises, \\ falls, * changes; or a value such as =0x3F")
        bar.addWidget(self.pattern)
        self.longer = self._field("laLonger", "", 62, "Only if the levels hold at least this long, for example 2u", "longer")
        bar.addWidget(self.longer)
        self.shorter = self._field("laShorter", "", 62, "Only if the levels end before this time, for example 500n: finds glitches", "shorter")
        bar.addWidget(self.shorter)
        self.byte = self._field("laByte", "0x41", 62, "A decoded byte: 0x41, 65 or 'A'. For I2C also an address: @0x48")
        bar.addWidget(self.byte)

        self.step_back, self.step_on = QPushButton("<"), QPushButton(">")
        for button, way, text in ((self.step_back, -1, "Previous"), (self.step_on, 1, "Next")):
            button.setObjectName("selectorButton")
            button.setToolTip(f"{text} place where the trigger condition is met")
            button.setAccessibleName(f"{text} trigger")
            button.clicked.connect(lambda _=False, way=way: self.step_trigger(way))
            bar.addWidget(button)

        bar.addWidget(QLabel("Live:"))
        self.sweep = QComboBox()
        self.sweep.setObjectName("laSweep")
        self.sweep.addItems(["Auto", "Normal", "Single"])
        self.sweep.setToolTip("Auto: always the latest signals. Normal: keep the picture until the next trigger. Single: stop at the first one.")
        self.sweep.currentIndexChanged.connect(self.arm)
        bar.addWidget(self.sweep)
        self.arm_btn = QPushButton("Arm")
        self.arm_btn.setObjectName("laArm")
        self.arm_btn.setToolTip("Wait for the next trigger")
        self.arm_btn.clicked.connect(self.arm)
        bar.addWidget(self.arm_btn)
        bar.addWidget(QLabel("Window:"))
        self.window_box = QComboBox()
        self.window_box.setObjectName("laWindow")
        self.window_box.addItems(["All", "10u", "50u", "200u", "1m", "5m", "20m", "100m", "500m"])
        self.window_box.setEditable(True)
        self.window_box.setMaximumWidth(80)
        self.window_box.setToolTip("Length of the picture in seconds; a fifth of it lies before the trigger")
        self.window_box.currentTextChanged.connect(self._redraw)
        bar.addWidget(self.window_box)

        bar.addWidget(QLabel("Decode:"))
        self.protocol_box = QComboBox()
        self.protocol_box.setObjectName("laProtocol")
        self.protocol_box.addItems(list(PROTOCOLS))
        self.protocol_box.currentIndexChanged.connect(self._protocol_changed)
        bar.addWidget(self.protocol_box)
        self.lines: dict[str, QComboBox] = {}
        self._line_boxes: dict[str, QWidget] = {}
        for name, usual in (line for lines in PROTOCOLS.values() for line in lines):
            self.lines[name] = choice = QComboBox()
            choice.setObjectName(f"laLine{name}")
            choice.addItems([*CHANNELS, *(["-"] if name in OPTIONAL else [])])
            choice.setCurrentText(usual)
            choice.currentIndexChanged.connect(self._redraw)
            self._line_boxes[name] = self._labelled(name, choice)
            bar.addWidget(self._line_boxes[name])
        self.baud = QComboBox()
        self.baud.setObjectName("laBaud")
        self.baud.setEditable(True)
        self.baud.addItems(["Auto", *map(str, RATES)])
        self.baud.setToolTip("Auto takes the usual rate that fits the shortest pulse")
        self.baud.currentTextChanged.connect(self._redraw)
        self._baud_box = self._labelled("Baud", self.baud)
        bar.addWidget(self._baud_box)
        self.spi_mode = QComboBox()
        self.spi_mode.setObjectName("laSpiMode")
        self.spi_mode.addItems(["0", "1", "2", "3"])
        self.spi_mode.currentIndexChanged.connect(self._redraw)
        self._mode_box = self._labelled("Mode", self.spi_mode)
        bar.addWidget(self._mode_box)

        self.clear_cursors_btn = QPushButton("Clear Cursors")
        self.clear_cursors_btn.setObjectName("laClearCursors")
        self.clear_cursors_btn.clicked.connect(self.clear_cursors)
        bar.addWidget(self.clear_cursors_btn)

        self.export_btn = QPushButton("Export...")
        self.export_btn.setObjectName("laExportCsv")
        self.export_btn.clicked.connect(self._export_dialog)
        bar.addWidget(self.export_btn)
        bar.addStretch(1)

        self.readout = QLabel("")
        self.readout.setObjectName("laReadout")
        self.readout.setStyleSheet("font-family:Consolas; padding:4px;")
        self.readout.setWordWrap(True)

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(bar)
        lay.addWidget(self.plot, 1)
        lay.addWidget(self.readout)
        self.setWidget(box)
        self.setMinimumHeight(210)
        self._labels: list[pg.TextItem] = []
        self.plot.getPlotItem().vb.sigXRangeChanged.connect(lambda *_: self._place_labels())
        self._trigger_at: float | None = None       # the event that is shown, where several were found
        self._decoded: list[dict] | None = None
        self._problem = ""
        self.seen = -math.inf                       # end of the last data that were searched for a trigger
        self._armed_at = -math.inf
        self.holding = False                        # a live run goes on behind a picture that stays
        self.clear()
        self._protocol_changed()
        self._trigger_changed()

    def _field(self, name: str, text: str, width: int, tip: str, placeholder: str = "") -> QLineEdit:
        made = QLineEdit(text)
        made.setObjectName(name)
        made.setFixedWidth(width)
        made.setToolTip(tip)
        made.setPlaceholderText(placeholder)
        made.editingFinished.connect(self._trigger_changed)
        return made

    @staticmethod
    def _labelled(text: str, widget: QWidget) -> QWidget:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(f"{text}:"))
        row.addWidget(widget)
        return box

    def _protocol_changed(self) -> None:
        mode = self.protocol_box.currentText()
        shown = {name for name, _ in PROTOCOLS[mode]}
        for name, box in self._line_boxes.items():
            box.setVisible(name in shown)
        self._baud_box.setVisible(mode == "UART")
        self._mode_box.setVisible(mode == "SPI")
        self._redraw()

    def _trigger_changed(self) -> None:
        kind = self.trigger_channel.currentText()
        self.trigger_edge.setVisible(kind in CHANNELS)
        for field in (self.pattern, self.longer, self.shorter):
            field.setVisible(kind == "Pattern")
        self.byte.setVisible(kind == "Byte")
        for button in (self.step_back, self.step_on):
            button.setVisible(kind != "Free")
        self._trigger_at = None
        if self.holding:
            self.arm()
        else:
            self._redraw()

    def arm(self) -> None:
        """Let a picture go that Normal or Single holds, and wait for the next trigger."""
        self.holding, self._armed_at, self._trigger_at = False, self.seen, None
        self._redraw()

    def set_capture(self, ref: str, t, channels: dict[str, list[float] | None],
                    nets: dict[str, str | None] | None = None,
                    threshold_v: float | None = None, live: bool = False) -> None:
        """Show a capture. In a live run the newest data come again and again; Normal and Single then keep a picture."""
        if self.holding and self.sweep.currentText() == "Single":
            self.seen = float(t[-1]) if len(t) else self.seen       # Arm waits for a trigger after this
            return
        kept = (self._t, self._raw, self._nets, self._trigger_at, self._decoded) if self.holding else None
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
        self._decoded, self._trigger_at = None, None
        if live and self.sweep.currentText() != "Auto" and self.trigger_channel.currentText() != "Free" and len(self._t):
            self._look_for_trigger(kept)
        else:
            self.holding = False
            self._note_levels()
            if len(self._t):
                self.seen = float(self._t[-1])
        self._redraw()

    def _look_for_trigger(self, kept) -> None:
        """Hold the new data if they have a trigger with a whole window after it, else what was held before."""
        end, after = float(self._t[-1]), (1 - PRE) * (self.window() or 0.0)
        found = self.trigger_events()
        self._note_levels()
        ready = found[(found > self._armed_at) & (found + after <= end)]
        if len(ready):
            at = float(ready[0] if self.sweep.currentText() == "Single" else ready[-1])
            self._trigger_at, self.holding, self._armed_at = at, True, at
        elif kept:
            self._t, self._raw, self._nets, self._trigger_at, self._decoded = kept
        # An event whose window is not complete yet has to be found again.
        waiting = found[(found > self._armed_at) & (found + after > end)]
        self.seen = float(waiting[0]) if len(waiting) else end

    def needed_from(self, end: float) -> float:
        """Time from which the next live data have to reach, so that no trigger is missed between two looks."""
        try:
            longer = self._condition()[1] if self.trigger_channel.currentText() == "Pattern" else 0.0
        except ValueError:
            longer = 0.0
        return min(self.seen, end) - 1.1 * (self.window() or 0.0) - 1.1 * longer

    def clear(self) -> None:
        self.seen = self._armed_at = -math.inf
        self.holding, self._decoded, self._trigger_at, self._held = False, None, None, None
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

    def window(self) -> float | None:
        """Length of the picture in seconds, None for all data."""
        try:
            value = parse_spice_value(self.window_box.currentText())
        except ValueError:
            return None
        return value if value > 0 and math.isfinite(value) else None

    def _condition(self) -> tuple[Pattern, float, float]:
        """The levels or edges to look for, and how long the levels hold."""
        kind = self.trigger_channel.currentText()
        if kind in CHANNELS:
            edge = "/" if self.trigger_edge.currentText() == "Rising" else "\\"
            return Pattern.parse(edge + "X" * CHANNELS.index(kind)), 0.0, math.inf
        longer, shorter = (parse_spice_value(field.text()) if field.text().strip() else usual
                           for field, usual in ((self.longer, 0.0), (self.shorter, math.inf)))
        if longer < 0 or shorter <= longer:
            raise ValueError("no length is longer and shorter than these limits")
        return Pattern.parse(self.pattern.text()), longer, shorter

    def _wanted_byte(self) -> tuple[str, int]:
        text = self.byte.text().strip()
        address = text.startswith("@")
        text = text.removeprefix("@").strip()
        try:
            value = ord(text[1]) if len(text) == 3 and text[0] == text[2] == "'" else int(text, 0)
        except ValueError:
            raise ValueError(f"{text or 'nothing'} is not a byte; write 0x41, 65 or 'A'") from None
        if address and self.protocol_box.currentText() != "I2C":
            raise ValueError("only I2C has addresses")
        return "addr" if address else "data", value

    def trigger_events(self) -> np.ndarray:
        """All times at which the trigger condition is met in the data."""
        kind, self._problem = self.trigger_channel.currentText(), ""
        if kind == "Free" or len(self._t) < 2:
            return np.empty(0)
        try:
            if kind == "Byte":
                if self.protocol_box.currentText() == "Hex Bus":
                    raise ValueError("choose a protocol under Decode")
                name, value = self._wanted_byte()
                keys = (name,) if self.protocol_box.currentText() == "I2C" else ("byte", "mosi", "miso")
                return np.array([f["time_s"] for f in self.decoded_protocol_frames() if value in [f.get(key) for key in keys]])
            pattern, longer, shorter = self._condition()
            unused = [c for bit, c in enumerate(CHANNELS) if (pattern.mask | pattern.edges) >> bit & 1 and self._raw[c] is None]
            if unused:
                raise ValueError(f"{', '.join(unused)} not connected")
            known = self._held[1] if self._held and self._held[0] == self._held_for(pattern) else None
            return pattern.find(self._t, self.bus_values(), longer, shorter, known)
        except ValueError as exc:
            self._problem = str(exc)
            return np.empty(0)

    _held = None            # (for what, since when the levels hold and until when that is known), from one look to the next

    def _held_for(self, pattern: Pattern) -> tuple:
        return pattern, self.threshold.value(), tuple(self._nets.items())

    def _note_levels(self) -> None:
        """A level can be longer than the data of a look; remember when the present one began."""
        try:
            pattern, longer, shorter = self._condition() if self.trigger_channel.currentText() == "Pattern" else (None, 0.0, math.inf)
        except ValueError:
            pattern = None
        if pattern is None or longer <= 0 and shorter == math.inf:
            self._held = None
            return
        key = self._held_for(pattern)
        since = pattern.holding(self._t, self.bus_values(), self._held[1] if self._held and self._held[0] == key else None)
        self._held = (key, since) if since else None

    def trigger_time(self) -> float | None:
        if self._trigger_at is None:
            found = self.trigger_events()
            self._trigger_at = float(found[0]) if len(found) else None
        return self._trigger_at

    def step_trigger(self, way: int) -> None:
        """Go to the next or the previous place where the condition is met."""
        found, now = self.trigger_events(), self.trigger_time()
        if now is None:
            return
        others = found[found > now + 1e-15] if way > 0 else found[found < now - 1e-15]
        if len(others):
            self._trigger_at = float(others[0] if way > 0 else others[-1])
            self._redraw(fresh=False)

    def _redraw(self, *_args, fresh: bool = True) -> None:
        if fresh:
            self._decoded = None                    # threshold, lines or data may have changed
            if not self.holding:
                self._trigger_at = None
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
            self.plot.setYRange(-0.4, len(active) * LANE_STEP + (0.9 if self.protocol_box.currentText() != "Hex Bus" else 0.1), padding=0)
        trig, window = self.trigger_time(), self.window()
        self.trigger_line.setVisible(trig is not None)
        if trig is not None:
            self.trigger_line.setPos(trig)
        if window and len(self._t):
            begin = trig - PRE * window if trig is not None else float(self._t[-1]) - window
            self.plot.setXRange(begin, begin + window, padding=0)
        elif trig is not None:
            span = max((self._t[-1] - self._t[0]) * 0.5, 1e-9)
            self.plot.setXRange(max(self._t[0], trig - span * 0.2), min(self._t[-1], trig + span * 0.8), padding=0)
        elif len(self._t) >= 2:
            self.plot.setXRange(float(self._t[0]), float(self._t[-1]), padding=0.02)
        self._place_labels()
        self._update_readout()

    def _place_labels(self) -> None:
        """Write the decoded bytes above the lanes, as many as can be read."""
        frames = self.decoded_protocol_frames() if len(self._t) else []
        low, high = self.plot.getPlotItem().vb.viewRange()[0]
        frames = [f for f in frames if low <= f["time_s"] <= high]
        frames = frames if len(frames) <= MAX_LABELS else []
        top = sum(v is not None for v in self._raw.values()) * LANE_STEP
        while len(self._labels) < len(frames):
            label = pg.TextItem(anchor=(0, 0.5), color="#e6edf3")
            self.plot.addItem(label, ignoreBounds=True)
            self._labels.append(label)
        for k, label in enumerate(self._labels):
            label.setVisible(k < len(frames))
            if k < len(frames):
                label.setText(self._frame_text(frames[k]))
                label.setPos(frames[k]["time_s"], top + 0.3 + 0.3 * (k % 2))

    @staticmethod
    def _frame_text(f: dict) -> str:
        if "event" in f:
            mark = "" if f.get("ack", True) else " NACK"
            return (f"@{f['addr']:02X}{f['rw']}{mark}" if f["event"] == "ADDR" else f"{f['data']:02X}{mark}" if f["event"] == "DATA"
                    else {"START": "S", "STOP": "P"}.get(f["event"], f["event"]))
        if "mosi" in f:
            return f"{f['mosi']:02X}" + (f"/{f['miso']:02X}" if f["miso"] is not None else "")
        return (f"'{f['char']}'" if 32 <= f["byte"] <= 126 else f"{f['byte']:02X}") + ("" if f["framing_ok"] else "!")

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
            found = len(self.trigger_events())
            parts.append(self._problem or (f"TRIG@{format_si(trig, 's')} ({found} found)" if trig is not None else "NO TRIG"))
        if self.holding:
            parts.append("HELD, press Arm for the next one" if self.sweep.currentText() == "Single" else "HELD until the next trigger")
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

    def baud_rate(self) -> float:
        """The rate that is set, or the one that fits the data; 0 if none does."""
        try:
            return max(0.0, parse_spice_value(self.baud.currentText()))
        except ValueError:
            line = self._raw.get(self.lines["RX"].currentText())
            return 0.0 if line is None else estimate_baud(self._t, line >= self.threshold.value())

    def decoded_protocol_frames(self) -> list[dict]:
        if self._decoded is None:
            self._decoded = self._decode()
        return self._decoded

    def _decode(self) -> list[dict]:
        mode, thr = self.protocol_box.currentText(), self.threshold.value()
        lines = [self._raw.get(self.lines[name].currentText()) for name, _ in PROTOCOLS[mode]]
        needed = [line for line, (name, _) in zip(lines, PROTOCOLS[mode]) if name not in OPTIONAL]
        if not len(self._t) or not needed or any(line is None for line in needed):
            return []
        if mode == "I2C":
            return decode_i2c(self._t, *lines, threshold=thr)
        if mode == "SPI":
            number = self.spi_mode.currentIndex()
            return decode_spi(self._t, *lines, threshold=thr, cpol=number >> 1, cpha=number & 1)
        return decode_uart(self._t, *lines, baud=self.baud_rate(), threshold=thr)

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
                return f"UART: no frames at {self.baud_rate():g} baud" if self.baud_rate() else "UART: no usual baud rate fits"
            text = "".join(f["char"] for f in frames[:32])
            return f"UART {self.baud_rate():g} baud ({len(frames)}B): {text!r}"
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

    def export_vcd(self, path: str | Path) -> None:
        """Value change dump, which GTKWave, sigrok and HDL simulators read; times in picoseconds from the first sample."""
        levels = self.logic_levels()
        marks = {c: chr(33 + k) for k, c in enumerate(levels)}
        with Path(path).open("w", newline="\n", encoding="utf-8") as fh:
            fh.write("$version PyVSM logic analyser $end\n$timescale 1 ps $end\n$scope module logic $end\n")
            for c, mark in marks.items():
                net = "".join(ch if ch.isalnum() else "_" for ch in str(self._nets.get(c) or ""))
                fh.write(f"$var wire 1 {mark} {c}{'_' + net if net else ''} $end\n")
            fh.write("$upscope $end\n$enddefinitions $end\n")
            if not len(self._t):
                return
            fh.write("#0\n$dumpvars\n" + "".join(f"{int(levels[c][0])}{mark}\n" for c, mark in marks.items()) + "$end\n")
            changes = sorted((int(i) + 1, c) for c, bits in levels.items() for i in np.flatnonzero(np.diff(bits.astype(np.int8))))
            last = 0
            for i, c in changes:
                at = round((float(self._t[i]) - float(self._t[0])) * 1e12)
                if at != last:
                    fh.write(f"#{at}\n")
                    last = at
                fh.write(f"{int(levels[c][i])}{marks[c]}\n")
            end = round((float(self._t[-1]) - float(self._t[0])) * 1e12)
            if end != last:
                fh.write(f"#{end}\n")

    def _export_dialog(self) -> None:
        if not len(self._t):
            return
        filename, _ = QFileDialog.getSaveFileName(self, "Export Logic Analyser Data", "logic_capture.csv",
                                                  "CSV files (*.csv);;Value change dump (*.vcd)")
        if filename:
            (self.export_vcd if filename.lower().endswith(".vcd") else self.export_csv)(filename)


__all__ = ["LogicAnalyserDock", "CHANNELS", "PROTOCOLS"]
