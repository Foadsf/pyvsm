#!/usr/bin/env python3
"""
pyvsm_studio_ux.py
Demonstrates 1:1 Proteus ISIS + VSM Studio UI/UX & Ergonomics in Python/PySide6:
  - Top-Left Overview Window (Click-to-Pan Minimap + Component Preview)
  - Left Mode Toolbar (Components, Terminals, LBL, Generators, Probes, Graphs, Instruments)
  - Modeless Green-Snap Pin Wiring & Drag-Probe-onto-Minimized-Graph (Left/Right Y-Axis)
  - Minimized On-Schematic Graph -> Click Header to Maximize (ESC to close) + Dual Locked Cursors
  - Auto-Hiding Debug Windows during Free-Running Simulation vs. Persistent Watch Window
  - Animated Capacitor Charge Plates (+/-), Blowable Fuse (F1), and Wire Current Arrows
"""

import sys
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, Signal
from PySide6.QtGui import (
    QPainter, QPen, QBrush, QColor, QFont, QPainterPath, QAction, QKeySequence, QPolygonF
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGraphicsView,
    QGraphicsScene, QDockWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QPushButton, QLabel, QComboBox, QListWidget, QToolBar, QStatusBar, QDialog,
    QFormLayout, QLineEdit, QDialogButtonBox, QMessageBox, QFrame
)

# =====================================================================
# 1. COMPONENT & PROBE DATA MODELS
# =====================================================================

@dataclass
class PinPort:
    comp_id: str
    pin_name: str
    scene_pos: QPointF
    net_name: str = ""

@dataclass
class SchematicComponent:
    ref: str
    kind: str                  # MCU, CAPACITOR, FUSE, RESISTOR, POT, SWITCH, GEN_PULSE
    pos: QPointF
    value: str
    model_type: str = "ANALOG" # ANALOG or DIGITAL (Proteus CPU optimization)
    program_file: str = "Debug/firmware.elf"
    clock_freq: str = "4MHz"
    state_val: float = 0.0     # Capacitor charge (-1..1), Pot (0..100), Switch (0/1), Fuse blown (0/1)

@dataclass
class SchematicProbe:
    name: str
    kind: str                  # VOLTAGE or CURRENT
    pos: QPointF
    orig_pos: QPointF
    net_name: str
    angle_deg: int = 0         # 0 = Horizontal L->R, 90/270 = Vertical

# =====================================================================
# 2. TOP-LEFT OVERVIEW WINDOW (MINIMAP + COMPONENT PREVIEW)
# =====================================================================

