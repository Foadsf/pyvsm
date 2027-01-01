"""QGraphicsItems: parts, wires, probes. Pure presentation: all state lives in the CircuitGraph."""

from __future__ import annotations

import colorsys
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import (QGraphicsItem, QGraphicsLineItem, QGraphicsObject, QGraphicsPathItem,
                               QStyleOptionGraphicsItem, QWidget)

from ..model import (BUILT_IN_MCUS, DEVICE_KINDS, MCU_KINDS, SEGMENTS, ComponentInstance, ComponentKind as K, chip_name,
                     format_si, hierarchy, parse_spice_value, user_devices)
from ..model import packages
from ..model.part_numbers import LEDS, TABLES
from . import analog_symbols, unit_symbols
from .device_symbols import WARNING, draw_device, summary, symbol_rect
from .shapes_paint import paint_shape, path_of, text_rect
from .sheet_symbol import draw_sheet_symbol, values_text
from .themes import THEMES, readable, theme_color, tint

GRID = 20
# Parts that the mouse operates during a run.
OPERATED = frozenset((K.SWITCH, K.PUSHBUTTON, K.LOGIC_STATE, K.POTENTIOMETER, K.KEYPAD_4X4, K.DIP_SWITCH_4,
                      K.ROTARY_ENCODER, K.JOYSTICK, K.PIR_SENSOR))
_LABEL_WIDTH = 232          # of the 240 in `ComponentItem._label_area`
INK, BODY, ACCENT, LABEL, WIRE_IDLE = (QColor(getattr(THEMES["Modern Light"], name))       # see apply_canvas_palette
                                       for name in ("ink", "body", "accent", "label", "wire_idle"))


def to_px(pt: tuple[int, int]) -> QPointF:
    return QPointF(pt[0] * GRID, pt[1] * GRID)


def voltage_color(v: float, vmax: float) -> QColor:
    """Blue (<=0 V) -> green (mid) -> red (vmax): the Proteus wire-colour convention."""
    t = 0.0 if vmax <= 0 else min(1.0, max(0.0, v / vmax))
    r, g, b = colorsys.hsv_to_rgb((240.0 * (1.0 - t)) / 360.0, 0.75, 0.95)
    return QColor.fromRgbF(r, g, b)


def _net_width(comp) -> float:
    """Width of the box of a net label: long names such as D[0..7],CS widen it."""
    text = str(comp.params.get("label", "NET"))
    return max(44, QFontMetricsF(QFont("Consolas", 8, QFont.Bold)).horizontalAdvance(text) + 10) if len(text) > 5 else 44


class WireItem(QGraphicsLineItem):
    def __init__(self, wire_id: str, a: tuple[int, int], b: tuple[int, int]) -> None:
        super().__init__(to_px(a).x(), to_px(a).y(), to_px(b).x(), to_px(b).y())
        self.wire_id, self.ends = wire_id, (a, b)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setZValue(1)
        self._color = WIRE_IDLE
        self._apply_pen()

    def set_color(self, color: QColor | None) -> None:
        color = color or WIRE_IDLE
        if color != self._color:
            self._color = color
            self._apply_pen()

    def _apply_pen(self) -> None:
        pen = QPen(ACCENT if self.isSelected() else self._color, 2.6)
        pen.setCapStyle(Qt.RoundCap)
        self.setPen(pen)

    def itemChange(self, change, value):
        r = super().itemChange(change, value)
        if change == QGraphicsItem.ItemSelectedHasChanged:
            self._apply_pen()
        return r

    def shape(self) -> QPainterPath:
        path = QPainterPath(self.line().p1())
        path.lineTo(self.line().p2())
        from PySide6.QtGui import QPainterPathStroker
        stroker = QPainterPathStroker()
        stroker.setWidth(10)
        return stroker.createStroke(path)


class JunctionDot(QGraphicsPathItem):
    def __init__(self, pt: tuple[int, int]) -> None:
        super().__init__()
        p = QPainterPath()
        p.addEllipse(to_px(pt), 4, 4)
        self.setPath(p)
        self.setBrush(QBrush(WIRE_IDLE))
        self.setPen(QPen(Qt.NoPen))
        self.setZValue(2)


class ProbeItem(QGraphicsObject):
    def __init__(self, probe_id: str, label: str, pt: tuple[int, int], pauses: bool = False) -> None:
        super().__init__()
        self.probe_id, self.label, self.pauses = probe_id, label, pauses
        self.setPos(to_px(pt))
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setZValue(5)
        self.reading: float | None = None

    def boundingRect(self) -> QRectF:
        return QRectF(-8, -34, 170, 44)

    def set_reading(self, v: float | None) -> None:
        v = v if v is None or math.isfinite(v) else None
        if v != self.reading:
            self.reading = v
            self.update()

    def paint(self, p: QPainter, opt: QStyleOptionGraphicsItem, w: QWidget | None = None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        col = theme_color("probe") if not self.isSelected() else ACCENT
        p.setPen(QPen(col, 2))
        p.drawLine(0, 0, 10, -14)
        p.setBrush(QBrush(col))
        p.drawEllipse(QPointF(0, 0), 3, 3)
        if self.pauses:                         # the red dot of a breakpoint
            p.setBrush(QBrush(WARNING))
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(1, -23), 4.5, 4.5)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        text = f"{self.label} --" if self.reading is None else f"{self.label} {format_si(self.reading, 'V')}"
        p.setPen(QPen(col))
        p.drawText(QRectF(12, -32, 156, 18), Qt.AlignLeft | Qt.AlignVCenter, text)


def _lead(p: QPainter, a: tuple[float, float], b: tuple[float, float]) -> None:
    p.drawLine(QPointF(*a), QPointF(*b))


