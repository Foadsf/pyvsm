"""2D graphics of a sheet and of a symbol: lines, boxes, circles, arcs, closed paths, texts, images and pins. No Qt.

A shape is a plain dictionary with coordinates in grid units. Shapes are never changed in place: every change
makes a new dictionary, so undo snapshots can share them."""

from __future__ import annotations

import base64
import binascii
import math
import re
from typing import Any, Iterable

TYPES = ("line", "box", "circle", "arc", "path", "text", "image", "pin")
DASHES = ("solid", "dash", "dot", "dashdot")
ALIGNS = ("left", "center", "right")
PIN_TYPES = ("passive", "input", "output", "bidirectional", "tristate", "open collector", "power", "not connected")

MAX_SHAPES = 20_000
MAX_POINTS = 2_000
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_TEXT = 4_000
_LIMIT = 100_000.0                  # no coordinate of a real sheet comes near this
_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
_IMAGE_HEADS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"BM", b"GIF87a", b"GIF89a")
_NEEDS = {"line": 2, "box": 2, "circle": 2, "arc": 3, "image": 2, "text": 1, "pin": 1}


def _number(value: Any, low: float, high: float, name: str) -> float:
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f"drawing: {name} must be between {low:g} and {high:g}")
    number = round(number, 3)
    return int(number) if number.is_integer() else number


def _point(value: Any) -> list:
    x, y = value
    return [_number(x, -_LIMIT, _LIMIT, "coordinate"), _number(y, -_LIMIT, _LIMIT, "coordinate")]


def image_bytes(data: str) -> bytes:
    """The picture inside an image shape; only the usual raster formats, which Qt decodes without opening anything."""
    if not isinstance(data, str) or len(data) > MAX_IMAGE_BYTES * 4 // 3 + 4:
        raise ValueError(f"image: the file may have {MAX_IMAGE_BYTES // 1024 // 1024} MB at most")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("image: the data of the picture is damaged") from None
    if not raw.startswith(_IMAGE_HEADS):
        raise ValueError("image: only PNG, JPEG, BMP and GIF pictures can be embedded")
    return raw


