"""Symbols of the analog parts that are chosen by part number. Coordinates are pixels from the part origin."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF

from ..model import ComponentInstance, ComponentKind as K
from . import device_symbols

GRID = 20
_ON = QColor("#ff3b30")


def _line(p: QPainter, *points) -> None:
    p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))


def _filled(p: QPainter, col: QColor, *points) -> None:
    p.setBrush(QBrush(col))
    p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
    p.setBrush(Qt.NoBrush)


def _outline(p: QPainter, *points) -> None:
    p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))


def _text(p: QPainter, x: float, y: float, text: str, size: int = 7) -> None:
    p.setFont(QFont("Consolas", size, QFont.Bold))
    p.drawText(QRectF(x - 24, y - 8, 48, 16), Qt.AlignCenter, text)


def _leads(p: QPainter, half: float) -> None:
    _line(p, (-40, 0), (-half, 0))
    _line(p, (half, 0), (40, 0))


def _jfet(p, item, col):
    _line(p, (-40, 0), (-6, 0))
    _line(p, (-6, -16), (-6, 16))
    _line(p, (-6, -10), (40, -10), (40, -40))
    _line(p, (-6, 10), (40, 10), (40, 40))
    if item.comp.kind == K.NJFET:
        _filled(p, col, (-7, 0), (-18, -4), (-18, 4))
    else:
        _filled(p, col, (-24, 0), (-13, -4), (-13, 4))
    p.drawEllipse(QPointF(8, 0), 26, 26)


def _igbt(p, item, col):
    _line(p, (-40, 0), (-13, 0))
    _line(p, (-13, -13), (-13, 13))
    _line(p, (-6, -15), (-6, 15))
    _line(p, (-6, -7), (40, -40))
    _line(p, (-6, 7), (40, 40))
    _filled(p, col, (40, 40), (27, 37), (33, 28))
    p.drawEllipse(QPointF(8, 0), 26, 26)


def _scr(p, item, col):
    _leads(p, 9)
    _outline(p, (-9, -10), (-9, 10), (9, 0))
    _line(p, (9, -10), (9, 10))
    _line(p, (9, 7), (22, 24), (40, 40))
    _text(p, -30, -10, "A")


def _bidirectional(p, gate: bool):
    _leads(p, 8)
    _line(p, (-8, -16), (-8, 16))
    _line(p, (8, -16), (8, 16))
    _outline(p, (-8, -15), (-8, -1), (8, -8))
    _outline(p, (8, 1), (8, 15), (-8, 8))
    if gate:
        _line(p, (8, 12), (22, 26), (40, 40))


def _triac(p, item, col):
    _bidirectional(p, True)
    _text(p, -30, -10, "MT2")


def _diac(p, item, col):
    _bidirectional(p, False)


def _bridge(p, item, col):
    _line(p, (0, -60), (0, -36))
    _line(p, (0, 36), (0, 60))
    _line(p, (-60, 0), (-36, 0))
    _line(p, (36, 0), (60, 0))
    _outline(p, (0, -36), (36, 0), (0, 36), (-36, 0))
    # One diode on each side of the diamond, all pointing from "-" toward "+".
    for x, y, ux, uy in ((18, -18, .707, .707), (18, 18, .707, -.707), (-18, -18, .707, -.707), (-18, 18, .707, .707)):
        a, b = (x - 6 * ux, y - 6 * uy), (x + 6 * ux, y + 6 * uy)
        _filled(p, col, (a[0] - 5 * uy, a[1] + 5 * ux), (a[0] + 5 * uy, a[1] - 5 * ux), b)
        _line(p, (b[0] - 5 * uy, b[1] + 5 * ux), (b[0] + 5 * uy, b[1] - 5 * ux))
    for x, y, text in ((13, -50, "~"), (13, 50, "~"), (48, -10, "+"), (-48, -10, "-")):
        _text(p, x, y, text, 10)


def _regulator(p, item, col):
    p.setBrush(QBrush(device_symbols.BODY))
    p.drawRect(QRectF(-46, -26, 92, 52))
    p.setBrush(Qt.NoBrush)
    _line(p, (-80, 0), (-46, 0))
    _line(p, (46, 0), (80, 0))
    _line(p, (0, 26), (0, 60))
    p.setPen(QPen(col))
    part = item.comp.params.get("part", "")
    adjustable = part.startswith(("LM317", "LM337"))
    _text(p, -30, -2, "IN", 8)
    _text(p, 29, -2, "OUT", 8)
    _text(p, 0, 16, "ADJ" if adjustable else "GND")


def _shunt_ref(p, item, col):
    _line(p, (0, -40), (0, -9))
    _line(p, (0, 9), (0, 40))
    _outline(p, (-10, 9), (10, 9), (0, -9))
    _line(p, (-14, -5), (-10, -9), (10, -9), (14, -13))
    _line(p, (-40, 0), (-5, 0))


def _comparator(p, item, col):
    _outline(p, (-30, -34), (-30, 34), (36, 0))
    for a, b in (((-40, -20), (-30, -20)), ((-40, 20), (-30, 20)), ((36, 0), (40, 0)), ((0, -40), (0, -18)), ((0, 40), (0, 18))):
        _line(p, a, b)
    _text(p, -21, -20, "+", 9)
    _text(p, -21, 20, "-", 9)
    _line(p, (-12, 7), (-2, 7), (-2, -7), (8, -7))


def _inamp(p, item, col):
    _outline(p, (-46, -76), (-46, 76), (62, 0))
    for y, name in ((-60, "-"), (-20, "RG"), (20, "RG"), (60, "+")):
        _line(p, (-80, y), (-46, y))
        _text(p, -32 if name == "RG" else -36, y, name, 9 if name != "RG" else 7)
    _line(p, (62, 0), (80, 0))
    _line(p, (0, -60), (0, -42))
    _line(p, (0, 60), (0, 42))
    _line(p, (40, 60), (40, 15))
    _text(p, 40, 70, "REF")


def _multiplier(p, item, col):
    device_symbols._draw_box(p, item.comp, col, "MULT")


def _timer555(p, item, col):
    p.setBrush(QBrush(device_symbols.BODY))
    p.drawRect(QRectF(-56, -56, 112, 112))
    p.setBrush(Qt.NoBrush)
    for pin in item.comp.pins:
        x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
        edge = (max(-56, min(56, x)), max(-56, min(56, y)))
        p.setPen(QPen(col, 2))
        _line(p, (x, y), edge)
        p.setPen(QPen(col))
        inward = (edge[0] - (24 if x >= 56 else -24 if x <= -56 else 0), edge[1] - (10 if y >= 56 else -10 if y <= -56 else 0))
        if x <= -56 and y < 0:
            inward = (inward[0], inward[1] + 8)                     # below the label of RESET
        _text(p, inward[0], inward[1], pin.name)
    p.setPen(QPen(col))
    _text(p, 6, 12, "555", 11)


def _relay(p, item, col):
    p.drawRect(QRectF(-52, -14, 24, 28))
    _line(p, (-80, -40), (-40, -40), (-40, -14))
    _line(p, (-80, 40), (-40, 40), (-40, 14))
    _line(p, (-52, 8), (-28, -8))
    pins = {pin.name: (pin.rel[0] * GRID, pin.rel[1] * GRID) for pin in item.comp.pins}
    p.setPen(QPen(col, 1, Qt.DashLine))
    p.drawLine(QPointF(-28, 0), QPointF(20, 0))
    p.setPen(QPen(col, 2))
    for pole in ("", "1", "2"):
        common = pins.get("COM" + pole)
        if common is None:
            continue
        x, y = 20, common[1]
        _line(p, common, (x, y))
        ends = {}
        for name in ("NO", "NC"):
            at = pins.get(name + pole)
            if at is not None:
                ends[name] = (42, at[1] if at[1] != y else y - 12)
                _line(p, at, (56, at[1]), (56, ends[name][1]), ends[name])
                p.drawEllipse(QPointF(*ends[name]), 2.5, 2.5)
        closed = "NO" if item.relay_energized else "NC"
        target = ends.get(closed, (40, y + 10 if closed == "NC" else y - 10))
        p.drawEllipse(QPointF(x, y), 2.5, 2.5)
        _line(p, (x, y), target)


def _lamp(p, item, col):
    if item.led_level > 0.02:
        glow = QColor("#ffd86b")
        glow.setAlphaF(min(1.0, 0.1 + 0.8 * item.led_level))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(0, 0), 14 + 14 * item.led_level, 14 + 14 * item.led_level)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(col, 2))
    _leads(p, 15)
    p.drawEllipse(QPointF(0, 0), 15, 15)
    _line(p, (-10.6, -10.6), (10.6, 10.6))
    _line(p, (-10.6, 10.6), (10.6, -10.6))


def _fuse(p, item, col):
    _leads(p, 18)
    p.drawRect(QRectF(-18, -7, 36, 14))
    if item.relay_energized:                    # blown
        p.setPen(QPen(_ON, 2))
        _line(p, (-18, 0), (-6, 0), (-2, -5))
        _line(p, (2, 5), (6, 0), (18, 0))
    else:
        _line(p, (-18, 0), (18, 0))


def _resistive(p, mark: str) -> None:
    _leads(p, 16)
    p.drawRect(QRectF(-16, -7, 32, 14))
    _line(p, (-18, 14), (-8, 14), (16, -14))
    _text(p, 14, 15, mark)


def _varistor(p, item, col):
    _resistive(p, "U")


def _ntc(p, item, col):
    _resistive(p, "-t\u00b0")


def _ptc(p, item, col):
    _resistive(p, "+t\u00b0")


def _crystal(p, item, col):
    _leads(p, 10)
    _line(p, (-10, -11), (-10, 11))
    _line(p, (10, -11), (10, 11))
    p.drawRect(QRectF(-4, -13, 8, 26))


def _tline(p, item, col):
    for y in (-20, 20):
        _line(p, (-60, y), (-36, y))
        _line(p, (36, y), (60, y))
    p.drawRoundedRect(QRectF(-36, -28, 72, 56), 10, 10)
    _line(p, (-36, -20), (36, -20))
    _line(p, (-36, 20), (36, 20))
    _text(p, 0, -6, f"{item.comp.params.get('z0', '')} \u03a9")
    _text(p, 0, 8, f"{item.comp.params.get('delay', '')}s")


def _box(p, item, col):
    device_symbols._draw_box(p, item.comp, col, item.comp.params.get("part", item.comp.kind.value))


def _two(width: float = 40, height: float = 24) -> QRectF:
    return QRectF(-width - 6, -height, 2 * width + 12, 2 * height)


# kind: (how to draw it, space of the symbol without labels)
SYMBOLS = {
    K.NJFET: (_jfet, QRectF(-46, -46, 92, 92)), K.PJFET: (_jfet, QRectF(-46, -46, 92, 92)), K.IGBT: (_igbt, QRectF(-46, -46, 92, 92)),
    K.SCR: (_scr, QRectF(-46, -26, 92, 70)), K.TRIAC: (_triac, QRectF(-46, -26, 92, 70)), K.DIAC: (_diac, _two()),
    K.BRIDGE: (_bridge, QRectF(-66, -66, 132, 132)), K.REGULATOR: (_regulator, QRectF(-84, -32, 168, 108)),
    K.SHUNT_REF: (_shunt_ref, QRectF(-46, -46, 66, 92)), K.COMPARATOR: (_comparator, QRectF(-46, -46, 92, 92)),
    K.INAMP: (_inamp, QRectF(-86, -82, 172, 164)), K.MULTIPLIER: (_multiplier, QRectF(-86, -116, 172, 216)),
    K.TIMER555: (_timer555, QRectF(-86, -86, 172, 172)), K.RELAY: (_relay, QRectF(-86, -92, 172, 184)),
    K.DRIVER_ARRAY: (_box, QRectF(-86, -196, 172, 388)), K.LM35: (_box, QRectF(-86, -76, 172, 134)),
    K.LAMP: (_lamp, _two(40, 30)), K.FUSE: (_fuse, _two()), K.VARISTOR: (_varistor, _two()), K.NTC: (_ntc, _two()),
    K.PTC: (_ptc, _two()), K.CRYSTAL: (_crystal, _two()), K.TLINE: (_tline, QRectF(-66, -34, 132, 68)),
}


def draw(p: QPainter, item, col: QColor) -> None:
    SYMBOLS[item.comp.kind][0](p, item, col)


def rect(comp: ComponentInstance) -> QRectF:
    return QRectF(SYMBOLS[comp.kind][1])