def drawn_rect(comp: ComponentInstance) -> QRectF:
    """The space of a drawn symbol, pins included."""
    rect = QRectF()
    for shape in user_devices.shapes_of(user_devices.definition(comp.device)):
        if shape["type"] == "text":
            area = text_rect(shape)
        elif shape["type"] == "pin":
            (x, y), far = shape["pts"][0], shape["length"]
            d = ((1, 0), (0, 1), (-1, 0), (0, -1))[shape["dir"] // 90]
            area = QRectF(QPointF(x * GRID, y * GRID), QPointF((x - d[0] * far) * GRID, (y - d[1] * far) * GRID))
            area = area.normalized().adjusted(-8, -8, 8, 8)
        else:
            area = path_of(shape).boundingRect().adjusted(-4, -4, 4, 4)
        rect = rect.united(area)
    return rect.adjusted(-6, -6, 6, 6)


class ComponentItem(QGraphicsObject):
    """One schematic part. Drawn in unrotated local coordinates; Qt rotation matches model rotation."""

    _outline = QRectF()             # until the part is measured

    def __init__(self, comp: ComponentInstance, scene_ref) -> None:
        super().__init__()
        self.comp = comp
        self.ref = comp.ref
        self._scene_ref = scene_ref
        self.led_level = 0.0       # 0..1 glow
        self.pin_colors: dict[str, QColor] = {}
        self.made_for: tuple = ()  # what the scene compares to see whether this item still fits its part
        self.setPos(to_px(comp.grid_pos))
        self.setRotation(comp.rotation_deg)
        if comp.mirror_x or comp.mirror_y:
            self.setTransform(QTransform.fromScale(-1.0 if comp.mirror_x else 1.0,
                                                   -1.0 if comp.mirror_y else 1.0))
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable |
                      QGraphicsItem.ItemSendsGeometryChanges)
        self.setZValue(3)
        self.setOpacity(1.0 if comp.simulated else 0.5)
        xs = [p.rel[0] * GRID for p in comp.pins] or [0]     # a sheet symbol may have no ports yet
        ys = [p.rel[1] * GRID for p in comp.pins] or [0]
        self._rect = QRectF(min(xs) - 14, min(ys) - 22, max(xs) - min(xs) + 28, max(ys) - min(ys) + 44)
        self.segments: dict[str, bool] = {}  # SEVEN_SEG: lit state per segment at the shown instant
        self.meter_text: str = ""            # VOLTMETER / AMMETER / WATTMETER / COUNTER_TIMER / DBG
        self.logic_level: int | None = None  # LOGIC_PROBE: 0, 1, or None
        self.relay_energized: bool = False   # RELAY_SPDT live contact state
        self.motor_rpm: float = 0.0          # DC_MOTOR live speed
        self.motor_angle: float = 0.0        # DC_MOTOR live rotor angle (deg)
        self.buzzer_active: bool = False     # BUZZER live acoustic state
        self.bar_levels: list[bool] = [False, False, False, False]  # LED_BARGRAPH
        self.lcd_lines: tuple[str, str] = ("", "")                  # LCD_16X2 live 2-line display
        self.device: dict | None = None      # peripheral part while it runs: status, display, messages
        self._given_angle = comp.params.get("angle_deg", 90)
        self.servo_angle: float = float(self._given_angle) if comp.kind == K.SERVO_MOTOR else 90.0
        self.stepper_angle: float = 0.0                             # STEPPER_MOTOR live rotor angle
        self.branch_current: float = 0.0                            # directional branch current (A) for flow arrows
        if comp.kind in MCU_KINDS:
            self._rect.setTop(min(ys) - 56)
        elif comp.kind == K.OSCILLOSCOPE:
            self._rect = QRectF(-94, -92, 198, 184)  # the panel extends right of its input pins
        elif comp.kind == K.LOGIC_ANALYSER:
            self._rect = QRectF(-94, -170, 210, 340)
        elif comp.kind == K.VIRTUAL_TERMINAL:
            self._rect = QRectF(-90, -56, 170, 112)
        elif comp.kind == K.PATTERN_GEN:
            self._rect = QRectF(-86, -86, 172, 172)
        elif comp.kind == K.SIGNAL_GEN:
            self._rect = QRectF(-90, -56, 176, 112)
        elif comp.kind == K.COUNTER_TIMER:
            self._rect = QRectF(-88, -42, 176, 84)
        elif comp.kind == K.I2C_DEBUGGER:
            self._rect = QRectF(-88, -50, 176, 100)
        elif comp.kind == K.SPI_DEBUGGER:
            self._rect = QRectF(-88, -74, 176, 148)
        elif comp.kind == K.RELAY_SPDT:
            self._rect = QRectF(-84, -56, 168, 112)
        elif comp.kind == K.DC_MOTOR:
            self._rect = QRectF(-46, -42, 92, 84)
        elif comp.kind == K.BUZZER:
            self._rect = QRectF(-46, -38, 92, 76)
        elif comp.kind in (K.OPTOCOUPLER, K.TRANSFORMER):
            self._rect = QRectF(-84, -56, 168, 112)
        elif comp.kind == K.REGULATOR_7805:
            self._rect = QRectF(-84, -36, 168, 100)
        elif comp.kind == K.LED_BARGRAPH:
            self._rect = QRectF(-88, -78, 152, 184)
        elif comp.kind == K.LCD_16X2:
            self._rect = QRectF(-126, -64, 290, 128)
        elif comp.kind == K.TMP36:
            self._rect = QRectF(-66, -48, 132, 96)
        elif comp.kind == K.LDR:
            self._rect = QRectF(-46, -32, 92, 64)
        elif comp.kind == K.SERVO_MOTOR:
            self._rect = QRectF(-86, -54, 184, 108)
        elif comp.kind == K.STEPPER_MOTOR:
            self._rect = QRectF(-86, -74, 176, 178)
        elif comp.kind == K.KEYPAD_4X4:
            self._rect = QRectF(-124, -84, 212, 208)
        elif comp.kind == K.DIP_SWITCH_4:
            self._rect = QRectF(-86, -74, 172, 148)
        elif comp.kind == K.H_BRIDGE_L293D:
            self._rect = QRectF(-86, -74, 172, 148)
        elif comp.kind == K.SPICE_SUBCKT:
            self._rect = QRectF(-86, -56, 172, 112)
        elif comp.kind == K.LOGIC_IC and ":" in comp.ref:
            self._rect = unit_symbols.rect(comp)
        elif comp.kind in DEVICE_KINDS or comp.kind == K.LOGIC_IC:
            self._rect = symbol_rect(comp)
        elif comp.kind in analog_symbols.SYMBOLS:
            self._rect = analog_symbols.rect(comp)
        elif comp.kind == K.PYBOARD:
            self._rect = QRectF(-86, -118, 172, 236)
        elif comp.kind in BUILT_IN_MCUS:
            self._rect = QRectF(-86, min(ys) - 18, 172, max(ys) - min(ys) + 36)
        elif comp.kind == K.CAN_TRANSCEIVER:
            self._rect = QRectF(-86, -56, 172, 112)
        elif comp.kind == K.VOLTMETER:
            self._rect = QRectF(-44, -44, 88, 88)
        elif comp.kind == K.AMMETER:
            self._rect = QRectF(-44, -34, 88, 68)
        elif comp.kind == K.WATTMETER:
            self._rect = QRectF(-48, -48, 96, 96)
        elif comp.kind == K.NET_LABEL:
            self._rect = QRectF(-36, -34, _net_width(comp) + 46, 44)
        elif comp.kind == K.POWER_RAIL:
            self._rect = QRectF(-36, -34, 90, 44)
        elif comp.kind == K.SHEET_SYMBOL:
            self._rect = QRectF(0, 0, *(n * GRID for n in hierarchy.size(comp.params)))
        elif comp.kind == K.LOGIC_STATE:
            self._rect = QRectF(-34, -22, 80, 44)
        elif comp.kind == K.LOGIC_PROBE:
            self._rect = QRectF(-46, -22, 80, 44)
        elif comp.kind in (K.AND2, K.OR2, K.NAND2, K.NOR2, K.XOR2, K.NOT1):
            self._rect = QRectF(-64, -34, 128, 68)
        elif comp.kind == K.DFF:
            self._rect = QRectF(-84, -56, 168, 112)
        elif comp.kind in (K.SEVEN_SEG, K.SEVEN_SEG_CA):
            self._rect = QRectF(-94, -164, 168, 358)  # the digit body lies right of the segment pins
        elif comp.kind == K.DCLOCK:
            self._rect = QRectF(-56, -22, 110, 44)  # the generator flag lies left of its terminal
        if comp.device:
            self._rect = drawn_rect(comp)
        self._outline = self._measure()
        self._drag_pot = False
        self._drag_stick = None             # where the mouse took hold of a joystick
        self._release = None                # what letting go of the mouse button sets

    def adopt(self, comp: ComponentInstance) -> None:
        """Show another state of the same part: moved, or with other values."""
        angle = comp.params.get("angle_deg", 90)
        if comp.kind == K.SERVO_MOTOR and angle != self._given_angle:       # else a run may have turned it
            self._given_angle, self.servo_angle = angle, float(angle)
        self.comp = comp
        self.prepareGeometryChange()
        self._outline = self._measure()
        if self.pos() != to_px(comp.grid_pos):
            self.setPos(to_px(comp.grid_pos))
        self.update()

    def look(self) -> tuple:
        """Everything a simulation result can change in the picture; equal looks need no repaint."""
        return (self.led_level, tuple(c.rgb() for c in self.pin_colors.values()), tuple(self.segments.values()),
                self.meter_text, self.logic_level, self.relay_energized, self.motor_rpm, self.motor_angle,
                self.buzzer_active, tuple(self.bar_levels), self.lcd_lines, self.servo_angle, self.stepper_angle)

    # ------------------------------------------------------------- geometry
    def boundingRect(self) -> QRectF:
        # Not worked out from the part each time: the model turns and renames parts before the scene hears of it, and
        # an outline that changes behind the back of the scene's index leaves it with pointers to deleted items.
        return self._outline

    def _measure(self) -> QRectF:
        # Include the upright reference/value text, so moving a part never leaves stale label pixels.
        area = self._rect
        if self.comp.kind == K.SHEET_SYMBOL:        # name above, circuit below, as long as they are
            own = values_text(self.comp)
            texts = max(len(self.ref), len(hierarchy.circuit_of(self.comp.params)), len(own))
            return area.adjusted(-8, -28, max(8, 9 * texts - area.width()), 38 if own else 24)
        if self.comp.kind != K.GND:
            area = area.united(QTransform().rotate(-self.comp.rotation_deg).mapRect(self._label_area()))
        return area.adjusted(-6, -6, 6, 6)

    def _is_vertical(self) -> bool:
        if self.comp.device:
            return False
        return (self.comp.kind in (K.V_SOURCE, K.I_SOURCE, K.WAVE_SOURCE, K.POTENTIOMETER, K.VOLTMETER)) == (self.comp.rotation_deg % 180 == 0)

    def _is_logic_unit(self) -> bool:
        return self.comp.kind == K.LOGIC_IC and ":" in self.comp.ref

    def _turned_rect(self) -> QRectF:
        """The space of a drawn symbol as it is seen: its pins may stand on any side, so labels go round it."""
        turn = QTransform().rotate(self.comp.rotation_deg)
        turn.scale(-1.0 if self.comp.mirror_x else 1.0, -1.0 if self.comp.mirror_y else 1.0)
        return turn.mapRect(self._rect)

    def _label_area(self) -> QRectF:
        """Screen-aligned rectangle (component origin) that _draw_labels may paint."""
        center = self._rect.center()
        if self._is_logic_unit():
            seen = self._turned_rect()
            return QRectF(seen.left() - 8, seen.top() - 20, 240, 20).united(QRectF(seen.left() - 8, seen.bottom(), 240, 22)).united(
                seen.adjusted(0, 0, 60, 0))            # the net names beside shown supply pins
        if self.comp.device:
            seen = self._turned_rect()
            return QRectF(seen.left(), seen.top() - 18, max(240, seen.width()), 18).united(
                QRectF(seen.left(), seen.bottom() - 4, max(240, seen.width()), 20))
        if not self.comp.device and (self.comp.kind in MCU_KINDS or self.comp.kind in (K.OSCILLOSCOPE, K.LOGIC_ANALYSER)):
            return QRectF(-40, self._rect.top() - 30, 240, 30)
        if self.comp.kind == K.NE555 and not self.comp.device:
            return QRectF(center.x() - 34, self._rect.top() - 28, 240, 18).united(
                QRectF(56, -80, 120, 20)).united(QRectF(56, self._rect.bottom() - 8, 240, 18))
        if self._is_vertical():
            return QRectF(center.x() + 12, center.y() - 40, 240, 56)
        return QRectF(center.x() - 34, self._rect.top() - 28, 240, 18).united(
            QRectF(center.x() - 34, self._rect.bottom() - 8, 240, 18))

    # The cap of a button, the arm of a switch and the field of a logic state reach beyond the space around their pins.
    _HANDLES = {K.PUSHBUTTON: QRectF(-40, -24, 80, 32), K.SWITCH: QRectF(-40, -17, 80, 25), K.LOGIC_STATE: QRectF(-29, -18, 69, 36)}

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        if self.comp.kind in self._HANDLES:
            path.addRect(self._HANDLES[self.comp.kind])
            return path
        inner = self._rect.adjusted(14, 14, -14, -14) if self.comp.kind not in (K.GND,) else self._rect
        path.addRect(inner if inner.width() > 8 and inner.height() > 8 else self._rect)
        return path

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange and isinstance(value, QPointF):
            return QPointF(round(value.x() / GRID) * GRID, round(value.y() / GRID) * GRID)
        return super().itemChange(change, value)

    def grid_position(self) -> tuple[int, int]:
        return (round(self.pos().x() / GRID), round(self.pos().y() / GRID))

    # ------------------------------------------------------------- painting
    def paint(self, p: QPainter, opt: QStyleOptionGraphicsItem, w: QWidget | None = None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        detail = opt.levelOfDetailFromTransform(p.worldTransform()) if opt is not None else 1.0
        self.paint_symbol(p)
        if not self.comp.simulated:                 # crossed out: the simulation leaves it out
            half = min(max(min(self._rect.width(), self._rect.height()) / 2 - 8, 16.0), 44.0)
            area = QRectF(-half, -half, 2 * half, 2 * half).translated(self._rect.center())
            p.setPen(QPen(WARNING, 2.5))
            p.drawLine(area.topLeft(), area.bottomRight())
            p.drawLine(area.bottomLeft(), area.topRight())
        if detail > 0.22:           # smaller than that, pins and texts are specks that cost most of the time
            self._draw_pins(p)
            self._draw_labels(p, ACCENT if self.isSelected() else INK)

    def paint_symbol(self, p: QPainter) -> None:
        """The part itself, without pin levels, reference and value."""
        col = ACCENT if self.isSelected() else INK
        p.setPen(QPen(col, 2))
        p.setBrush(Qt.NoBrush)
        if self.comp.device:
            self._draw_drawn(p)
        elif self.comp.kind in MCU_KINDS:
            self._draw_real_mcu(p, col)
        elif self.comp.kind in analog_symbols.SYMBOLS:
            analog_symbols.draw(p, self, col)
        elif self._is_logic_unit():
            unit_symbols.draw(p, self.comp, col)
        elif self.comp.kind in DEVICE_KINDS or self.comp.kind == K.LOGIC_IC:
            draw_device(p, self.comp, col, self.device)
        else:
            getattr(self, f"_draw_{self.comp.kind.name.lower()}")(p, col)

    def _draw_drawn(self, p: QPainter) -> None:
        """The symbol that the user drew, with what a run shows: the glow of an LED under it."""
        if self.led_level > 0.02:
            glow = QColor("#ff3b30")
            glow.setAlphaF(min(0.7, self.led_level * 0.7))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(self._rect.center(), 22, 22)
        selected = ACCENT if self.isSelected() else None
        for shape in user_devices.shapes_of(user_devices.definition(self.comp.device)):
            paint_shape(p, shape, selected, getattr(self._scene_ref, "mono", False))

    def _draw_pins(self, p: QPainter) -> None:
        idle, edge = theme_color("pin"), theme_color("canvas_bg")
        for pin in self.comp.pins:
            c = self.pin_colors.get(pin.name)
            if c is None:           # quiet while nothing runs; coloured squares show the levels of a run
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(idle))
                p.drawRect(QRectF(pin.rel[0] * GRID - 2, pin.rel[1] * GRID - 2, 4, 4))
                continue
            p.setPen(QPen(edge, 1))
            p.setBrush(QBrush(c))
            p.drawRect(QRectF(pin.rel[0] * GRID - 3.5, pin.rel[1] * GRID - 3.5, 7, 7))

    def _draw_labels(self, p: QPainter, col: QColor) -> None:
        if self.comp.kind in (K.GND, K.NET_LABEL, K.POWER_RAIL, K.SHEET_SYMBOL):
            return
        p.save()
        if self.comp.mirror_x or self.comp.mirror_y:
            p.scale(-1.0 if self.comp.mirror_x else 1.0, -1.0 if self.comp.mirror_y else 1.0)
        p.rotate(-self.comp.rotation_deg)  # keep text upright
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.setPen(QPen(LABEL))
        center = self._rect.center()
        # Parts whose leads run vertically on screen get their labels beside the body
        # (as Proteus does), so the text never sits on the wires above and below.
        vertical = self._is_vertical()
        dx_vert = 42 if self.comp.kind == K.VOLTMETER else 20
        spot = QPointF(center.x() + dx_vert, center.y() - 6) if vertical \
            else QPointF(center.x() - 30, self._rect.top() - 14)
        if self.comp.kind == K.POTENTIOMETER and vertical:
            spot = QPointF(center.x() + 14, center.y() - 26)    # above the lead of the wiper
        if self._is_logic_unit():                        # above and below the body, clear of its leads
            seen = self._turned_rect()
            spot = QPointF(seen.left() + 4, seen.top() - 4)
        elif self.comp.device:
            seen = self._turned_rect()
            spot = QPointF(seen.left() + 6, seen.top() - 2)
        elif self.comp.kind in MCU_KINDS:
            spot = QPointF(-30, min(pin.rel[1] * GRID for pin in self.comp.pins) - 48)
        elif self.comp.kind == K.OSCILLOSCOPE:
            spot = QPointF(-34, -82)
        elif self.comp.kind == K.LOGIC_ANALYSER:
            spot = QPointF(-34, -162)
        elif self.comp.kind == K.NE555 and self.comp.rotation_deg % 180 == 0:
            spot = QPointF(62, -64)  # the RESET and VCC leads leave the top edge
        p.drawText(spot, self.ref)
        val = self._value_text()
        if val:
            room = _LABEL_WIDTH - (48 if self.comp.kind == K.HD44780 else 0)
            val = p.fontMetrics().elidedText(val, Qt.ElideRight, room)
            p.setPen(QPen(WARNING if self.device and self.device["messages"] else LABEL))
            if self.comp.kind == K.HD44780 and not self.comp.device:        # its pins leave the lower edge
                p.drawText(QPointF(spot.x() + 48, spot.y()), val)
            else:
                bottom = self._turned_rect().bottom() + 8 if self.comp.device else self._rect.bottom() + 4
                if self._is_logic_unit():
                    bottom = self._turned_rect().bottom() + 12
                p.drawText(QPointF(spot.x(), spot.y() + 12 if vertical else bottom), val)
        p.restore()

    def _value_text(self) -> str:
        c, prm = self.comp, self.comp.params
        if c.device:
            made = user_devices.definition(c.device)
            own = prm.get("value") or self.meter_text if made["model"]["type"] == "kind" else ""
            return str(own or made["value"] or made["name"])
        part = prm.get("part")
        if part and part != TABLES[c.kind.value][1]:                # chosen by part number
            return part.replace("_", " ") + (f"  {prm['temp_c']} C" if "temp_c" in prm else "")
        if c.kind in DEVICE_KINDS:
            return summary(c) if self.device is None else (self.device["messages"] or [self.device["status"]])[0]
        if c.kind == K.V_SOURCE:
            if prm.get("waveform") == "SIN":
                return f"SIN {prm['amplitude']} V, {prm['frequency']} Hz, {prm['phase']} deg"
            if prm.get("waveform") == "PULSE":
                return f"PULSE {prm['low']}..{prm['high']} V, T={prm['period']} s"
            return f"{prm['dc']} V"
        if c.kind == K.I_SOURCE:
            if prm.get("waveform") == "SIN":
                return f"SIN {prm['amplitude']} A, {prm['frequency']} Hz"
            if prm.get("waveform") == "PULSE":
                return f"PULSE {prm['low']}..{prm['high']} A"
            return f"{prm['dc']} A"
        if c.kind == K.ZENER:
            return f"Vz={prm['bv']} V"
        if c.kind == K.PUSHBUTTON:
            return "pressed" if prm["pressed"] else "open"
        if c.kind in (K.RESISTOR, K.CAPACITOR, K.INDUCTOR):
            return str(prm["value"])
        if c.kind == K.POTENTIOMETER:
            return f"{prm['value']} @ {float(prm['alpha']) * 100:.0f}%"
        if c.kind == K.NE555:
            return "TLC555 CMOS (TI)" if prm.get("model_variant", "TLC555ng") == "TLC555ng" else "NE555 bipolar: RESET unqualified"
        if c.kind == K.SWITCH:
            return "closed" if prm["closed"] else "open"
        if c.kind == K.LOGIC_STATE:
            return "HIGH" if prm["high"] else "LOW"
        if c.kind == K.DCLOCK:
            return f"DCLOCK {prm['frequency']} Hz"
        if c.kind == K.WAVE_SOURCE:
            return f"noise {prm['amplitude']} V" if prm["source"] == "NOISE" else Path(str(prm["file"])).name or f"no {prm['source']} file"
        if c.kind == K.SIGNAL_GEN:
            return f"{prm['waveform']} {prm['amplitude']}V {prm['frequency']}Hz"
        if c.kind == K.REGULATOR_7805:
            return f"{prm['v_out']} V reg"
        if c.kind == K.TRANSFORMER:
            return f"1:{prm['ratio']}"
        if c.kind == K.RELAY_SPDT:
            return f"Vpull={prm['v_pull']}V"
        if c.kind == K.DC_MOTOR:
            return f"{self.motor_rpm:.0f} RPM" if abs(self.motor_rpm) > 1.0 else f"Kv={prm['kv']}"
        if c.kind == K.TMP36:
            return f"{prm['temp_c']} C"
        if c.kind == K.LDR:
            return f"{prm['lux']} lux"
        if c.kind == K.SERVO_MOTOR:
            return f"{self.servo_angle:.0f} deg"
        if c.kind == K.SPICE_SUBCKT:
            return str(prm.get("subckt_name", "SUBCKT"))
        if c.kind == K.KEYPAD_4X4:
            k = prm.get("pressed_key", "NONE")
            return f"Key: {k}" if k != "NONE" else "4x4 Keypad"
        if c.kind in (K.CD4518, K.SN7448):
            return c.kind.value[-4:]
        if c.kind == K.LOGIC_IC:
            if ":" in c.ref:                                # a box has its name inside
                return prm["device"] if packages.gate_shape(prm["device"]) else ""
            return f"{prm['vcc']} V"
        return ""

    # --- symbols (all in px, origin = component origin) ---
    def _two_pin_body(self, p: QPainter, half: float) -> None:
        _lead(p, (-40, 0), (-half, 0))
        _lead(p, (half, 0), (40, 0))

    def _draw_resistor(self, p, col):
        self._two_pin_body(p, 14)
        p.drawRect(QRectF(-14, -6, 28, 12))

    def _draw_capacitor(self, p, col):
        self._two_pin_body(p, 4)
        _lead(p, (-4, -12), (-4, 12))
        _lead(p, (4, -12), (4, 12))
        if self.led_level:  # re-used: charge indication
            p.setPen(QPen(QColor("#f38ba8")))

    def _draw_inductor(self, p, col):
        self._two_pin_body(p, 16)
        path = QPainterPath(QPointF(-16, 0))
        for k in range(4):
            path.arcTo(QRectF(-16 + k * 8, -6, 8, 12), 180, -180)
        p.drawPath(path)

    def _draw_diode(self, p, col):
        self._two_pin_body(p, 8)
        p.drawPolygon(QPolygonF([QPointF(-8, -9), QPointF(-8, 9), QPointF(8, 0)]))
        _lead(p, (8, -9), (8, 9))

    def _draw_led(self, p, col):
        self._draw_diode(p, col)
        if self.led_level > 0.02:
            part = self.comp.params.get("part", "red")
            glow = QColor("#f9e2af" if part == "red" else LEDS[part]["colour"])
            glow.setAlphaF(min(1.0, 0.15 + 0.85 * self.led_level))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(QPointF(0, 0), 10 + 8 * self.led_level, 10 + 8 * self.led_level)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(col, 2))
            self._draw_diode(p, col)
        p.setPen(QPen(ACCENT, 1.5))
        for dx in (-2, 6):
            _lead(p, (dx, -12), (dx + 8, -22))
            _lead(p, (dx + 8, -22), (dx + 3, -21))

    def _draw_switch(self, p, col):
        self._two_pin_body(p, 14)
        p.setBrush(QBrush(col))
        p.drawEllipse(QPointF(-14, 0), 2.5, 2.5)
        p.drawEllipse(QPointF(14, 0), 2.5, 2.5)
        p.setBrush(Qt.NoBrush)
        _lead(p, (-14, 0), (14, 0) if self.comp.params["closed"] else (11, -13))

    def _draw_pushbutton(self, p, col):
        self._two_pin_body(p, 14)
        p.setBrush(QBrush(col))
        p.drawEllipse(QPointF(-14, 0), 2.5, 2.5)
        p.drawEllipse(QPointF(14, 0), 2.5, 2.5)
        p.setBrush(Qt.NoBrush)
        y_bar = -2 if self.comp.params["pressed"] else -11
        _lead(p, (-15, y_bar), (15, y_bar))
        _lead(p, (0, y_bar), (0, y_bar - 10))
        _lead(p, (-8, y_bar - 10), (8, y_bar - 10))

    def _draw_zener(self, p, col):
        self._draw_diode(p, col)
        _lead(p, (8, -10), (13, -13))
        _lead(p, (8, 10), (3, 13))

    def _draw_schottky(self, p, col):
        self._draw_diode(p, col)
        _lead(p, (8, -10), (13, -10))
        _lead(p, (13, -10), (13, -6))
        _lead(p, (8, 10), (3, 10))
        _lead(p, (3, 10), (3, 6))

    def _draw_i_source(self, p, col):
        _lead(p, (0, -40), (0, -14))
        _lead(p, (0, 14), (0, 40))
        p.drawEllipse(QPointF(0, 0), 14, 14)
        _lead(p, (0, -9), (0, 9))
        p.setBrush(QBrush(col))
        p.drawPolygon(QPolygonF([QPointF(0, 9), QPointF(-4, 2), QPointF(4, 2)]))
        p.setBrush(Qt.NoBrush)

    def _draw_sheet_symbol(self, p, col):
        draw_sheet_symbol(p, self.comp, col, self.isSelected())

    def _draw_net_label(self, p, col):
        _lead(p, (0, 0), (10, -10))
        fill = tint("#eef6fb")
        p.setBrush(QBrush(fill))
        width = _net_width(self.comp)
        p.drawRoundedRect(QRectF(10, -20, width, 18), 3, 3)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.setPen(QPen(readable(theme_color("probe"), fill)))
        p.drawText(QRectF(12, -20, width - 4, 18), Qt.AlignCenter, str(self.comp.params.get("label", "NET")))

    def _draw_power_rail(self, p, col):
        _lead(p, (0, 0), (0, -12))
        _lead(p, (-12, -12), (12, -12))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.setPen(QPen(theme_color("supply")))
        rail = str(self.comp.params.get("rail", "VCC"))
        volt = str(self.comp.params.get("voltage", "5"))
        text = f"{rail} ({volt}V)" if self.comp.params.get("drive_dc") else rail
        p.drawText(QRectF(-34, -30, 68, 16), Qt.AlignCenter, text)

    def _draw_pnp(self, p, col):
        _lead(p, (-40, 0), (-8, 0))
        _lead(p, (-8, -14), (-8, 14))
        _lead(p, (-8, -7), (40, -40))
        _lead(p, (-8, 7), (40, 40))
        p.setBrush(QBrush(col))
        p.drawPolygon(QPolygonF([QPointF(-6, -8), QPointF(6, -12), QPointF(1, -20)]))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(8, 0), 26, 26)

    def _draw_nmos(self, p, col):
        _lead(p, (-40, 0), (-12, 0))
        _lead(p, (-12, -14), (-12, 14))
        for y0 in (-12, -2, 8):
            _lead(p, (-6, y0), (-6, y0 + 6))
        _lead(p, (-6, -10), (40, -10))
        _lead(p, (40, -10), (40, -40))
        _lead(p, (-6, 10), (40, 10))
        _lead(p, (40, 10), (40, 40))
        _lead(p, (-6, 0), (40, 0))
        _lead(p, (40, 0), (40, 10))
        p.setBrush(QBrush(col))
        p.drawPolygon(QPolygonF([QPointF(-5, 0), QPointF(5, -4), QPointF(5, 4)]))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(8, 0), 26, 26)

    def _draw_pmos(self, p, col):
        _lead(p, (-40, 0), (-12, 0))
        _lead(p, (-12, -14), (-12, 14))
        for y0 in (-12, -2, 8):
            _lead(p, (-6, y0), (-6, y0 + 6))
        _lead(p, (-6, -10), (40, -10))
        _lead(p, (40, -10), (40, -40))
        _lead(p, (-6, 10), (40, 10))
        _lead(p, (40, 10), (40, 40))
        _lead(p, (-6, 0), (40, 0))
        _lead(p, (40, 0), (40, -10))
        p.setBrush(QBrush(col))
        p.drawPolygon(QPolygonF([QPointF(10, 0), QPointF(0, -4), QPointF(0, 4)]))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(8, 0), 26, 26)

    def _draw_gate_box(self, p, col, label: str, inverted: bool = False):
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-34, -26, 62, 52), 6, 6)
        p.setBrush(Qt.NoBrush)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            if x < 0:
                _lead(p, (x, y), (-34, y))
            else:
                if inverted:
                    p.drawEllipse(QPointF(33, y), 5, 5)
                    _lead(p, (38, y), (x, y))
                else:
                    _lead(p, (28, y), (x, y))
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(QRectF(-32, -24, 58, 48), Qt.AlignCenter, label)

    def _draw_and2(self, p, col):
        self._draw_gate_box(p, col, "&", False)

    def _draw_or2(self, p, col):
        self._draw_gate_box(p, col, ">=1", False)

    def _draw_nand2(self, p, col):
        self._draw_gate_box(p, col, "&", True)

    def _draw_nor2(self, p, col):
        self._draw_gate_box(p, col, ">=1", True)

    def _draw_xor2(self, p, col):
        self._draw_gate_box(p, col, "=1", False)

    def _draw_not1(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawPolygon(QPolygonF([QPointF(-24, -20), QPointF(-24, 20), QPointF(22, 0)]))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(27, 0), 5, 5)
        _lead(p, (-60, 0), (-24, 0))
        _lead(p, (32, 0), (60, 0))

    def _draw_dff(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-30, -10, 60, 20), Qt.AlignCenter, "D-FF")

    def _draw_ammeter(self, p, col):
        _lead(p, (-40, 0), (-34, 0))
        _lead(p, (34, 0), (40, 0))
        p.setBrush(QBrush(tint("#e8f4fb")))
        p.drawRoundedRect(QRectF(-34, -24, 68, 48), 4, 4)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.setPen(QPen(LABEL))
        p.drawText(QRectF(-32, -22, 64, 16), Qt.AlignCenter, "DC AMPS")
        p.setBrush(QBrush(QColor("#11191d")))
        p.setPen(QPen(QColor("#526068"), 1))
        p.drawRect(QRectF(-30, -4, 60, 22))
        p.setPen(QPen(QColor("#89dceb")))
        p.drawText(QRectF(-30, -4, 60, 22), Qt.AlignCenter, self.meter_text or "-- A")

    def _draw_wattmeter(self, p, col):
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-34 if x < 0 else 34, y))
        p.setBrush(QBrush(tint("#f5ebfc")))
        p.drawRoundedRect(QRectF(-34, -36, 68, 72), 4, 4)
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.setPen(QPen(LABEL))
        p.drawText(QRectF(-32, -32, 64, 16), Qt.AlignCenter, "WATTS")
        p.setBrush(QBrush(QColor("#11191d")))
        p.setPen(QPen(QColor("#526068"), 1))
        p.drawRect(QRectF(-30, -12, 60, 26))
        p.setPen(QPen(QColor("#f9e2af")))
        p.drawText(QRectF(-30, -12, 60, 26), Qt.AlignCenter, self.meter_text or "-- W")

    def _draw_v_source(self, p, col):
        _lead(p, (0, -40), (0, -14))
        _lead(p, (0, 14), (0, 40))
        p.drawEllipse(QPointF(0, 0), 14, 14)
        waveform = self.comp.params.get("waveform", "DC")
        if waveform == "SIN":
            path = QPainterPath(QPointF(-11, 0))
            for index in range(1, 41):
                x = -11 + 22 * index / 40
                path.lineTo(x, -7 * math.sin(math.pi * (x + 11) / 11))
            p.drawPath(path)
            return
        if waveform == "PULSE":
            path = QPainterPath(QPointF(-11, 7))
            for x, y in ((-6, 7), (-6, -7), (5, -7), (5, 7), (11, 7)):
                path.lineTo(x, y)
            p.drawPath(path)
            return
        p.setFont(QFont("Consolas", 10, QFont.Bold))
        p.drawText(QRectF(-8, -13, 16, 14), Qt.AlignCenter, "+")
        p.drawText(QRectF(-8, 0, 16, 14), Qt.AlignCenter, "-")

    def _draw_gnd(self, p, col):
        _lead(p, (0, 0), (0, 8))
        _lead(p, (-12, 8), (12, 8))
        _lead(p, (-8, 13), (8, 13))
        _lead(p, (-4, 18), (4, 18))

    def _draw_potentiometer(self, p, col):
        _lead(p, (0, -40), (0, -24))
        _lead(p, (0, 24), (0, 40))
        p.drawRect(QRectF(-6, -24, 12, 48))
        y = 24 - float(self.comp.params["alpha"]) * 48   # alpha 1 = wiper at A (top)
        _lead(p, (40, 0), (22, 0))
        _lead(p, (22, 0), (22, y))
        _lead(p, (22, y), (6, y))
        p.setBrush(QBrush(ACCENT))
        p.drawPolygon(QPolygonF([QPointF(6, y), QPointF(13, y - 4), QPointF(13, y + 4)]))
        p.setBrush(Qt.NoBrush)

    def _draw_npn(self, p, col):
        _lead(p, (-40, 0), (-8, 0))
        _lead(p, (-8, -14), (-8, 14))
        _lead(p, (-8, -7), (40, -40))
        _lead(p, (-8, 7), (40, 40))
        p.setBrush(QBrush(col))
        p.drawPolygon(QPolygonF([QPointF(40, 40), QPointF(27, 37), QPointF(33, 28)]))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(8, 0), 26, 26)

    def _draw_opamp(self, p, col):
        p.drawPolygon(QPolygonF([QPointF(-30, -34), QPointF(-30, 34), QPointF(36, 0)]))
        _lead(p, (-40, -20), (-30, -20))
        _lead(p, (-40, 20), (-30, 20))
        _lead(p, (36, 0), (40, 0))
        self._supply_leads(p, col)
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(QPointF(-27, -16), "+")
        p.drawText(QPointF(-27, 24), "-")

    def _supply_leads(self, p, col) -> None:
        """The supply connections of an amplifier; a unit of a package shows them only if asked, with their nets."""
        if ":" not in self.comp.ref:
            _lead(p, (0, -40), (0, -18))
            _lead(p, (0, 40), (0, 18))
        elif self.comp.params.get("show_supply"):
            _lead(p, (0, -40), (0, -18))
            _lead(p, (0, 40), (0, 18))
            p.setFont(QFont("Consolas", 7))
            for net, y in zip(packages.supply_nets(self.comp), (-34, 42)):
                p.drawText(QPointF(5, y), net)

    def _draw_lm741(self, p, col):
        self._draw_opamp(p, col)
        p.setFont(QFont("Consolas", 7))
        p.drawText(QPointF(-17, 4), "741")

    def _draw_ne555(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-58, -58, 116, 116))
        p.setBrush(Qt.NoBrush)
        p.setFont(QFont("Consolas", 7))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            bx, by = max(-58, min(58, x)), max(-58, min(58, y))
            _lead(p, (x, y), (bx, by))
            if abs(x) == 80:
                rect = QRectF(-54 if x < 0 else 9, y + 1 if pin.name == "TRIG" else y - 9, 45, 18)
                align = Qt.AlignLeft if x < 0 else Qt.AlignRight
            else:
                rect = QRectF(x - 23, -54 if y < 0 else 36, 46, 18)
                align = Qt.AlignCenter
            p.drawText(rect, align | Qt.AlignVCenter, pin.name)
        p.setFont(QFont("Consolas", 10, QFont.Bold))
        p.drawText(QRectF(-35, -22, 70, 20), Qt.AlignCenter,
                   "TLC555" if self.comp.params.get("model_variant", "TLC555ng") == "TLC555ng" else "NE555")

    def _draw_oscilloscope(self, p, col):
        # Proteus virtual-instrument look: a framed panel with a phosphor screen.
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-60, -76, 150, 152))
        p.setBrush(QBrush(QColor("#06150c")))
        p.drawRect(QRectF(-34, -60, 112, 86))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        colors = {"A": "#f5e400", "B": "#3aa0ff", "C": "#ff4d6d", "D": "#3ddc84"}
        for index, pin in enumerate(self.comp.pins):
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (x, y), (-60, y))
            p.setPen(QPen(readable("#a01818", BODY)))
            p.drawText(QRectF(-58, y - 9, 20, 18), Qt.AlignCenter, pin.name)
            trace = QPainterPath(QPointF(-30, -48 + 20 * index))
            for k in range(1, 26):
                xx = -30 + 104 * k / 25
                yy = -48 + 20 * index - 5 * (math.sin(k * 0.9 + index) if index % 2 else (1 if (k // 4) % 2 else -1))
                trace.lineTo(xx, yy)
            p.setPen(QPen(QColor(colors[pin.name]), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawPath(trace)
        p.setPen(QPen(col))
        p.setFont(QFont("Consolas", 7))
        p.drawText(QRectF(-34, 30, 112, 40), Qt.AlignCenter, "OSCILLOSCOPE\nA B C D vs GND")

    def _draw_logic_analyser(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-60, -156, 162, 312))
        p.setBrush(QBrush(QColor("#0c1118")))
        p.drawRect(QRectF(-32, -142, 122, 244))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        lane_colors = ("#f5e400", "#3aa0ff", "#ff4d6d", "#3ddc84", "#c792ea", "#ff9e64", "#73daca", "#f7768e")
        for idx, pin in enumerate(self.comp.pins):
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (x, y), (-60, y))
            p.setPen(QPen(readable("#1d38c4", BODY)))
            p.drawText(QRectF(-58, y - 9, 24, 18), Qt.AlignCenter, pin.name)
            yy = -126 + idx * 30
            path = QPainterPath(QPointF(-26, yy + 6))
            for k in range(8):
                hi = ((k + idx) % 2) == 0
                xx0, xx1 = -26 + k * 14, -26 + (k + 1) * 14
                path.lineTo(xx0, yy - 5 if hi else yy + 6)
                path.lineTo(xx1, yy - 5 if hi else yy + 6)
            p.setPen(QPen(QColor(lane_colors[idx % len(lane_colors)]), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        p.setPen(QPen(col))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.drawText(QRectF(-32, 108, 122, 40), Qt.AlignCenter, "LOGIC ANALYSER\nD0..D7 + BUS")

    def _draw_virtual_terminal(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-56, -44, 124, 88))
        p.setBrush(QBrush(QColor("#08120c")))
        p.drawRect(QRectF(-28, -32, 86, 52))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (x, y), (-56, y))
            p.setPen(QPen(readable("#1d38c4", BODY)))
            p.drawText(QRectF(-54, y - 9, 24, 18), Qt.AlignCenter, pin.name)
        p.setPen(QPen(QColor("#3ddc84")))
        p.drawText(QRectF(-24, -26, 78, 40), Qt.AlignLeft | Qt.AlignVCenter, ">_ UART\n  8N1")
        p.setPen(QPen(col))
        p.drawText(QRectF(-28, 22, 86, 18), Qt.AlignCenter, "TERMINAL")

    def _draw_pattern_gen(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-64, -74, 124, 148))
        p.setBrush(QBrush(QColor("#11191d")))
        p.drawRect(QRectF(-52, -56, 74, 86))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        for idx, pin in enumerate(self.comp.pins):
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (60, y), (x, y))
            p.setPen(QPen(readable("#1d38c4", BODY)))
            p.drawText(QRectF(28, y - 9, 28, 18), Qt.AlignCenter, pin.name)
            p.setPen(QPen(QColor("#a6e3a1")))
            p.drawText(QRectF(-48, -50 + idx * 20, 66, 18), Qt.AlignLeft | Qt.AlignVCenter, f"{pin.name}: 0101")
        p.setPen(QPen(col))
        p.drawText(QRectF(-56, 36, 108, 30), Qt.AlignCenter, "PATTERN GEN")

    def _draw_wave_source(self, p, col):
        _lead(p, (0, -40), (0, -14))
        _lead(p, (0, 14), (0, 40))
        p.drawEllipse(QPointF(0, 0), 14, 14)
        path = QPainterPath(QPointF(-10, 1))
        for x, y in ((-8, -4), (-6, 6), (-4, -8), (-1, 3), (1, -3), (3, 8), (5, -6), (7, 4), (10, -1)):
            path.lineTo(x, y)
        p.setPen(QPen(col, 1.4))
        p.drawPath(path)
        p.drawText(QRectF(4, -36, 14, 14), Qt.AlignCenter, "+")

    def _draw_signal_gen(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-76, -44, 136, 88))
        p.setBrush(QBrush(QColor("#0a1914")))
        p.drawRect(QRectF(-64, -32, 96, 46))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (60, y), (x, y))
            p.setFont(QFont("Consolas", 8, QFont.Bold))
            p.drawText(QRectF(36, y - 9, 20, 18), Qt.AlignCenter, pin.name)
        wf = str(self.comp.params.get("waveform", "SINE"))
        path = QPainterPath(QPointF(-56, -9))
        for i in range(1, 33):
            xx = -56 + 80 * i / 32.0
            ph = 2 * math.pi * i / 16.0
            if wf == "SQUARE":
                yy = -21 if math.sin(ph) >= 0 else 3
            elif wf == "TRIANGLE":
                yy = -9 - 12 * (2 / math.pi) * math.asin(math.sin(ph))
            elif wf == "SAWTOOTH":
                yy = 3 - 24 * ((i % 16) / 16.0)
            else:
                yy = -9 - 12 * math.sin(ph)
            path.lineTo(xx, yy)
        p.setPen(QPen(QColor("#f5e400"), 1.6))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.setPen(QPen(col))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.drawText(QRectF(-72, 18, 128, 22), Qt.AlignCenter, f"SIG GEN ({wf})")

    def _draw_counter_timer(self, p, col):
        _lead(p, (-80, 0), (-60, 0))
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-60, -32, 136, 64), 4, 4)
        p.setBrush(QBrush(QColor("#0c1412")))
        p.drawRect(QRectF(-50, -10, 116, 32))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.setPen(QPen(col))
        p.drawText(QRectF(-54, -29, 124, 18), Qt.AlignCenter, "COUNTER / TIMER")
        p.setPen(QPen(QColor("#3ddc84")))
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(QRectF(-48, -8, 112, 28), Qt.AlignCenter, self.meter_text or "-- Hz")

    def _draw_i2c_debugger(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-58, -40, 134, 80))
        p.setBrush(QBrush(QColor("#0b1320")))
        p.drawRect(QRectF(-26, -28, 92, 46))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (x, y), (-58, y))
            p.setPen(QPen(readable("#1d38c4", BODY)))
            p.drawText(QRectF(-56, y - 9, 28, 18), Qt.AlignCenter, pin.name)
        p.setPen(QPen(QColor("#89b4fa")))
        p.drawText(QRectF(-22, -24, 84, 38), Qt.AlignCenter, self.meter_text or "I2C\nBUS DBG")
        p.setPen(QPen(col))
        p.drawText(QRectF(-54, 20, 126, 18), Qt.AlignCenter, "I2C DEBUGGER")

    def _draw_spi_debugger(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-58, -66, 134, 132))
        p.setBrush(QBrush(QColor("#130d20")))
        p.drawRect(QRectF(-20, -52, 86, 86))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (x, y), (-58, y))
            p.setPen(QPen(readable("#1d38c4", BODY)))
            p.drawText(QRectF(-56, y - 9, 34, 18), Qt.AlignCenter, pin.name)
        p.setPen(QPen(QColor("#cba6f7")))
        p.drawText(QRectF(-16, -46, 78, 74), Qt.AlignCenter, self.meter_text or "SPI\nBUS DBG")
        p.setPen(QPen(col))
        p.drawText(QRectF(-54, 38, 126, 22), Qt.AlignCenter, "SPI DEBUGGER")

    def _draw_relay_spdt(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-62, -48, 124, 96), 5, 5)
        p.setBrush(Qt.NoBrush)
        # Coil on left
        _lead(p, (-80, -40), (-36, -40))
        _lead(p, (-36, -40), (-36, -24))
        _lead(p, (-80, 40), (-36, 40))
        _lead(p, (-36, 40), (-36, 24))
        p.setBrush(QBrush(QColor("#fce6b4") if self.relay_energized else tint("#eef2f6")))
        p.drawRect(QRectF(-48, -24, 24, 48))
        p.setBrush(Qt.NoBrush)
        _lead(p, (-48, 16), (-24, -16))
        # Coupling dashed line
        p.setPen(QPen(col, 1.3, Qt.DashLine))
        _lead(p, (-22, 0), (14, 0))
        # Contacts on right (COM, NO top, NC bottom)
        p.setPen(QPen(col, 2))
        _lead(p, (80, -40), (42, -40))
        _lead(p, (80, 40), (42, 40))
        _lead(p, (80, 0), (16, 0))
        p.setBrush(QBrush(col))
        for cx, cy in ((42, -40), (42, 40), (16, 0)):
            p.drawEllipse(QPointF(cx, cy), 3, 3)
        # Live animated contact blade
        p.setPen(QPen(QColor("#d93829") if self.relay_energized else col, 2.6))
        target = (42, -36) if self.relay_energized else (42, 36)
        _lead(p, (16, 0), target)
        p.setFont(QFont("Consolas", 6, QFont.Bold))
        p.setPen(QPen(col))
        p.drawText(QPointF(44, -26), "NO")
        p.drawText(QPointF(44, 34), "NC")

    def _draw_dc_motor(self, p, col):
        self._two_pin_body(p, 22)
        p.setBrush(QBrush(BODY))
        p.drawEllipse(QPointF(0, 0), 22, 22)
        p.setBrush(Qt.NoBrush)
        p.setFont(QFont("Consolas", 11, QFont.Bold))
        p.drawText(QRectF(-12, -16, 24, 18), Qt.AlignCenter, "M")
        # Live rotating rotor indicator
        rad = math.radians(self.motor_angle)
        rx, ry = 14 * math.cos(rad), 14 * math.sin(rad)
        p.setPen(QPen(QColor("#d93829") if abs(self.motor_rpm) > 1.0 else col, 2.2))
        _lead(p, (-rx * 0.4, 6 - ry * 0.4), (rx, 6 + ry))
        p.setBrush(QBrush(QColor("#d93829") if abs(self.motor_rpm) > 1.0 else col))
        p.drawEllipse(QPointF(rx, 6 + ry), 2.5, 2.5)

    def _draw_buzzer(self, p, col):
        self._two_pin_body(p, 16)
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-16, -12, 16, 24))
        p.drawPolygon(QPolygonF([QPointF(0, -12), QPointF(16, -24), QPointF(16, 24), QPointF(0, 12)]))
        p.setBrush(Qt.NoBrush)
        if self.buzzer_active:
            p.setPen(QPen(QColor("#d93829"), 2))
            for r in (22, 28, 34):
                p.drawArc(QRectF(12 - r, -r, 2 * r, 2 * r), -40 * 16, 80 * 16)

    def _draw_optocoupler(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-60, -48, 120, 96))
        p.setBrush(Qt.NoBrush)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-60 if x < 0 else 60, y))
        # Input LED
        _lead(p, (-60, -40), (-34, -40))
        _lead(p, (-34, -40), (-34, -10))
        _lead(p, (-34, 10), (-34, 40))
        _lead(p, (-34, 40), (-60, 40))
        if self.led_level > 0.02:
            p.setBrush(QBrush(QColor("#f9e2af")))
        p.drawPolygon(QPolygonF([QPointF(-44, -10), QPointF(-24, -10), QPointF(-34, 10)]))
        p.setBrush(Qt.NoBrush)
        _lead(p, (-44, 10), (-24, 10))
        # Optical arrows
        p.setPen(QPen(ACCENT, 1.5))
        for yy in (-6, 6):
            _lead(p, (-16, yy), (4, yy))
            _lead(p, (4, yy), (-1, yy - 3))
            _lead(p, (4, yy), (-1, yy + 3))
        # Output phototransistor
        p.setPen(QPen(col, 2))
        _lead(p, (16, -16), (16, 16))
        _lead(p, (16, -8), (40, -40))
        _lead(p, (40, -40), (60, -40))
        _lead(p, (16, 8), (40, 40))
        _lead(p, (40, 40), (60, 40))

    def _draw_transformer(self, p, col):
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-24 if x < 0 else 24, y))
        # Primary coils
        p1 = QPainterPath(QPointF(-24, -40))
        for k in range(4):
            p1.arcTo(QRectF(-34, -40 + k * 20, 20, 20), 90, -180)
        p.drawPath(p1)
        # Secondary coils
        p2 = QPainterPath(QPointF(24, -40))
        for k in range(4):
            p2.arcTo(QRectF(14, -40 + k * 20, 20, 20), 90, 180)
        p.drawPath(p2)
        # Iron core bars
        _lead(p, (-4, -42), (-4, 42))
        _lead(p, (4, -42), (4, 42))

    def _draw_regulator_7805(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-56, -28, 112, 56))
        p.setBrush(Qt.NoBrush)
        _lead(p, (-80, 0), (-56, 0))
        _lead(p, (56, 0), (80, 0))
        _lead(p, (0, 28), (0, 60))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.drawText(QRectF(-52, -10, 28, 20), Qt.AlignLeft | Qt.AlignVCenter, "IN")
        p.drawText(QRectF(20, -10, 32, 20), Qt.AlignRight | Qt.AlignVCenter, "OUT")
        p.drawText(QRectF(-20, 8, 40, 18), Qt.AlignCenter, "GND")
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(QRectF(-34, -22, 68, 22), Qt.AlignCenter, "78xx")

    def _draw_led_bargraph(self, p, col):
        p.setBrush(QBrush(QColor("#1d2328")))
        p.drawRect(QRectF(-56, -72, 108, 152))
        p.setBrush(Qt.NoBrush)
        _lead(p, (0, 80), (0, 100))
        bar_colors = ("#3ddc84", "#3ddc84", "#f9e2af", "#ff4d6d")
        for i in range(4):
            y = (-3 + 2 * i) * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (-80, y), (-56, y))
            lit = i < len(self.bar_levels) and self.bar_levels[i]
            p.setBrush(QBrush(QColor(bar_colors[i]) if lit else QColor("#364149")))
            p.setPen(QPen(QColor("#62727b"), 1))
            p.drawRoundedRect(QRectF(-42, y - 10, 80, 20), 3, 3)

    def _draw_lcd_16x2(self, p, col):
        p.setBrush(QBrush(QColor("#2c3c2f")))
        p.drawRoundedRect(QRectF(-92, -56, 248, 112), 6, 6)
        p.setBrush(QBrush(QColor("#92c44d")))
        p.setPen(QPen(QColor("#1e2b20"), 2))
        p.drawRect(QRectF(-78, -36, 220, 72))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (x, y), (-92, y))
            p.setFont(QFont("Consolas", 6, QFont.Bold))
            p.setPen(QPen(QColor("#dce8d5")))
            p.drawText(QRectF(-118, y - 8, 24, 16), Qt.AlignRight | Qt.AlignVCenter, pin.name)
        line1, line2 = self.lcd_lines
        if not line1 and not line2:
            raw = str(self.comp.params.get("text", "PyVSM 16x2 LCD  |Ready"))
            parts = raw.split("|", 1)
            line1 = parts[0][:16]
            line2 = (parts[1] if len(parts) > 1 else "")[:16]
        p.setPen(QPen(QColor("#10240c")))
        p.setFont(QFont("Consolas", 11, QFont.Bold))
        p.drawText(QRectF(-70, -30, 204, 28), Qt.AlignLeft | Qt.AlignVCenter, line1[:16])
        p.drawText(QRectF(-70, 2, 204, 28), Qt.AlignLeft | Qt.AlignVCenter, line2[:16])

    def _draw_tmp36(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-44, -42, 88, 84), 6, 6)
        p.setBrush(Qt.NoBrush)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-44 if x < 0 else 44, y))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.drawText(QRectF(-40, -36, 80, 18), Qt.AlignCenter, "TMP36")
        p.setPen(QPen(QColor("#d93829")))
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(QRectF(-40, -10, 80, 24), Qt.AlignCenter, f"{self.comp.params.get('temp_c', '25')} C")

    def _draw_ldr(self, p, col):
        self._draw_resistor(p, col)
        p.drawEllipse(QPointF(0, 0), 18, 18)
        p.setPen(QPen(ACCENT, 1.5))
        for dx in (-14, -6):
            _lead(p, (dx, -26), (dx + 8, -16))
            _lead(p, (dx + 8, -16), (dx + 3, -17))

    def _draw_servo_motor(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-56, -44, 146, 88), 5, 5)
        p.setBrush(Qt.NoBrush)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-56, y))
            p.setFont(QFont("Consolas", 6, QFont.Bold))
            p.drawText(QRectF(-52, y - 8, 28, 16), Qt.AlignLeft | Qt.AlignVCenter, pin.name)
        # Servo dial & live horn
        cx, cy = 34.0, 0.0
        p.drawEllipse(QPointF(cx, cy), 30, 30)
        rad = math.radians(self.servo_angle - 180.0)
        hx, hy = cx + 24 * math.cos(rad), cy + 24 * math.sin(rad)
        p.setPen(QPen(QColor("#d93829"), 3.2))
        _lead(p, (cx, cy), (hx, hy))
        p.setBrush(QBrush(QColor("#d93829")))
        p.drawEllipse(QPointF(cx, cy), 4, 4)

    def _draw_stepper_motor(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-58, -68, 144, 148), 6, 6)
        p.setBrush(Qt.NoBrush)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            if pin.name == "COM":
                _lead(p, (x, y), (x, 80))
            else:
                _lead(p, (x, y), (-58, y))
                p.setFont(QFont("Consolas", 6, QFont.Bold))
                p.drawText(QRectF(-54, y - 8, 24, 16), Qt.AlignLeft | Qt.AlignVCenter, pin.name)
        cx, cy = 22.0, 0.0
        p.drawEllipse(QPointF(cx, cy), 38, 38)
        rad = math.radians(self.stepper_angle)
        rx, ry = cx + 30 * math.cos(rad), cy + 30 * math.sin(rad)
        p.setPen(QPen(QColor("#2a62b6"), 3))
        _lead(p, (cx, cy), (rx, ry))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.setPen(QPen(col))
        p.drawText(QRectF(-12, 42, 68, 20), Qt.AlignCenter, "STEPPER")

    _KEYPAD_KEYS = (
        ("1", "2", "3", "A"),
        ("4", "5", "6", "B"),
        ("7", "8", "9", "C"),
        ("*", "0", "#", "D"),
    )

    def _draw_keypad_4x4(self, p, col):
        p.setBrush(QBrush(QColor("#2b333b")))
        p.drawRoundedRect(QRectF(-92, -78, 174, 174), 6, 6)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            p.setPen(QPen(col, 2))
            if pin.name.startswith("R"):
                _lead(p, (x, y), (-92, y))
            else:
                _lead(p, (x, y), (x, 96))
        active = str(self.comp.params.get("pressed_key", "NONE"))
        p.setFont(QFont("Consolas", 10, QFont.Bold))
        for r in range(4):
            for c in range(4):
                k = self._KEYPAD_KEYS[r][c]
                rect = QRectF(-80 + c * 39, -66 + r * 39, 32, 32)
                p.setBrush(QBrush(QColor("#d93829") if k == active else QColor("#eef2f6")))
                p.setPen(QPen(QColor("#111"), 1.2))
                p.drawRoundedRect(rect, 4, 4)
                p.setPen(QPen(Qt.white if k == active else QColor("#111")))
                p.drawText(rect, Qt.AlignCenter, k)

    def _draw_dip_switch_4(self, p, col):
        p.setBrush(QBrush(QColor("#a81d1d")))
        p.drawRoundedRect(QRectF(-56, -68, 112, 136), 4, 4)
        for i in range(4):
            y = (-3 + 2 * i) * GRID
            p.setPen(QPen(col, 2))
            _lead(p, (-80, y), (-56, y))
            _lead(p, (56, y), (80, y))
            on = bool(self.comp.params.get(f"s{i}", False))
            p.setBrush(QBrush(QColor("#20262b")))
            p.setPen(QPen(Qt.white, 1))
            p.drawRect(QRectF(-34, y - 10, 68, 20))
            knob = QRectF(4 if on else -30, y - 8, 26, 16)
            p.setBrush(QBrush(QColor("#3ddc84") if on else QColor("#dce4ee")))
            p.drawRect(knob)
            p.setPen(QPen(Qt.white))
            p.setFont(QFont("Consolas", 6, QFont.Bold))
            p.drawText(QRectF(-54, y - 8, 18, 16), Qt.AlignCenter, str(i + 1))

    def _draw_h_bridge_l293d(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-40, -14, 80, 28), Qt.AlignCenter, "L293D\nH-BRIDGE")

    def _draw_spice_subckt(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-56, -48, 112, 96))
        p.setBrush(Qt.NoBrush)
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-56 if x < 0 else 56, y))
            p.setFont(QFont("Consolas", 7))
            p.drawText(QRectF(-52 if x < 0 else 18, y - 8, 34, 16),
                       (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter, pin.name)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-48, -16, 96, 32), Qt.AlignCenter, f".SUBCKT\n{self.comp.params.get('subckt_name', 'X')}")

    def _draw_at89c51(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(QRectF(-48, -20, 96, 40), Qt.AlignCenter, "AT89C51\n8051 MCU")

    def _draw_pyboard(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-48, -20, 96, 40), Qt.AlignCenter, "PYBOARD\nMicroPython")

    def _draw_stm32f407(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-48, -24, 96, 48), Qt.AlignCenter, "STM32F407\nCortex-M4")

    def _draw_msp430g2553(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-48, -24, 96, 48), Qt.AlignCenter, "MSP430\n16-bit RISC")

    def _draw_at89s52(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-4, -300, 60, 40), Qt.AlignRight, f"{chip_name(self.comp)}\n8051")

    def _draw_atmega1284p(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.save()                                            # between the pin names there is no room for a line of text
        p.rotate(-90)
        p.drawText(QRectF(-80, -9, 160, 18), Qt.AlignCenter, f"{chip_name(self.comp)}  megaAVR")
        p.restore()

    _draw_atmega2560 = _draw_atmega1284p
    _draw_atmega32u4 = _draw_atmega1284p

    def _draw_pic16f628a(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.save()                                            # as the large AVRs: no room for a line between the pin names
        p.rotate(-90)
        p.drawText(QRectF(-80, -9, 160, 18), Qt.AlignCenter, chip_name(self.comp))
        p.restore()

    _draw_pic16f676 = _draw_pic16f690 = _draw_pic16f876a = _draw_pic16f877a = _draw_pic18f2550 = _draw_pic16f628a

    def _draw_attiny85(self, p, col):
        self._draw_logic_box(p, col)                        # the few pins leave room above the body for the name
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        top = min(pin.rel[1] for pin in self.comp.pins) * GRID - 16
        p.drawText(QRectF(-60, top - 16, 120, 14), Qt.AlignCenter, chip_name(self.comp))

    _draw_attiny84 = _draw_attiny2313 = _draw_attiny85

    def _draw_stm32f103(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.save()                                            # between the pin names, as above
        p.rotate(-90)
        p.drawText(QRectF(-80, -9, 160, 18), Qt.AlignCenter, chip_name(self.comp))
        p.restore()

    _draw_stm32f4 = _draw_msp430g2 = _draw_at89c2051 = _draw_stm32f103

    def _draw_can_transceiver(self, p, col):
        self._draw_logic_box(p, col)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-44, -18, 88, 36), Qt.AlignCenter, "CAN 2.0/FD\nBUS XCVR")

    def _draw_voltmeter(self, p, col):
        _lead(p, (0, -40), (0, -24))
        _lead(p, (0, 24), (0, 40))
        p.setBrush(QBrush(tint("#fbf6c8")))
        p.drawRoundedRect(QRectF(-36, -24, 72, 48), 4, 4)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.setPen(QPen(LABEL))
        p.drawText(QRectF(-34, -22, 68, 16), Qt.AlignCenter, "DC VOLTS")
        p.setBrush(QBrush(QColor("#11191d")))
        p.setPen(QPen(QColor("#526068"), 1))
        p.drawRect(QRectF(-32, -4, 64, 22))
        p.setPen(QPen(QColor("#3ddc84")))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-32, -4, 64, 22), Qt.AlignCenter, self.meter_text or "-- V")
        p.setPen(QPen(readable("#a01818", BODY)))
        p.drawText(QPointF(5, -26), "+")
        p.setPen(QPen(col))
        p.drawText(QPointF(5, 36), "-")

    def _draw_logic_state(self, p, col):
        _lead(p, (14, 0), (40, 0))
        hi = bool(self.comp.params.get("high", False))
        p.setBrush(QBrush(QColor("#d93829") if hi else QColor("#2a62b6")))
        p.setPen(QPen(col, 2))
        p.drawRoundedRect(QRectF(-26, -15, 40, 30), 4, 4)
        p.setPen(QPen(Qt.white))
        p.setFont(QFont("Consolas", 12, QFont.Bold))
        p.drawText(QRectF(-26, -15, 40, 30), Qt.AlignCenter, "1" if hi else "0")

    def _draw_logic_probe(self, p, col):
        _lead(p, (-40, 0), (-14, 0))
        lvl = self.logic_level
        bg = QColor("#d93829") if lvl == 1 else (QColor("#2a62b6") if lvl == 0 else QColor("#7c878e"))
        p.setBrush(QBrush(bg))
        p.setPen(QPen(col, 2))
        p.drawRoundedRect(QRectF(-14, -15, 40, 30), 4, 4)
        p.setPen(QPen(Qt.white))
        p.setFont(QFont("Consolas", 12, QFont.Bold))
        p.drawText(QRectF(-14, -15, 40, 30), Qt.AlignCenter, "?" if lvl is None else str(lvl))

    def _draw_dclock(self, p, col):
        # Proteus generator terminal: a flag pointing at the net, with a square-wave mark.
        _lead(p, (14, 0), (40, 0))
        p.drawPolygon(QPolygonF([QPointF(-6, -9), QPointF(-6, 9), QPointF(14, 0)]))
        path = QPainterPath(QPointF(-50, 6))
        for x, y in ((-44, 6), (-44, -6), (-36, -6), (-36, 6), (-28, 6), (-28, -6), (-20, -6), (-20, 6), (-12, 6)):
            path.lineTo(x, y)
        p.setPen(QPen(readable("#1d38c4", BODY), 1.6))
        p.drawPath(path)

    def _draw_logic_box(self, p, col, active_low=()):
        ys = [pin.rel[1] * GRID for pin in self.comp.pins]
        top, bottom = min(ys) - 16, max(ys) + 16
        p.setBrush(QBrush(BODY))
        p.drawRect(QRectF(-60, top, 120, bottom - top))
        p.setBrush(Qt.NoBrush)
        p.setFont(QFont("Consolas", 7))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            edge = -60 if x < 0 else 60
            if pin.name in active_low:
                _lead(p, (x, y), (edge - 8, y))
                p.drawEllipse(QPointF(edge - 4, y), 4, 4)
            else:
                _lead(p, (x, y), (edge, y))
            if pin.name == "CLK":  # edge-triggered input mark
                _lead(p, (edge, y - 5), (edge + 7, y))
                _lead(p, (edge + 7, y), (edge, y + 5))
            rect = QRectF(-52, y - 9, 56, 18) if x < 0 else QRectF(-4, y - 9, 56, 18)
            p.drawText(rect, (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter, pin.name)

    def _draw_cd4518(self, p, col):
        self._draw_logic_box(p, col)

    def _draw_sn7448(self, p, col):
        self._draw_logic_box(p, col, ("BI/RBO", "RBI", "LT"))

    _SEGMENT_LINES = {"A": ((-26, -104), (26, -104)), "B": ((34, -96), (34, -8)), "C": ((34, 8), (34, 96)),
                      "D": ((-26, 104), (26, 104)), "E": ((-34, 8), (-34, 96)), "F": ((-34, -96), (-34, -8)),
                      "G": ((-26, 0), (26, 0))}

    def _draw_seven_seg(self, p, col):
        p.setBrush(QBrush(QColor("#3a0505")))
        p.drawRect(QRectF(-60, -150, 120, 300))
        p.setBrush(Qt.NoBrush)
        p.setFont(QFont("Consolas", 7))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            if pin.name == "COM":
                _lead(p, (x, y), (x, 150))
                continue
            _lead(p, (x, y), (-60, y))
            p.setPen(QPen(QColor("#e7c0c0")))
            p.drawText(QRectF(-58, y - 9, 14, 18), Qt.AlignCenter, pin.name)
            p.setPen(QPen(col, 2))
        for segment, (a, b) in self._SEGMENT_LINES.items():
            lit = self.segments.get(segment, False)
            pen = QPen(QColor("#ff3b30") if lit else QColor("#5a1a14"), 11)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.save()
            p.translate(6, 0)
            p.shear(-0.08, 0)  # slight italic, as on real displays
            _lead(p, a, b)
            p.restore()
        p.setPen(QPen(col, 2))

    def _draw_seven_seg_ca(self, p, col):
        self._draw_seven_seg(p, col)

    def _draw_mcu_placeholder(self, p, col):
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-40, -70, 80, 140), 5, 5)
        p.setBrush(Qt.NoBrush)
        p.setFont(QFont("Consolas", 7))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-40 if x < 0 else 40, y))
            p.drawText(QRectF(-36, y - 7, 32, 14) if x < 0 else QRectF(4, y - 7, 32, 14),
                       (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter, pin.name)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-40, -70, 80, 12), Qt.AlignCenter, "MCU I/O")
        p.drawText(QRectF(-40, -8, 80, 16), Qt.AlignCenter, "PLACEHOLDER")

    def _draw_real_mcu(self, p, col):
        half_width = 40 if self.comp.kind == K.PIC12F629 else 60
        ys = [pin.rel[1] * GRID for pin in self.comp.pins]
        top, bottom = min(ys) - 16, max(ys) + 16
        p.setBrush(QBrush(BODY))
        p.drawRoundedRect(QRectF(-half_width, top, half_width * 2, bottom - top), 4, 4)
        p.setBrush(Qt.NoBrush)
        p.setFont(QFont("Consolas", 8))
        for pin in self.comp.pins:
            x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
            _lead(p, (x, y), (-half_width if x < 0 else half_width, y))
            rect = QRectF(-half_width + 5, y - 9, 33, 18) if x < 0 else QRectF(half_width - 38, y - 9, 33, 18)
            p.drawText(rect, (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter, pin.name)
        # Device identity stays in a dedicated strip above the pin rows.
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(-half_width - 20, top - 18, half_width * 2 + 40, 16),
                   Qt.AlignCenter, chip_name(self.comp).upper())

    # --------------------------------------------------- live interaction
    def mousePressEvent(self, ev):
        sc = self._scene_ref
        if sc.interactive and ev.button() == Qt.LeftButton:
            if sc.operated_under(ev.scenePos(), self) is not None:
                ev.ignore()                     # the click goes on to the part below the label
                return
            if self.comp.kind == K.SWITCH:
                sc.circuit.set_param(self.ref, "closed", not self.comp.params["closed"], record=False)
                ev.accept()
                return
            stays = bool(ev.modifiers() & Qt.ControlModifier)       # for two keys at once, or hands that are needed elsewhere
            if self.comp.kind == K.PIR_SENSOR:
                sc.circuit.set_param(self.ref, "motion", not self.comp.params["motion"], record=False)
                ev.accept()
                return
            if self.comp.kind == K.JOYSTICK and not stays:
                self._drag_stick, self._stick_moved = ev.pos(), False       # dragging moves the stick, a click without it presses the button
                ev.accept()
                return
            if self.comp.kind in (K.PUSHBUTTON, K.ROTARY_ENCODER, K.JOYSTICK):
                sc.circuit.set_param(self.ref, "pressed", not self.comp.params["pressed"] if stays else True, record=False)
                self._release = None if stays else ("pressed", False)
                ev.accept()
                return
            if self.comp.kind == K.LOGIC_STATE:
                sc.circuit.set_param(self.ref, "high", not self.comp.params["high"], record=False)
                ev.accept()
                return
            if self.comp.kind == K.POTENTIOMETER:
                self._drag_pot = True
                self._set_alpha_from(ev.pos())
                ev.accept()
                return
            if self.comp.kind == K.KEYPAD_4X4:
                lx, ly = ev.pos().x(), ev.pos().y()
                col_i = int((lx + 80) // 39)
                row_i = int((ly + 66) // 39)
                if 0 <= row_i < 4 and 0 <= col_i < 4:
                    k = self._KEYPAD_KEYS[row_i][col_i]
                    held = str(self.comp.params.get("pressed_key", "NONE")) == k
                    sc.circuit.set_param(self.ref, "pressed_key", "NONE" if stays and held else k, record=False)
                    self._release = None if stays else ("pressed_key", "NONE")
                    ev.accept()
                    return
            if self.comp.kind == K.DIP_SWITCH_4:
                ly = ev.pos().y()
                idx = int(round((ly / GRID + 3) / 2))
                if 0 <= idx < 4:
                    key = f"s{idx}"
                    sc.circuit.set_param(self.ref, key, not bool(self.comp.params.get(key, False)), record=False)
                    ev.accept()
                    return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._drag_pot:
            self._set_alpha_from(ev.pos())
            ev.accept()
            return
        if self._drag_stick is not None:
            # A click may tremble by a few pixels of the screen, at any magnification.
            self._stick_moved |= (ev.screenPos() - ev.buttonDownScreenPos(Qt.LeftButton)).manhattanLength() > 4
            if self._stick_moved:
                self._set_stick_from(ev.pos())
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def _set_stick_from(self, pos) -> None:
        """40 units of the sheet are the full way; up is positive."""
        x, y = (max(-100, min(100, round(2.5 * way))) for way in (pos.x() - self._drag_stick.x(), self._drag_stick.y() - pos.y()))
        self._scene_ref.circuit.set_params(self.ref, {"x": str(x), "y": str(y)}, record=False)

    def mouseReleaseEvent(self, ev):
        self._drag_pot = False
        if self._drag_stick is not None:
            self._drag_stick = None
            if self._stick_moved:                                       # the stick springs back
                self._scene_ref.circuit.set_params(self.ref, {"x": "0", "y": "0"}, record=False)
            else:
                self._scene_ref.circuit.set_param(self.ref, "pressed", True, record=False)
                self._scene_ref.circuit.set_param(self.ref, "pressed", False, record=False)
        released, self._release = self._release, None
        if released:                                # also when the run has ended meanwhile
            self._scene_ref.circuit.set_param(self.ref, *released, record=False)
        super().mouseReleaseEvent(ev)

    def wheelEvent(self, ev):
        delta = 1 if ev.delta() > 0 else -1
        if self.comp.kind == K.POTENTIOMETER:
            a = min(1.0, max(0.0, round(float(self.comp.params["alpha"]) + delta * 0.05, 4)))
            self._scene_ref.circuit.set_param(self.ref, "alpha", a, record=False)
            ev.accept()
            return
        if self.comp.kind == K.ROTARY_ENCODER and self._scene_ref.interactive:
            now = round(parse_spice_value(self.comp.params["position"]))
            self._scene_ref.circuit.set_param(self.ref, "position", str(now + delta), record=False)
            ev.accept()
            return
        if self.comp.kind == K.TMP36:
            cur = float(self.comp.params.get("temp_c", 25))
            nxt = min(125.0, max(-40.0, round(cur + delta * 5.0, 1)))
            self._scene_ref.circuit.set_param(self.ref, "temp_c", f"{nxt:g}", record=False)
            ev.accept()
            return
        if self.comp.kind == K.LDR:
            cur = float(self.comp.params.get("lux", 100))
            nxt = min(100000.0, max(1.0, round(cur * (1.5 if delta > 0 else 1.0 / 1.5), 1)))
            self._scene_ref.circuit.set_param(self.ref, "lux", f"{nxt:g}", record=False)
            ev.accept()
            return
        if self.comp.kind == K.SERVO_MOTOR:
            cur = float(self.comp.params.get("angle_deg", 90))
            nxt = min(180.0, max(0.0, round(cur + delta * 10.0, 1)))
            self.servo_angle = nxt
            self._scene_ref.circuit.set_param(self.ref, "angle_deg", f"{nxt:g}", record=False)
            ev.accept()
            return
        super().wheelEvent(ev)

    def _set_alpha_from(self, local: QPointF) -> None:
        alpha = min(1.0, max(0.0, (24 - local.y()) / 48.0))
        self._scene_ref.circuit.set_param(self.ref, "alpha", round(alpha, 3), record=False)


def led_level_from_current(i_amps: float) -> float:
    """0 mA -> 0.0, 20 mA -> 1.0, saturating."""
    return 0.0 if not math.isfinite(i_amps) or i_amps <= 0 else min(1.0, i_amps / 0.020)


# A display segment is lit when its LED is forward biased past this (DLED conducts ~1.7 V at 1.6 mA).
SEGMENT_ON_V = 1.0


def lit_segments(comp: ComponentInstance, pin_to_node: dict[str, str], volts: dict[str, float]) -> dict[str, bool]:
    """Segment -> lit, from the captured voltages of a SEVEN_SEG's segment and COM nets."""
    def level(pin: str) -> float:
        node = pin_to_node.get(f"{comp.ref}.{pin}")
        return 0.0 if node == "0" else volts.get(node, math.nan)
    common = level("COM")
    sign = -1 if comp.kind == K.SEVEN_SEG_CA else 1          # common anode: a segment lights when pulled low
    return {s: sign * (level(s) - common) > SEGMENT_ON_V for s in SEGMENTS}


__all__ = ["GRID", "OPERATED", "to_px", "voltage_color", "WireItem", "JunctionDot", "ProbeItem", "ComponentItem",
           "led_level_from_current", "lit_segments", "SEGMENT_ON_V", "math"]
