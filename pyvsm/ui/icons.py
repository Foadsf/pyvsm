"""Small original vector toolbar icons; no vendor artwork."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


def tool_icon(name: str) -> QIcon:
    pix = QPixmap(24, 24)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    color = QColor({"run": "#278743", "pause": "#b1841d", "stop": "#b53b35"}.get(name, "#35546e"))
    p.setPen(QPen(color, 1.7))
    p.setBrush(color)
    if name in ("run", "step"):
        p.drawPolygon(QPolygonF([QPointF(6, 4), QPointF(6, 20), QPointF(18, 12)]))
        if name == "step":
            p.drawRect(19, 4, 2, 16)
    elif name == "pause":
        p.drawRect(5, 4, 4, 16)
        p.drawRect(15, 4, 4, 16)
    elif name == "stop":
        p.drawRect(5, 5, 14, 14)
    elif name == "select":
        p.drawPolygon(QPolygonF([QPointF(5, 3), QPointF(5, 19), QPointF(10, 15), QPointF(14, 22),
                                 QPointF(17, 20), QPointF(13, 13), QPointF(20, 13)]))
    elif name == "probe":
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(3, 14, 5, 5)
        p.drawLine(7, 15, 17, 5)
        p.drawText(QRectF(12, 1, 12, 12), Qt.AlignCenter, "V")
    elif name == "ground":
        p.drawLine(12, 3, 12, 10)
        for y, half in ((11, 9), (15, 6), (19, 3)):
            p.drawLine(12-half, y, 12+half, y)
    elif name == "device":
        p.setBrush(Qt.NoBrush)
        p.drawRect(7, 5, 10, 14)
        for y in (7, 12, 17):
            p.drawLine(3, y, 7, y)
            p.drawLine(17, y, 21, y)
    p.end()
    return QIcon(pix)
