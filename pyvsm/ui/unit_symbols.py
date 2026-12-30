"""The symbols of the units of a logic chip: gates as the gate parts are drawn, the others as a box."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen

from ..model import packages
from . import device_symbols

GRID = 20


def _px(pin) -> tuple[float, float]:
    return pin.rel[0] * GRID, pin.rel[1] * GRID


def body(comp) -> QRectF:
    """The body of a unit of a logic chip, without its leads."""
    sides = [_px(p)[1] for p in comp.pins if p.rel[0]]
    if packages.gate_shape(comp.params["device"]):
        half = max([26] + [abs(_px(p)[1]) + 10 for p in comp.pins if p.rel[0] < 0])
        return QRectF(-34, -half, 62, 2 * half)
    top = min(sides) - 34
    return QRectF(-60, top, 120, max(sides) + 14 - top)


def rect(comp) -> QRectF:
    """The space of the symbol with its leads, without reference and value."""
    area = body(comp)
    for x, y in map(_px, comp.pins):
        area = area.united(QRectF(x - 4, y - 4, 8, 8))
    return area


def draw(p: QPainter, comp, col: QColor) -> None:
    device = comp.params["device"]
    shape, frame = packages.gate_shape(device), body(comp)
    supply = packages.supply_pin_names(comp.kind, comp.params)
    p.setBrush(QBrush(device_symbols.BODY))           # follows the theme
    if shape:
        p.drawRoundedRect(frame, 6, 6)
    else:
        p.drawRect(frame)
    p.setBrush(Qt.NoBrush)
    small = QFont("Consolas", 7)
    for pin in comp.pins:
        x, y = _px(pin)
        p.setPen(QPen(col, 2))
        if pin.name in supply:                              # from above or below, named beside the pin
            edge = frame.top() if y < 0 else frame.bottom()
            p.drawLine(QPointF(x, y), QPointF(x, edge))
            p.setFont(small)
            net = packages.supply_nets(comp)[pin.name == supply[1]]
            p.drawText(QPointF(x + 5, y + (4 if y < 0 else 2)), net)
        elif shape:
            if not x:                                       # the output enable enters from above
                p.drawLine(QPointF(x, y), QPointF(x, frame.top()))
                if pin.name.startswith("/"):
                    p.drawEllipse(QPointF(x, frame.top() - 4), 4, 4)
            elif x < 0:
                p.drawLine(QPointF(x, y), QPointF(frame.left(), y))
            elif shape[1]:
                p.drawEllipse(QPointF(frame.right() + 5, y), 5, 5)
                p.drawLine(QPointF(frame.right() + 10, y), QPointF(x, y))
            else:
                p.drawLine(QPointF(frame.right(), y), QPointF(x, y))
        else:
            edge = frame.left() if x < 0 else frame.right()
            label = packages.pin_label(pin.name)
            p.drawLine(QPointF(x, y), QPointF(edge, y))
            font = QFont(small)
            font.setOverline(label.startswith("/"))         # active low
            p.setFont(font)
            p.drawText(QRectF(-55 if x < 0 else 0, y - 9, 55, 18), (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter,
                       label.lstrip("/"))
    p.setPen(QPen(col, 2))
    if shape:
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(frame, Qt.AlignCenter, shape[0])
        if shape[2]:                                        # hysteresis: a Schmitt-trigger input
            p.setPen(QPen(col, 1))
            p.drawPolyline([QPointF(-10, 16), QPointF(-2, 16), QPointF(-2, 9), QPointF(8, 9)])
            p.drawPolyline([QPointF(-2, 16), QPointF(2, 16), QPointF(2, 9)])
    else:
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(QRectF(frame.left(), frame.top() + 3, frame.width(), 18), Qt.AlignCenter, device)


__all__ = ["body", "draw", "rect"]