def clean_shape(shape: Any) -> dict:
    """A checked copy with all fields of its type, or ValueError, whatever the file held."""
    try:
        return _cleaned(shape)
    except (TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(f"drawing: damaged shape ({exc})") from None


def _cleaned(shape: Any) -> dict:
    if not isinstance(shape, dict) or shape.get("type") not in TYPES:
        raise ValueError("drawing: unknown shape")
    kind = shape["type"]
    points = shape.get("pts")
    if not isinstance(points, list) or len(points) > MAX_POINTS or len(points) != _NEEDS.get(kind, len(points)) \
            or (kind == "path" and len(points) < 2):
        raise ValueError(f"drawing: wrong number of points for a {kind}")
    out: dict[str, Any] = {"type": kind, "pts": [_point(p) for p in points]}
    if "id" in shape:
        out["id"] = str(shape["id"])[:32]
    if shape.get("front"):
        out["front"] = True
    if kind not in ("image", "pin"):
        for key in ("color", "fill"):
            value = str(shape.get(key, ""))
            if value and not (_COLOR.fullmatch(value) or key == "fill" and value == "sheet"):
                raise ValueError(f"drawing: {key} must be #rrggbb")
            out[key] = value
        out["width"] = _number(shape.get("width", 2), 0, 40, "line width")
        out["dash"] = shape.get("dash", "solid")
        if out["dash"] not in DASHES:
            raise ValueError("drawing: unknown dash pattern")
    if kind == "path":
        via = shape.get("via") or [None] * len(points)
        if len(via) != len(points):
            raise ValueError("drawing: one curve point per segment")
        out["via"] = [None if p is None else _point(p) for p in via]
    elif kind == "text":
        text = str(shape.get("text", ""))
        if not text.strip() or len(text) > MAX_TEXT:
            raise ValueError(f"drawing: a text needs 1 to {MAX_TEXT} characters")
        out.update(text=text, size=_number(shape.get("size", 10), 4, 200, "text size"), bold=bool(shape.get("bold")),
                   italic=bool(shape.get("italic")), align=shape.get("align", "left"),
                   angle=int(shape.get("angle", 0)) % 360 // 90 * 90)
        if out["align"] not in ALIGNS:
            raise ValueError("drawing: unknown alignment")
    elif kind == "image":
        image_bytes(shape.get("data", ""))
        out.update(data=shape["data"], angle=int(shape.get("angle", 0)) % 360 // 90 * 90, flip=bool(shape.get("flip")))
    elif kind == "pin":
        out["pts"] = [[round(v) for v in out["pts"][0]]]        # wires only reach whole grid points
        out.update(name=str(shape.get("name", "")).strip()[:64], number=str(shape.get("number", "")).strip()[:16],
                   etype=shape.get("etype", "passive"), dir=int(shape.get("dir", 180)) % 360 // 90 * 90,
                   length=int(_number(shape.get("length", 1), 0, 20, "pin length")),
                   inverted=bool(shape.get("inverted")), clock=bool(shape.get("clock")))
        if out["etype"] not in PIN_TYPES:
            raise ValueError("drawing: unknown electrical type of a pin")
        if shape.get("device"):
            out["device"] = str(shape["device"])[:96]
    return out


def clean_shapes(shapes: Iterable) -> list[dict]:
    if not isinstance(shapes, (list, tuple)):
        raise ValueError("drawing: damaged list of shapes")
    if len(shapes) > MAX_SHAPES:
        raise ValueError(f"drawing: more than {MAX_SHAPES} shapes")
    return [clean_shape(s) for s in shapes]


# ------------------------------------------------------------------ sheet sizes
MM_PER_GRID = 2.54
SHEET_SIZES = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841)}


def sheet_size_mm(size: str) -> tuple[float, float] | None:
    """Width and height of "A4".."A0" (landscape) or of "420x297" in millimetres."""
    text = str(size).strip()
    if text.upper() in SHEET_SIZES:
        return SHEET_SIZES[text.upper()]
    match = re.fullmatch(r"(\d{2,4}(?:\.\d+)?)\s*[xX]\s*(\d{2,4}(?:\.\d+)?)", text)
    if not match:
        return None
    width, height = float(match[1]), float(match[2])
    return (width, height) if 50 <= width <= 2000 and 50 <= height <= 2000 else None


def sheet_frame(info: dict) -> tuple[float, float, float, float] | None:
    """Left, top, width and height of the page in grid units, when the sheet has a fixed frame."""
    size = sheet_size_mm(info.get("size", ""))
    try:
        x, y = (float(v) for v in str(info.get("frame", "")).split(","))
    except ValueError:
        return None
    if size is None or not (abs(x) <= _LIMIT and abs(y) <= _LIMIT):
        return None
    return x, y, size[0] / MM_PER_GRID, size[1] / MM_PER_GRID


# ------------------------------------------------------------------ geometry
def direction(angle: int) -> tuple[int, int]:
    """Unit vector of a screen angle: 0 right, 90 down, 180 left, 270 up."""
    return ((1, 0), (0, 1), (-1, 0), (0, -1))[angle // 90 % 4]


def mapped(shape: dict, fn) -> dict:
    """The shape with every point moved by `fn(x, y)`."""
    def point(p):
        return [round(v, 3) for v in fn(*p)]
    out = {**shape, "pts": [point(p) for p in shape["pts"]]}
    if "via" in shape:
        out["via"] = [None if p is None else point(p) for p in shape["via"]]
    return out


def moved(shape: dict, dx: float, dy: float) -> dict:
    return mapped(shape, lambda x, y: (x + dx, y + dy)) if dx or dy else shape


def rotated(shape: dict, centre: tuple[float, float]) -> dict:
    """A quarter turn clockwise on the screen."""
    cx, cy = centre
    out = mapped(shape, lambda x, y: (cx - (y - cy), cy + (x - cx)))
    if shape["type"] == "pin":
        out["dir"] = (shape["dir"] + 90) % 360
    elif "angle" in shape:
        out["angle"] = (shape["angle"] + 90) % 360
    return out


def mirrored(shape: dict, axis: str, centre: tuple[float, float]) -> dict:
    """`axis` "x" swaps left and right, "y" top and bottom. Letters are never written backwards."""
    cx, cy = centre
    out = mapped(shape, lambda x, y: (2 * cx - x, y) if axis == "x" else (x, 2 * cy - y))
    kind = shape["type"]
    if kind == "pin":
        out["dir"] = ((180 if axis == "x" else 0) - shape["dir"]) % 360
    elif kind == "image":
        out["flip"] = not shape["flip"]
        out["angle"] = ((0 if axis == "x" else 180) - shape["angle"]) % 360
    elif kind == "text" and (shape["angle"] % 180 == 0) == (axis == "x"):
        out["align"] = {"left": "right", "right": "left"}.get(shape["align"], "center")
    return out


def circle_of(a, b, c) -> tuple[float, float, float] | None:
    """Centre and radius of the circle through three points, or None when they lie on a line."""
    (ax, ay), (bx, by), (cx, cy) = a, b, c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-6:
        return None
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    x = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    y = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return x, y, math.hypot(ax - x, ay - y)


def arc_angles(a, through, b) -> tuple[float, float, float, float, float] | None:
    """Centre, radius, start angle and sweep (degrees, screen: clockwise positive) of the arc a - through - b."""
    circle = circle_of(a, through, b)
    if circle is None:
        return None
    x, y, r = circle
    start, mid, end = (math.degrees(math.atan2(p[1] - y, p[0] - x)) for p in (a, through, b))
    sweep = (end - start) % 360
    if (mid - start) % 360 > sweep:
        sweep -= 360
    return x, y, r, start, sweep


def control(a, through, b) -> tuple[float, float]:
    """Control point of the quadratic curve that runs from a to b and passes `through` halfway."""
    return 2 * through[0] - (a[0] + b[0]) / 2, 2 * through[1] - (a[1] + b[1]) / 2


def outline(shape: dict, steps: int = 24) -> list[list[tuple[float, float]]]:
    """The shape as polylines, for exports that only know straight lines. Text has none."""
    kind, pts = shape["type"], shape["pts"]
    if kind == "line":
        return [[tuple(pts[0]), tuple(pts[1])]]
    if kind in ("box", "image"):
        (x0, y0), (x1, y1) = pts
        return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
    if kind == "circle":
        (x0, y0), (x1, y1) = pts
        cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, abs(x1 - x0) / 2, abs(y1 - y0) / 2
        return [[(cx + rx * math.cos(2 * math.pi * i / (2 * steps)), cy + ry * math.sin(2 * math.pi * i / (2 * steps)))
                 for i in range(2 * steps + 1)]]
    if kind == "arc":
        arc = arc_angles(*pts)
        if arc is None:
            return [[tuple(p) for p in pts]]
        x, y, r, start, sweep = arc
        return [[(x + r * math.cos(math.radians(start + sweep * i / steps)),
                  y + r * math.sin(math.radians(start + sweep * i / steps))) for i in range(steps + 1)]]
    if kind == "path":
        line = [tuple(pts[0])]
        for i, a in enumerate(pts):
            b, via = pts[(i + 1) % len(pts)], shape["via"][i]
            if via is None:
                line.append(tuple(b))
                continue
            c = control(a, via, b)
            line += [tuple((1 - t) ** 2 * a[k] + 2 * t * (1 - t) * c[k] + t * t * b[k] for k in (0, 1))
                     for t in (j / steps for j in range(1, steps + 1))]
        return [line]
    if kind == "pin":
        (x, y), d = pts[0], direction(shape["dir"])
        return [[(x, y), (x - d[0] * shape["length"], y - d[1] * shape["length"])]]
    return []


def bounds(shapes: Iterable[dict]) -> tuple[float, float, float, float] | None:
    """Left, top, right, bottom of the points of the shapes."""
    points = [p for s in shapes for p in (*s["pts"], *(v for v in s.get("via", ()) if v is not None))]
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def centre(shapes: Iterable[dict], step: float = 1.0) -> tuple[float, float]:
    box = bounds(shapes) or (0, 0, 0, 0)
    return round((box[0] + box[2]) / 2 / step) * step, round((box[1] + box[3]) / 2 / step) * step
