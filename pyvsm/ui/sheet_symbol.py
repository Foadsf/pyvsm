"""The picture of a sheet symbol."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QFont, QPainter, QPen, QPolygonF

from ..model import hierarchy
from ..model.buses import is_bus_label
from . import themes

GRID = 20
BUS_WIDTH = 7          # of a bus line, also in `buses.py`


def values_text(comp) -> str:
    text = str(comp.params.get("values", "none"))
    return "" if text == "none" else text.replace(";", ", ")


def draw_sheet_symbol(p: QPainter, comp, ink, selected) -> None:
    """A rectangle with its name above, its circuit below and a flag for each port."""
    width, height = (n * GRID for n in hierarchy.size(comp.params))
    body = themes.theme_color("body")
    accent = themes.theme_color("accent")
    p.setPen(QPen(accent if selected else ink, 3))
    p.setBrush(QBrush(body))
    p.drawRect(QRectF(0, 0, width, height))
    label = themes.readable(themes.theme_color("label"), themes.theme_color("canvas_bg"))
    p.setFont(QFont("Consolas", 10, QFont.Bold))
    p.setPen(QPen(label))
    p.drawText(QPointF(0, -8), comp.ref)
    p.setFont(QFont("Consolas", 8))
    p.drawText(QPointF(0, height + 16), hierarchy.circuit_of(comp.params))
    if own := values_text(comp):                        # what this instance sets, under the circuit name
        p.drawText(QPointF(0, height + 30), own)
    text = themes.readable(ink, body)
    for port in hierarchy.parse_ports(comp.params.get("ports", "")):
        x, y = hierarchy.port_point(port, width // GRID, height // GRID)
        x, y = x * GRID, y * GRID
        bus = is_bus_label(port.name)
        p.save()
        p.translate(x, y)
        p.rotate({"L": 0, "R": 180, "T": 90, "B": 270}[port.side])       # +x now points into the symbol
        p.setPen(QPen(label if bus else ink, BUS_WIDTH - 3 if bus else 2))
        p.setBrush(QBrush(body))
        shape = {"in": ((0, -6), (8, -6), (15, 0), (8, 6), (0, 6)),
                 "out": ((0, 0), (7, -6), (15, -6), (15, 6), (7, 6)),
                 "bidir": ((0, 0), (7, -6), (14, 0), (7, 6))}[port.direction]
        p.drawPolygon(QPolygonF([QPointF(*at) for at in shape]))
        p.restore()
        p.setPen(QPen(text))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        room = max(20, width / (2 if port.side in "LR" else 3) - 22)
        name = p.fontMetrics().elidedText(port.name, Qt.ElideRight, int(width - 24 if port.side in "TB" else room))
        if port.side == "L":
            p.drawText(QRectF(x + 20, y - 9, room, 18), Qt.AlignLeft | Qt.AlignVCenter, name)
        elif port.side == "R":
            p.drawText(QRectF(x - 20 - room, y - 9, room, 18), Qt.AlignRight | Qt.AlignVCenter, name)
        else:
            top = y + 18 if port.side == "T" else y - 34
            p.drawText(QRectF(x - 50, top, 100, 16), Qt.AlignCenter, name)