class OverviewMinimapWidget(QWidget):
    """
    Replicates the ISIS Overview Window at the top-left of the workspace:
    - Shows a bird's-eye minimap of the schematic sheet with a green viewport box.
    - Left-clicking anywhere in the minimap pans the main Editing Window.
    - Displays the active tool/component preview banner at the top.
    """
    pan_requested = Signal(QPointF)

    def __init__(self, scene: QGraphicsScene):
        super().__init__()
        self.scene = scene
        self.setFixedSize(210, 145)
        self.active_preview_label: str = "MODE: COMPONENT"
        self.viewport_norm_rect = QRectF(0.05, 0.05, 0.9, 0.9)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            rx = event.position().x() / max(1, self.width())
            ry = event.position().y() / max(1, self.height())
            sr = self.scene.sceneRect()
            target = QPointF(sr.left() + rx * sr.width(), sr.top() + ry * sr.height())
            self.pan_requested.emit(target)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#11111b"))

        # Render scaled-down scene snapshot
        target_rect = QRectF(6, 22, self.width() - 12, self.height() - 28)
        p.setPen(QPen(QColor("#45475a"), 1))
        p.drawRect(target_rect)
        self.scene.render(p, target_rect, self.scene.sceneRect())

        # Viewport indicator box
        vx = target_rect.left() + self.viewport_norm_rect.left() * target_rect.width()
        vy = target_rect.top() + self.viewport_norm_rect.top() * target_rect.height()
        vw = self.viewport_norm_rect.width() * target_rect.width()
        vh = self.viewport_norm_rect.height() * target_rect.height()
        p.setPen(QPen(QColor("#a6e3a1"), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(QRectF(vx, vy, vw, vh))

        # Top status banner
        p.fillRect(0, 0, self.width(), 19, QColor("#313244"))
        p.setFont(QFont("Monospace", 8, QFont.Bold))
        p.setPen(QColor("#f9e2af"))
        p.drawText(6, 13, self.active_preview_label)

# =====================================================================
# 3. MAXIMIZED PROSPICE GRAPH DIALOG WITH LOCKED DUAL CURSORS
# =====================================================================

class MaximizedGraphDialog(QDialog):
    """
    Replicates the maximized PROSPICE Graph window:
    - Pressing ESC closes the window and returns immediately to the schematic.
    - Left-Click locks/drags the Primary (Green) cursor with an 'X' riding the waveform.
    - Ctrl+Left-Click locks/drags the Reference (Red) cursor with an 'X' marker.
    - Up/Down arrow keys switch which trace the cursor is locked to.
    - Left/Right arrow keys step the cursor along time divisions.
    - Displays Left Y-Axis (Voltage/dB) and Right Y-Axis (Current/Phase) traces.
    """
    def __init__(self, parent, title: str, time_vec: List[float],
                 left_traces: Dict[str, List[float]], right_traces: Dict[str, List[float]]):
        super().__init__(parent)
        self.setWindowTitle(f"{title} - PROSPICE (Press ESC to return to Schematic)")
        self.resize(960, 560)
        self.time_vec = time_vec
        self.left_traces = left_traces
        self.right_traces = right_traces
        self.all_trace_names = list(left_traces.keys()) + list(right_traces.keys())

        self.primary_idx: int = len(time_vec) // 3 if time_vec else 0
        self.ref_idx: int = (2 * len(time_vec)) // 3 if time_vec else 0
        self.locked_trace_idx: int = 0
        self.setFocusPolicy(Qt.StrongFocus)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.accept()
            return
        n = len(self.time_vec)
        if n == 0:
            return
        is_ctrl = bool(event.modifiers() & Qt.ControlModifier)
        if event.key() == Qt.Key_Left:
            if is_ctrl:
                self.ref_idx = max(0, self.ref_idx - 1)
            else:
                self.primary_idx = max(0, self.primary_idx - 1)
        elif event.key() == Qt.Key_Right:
            if is_ctrl:
                self.ref_idx = min(n - 1, self.ref_idx + 1)
            else:
                self.primary_idx = min(n - 1, self.primary_idx + 1)
        elif event.key() == Qt.Key_Up and self.all_trace_names:
            self.locked_trace_idx = (self.locked_trace_idx - 1) % len(self.all_trace_names)
        elif event.key() == Qt.Key_Down and self.all_trace_names:
            self.locked_trace_idx = (self.locked_trace_idx + 1) % len(self.all_trace_names)
        self.update()

    def mousePressEvent(self, event):
        self._update_cursor(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self._update_cursor(event)

    def _update_cursor(self, event):
        n = len(self.time_vec)
        if n == 0:
            return
        left_m, right_m = 105, 95
        pw = max(1, self.width() - left_m - right_m)
        rel = max(0.0, min(1.0, (event.position().x() - left_m) / pw))
        idx = int(round(rel * (n - 1)))
        if event.modifiers() & Qt.ControlModifier:
            self.ref_idx = idx
        else:
            self.primary_idx = idx
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#07130c"))

        w, h = self.width(), self.height()
        left_m, right_m, top_m, bot_m = 105, 95, 28, h - 34
        pw = max(10, w - left_m - right_m)
        ph = max(10, bot_m - top_m)

        # Top green title bar
        p.fillRect(0, 0, w, 22, QColor("#16a34a"))
        p.setFont(QFont("Monospace", 9, QFont.Bold))
        p.setPen(Qt.black)
        p.drawText(10, 15, "ANALOGUE / MIXED ANALYSIS - PROSPICE   [Up/Down Arrows: Lock Trace | Left/Right: Step | Ctrl: Red Cursor]")

        # Grid
        p.setPen(QPen(QColor("#14532d"), 1))
        for gx in range(left_m, left_m + pw + 1, max(20, pw // 10)):
            p.drawLine(gx, top_m, gx, bot_m)
        for gy in range(top_m, bot_m + 1, max(20, ph // 6)):
            p.drawLine(left_m, gy, left_m + pw, gy)

        n = len(self.time_vec)
        if n < 2:
            return

        palette = [QColor("#4ade80"), QColor("#facc15"), QColor("#38bdf8"), QColor("#f472b6")]

        def map_pt(i: int, val: float, vmin: float, vmax: float) -> QPointF:
            x = left_m + (i / (n - 1)) * pw
            y = bot_m - ((val - vmin) / max(1e-9, vmax - vmin)) * ph
            return QPointF(x, y)

        # Draw Left Axis Traces (Voltage: -5V .. +5V)
        c_idx = 0
        trace_coords: Dict[str, List[QPointF]] = {}
        for tname, vals in self.left_traces.items():
            col = palette[c_idx % len(palette)]
            c_idx += 1
            p.setPen(QPen(col, 1.8))
            p.drawText(8, top_m + c_idx * 18, f"L: {tname}")
            pts = [map_pt(i, v, -5.0, 5.0) for i, v in enumerate(vals)]
            trace_coords[tname] = pts
            path = QPainterPath(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            p.drawPath(path)

        # Draw Right Axis Traces (Current: -5mA .. +5mA)
        for tname, vals in self.right_traces.items():
            col = palette[c_idx % len(palette)]
            c_idx += 1
            p.setPen(QPen(col, 1.8, Qt.DashDotLine))
            p.drawText(w - right_m + 6, top_m + c_idx * 18, f"R: {tname}")
            pts = [map_pt(i, v, -0.005, 0.005) for i, v in enumerate(vals)]
            trace_coords[tname] = pts
            path = QPainterPath(pts[0])
            for pt in pts[1:]:
                path.lineTo(pt)
            p.drawPath(path)

        # Locked Trace Name
        locked_name = self.all_trace_names[self.locked_trace_idx] if self.all_trace_names else ""
        locked_vals = self.left_traces.get(locked_name) or self.right_traces.get(locked_name) or [0.0] * n
        locked_pts = trace_coords.get(locked_name, [])

        # Reference Cursor (Red) + 'X' marker riding the locked waveform
        if 0 <= self.ref_idx < len(locked_pts):
            rpt = locked_pts[self.ref_idx]
            p.setPen(QPen(QColor("#f87171"), 1.4, Qt.DashLine))
            p.drawLine(int(rpt.x()), top_m, int(rpt.x()), bot_m)
            p.setPen(QPen(QColor("#f87171"), 2.2))
            p.drawText(int(rpt.x()) - 5, int(rpt.y()) + 5, "X")

        # Primary Cursor (Green) + 'X' marker riding the locked waveform
        if 0 <= self.primary_idx < len(locked_pts):
            gpt = locked_pts[self.primary_idx]
            p.setPen(QPen(QColor("#4ade80"), 1.4, Qt.DashLine))
            p.drawLine(int(gpt.x()), top_m, int(gpt.x()), bot_m)
            p.setPen(QPen(QColor("#4ade80"), 2.2))
            p.drawText(int(gpt.x()) - 5, int(gpt.y()) + 5, "X")

        # Status readout bar at bottom (Primary minus Reference delta)
        tp, vp = self.time_vec[self.primary_idx], locked_vals[self.primary_idx]
        tr, vr = self.time_vec[self.ref_idx], locked_vals[self.ref_idx]
        dt = tp - tr
        dv = vp - vr
        p.fillRect(0, h - 28, w, 28, QColor("#11111b"))
        p.setFont(QFont("Monospace", 9, QFont.Bold))
        p.setPen(QColor("#4ade80"))
        p.drawText(10, h - 10, f"Primary[{locked_name}]: T={tp*1e3:.2f}ms ({vp:.4f})")
        p.setPen(QColor("#f87171"))
        p.drawText(330, h - 10, f"Ref: T={tr*1e3:.2f}ms ({vr:.4f})")
        p.setPen(QColor("#f9e2af"))
        p.drawText(590, h - 10, f"ΔT (P-R) = {dt*1e3:+.2f} ms   |   ΔY (P-R) = {dv:+.4f}")

# =====================================================================
# 4. ISIS SCHEMATIC SCENE (MODELESS WIRING, PROBE DRAG, ANIMATIONS)
# =====================================================================

class ISISSchematicScene(QGraphicsScene):
    """
    Implements signature Proteus ISIS interactions:
    - Hover over pin -> Green snap ring; Left-Click to start/finish modeless wire.
    - Drag Voltage/Current Probe onto the On-Schematic Minimized Graph (Left vs. Right axis drop).
    - Click Minimized Graph title bar to launch MaximizedGraphDialog.
    - Animated Capacitor (+/- charge plates), Blowable Fuse (F1), and Current Arrows on wires.
    """
    status_hint = Signal(str)
    open_maximized_graph = Signal()
    edit_component_requested = Signal(SchematicComponent)

    def __init__(self):
        super().__init__(0, 0, 1050, 640)
        self.setBackgroundBrush(QBrush(QColor("#181825")))
        self.sim_time: float = 0.0
        self.ac_freq_hz: float = 0.5  # Slow 0.5Hz AC for visible charge/current animation

        # Components
        self.components: Dict[str, SchematicComponent] = {
            "AC1": SchematicComponent("AC1", "ALTERNATOR", QPointF(110, 220), "5V / 0.5Hz"),
            "SW1": SchematicComponent("SW1", "SWITCH", QPointF(230, 130), "SPST", state_val=1.0),
            "RV1": SchematicComponent("RV1", "POT", QPointF(370, 130), "50R", state_val=40.0),
            "C1":  SchematicComponent("C1", "CAPACITOR", QPointF(370, 250), "500uF", state_val=0.0),
            "F1":  SchematicComponent("F1", "FUSE", QPointF(520, 220), "1A", state_val=0.0),
            "U1":  SchematicComponent("U1", "MCU", QPointF(150, 440), "PIC16F1937", "DIGITAL"),
        }

        # Probes (can be dragged onto the Minimized Graph)
        self.probes: List[SchematicProbe] = [
            SchematicProbe("V_OUT", "VOLTAGE", QPointF(455, 130), QPointF(455, 130), "V_CAP"),
            SchematicProbe("I_BRANCH", "CURRENT", QPointF(305, 130), QPointF(305, 130), "I_LOAD", angle_deg=0),
        ]
        self.dragging_probe: Optional[SchematicProbe] = None

        # On-Schematic Minimized Graph rectangle
        self.graph_rect = QRectF(620, 70, 380, 230)
        self.graph_title_rect = QRectF(620, 70, 380, 24)
        self.graph_left_traces: List[str] = ["V_OUT"]
        self.graph_right_traces: List[str] = ["I_BRANCH"]

        # Recorded Graph Data
        self.graph_time: List[float] = []
        self.graph_data_left: Dict[str, List[float]] = {"V_OUT": []}
        self.graph_data_right: Dict[str, List[float]] = {"I_BRANCH": []}

        # Modeless Green-Snap Wiring state
        self.pins: List[PinPort] = [
            PinPort("U1", "RA0", QPointF(290, 465), "NET_RA0"),
            PinPort("U1", "RD2", QPointF(290, 495), "NET_RD2"),
            PinPort("C1", "BOTTOM", QPointF(370, 310), "GND"),
        ]
        self.hovered_pin: Optional[PinPort] = None
        self.wire_start_pin: Optional[PinPort] = None
        self.mouse_scene_pos: QPointF = QPointF(0, 0)
        self.user_wires: List[Tuple[QPointF, QPointF]] = []

        self.simulate_graph_data()

    def simulate_graph_data(self):
        """Pre-populates transient curves for the on-schematic graph (Spacebar trigger)."""
        self.graph_time = [i * 0.002 for i in range(200)]
        self.graph_data_left["V_OUT"] = [
            4.5 * math.sin(2 * math.pi * 2.5 * t) * math.exp(-t * 1.2) for t in self.graph_time
        ]
        self.graph_data_right["I_BRANCH"] = [
            0.0035 * math.cos(2 * math.pi * 2.5 * t) for t in self.graph_time
        ]
        self.update()

    def step_physics(self, dt: float):
        self.sim_time += dt
        sw_closed = self.components["SW1"].state_val > 0.5
        fuse_blown = self.components["F1"].state_val > 0.5
        pot_pct = self.components["RV1"].state_val

        # If switch closed and pot resistance is lowered below 15%, blow the 1A fuse F1!
        if sw_closed and not fuse_blown and pot_pct <= 15.0:
            self.components["F1"].state_val = 1.0
            self.status_hint.emit("WARNING: Fuse F1 (1A) blew due to overcurrent! Stop & Restart to reset.")

        if sw_closed and not fuse_blown:
            self.components["C1"].state_val = math.sin(2 * math.pi * self.ac_freq_hz * self.sim_time)
        else:
            self.components["C1"].state_val *= 0.95
        self.update()

    def reset_fuse_and_state(self):
        self.sim_time = 0.0
        self.components["F1"].state_val = 0.0
        self.components["C1"].state_val = 0.0
        self.update()

    def mouseMoveEvent(self, event):
        pos = event.scenePos()
        self.mouse_scene_pos = pos

        if self.dragging_probe:
            self.dragging_probe.pos = pos
            self.update()
            return

        # Check green-snap proximity to pins for modeless wiring
        self.hovered_pin = None
        for pin in self.pins:
            if (pin.scene_pos - pos).manhattanLength() < 16:
                self.hovered_pin = pin
                self.status_hint.emit(f"GREEN SNAP: Pin {pin.comp_id}.{pin.pin_name} — Left-Click to Wire")
                break
        self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        pos = event.scenePos()

        # 1. Right-Click opens Component Property Dialog (or Ctrl+E behavior)
        if event.button() == Qt.RightButton:
            for comp in self.components.values():
                if QRectF(comp.pos.x() - 45, comp.pos.y() - 35, 90, 70).contains(pos):
                    self.edit_component_requested.emit(comp)
                    return

        if event.button() == Qt.LeftButton:
            # 2. Check if clicking Minimized Graph Title Bar -> Maximize Graph
            if self.graph_title_rect.contains(pos):
                self.open_maximized_graph.emit()
                return

            # 3. Check if clicking Green-Snap Pin for Modeless Wiring
            if self.hovered_pin:
                if self.wire_start_pin is None:
                    self.wire_start_pin = self.hovered_pin
                    self.status_hint.emit(f"Wiring from {self.wire_start_pin.pin_name}... Click destination pin.")
                else:
                    if self.hovered_pin != self.wire_start_pin:
                        self.user_wires.append((self.wire_start_pin.scene_pos, self.hovered_pin.scene_pos))
                        self.status_hint.emit("Wire connected.")
                    self.wire_start_pin = None
                self.update()
                return

            # 4. Check if clicking a Probe to drag onto the Graph
            for pr in self.probes:
                if (pr.pos - pos).manhattanLength() < 22:
                    self.dragging_probe = pr
                    self.status_hint.emit(
                        f"Dragging Probe {pr.name}: Drop on LEFT or RIGHT half of Graph to assign Y-Axis!"
                    )
                    return

            # 5. Interactive On-Canvas Actuators (SW1 toggle & RV1 +/- buttons)
            sw_rect = QRectF(200, 100, 60, 45)
            if sw_rect.contains(pos):
                c = self.components["SW1"]
                c.state_val = 0.0 if c.state_val > 0.5 else 1.0
                self.update()
                return

            rv_dn = QRectF(340, 88, 22, 22)
            rv_up = QRectF(375, 88, 22, 22)
            if rv_dn.contains(pos):
                self.components["RV1"].state_val = max(5.0, self.components["RV1"].state_val - 10.0)
                self.update()
                return
            if rv_up.contains(pos):
                self.components["RV1"].state_val = min(100.0, self.components["RV1"].state_val + 10.0)
                self.update()
                return

        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.dragging_probe:
            pos = event.scenePos()
            if self.graph_rect.contains(pos):
                mid_x = self.graph_rect.center().x()
                p_name = self.dragging_probe.name
                if pos.x() < mid_x:
                    if p_name not in self.graph_left_traces:
                        self.graph_left_traces.append(p_name)
                        self.graph_data_left[p_name] = self.graph_data_left["V_OUT"]
                    self.status_hint.emit(f"Added {p_name} to Graph LEFT Y-Axis (Restored probe to wire).")
                else:
                    if p_name not in self.graph_right_traces:
                        self.graph_right_traces.append(p_name)
                        self.graph_data_right[p_name] = self.graph_data_right["I_BRANCH"]
                    self.status_hint.emit(f"Added {p_name} to Graph RIGHT Y-Axis (Restored probe to wire).")
            # Proteus behavior: restore probe to its wire after dropping on graph!
            self.dragging_probe.pos = QPointF(self.dragging_probe.orig_pos)
            self.dragging_probe = None
            self.update()
        super().mouseReleaseEvent(event)

    def drawBackground(self, p: QPainter, rect: QRectF):
        super().drawBackground(p, rect)
        p.setRenderHint(QPainter.Antialiasing, True)

        # Grid dots
        p.setPen(QPen(QColor("#313244"), 1))
        for x in range(25, 1025, 25):
            for y in range(25, 615, 25):
                p.drawPoint(x, y)

        # Sheet Border
        p.setPen(QPen(QColor("#585b70"), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(15, 15, 1020, 610)

        # -----------------------------------------------------------------
        # 1. Animated AC Circuit with Capacitor Charge Plates & Blowable Fuse
        # -----------------------------------------------------------------
        c_val = self.components["C1"].state_val
        fuse_blown = self.components["F1"].state_val > 0.5
        sw_closed = self.components["SW1"].state_val > 0.5

        top_wire_col = QColor("#f38ba8") if c_val > 0.15 else (QColor("#89b4fa") if c_val < -0.15 else QColor("#a6adc8"))
        p.setPen(QPen(top_wire_col, 2.5))
        p.drawLine(110, 130, 210, 130)
        p.drawLine(255, 130, 520, 130)
        p.setPen(QPen(QColor("#89b4fa"), 2.5))
        p.drawLine(110, 310, 520, 310)
        p.drawLine(110, 130, 110, 190)
        p.drawLine(110, 250, 110, 310)

        # Current direction arrows along top & bottom wires when active
        if sw_closed and not fuse_blown and abs(c_val) > 0.1:
            arrow_dir = 1 if c_val > 0 else -1
            p.setPen(QPen(QColor("#f9e2af"), 2))
            for ax in (160, 320, 440):
                p.drawLine(ax, 130, ax - 7 * arrow_dir, 124)
                p.drawLine(ax, 130, ax - 7 * arrow_dir, 136)

        # AC1 Alternator
        p.setPen(QPen(QColor("#a6e3a1"), 2))
        p.setBrush(QBrush(QColor("#14532d")))
        p.drawEllipse(QPointF(110, 220), 28, 28)
        p.setFont(QFont("Sans Serif", 9, QFont.Bold))
        p.setPen(Qt.white)
        p.drawText(QRectF(82, 192, 56, 56), Qt.AlignCenter, "~ AC1")

        # SW1 Interactive Switch
        p.setPen(QPen(QColor("#f9e2af"), 2.5))
        p.drawLine(210, 130, 252, 130 if sw_closed else 112)
        p.setBrush(QBrush(QColor("#d20f39")))
        p.drawEllipse(QRectF(220, 92, 18, 18))
        p.setFont(QFont("Sans Serif", 8))
        p.setPen(QColor("#cdd6f4"))
        p.drawText(205, 86, "SW1 (Click)")

        # RV1 Variable Resistor with +/- Actuators (Lower <= 15% to blow fuse F1)
        p.setBrush(QBrush(QColor("#16a34a")))
        p.setPen(QPen(Qt.white, 1.5))
        p.drawRect(340, 122, 60, 16)
        p.drawText(335, 156, f"RV1: {int(self.components['RV1'].state_val)}% (<=15% blows F1)")
        for r_act, sym in [(QRectF(340, 88, 22, 22), "-"), (QRectF(375, 88, 22, 22), "+")]:
            p.setBrush(QBrush(QColor("#d20f39")))
            p.drawEllipse(r_act)
            p.drawText(r_act, Qt.AlignCenter, sym)

        # C1 Animated Capacitor with dynamic +/- charge plates
        p.setPen(QPen(top_wire_col, 2))
        p.drawLine(370, 138, 370, 205)
        p.setPen(QPen(QColor("#89b4fa"), 2))
        p.drawLine(370, 235, 370, 310)
        p.setBrush(QBrush(QColor("#16a34a")))
        p.setPen(QPen(Qt.white, 1.5))
        p.drawRect(342, 205, 56, 10)
        p.drawRect(342, 225, 56, 10)
        p.drawText(406, 225, "C1 (500uF)")

        num_charges = int(abs(c_val) * 4)
        if num_charges > 0:
            top_sym = "+" if c_val > 0 else "-"
            bot_sym = "-" if c_val > 0 else "+"
            p.setFont(QFont("Monospace", 10, QFont.Bold))
            p.setPen(QColor("#f9e2af"))
            p.drawText(345, 201, top_sym * num_charges)
            p.drawText(345, 248, bot_sym * num_charges)

        # F1 Blowable 1A Fuse
        p.setPen(QPen(top_wire_col, 2))
        p.drawLine(520, 130, 520, 185)
        p.setPen(QPen(QColor("#89b4fa"), 2))
        p.drawLine(520, 255, 520, 310)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#cdd6f4"), 2))
        p.drawRect(506, 185, 28, 70)
        if not fuse_blown:
            p.setPen(QPen(QColor("#a6e3a1"), 2))
            p.drawLine(520, 185, 520, 255)
            p.drawText(542, 225, "F1 (1A: OK)")
        else:
            p.setPen(QPen(QColor("#f38ba8"), 2.5))
            p.drawLine(520, 185, 514, 210)
            p.drawLine(526, 230, 520, 255)
            p.drawText(542, 225, "F1 (BLOWN!)")

        # -----------------------------------------------------------------
        # 2. U1 Microcontroller & Modeless Green-Snap Pins
        # -----------------------------------------------------------------
        u1 = self.components["U1"]
        p.setBrush(QBrush(QColor("#313244")))
        p.setPen(QPen(QColor("#f38ba8"), 2))
        p.drawRoundedRect(QRectF(110, 410, 180, 130), 6, 6)
        p.setFont(QFont("Monospace", 9, QFont.Bold))
        p.setPen(QColor("#f9e2af"))
        p.drawText(122, 432, f"U1: {u1.value} [{u1.model_type}]")
        p.setFont(QFont("Monospace", 8))
        p.setPen(QColor("#cdd6f4"))
        p.drawText(122, 452, f"FW: {u1.program_file}")
        p.drawText(122, 470, f"CLK: {u1.clock_freq} (Right-Click Edit)")

        for pin in self.pins:
            p.setPen(QPen(QColor("#cdd6f4"), 2))
            p.drawEllipse(pin.scene_pos, 4, 4)
            p.drawText(int(pin.scene_pos.x()) + 8, int(pin.scene_pos.y()) + 4, pin.pin_name)

        # User-drawn wires & active rubber-band wire
        p.setPen(QPen(QColor("#a6e3a1"), 2.5))
        for p1, p2 in self.user_wires:
            p.drawLine(p1, p2)
        if self.wire_start_pin:
            p.setPen(QPen(QColor("#4ade80"), 2, Qt.DashLine))
            p.drawLine(self.wire_start_pin.scene_pos, self.mouse_scene_pos)

        # Green Snap Ring when hovering over any pin
        if self.hovered_pin:
            p.setPen(QPen(QColor("#22c55e"), 3))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(self.hovered_pin.scene_pos, 10, 10)

        # -----------------------------------------------------------------
        # 3. Draggable Voltage & Directional Current Probes
        # -----------------------------------------------------------------
        for pr in self.probes:
            col = QColor("#38bdf8") if pr.kind == "VOLTAGE" else QColor("#f472b6")
            p.setPen(QPen(col, 2))
            p.setBrush(QBrush(QColor("#1e1e2e")))
            p.drawEllipse(pr.pos, 11, 11)
            arrow_txt = "V" if pr.kind == "VOLTAGE" else "I→"
            p.drawText(QRectF(pr.pos.x() - 11, pr.pos.y() - 11, 22, 22), Qt.AlignCenter, arrow_txt)
            p.drawText(int(pr.pos.x()) - 18, int(pr.pos.y()) - 15, pr.name)

        # -----------------------------------------------------------------
        # 4. On-Schematic Minimized PROSPICE Graph
        # -----------------------------------------------------------------
        p.setPen(QPen(QColor("#16a34a"), 2))
        p.setBrush(QBrush(QColor("#07130c")))
        p.drawRect(self.graph_rect)
        p.fillRect(self.graph_title_rect, QColor("#16a34a"))
        p.setFont(QFont("Monospace", 8, QFont.Bold))
        p.setPen(Qt.black)
        p.drawText(self.graph_title_rect, Qt.AlignCenter, "ANALOGUE ANALYSIS (Click Title to Maximize | Drop Probes Here)")

        # Plot mini preview waveforms inside minimized graph
        gx0 = self.graph_rect.left() + 45
        gw = self.graph_rect.width() - 90
        gy_mid = self.graph_rect.center().y() + 10
        n = len(self.graph_time)
        if n > 1:
            p.setPen(QPen(QColor("#4ade80"), 1.5))
            for i in range(n - 1):
                x1 = gx0 + (i / (n - 1)) * gw
                x2 = gx0 + ((i + 1) / (n - 1)) * gw
                y1 = gy_mid - self.graph_data_left["V_OUT"][i] * 14
                y2 = gy_mid - self.graph_data_left["V_OUT"][i + 1] * 14
                p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        p.setFont(QFont("Monospace", 8))
        p.setPen(QColor("#4ade80"))
        p.drawText(int(self.graph_rect.left()) + 6, int(self.graph_rect.top()) + 42, "L:" + ",".join(self.graph_left_traces))
        p.setPen(QColor("#f472b6"))
        p.drawText(int(self.graph_rect.right()) - 95, int(self.graph_rect.top()) + 42, "R:" + ",".join(self.graph_right_traces))

# =====================================================================
# 5. MAIN ISIS + VSM STUDIO WORKBENCH
# =====================================================================

class ProteusUXWorkbench(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PyVSM Workbench — 1:1 Proteus ISIS / VSM Studio UI & UX Parity")
        self.resize(1440, 860)
        self.setStyleSheet("""
            QMainWindow, QWidget { background-color: #1e1e2e; color: #cdd6f4; font-family: 'Segoe UI', sans-serif; }
            QDockWidget::title { background: #181825; padding: 5px; border: 1px solid #313244; font-weight: bold; }
            QPushButton { background-color: #313244; color: #cdd6f4; border: 1px solid #45475a; border-radius: 4px; padding: 5px 9px; font-weight: bold; }
            QPushButton:hover { background-color: #45475a; border-color: #89b4fa; }
            QPushButton:checked { background-color: #89b4fa; color: #11111b; }
            QListWidget, QTableWidget { background-color: #181825; color: #cdd6f4; border: 1px solid #313244; font-family: 'Monospace'; }
        """)

        self.scene = ISISSchematicScene()
        self.view = QGraphicsView(self.scene)
        self.setCentralWidget(self.view)

        self.sim_timer = QTimer(self)
        self.sim_timer.setInterval(40)
        self.sim_timer.timeout.connect(lambda: (self.scene.step_physics(0.04), self.minimap.update()))

        self._build_left_isis_sidebar()
        self._build_debug_and_watch_docks()
        self._build_bottom_animation_bar()
        self._bind_shortcuts_and_signals()

    def _build_left_isis_sidebar(self):
        """Replicates the left ISIS Mode Icon Strip + Overview Window + Object Selector ('P')."""
        left_dock = QDockWidget("ISIS Mode Selector & Overview", self)
        left_dock.setFeatures(QDockWidget.NoDockWidgetFeatures)
        container = QWidget()
        h_lay = QHBoxLayout(container)
        h_lay.setContentsMargins(4, 4, 4, 4)

        # Vertical Mode Icon Strip
        mode_strip = QVBoxLayout()
        modes = [
            ("▶ Component", "MODE: COMPONENT"),
            ("⏚ Terminals", "MODE: TERMINALS"),
            ("🏷 Wire LBL", "MODE: WIRE LABEL"),
            ("∿ Generator", "MODE: GENERATORS"),
            ("📌 V-Probe", "MODE: VOLTAGE PROBE"),
            ("🧷 I-Probe", "MODE: CURRENT PROBE"),
            ("📈 Graph", "MODE: PROSPICE GRAPH"),
            ("📟 Instrum.", "MODE: INSTRUMENTS"),
        ]
        self.mode_btns: List[QPushButton] = []
        for label, preview_txt in modes:
            b = QPushButton(label)
            b.setCheckable(True)
            b.clicked.connect(lambda _chk, t=preview_txt, btn=b: self._switch_isis_mode(t, btn))
            mode_strip.addWidget(b)
            self.mode_btns.append(b)
        self.mode_btns[0].setChecked(True)
        mode_strip.addStretch()
        h_lay.addLayout(mode_strip)

        # Overview Minimap + Object Selector ('P' Pick Devices)
        right_col = QVBoxLayout()
        self.minimap = OverviewMinimapWidget(self.scene)
        self.minimap.pan_requested.connect(self.view.centerOn)
        right_col.addWidget(self.minimap)

        pick_hdr = QHBoxLayout()
        btn_p = QPushButton("P (Pick Devices)")
        btn_p.clicked.connect(lambda: QMessageBox.information(
            self, "Pick Devices (KiCad / SPICE Library)",
            "Searches KiCad .kicad_sym & SPICE libraries by Keyword, Category, and Manufacturer."
        ))
        pick_hdr.addWidget(btn_p)
        right_col.addLayout(pick_hdr)

        self.obj_list = QListWidget()
        self.obj_list.addItems([
            "PIC16F1937 (MCU)", "CAPACITOR (Animated)", "FUSE (Blowable 1A)",
            "ALTERNATOR (AC)", "RES (ANALOG/DIGITAL)", "741 (Op-Amp)", "MCP9800 (I2C)"
        ])
        self.obj_list.currentTextChanged.connect(
            lambda txt: (setattr(self.minimap, "active_preview_label", f"PREVIEW: {txt.split()[0]}"), self.minimap.update())
        )
        right_col.addWidget(self.obj_list)
        h_lay.addLayout(right_col)

        left_dock.setWidget(container)
        self.addDockWidget(Qt.LeftDockWidgetArea, left_dock)

    def _switch_isis_mode(self, preview_txt: str, active_btn: QPushButton):
        for b in self.mode_btns:
            b.setChecked(b is active_btn)
        self.minimap.active_preview_label = preview_txt
        self.minimap.update()

    def _build_debug_and_watch_docks(self):
        """
        Replicates Proteus's Auto-Hiding Debug Windows vs. Persistent Watch Window:
        - Source Debugger Dock automatically hides during Play (free-running) and re-appears on Pause!
        - Watch Window remains open at all times and supports Spacebar minimum auto-sizing.
        """
        self.dbg_dock = QDockWidget("PIC CPU Source Code & Variables (Auto-Hides When Free-Running)", self)
        self.dbg_table = QTableWidget(4, 3)
        self.dbg_table.setHorizontalHeaderLabels(["Address", "Opcode", "Source / Disassembly"])
        self.dbg_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        sample_code = [
            ("0x0084", "018C", "ANSELE = 0; // Configure digital port"),
            ("0x0110", "1D0F", "if (BUTTON_RELEASED) display_mode = MODE_TEST;"),
            ("0x0C24", "120E", "i2c_start(); // Hardware BP target"),
            ("0x0345", "0090", "PORTE = (i + 1) % 8; // Binary LED counter"),
        ]
        for r, row in enumerate(sample_code):
            for c, val in enumerate(row):
                self.dbg_table.setItem(r, c, QTableWidgetItem(val))
        self.dbg_dock.setWidget(self.dbg_table)
        self.addDockWidget(Qt.RightDockWidgetArea, self.dbg_dock)

        self.watch_dock = QDockWidget("Watch Window (Persistent During Free-Run)", self)
        self.watch_table = QTableWidget(3, 4)
        self.watch_table.setHorizontalHeaderLabels(["Name", "Address", "Value", "Watch Exp"])
        self.watch_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        watches = [
            ("ADRESH", "0x009C", "0x01", "== 0x01"),
            ("ADRESL", "0x009B", "0xFF", "<= 0xFF"),
            ("PORTB",  "0x0006", "0b00000001", "& 0x01 == 0x01"),
        ]
        for r, row in enumerate(watches):
            for c, val in enumerate(row):
                self.watch_table.setItem(r, c, QTableWidgetItem(val))
        self.watch_dock.setWidget(self.watch_table)
        self.addDockWidget(Qt.RightDockWidgetArea, self.watch_dock)

    def _build_bottom_animation_bar(self):
        status = QStatusBar()
        self.setStatusBar(status)

        btn_play = QPushButton("▶ Play (Auto-Hides Source Dock)")
        btn_play.clicked.connect(self.start_free_running)
        btn_pause = QPushButton("|| Pause (Restores Source Dock)")
        btn_pause.clicked.connect(self.pause_simulation)
        btn_stop = QPushButton("■ Stop / Reset Fuse")
        btn_stop.clicked.connect(self.stop_simulation)

        for b in (btn_play, btn_pause, btn_stop):
            status.addWidget(b)

        self.lbl_hint = QLabel("  Hover pins for Green-Snap wiring | Drag Probes onto Graph | Click Graph Header to Maximize")
        self.lbl_hint.setStyleSheet("color: #a6e3a1; font-family: 'Monospace';")
        status.addPermanentWidget(self.lbl_hint)

    def _bind_shortcuts_and_signals(self):
        self.scene.status_hint.connect(self.lbl_hint.setText)
        self.scene.open_maximized_graph.connect(self.launch_maximized_graph)
        self.scene.edit_component_requested.connect(self.open_edit_component_dialog)

        # ISIS Classic Function Key Shortcuts: F6, F7, F8, Space
        for key, fn in [
            ("F6", lambda: self.view.scale(1.18, 1.18)),
            ("F7", lambda: self.view.scale(1 / 1.18, 1 / 1.18)),
            ("F8", lambda: self.view.resetTransform()),
            ("Space", self.scene.simulate_graph_data),
        ]:
            act = QAction(self)
            act.setShortcut(QKeySequence(key))
            act.triggered.connect(fn)
            self.addAction(act)

    def start_free_running(self):
        # Proteus VSM UX: Hide source/variable debug windows during free-run so user sees the schematic;
        # keep Watch Window visible!
        self.dbg_dock.hide()
        self.watch_dock.show()
        self.sim_timer.start()
        self.lbl_hint.setText("  ANIMATING (Free-Running): Source dock hidden; Watch Window remains active.")

    def pause_simulation(self):
        self.sim_timer.stop()
        # Proteus VSM UX: Restore source debug windows automatically when paused!
        self.dbg_dock.show()
        self.lbl_hint.setText("  PAUSED: Source & Variables debug windows restored under lockstep time control.")

    def stop_simulation(self):
        self.sim_timer.stop()
        self.scene.reset_fuse_and_state()
        self.dbg_dock.show()
        self.lbl_hint.setText("  STOPPED: Time reset to 0.000s, capacitors discharged, and blown fuses restored.")

    def launch_maximized_graph(self):
        dlg = MaximizedGraphDialog(
            self, "ANALOGUE / MIXED TRANSIENT ANALYSIS",
            self.scene.graph_time, self.scene.graph_data_left, self.scene.graph_data_right
        )
        dlg.exec()

    def open_edit_component_dialog(self, comp: SchematicComponent):
        """Replicates Proteus 'Edit Component (Ctrl+E)' with Model Type (ANALOG vs DIGITAL) & Firmware fields."""
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Edit Component — {comp.ref} ({comp.kind})")
        form = QFormLayout(dlg)

        edt_val = QLineEdit(comp.value)
        cmb_model = QComboBox()
        cmb_model.addItems(["ANALOG", "DIGITAL"])
        cmb_model.setCurrentText(comp.model_type)
        edt_fw = QLineEdit(comp.program_file)
        edt_clk = QLineEdit(comp.clock_freq)

        form.addRow("Component Value:", edt_val)
        form.addRow("Simulation Model Type (CPU Load):", cmb_model)
        if comp.kind == "MCU":
            form.addRow("Program File (.HEX/.ELF/.COF):", edt_fw)
            form.addRow("Processor Clock Frequency:", edt_clk)

        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        form.addRow(btns)

        if dlg.exec() == QDialog.Accepted:
            comp.value = edt_val.text()
            comp.model_type = cmb_model.currentText()
            comp.program_file = edt_fw.text()
            comp.clock_freq = edt_clk.text()
            self.scene.update()

if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = ProteusUXWorkbench()
    win.show()
    sys.exit(app.exec())
