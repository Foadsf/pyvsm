"""Painting of the shapes of `model/drawing.py`, on the sheet and as the symbol of a drawn device."""

from __future__ import annotations

import math

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QImage, QImageReader, QPainter, QPainterPath, QPen, QTransform

from ..model.drawing import arc_angles, control, direction, image_bytes
from .themes import readable, theme_color

GRID = 20
MAX_SIDE = 4096
_DASHES = {"solid": Qt.SolidLine, "dash": Qt.DashLine, "dot": Qt.DotLine, "dashdot": Qt.DashDotLine}
_images: dict[tuple, QImage] = {}


def px(point) -> QPointF:
    return QPointF(point[0] * GRID, point[1] * GRID)


def decode_image(raw: bytes) -> QImage:
    """Decode with Qt, after a look at the size: a small file can hold a huge picture."""
    buffer = QBuffer()
    buffer.setData(QByteArray(raw))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    size = reader.size()
    if not size.isValid() or size.width() > MAX_SIDE or size.height() > MAX_SIDE:
        return QImage()
    return reader.read()


def _image(data: str, mono: bool) -> QImage:
    key = (hash(data), len(data), mono)
    if key not in _images:
        if len(_images) > 64:
            _images.clear()
        picture = decode_image(image_bytes(data))
        if mono and not picture.isNull():
            alpha = picture.hasAlphaChannel()
            gray = picture.convertToFormat(QImage.Format_Grayscale8).convertToFormat(QImage.Format_ARGB32)
            if alpha:
                gray.setAlphaChannel(picture.convertToFormat(QImage.Format_Alpha8))
            picture = gray
        _images[key] = picture
    return _images[key]


def font_of(shape: dict) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(max(1, round(shape["size"] * 1.6)))
    font.setBold(shape["bold"])
    font.setItalic(shape["italic"])
    return font


def path_of(shape: dict) -> QPainterPath:
    """The line of a line, box, circle, arc or closed path, in pixels."""
    kind, pts = shape["type"], shape["pts"]
    path = QPainterPath()
    if kind == "line":
        path.moveTo(px(pts[0]))
        path.lineTo(px(pts[1]))
    elif kind in ("box", "circle", "image"):
        rect = QRectF(px(pts[0]), px(pts[1])).normalized()
        path.addEllipse(rect) if kind == "circle" else path.addRect(rect)
    elif kind == "arc":
        arc = arc_angles(*pts)
        path.moveTo(px(pts[0]))
        if arc is None:
            path.lineTo(px(pts[1]))
            path.lineTo(px(pts[2]))
        else:
            x, y, r, start, sweep = arc
            path.arcTo(QRectF((x - r) * GRID, (y - r) * GRID, 2 * r * GRID, 2 * r * GRID), -start, -sweep)
    elif kind == "path":
        path.moveTo(px(pts[0]))
        for index, a in enumerate(pts):
            b, via = pts[(index + 1) % len(pts)], shape["via"][index]
            if via is None:
                path.lineTo(px(b))
            else:
                path.quadTo(px(control(a, via, b)), px(b))
        path.closeSubpath()
    return path


def upright(p: QPainter, anchor: QPointF, angle: int) -> bool:
    """Set the painter to write at `anchor` along `angle` of the shape, never upside down or in mirror writing.
    Returns True when the text had to be turned round, so that left and right change places."""
    t = p.worldTransform()
    origin = t.map(anchor)
    d = direction(angle)
    along = t.map(anchor + QPointF(*d)) - origin
    scale = math.hypot(along.x(), along.y()) or 1.0
    turn = math.degrees(math.atan2(along.y(), along.x()))
    flipped = not -90.5 < turn <= 89.5
    if flipped:
        turn += 180
    p.setWorldTransform(QTransform().translate(origin.x(), origin.y()).rotate(turn).scale(scale, scale))
    return flipped


def _text(p: QPainter, shape: dict, ink: QColor) -> None:
    p.save()
    align = shape["align"]
    if upright(p, px(shape["pts"][0]), shape["angle"]):
        align = {"left": "right", "right": "left"}.get(align, align)
    font = font_of(shape)
    p.setFont(font)
    p.setPen(QPen(ink))
    metrics = QFontMetricsF(font)
    lines = shape["text"].split("\n")
    top = -metrics.height() * len(lines) / 2
    for index, line in enumerate(lines):
        width = metrics.horizontalAdvance(line)
        x = {"left": 0.0, "center": -width / 2, "right": -width}[align]
        p.drawText(QPointF(x, top + index * metrics.height() + metrics.ascent()), line)
    p.restore()


