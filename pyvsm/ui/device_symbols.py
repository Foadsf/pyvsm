"""Drawing of the peripheral parts: a box with its pins, its present state, and the contents of displays."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen

from ..model import ComponentInstance, parse_spice_value
from ..model.parts import part_of

GRID = 20
BODY = QColor("#f8f8e7")
WARNING = QColor("#b3261e")
_FACE = QRectF(-92, -64, 248, 128)          # displays with their pins on the left
_CELL = (12.0, 22.0)                        # one character of a text display
_UNITS = (("address", ""), ("temp_c", " C"), ("thermocouple_c", " C"), ("humidity", " %"), ("pressure_hpa", " hPa"), ("distance_cm", " cm"),
          ("r_ab", " ohm"))


def box_name(comp: ComponentInstance) -> str:
    """What is written on the box of a part that is drawn as one."""
    return comp.params.get("device") or comp.params.get("chip") or part_of(comp.kind).name


def symbol_rect(comp: ComponentInstance) -> QRectF:
    """The space of the symbol without its labels."""
    ys = [pin.rel[1] * GRID for pin in comp.pins]
    screen = "" if "device" in comp.params else part_of(comp.kind).screen
    if screen == "text":
        columns, rows = _size(comp)
        half = max(columns * _CELL[0] / 2 + 18, 252)
        return QRectF(-half, 78 - _text_height(rows), 2 * half, 48 + _text_height(rows))
    if screen:
        face = _face(comp)
        reach = part_of(comp.kind).reach * GRID
        return QRectF(-134, face.top() - 6, max(40 + face.width() + 8, 134 + reach + 12 if reach else 0), face.height() + 12)
    return QRectF(-86, min(ys) - 36, 172, max(ys) - min(ys) + 58)


def summary(comp: ComponentInstance) -> str:
    """What identifies the part while nothing runs."""
    return "  ".join(f"{comp.params[name]}{unit}" for name, unit in _UNITS if name in comp.params)


def draw_device(p: QPainter, comp: ComponentInstance, col: QColor, live: dict | None) -> None:
    screen = "" if "device" in comp.params else part_of(comp.kind).screen
    if not screen:
        _draw_box(p, comp, col)
        return
    shown = live["display"] if live else None
    if screen == "text":
        _draw_text(p, comp, col, shown)
        return
    face = _face(comp)
    p.setBrush(QBrush(QColor("#1b2027")))
    p.drawRoundedRect(face, 6, 6)
    for pin in comp.pins:
        x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
        p.setPen(QPen(col, 2))
        p.drawLine(QPointF(x, y), QPointF(face.left() if x < 0 else face.right(), y))
        p.setFont(QFont("Consolas", 7))
        p.setPen(QPen(QColor("#dfe7ee")))
        p.drawText(QRectF(face.left() + 5 if x < 0 else face.right() - 39, y - 9, 34, 18),
                   (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter, pin.name)
    room = face.adjusted(38, 10, -38 if part_of(comp.kind).reach else -8, -10)
    {"oled": _draw_oled, "digits": _draw_digits, "bars": _draw_bars, "pixels": _draw_pixels, "leds": _draw_leds}[screen](p, comp, room, shown)


def _face(comp: ComponentInstance) -> QRectF:
    ys = [pin.rel[1] * GRID for pin in comp.pins]
    part, wide, high = part_of(comp.kind), _FACE.width(), _FACE.height()
    if part.glass:
        wide, high = 38 + part.glass[0] + (38 if part.reach else 8), max(high, part.glass[1] + 20)
    elif part.screen == "leds":
        wide, columns, rows = 92 + 156, *_strip(comp)
        high = max(high, 20 + 172 / columns * rows)
    return QRectF(_FACE.left(), -high / 2, wide, high).united(QRectF(_FACE.left(), min(ys) - 14, wide, max(ys) - min(ys) + 28))


def _strip(comp: ComponentInstance) -> tuple[int, int]:
    """Columns and rows of the drawing of an LED strip."""
    count, columns = (max(1, min(256, int(parse_spice_value(comp.params[name])))) for name in ("count", "columns"))
    columns = min(columns, count)
    return columns, -(-count // columns)


def _draw_pixels(p: QPainter, comp: ComponentInstance, room: QRectF, shown: tuple | None) -> None:
    wide, high, dark = part_of(comp.kind).glass
    glass = QRectF(room.left(), -high / 2, wide, high)
    if shown is None:
        p.fillRect(glass, QColor(dark))
        return
    columns, rows, rgb = shown[1:]
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(glass, QImage(rgb, columns, rows, 3 * columns, QImage.Format_RGB888))


def _draw_leds(p: QPainter, comp: ComponentInstance, room: QRectF, shown: tuple | None) -> None:
    columns, rows = _strip(comp)
    count = min(columns * rows, max(1, min(256, int(parse_spice_value(comp.params["count"])))))
    colours = shown[1] if shown else bytes(3 * count)
    pitch = min(172 / columns, 44.0)
    left, top = room.center().x() - pitch * columns / 2, -pitch * rows / 2
    for n in range(min(count, len(colours) // 3)):
        r, g, b = (round(255 * (value / 255) ** 0.45) for value in colours[3 * n:3 * n + 3])      # as the eye sees the current
        cell = QRectF(left + n % columns * pitch, top + n // columns * pitch, pitch, pitch)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(QColor("#dfe3e6")))
        p.drawRect(cell.adjusted(0.1 * pitch, 0.1 * pitch, -0.1 * pitch, -0.1 * pitch))
        p.setBrush(QBrush(QColor(r, g, b) if r or g or b else QColor("#4a4f55")))
        p.drawEllipse(cell.center(), 0.32 * pitch, 0.32 * pitch)


def _draw_box(p: QPainter, comp: ComponentInstance, col: QColor, name: str = "") -> None:
    ys = [pin.rel[1] * GRID for pin in comp.pins]
    top, bottom = min(ys) - 34, max(ys) + 14
    p.setBrush(QBrush(BODY))
    p.drawRect(QRectF(-60, top, 120, bottom - top))
    p.setBrush(Qt.NoBrush)
    p.setFont(QFont("Consolas", 7))
    for pin in comp.pins:
        x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
        side = -1 if x < 0 else 1
        p.drawLine(QPointF(x, y), QPointF(60 * side, y))
        font = p.font()
        font.setOverline(pin.name.startswith("/"))                 # active low
        p.setFont(font)
        p.drawText(QRectF(-55 if x < 0 else 0, y - 9, 55, 18), (Qt.AlignLeft if x < 0 else Qt.AlignRight) | Qt.AlignVCenter,
                   pin.name.lstrip("/"))
    p.setFont(QFont("Consolas", 8, QFont.Bold))
    p.drawText(QRectF(-60, top + 3, 120, 18), Qt.AlignCenter, name or box_name(comp))


def _draw_oled(p: QPainter, comp: ComponentInstance, room: QRectF, shown: tuple | None) -> None:
    glass = QRectF(room.left() - 2, room.center().y() - 50, 200, 100)
    p.fillRect(glass, QColor("#02060c"))
    if shown is None:
        p.setPen(QPen(QColor("#4d6b80")))
        p.setFont(QFont("Consolas", 9))
        p.drawText(glass, Qt.AlignCenter, str(comp.params.get("banner", "")).replace("|", "\n"))
        return
    pages = np.frombuffer(shown[1], np.uint8).reshape(8, 1, 128)
    dots = (pages >> np.arange(8, dtype=np.uint8).reshape(1, 8, 1) & 1).reshape(64, 128)
    rgb = np.where(dots[..., None], np.array([120, 225, 255], np.uint8), np.array([2, 6, 12], np.uint8)).astype(np.uint8)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawImage(glass, QImage(rgb.tobytes(), 128, 64, 3 * 128, QImage.Format_RGB888))


_SEGMENTS = (((.14, 0), (.86, 0)), ((1, .06), (1, .44)), ((1, .56), (1, .94)), ((.14, 1), (.86, 1)), ((0, .56), (0, .94)), ((0, .06), (0, .44)),
             ((.14, .5), (.86, .5)))


def _red(level: float) -> QColor:
    """A lit segment at this brightness; the rest is dark red plastic."""
    return QColor(90 + round(165 * level), 26 + round(40 * level), 20 + round(34 * level))


def _draw_digits(p: QPainter, comp: ComponentInstance, room: QRectF, shown: tuple | None) -> None:
    if (shown[0] if shown else comp.params.get("display")) == "matrix":
        side = min(room.width(), room.height())
        step, left, top = side / 8, room.center().x() - side / 2, room.top()
        rows, level = shown[1:] if shown else (bytes(8), 0)
        p.setPen(Qt.NoPen)
        for y, row in enumerate(rows):
            for x in range(8):
                p.setBrush(QBrush(_red(0.4 + 0.6 * level) if row >> 7 - x & 1 else QColor("#3a1512")))
                p.drawEllipse(QPointF(left + (x + .5) * step, top + (y + .5) * step), 0.4 * step, 0.4 * step)
        return
    count = int(comp.params.get("digits", 8))
    digits, level = shown[1:] if shown else (bytes(count), 0)
    pitch = min(room.width() / count, 44.0)
    wide, high = 0.58 * pitch, min(1.25 * pitch, room.height())
    left, top = room.center().x() - pitch * count / 2 + 0.15 * pitch, room.center().y() - high / 2
    for n, code in enumerate(digits):
        for bit, (a, b) in enumerate(_SEGMENTS):
            pen = QPen(_red(0.4 + 0.6 * level) if code >> bit & 1 else QColor("#3a1512"), max(2.5, 0.11 * pitch))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            x = left + n * pitch
            p.drawLine(QPointF(x + a[0] * wide, top + a[1] * high), QPointF(x + b[0] * wide, top + b[1] * high))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(_red(0.4 + 0.6 * level) if code & 0x80 else QColor("#3a1512")))
        p.drawEllipse(QPointF(left + n * pitch + wide + 0.17 * pitch, top + high), 0.07 * pitch, 0.07 * pitch)


def _draw_bars(p: QPainter, comp: ComponentInstance, room: QRectF, shown: tuple | None) -> None:
    levels, first = shown[1:] if shown else (bytes(8), int(float(comp.params["first"])))
    pitch, high = room.width() / len(levels), room.height() - 26
    p.setFont(QFont("Consolas", 7))
    for n, level in enumerate(levels):
        x = room.left() + n * pitch
        p.fillRect(QRectF(x + 3, room.top() + 12, pitch - 6, high), QColor("#0b0e12"))
        p.fillRect(QRectF(x + 3, room.top() + 12 + high * (1 - level / 255), pitch - 6, high * level / 255), QColor("#4cc38a"))
        p.setPen(QPen(QColor("#dfe7ee")))
        p.drawText(QRectF(x - 2, room.top() - 4, pitch + 4, 14), Qt.AlignCenter, str(level))
        p.drawText(QRectF(x - 2, room.bottom() - 12, pitch + 4, 14), Qt.AlignCenter, str(first + n))


# ----------------------------------------------------------------- character displays
def _size(comp: ComponentInstance) -> tuple[int, int]:
    columns, rows = comp.params["size"].split("x")
    return int(columns), int(rows)


def _text_height(rows: int) -> float:
    return rows * _CELL[1] + 42


def character(code: int) -> str:
    """The character set of the ROM A00: ASCII with a yen sign and arrows, then katakana."""
    if 0xA1 <= code <= 0xDE:
        return chr(0xFF61 + code - 0xA1)
    known = {0x5C: "\u00a5", 0x7E: "\u2192", 0x7F: "\u2190", 0xDF: "\u00b0", 0xE0: "\u03b1", 0xE1: "\u00e4", 0xE2: "\u03b2", 0xE4: "\u00b5",
             0xE8: "\u221a", 0xEF: "\u00f6", 0xF2: "\u03b8", 0xF4: "\u03a9", 0xF5: "\u00fc", 0xF6: "\u03a3", 0xF7: "\u03c0", 0xFD: "\u00f7", 0xFF: "\u2588"}
    return known.get(code) or (chr(code) if 0x20 <= code < 0x7E else " ")


def _draw_text(p: QPainter, comp: ComponentInstance, col: QColor, shown: tuple | None) -> None:
    columns, rows = _size(comp)
    rect = symbol_rect(comp)
    board = QRectF(rect.left() + 6, rect.top() + 6, rect.width() - 12, 100 - rect.top() - 6)
    p.setBrush(QBrush(QColor("#1f5c3a")))
    p.drawRoundedRect(board, 5, 5)
    for pin in comp.pins:
        x, y = pin.rel[0] * GRID, pin.rel[1] * GRID
        p.setPen(QPen(col, 2))
        p.drawLine(QPointF(x, y), QPointF(x, 100))
        p.setPen(QPen(QColor("#e8f2ea")))
        p.setFont(QFont("Consolas", 7))
        p.drawText(QRectF(x - 19, 85, 38, 14), Qt.AlignCenter, pin.name)
    wide, high = _CELL
    glass = QRectF(-columns * wide / 2 - 8, board.top() + 6, columns * wide + 16, rows * high + 10)
    lit = shown is not None
    p.setPen(QPen(QColor("#14281b"), 2))
    p.setBrush(QBrush(QColor("#9ccf4e" if lit else "#75934a")))
    p.drawRect(glass)
    text, patterns, cursor = shown[1:] if shown else ([bytes(columns)] * rows, bytes(64), -1)
    ink = QColor("#142b0e")
    p.setFont(QFont("Consolas", 11, QFont.Bold))
    for r, row in enumerate(text):
        for c, code in enumerate(row):
            cell = QRectF(glass.left() + 8 + c * wide, glass.top() + 5 + r * high, wide - 1, high - 2)
            p.fillRect(cell, QColor("#8fc244" if lit else "#6d8a44"))
            if lit and code < 16:                           # a character that the firmware has defined
                dot, tall = cell.width() / 5, cell.height() / 8
                for y, bits in enumerate(patterns[8 * (code & 7):8 * (code & 7) + 8]):
                    for x in range(5):
                        if bits >> 4 - x & 1:
                            p.fillRect(QRectF(cell.left() + x * dot, cell.top() + y * tall, dot, tall), ink)
            elif lit and code != 0x20:
                p.setPen(QPen(ink))
                p.drawText(cell.adjusted(-3, -2, 3, 2), Qt.AlignCenter, character(code))
            if lit and cursor == r * columns + c:
                p.fillRect(QRectF(cell.left(), cell.bottom() - 2, cell.width(), 2), ink)


__all__ = ["character", "draw_device", "summary", "symbol_rect"]