def text_rect(shape: dict) -> QRectF:
    """Where a text is on the sheet."""
    metrics = QFontMetricsF(font_of(shape))
    lines = shape["text"].split("\n")
    width = max(metrics.horizontalAdvance(line) for line in lines)
    height = metrics.height() * len(lines)
    x = {"left": 0.0, "center": -width / 2, "right": -width}[shape["align"]]
    rect = QRectF(x, -height / 2, width, height)
    if shape["angle"] == 90:        # as `upright` turns it
        rect = QTransform().rotate(-90).rotate(180).mapRect(rect)
    elif shape["angle"] == 270:
        rect = QTransform().rotate(-90).mapRect(rect)
    elif shape["angle"] == 180:
        rect = QRectF(-rect.right(), rect.top(), rect.width(), rect.height())
    return rect.translated(px(shape["pts"][0]))


def paint_pin(p: QPainter, shape: dict, ink: QColor, labels: QColor) -> None:
    at, d = px(shape["pts"][0]), QPointF(*direction(shape["dir"]))
    length = shape["length"] * GRID
    end = at - d * length                       # where the pin meets the body
    p.setPen(QPen(ink, 2))
    p.setBrush(Qt.NoBrush)
    normal = QPointF(-d.y(), d.x())
    if shape["inverted"] and length:
        p.drawLine(at, end + d * 8)
        p.drawEllipse(end + d * 4, 4, 4)
    elif length:
        p.drawLine(at, end)
    if shape["clock"]:
        p.drawPolyline([end + normal * 6, end - d * 9, end - normal * 6])
    p.save()                                    # name inside the body, number over the lead
    flipped = upright(p, end - d * (12 if shape["clock"] else 5), shape["dir"])
    font = QFont("Consolas")
    font.setPixelSize(11)
    p.setFont(font)
    p.setPen(QPen(labels))
    if shape["name"]:
        # +x of this system points away from the body unless it was turned round
        p.drawText(QRectF(0 if flipped else -200, -10, 200, 20),
                   (Qt.AlignLeft if flipped else Qt.AlignRight) | Qt.AlignVCenter, shape["name"])
    p.restore()
    if shape["number"] and length:
        p.save()
        upright(p, (at + end) / 2, shape["dir"])
        font.setPixelSize(9)
        p.setFont(font)
        p.setPen(QPen(labels))
        p.drawText(QRectF(-30, -14, 60, 12), Qt.AlignCenter, shape["number"])
        p.restore()


def paint_shape(p: QPainter, shape: dict, selected: QColor | None = None, mono: bool = False) -> None:
    ink = selected or theme_color("ink")
    kind = shape["type"]
    if kind == "pin":
        paint_pin(p, shape, ink, selected or theme_color("label"))
        return
    background = theme_color("canvas_bg")
    color = shape.get("color")
    if color and not selected and not mono:
        ink = QColor(color)
        if ink == QColor("#000000") or ink == QColor("#ffffff"):
            ink = readable(ink, background, 3.0)        # black on a dark sheet would vanish
    if kind == "text":
        _text(p, shape, ink)
        return
    if kind == "image":
        rect = QRectF(px(shape["pts"][0]), px(shape["pts"][1])).normalized()
        picture = _image(shape["data"], mono)
        if picture.isNull():
            p.setPen(QPen(ink, 1, Qt.DashLine))
            p.drawRect(rect)
            p.drawText(rect, Qt.AlignCenter, "picture")
            return
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.translate(rect.center())
        p.rotate(shape["angle"])
        if shape["flip"]:
            p.scale(-1, 1)
        wide, high = (rect.height(), rect.width()) if shape["angle"] % 180 else (rect.width(), rect.height())
        p.drawImage(QRectF(-wide / 2, -high / 2, wide, high), picture)
        p.restore()
        if selected:
            p.setPen(QPen(ink, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(rect)
        return
    pen = QPen(ink, shape["width"], _DASHES[shape["dash"]], Qt.RoundCap, Qt.RoundJoin)
    if not shape["width"]:
        pen = QPen(Qt.NoPen) if shape["fill"] and not selected else QPen(ink, 0)
    p.setPen(pen)
    fill = shape["fill"]
    if fill:
        if mono:
            brush = QColor("#ffffff") if fill == "sheet" or QColor(fill).lightness() > 128 else QColor("#000000")
        else:
            brush = theme_color("body") if fill == "sheet" else QColor(fill)
        p.setBrush(QBrush(brush))
    else:
        p.setBrush(Qt.NoBrush)
    p.drawPath(path_of(shape))
