"""Graphics on the sheet: the items with their handles, the drawing tools and the panel with the styles."""

from __future__ import annotations

import base64
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout, QGraphicsItem, QGraphicsObject,
                               QGridLayout, QListWidget, QListWidgetItem, QMenu, QPushButton, QVBoxLayout, QWidget)

from ..model.block import block_centre, transform
from ..model.drawing import DASHES, MAX_IMAGE_BYTES, bounds, circle_of, clean_shape, image_bytes, moved
from .icons import tool_icon
from .shapes_paint import GRID, MAX_SIDE, decode_image, paint_shape, path_of, px, text_rect
from .themes import theme_color

TOOLS = (("line", "Line"), ("box", "Box"), ("circle", "Circle"), ("arc", "Arc"), ("path", "Closed path"),
         ("text", "Graphic text"), ("image", "Picture from a file"), ("pin", "Device pin"))
HINTS = {"line": "Line: click both ends, or drag", "box": "Box: click two corners, or drag",
         "circle": "Circle: click the centre, then a point of the rim",
         "arc": "Arc: click both ends, then a point between them",
         "path": "Closed path: click the corners; Ctrl+click bends the next side through that point; "
                 "click the first corner, double-click or Enter closes; Backspace takes back",
         "text": "Text: click where it stands", "image": "Picture: click two corners",
         "pin": "Pin: click where wires will connect; R turns it; double-click it later for its name and type"}
DEFAULT_STYLE = {"width": 2.0, "color": "", "fill": "", "dash": "solid"}


def snap_point(scene, pos: QPointF) -> tuple[float, float]:
    """A scene position in grid units, on the chosen snap step."""
    step = scene.snap_step
    return round(pos.x() / GRID / step) * step, round(pos.y() / GRID / step) * step


# ------------------------------------------------------------------ the items
def handles_of(shape: dict) -> list[tuple[float, float]]:
    kind, pts = shape["type"], shape["pts"]
    if kind in ("box", "circle", "image"):
        (x0, y0), (x1, y1) = pts
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if kind in ("line", "arc"):
        return [tuple(p) for p in pts]
    if kind == "path":
        middles = [shape["via"][i] or ((a[0] + pts[(i + 1) % len(pts)][0]) / 2, (a[1] + pts[(i + 1) % len(pts)][1]) / 2)
                   for i, a in enumerate(pts)]
        return [*(tuple(p) for p in pts), *(tuple(m) for m in middles)]
    return []


def with_handle(shape: dict, index: int, point: tuple[float, float]) -> dict:
    """The shape after its handle `index` was pulled to `point`."""
    kind = shape["type"]
    pts = [list(p) for p in shape["pts"]]
    out = {**shape, "pts": pts}
    x, y = point
    if kind in ("box", "circle", "image"):
        pts[0 if index in (0, 3) else 1][0] = x
        pts[0 if index in (0, 1) else 1][1] = y
    elif kind in ("line", "arc"):
        pts[index] = [x, y]
    elif kind == "path":
        via = list(shape["via"])
        out["via"] = via
        if index < len(pts):
            pts[index] = [x, y]
        else:
            i = index - len(pts)
            a, b = pts[i], pts[(i + 1) % len(pts)]
            straight = math.hypot(x - (a[0] + b[0]) / 2, y - (a[1] + b[1]) / 2) < 0.05
            via[i] = None if straight else [x, y]
    return out


class DrawingItem(QGraphicsObject):
    """One shape. Its position is only the way it was dragged; the model holds the coordinates."""

    def __init__(self, shape: dict, scene, order: int = 0) -> None:
        super().__init__()
        self.shape_data = shape
        self.key = shape.get("id", "")
        self._sheet = scene
        self._drag: int | None = None
        self._preview: dict | None = None
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable |
                      QGraphicsItem.ItemSendsGeometryChanges)
        self.set_order(order)

    def set_order(self, order: int) -> None:
        # Behind wires and parts, or in front of all of them (and of the pictures of the title block).
        self.setZValue((8.5 if self.shape_data.get("front") else -0.5) + order * 1e-6)

    def current(self) -> dict:
        return self._preview or self.shape_data

    def _box(self) -> QRectF:
        shape = self.current()
        if shape["type"] == "text":
            return text_rect(shape)
        if shape["type"] == "pin":
            (x, y), far = shape["pts"][0], shape["length"] + max(1, len(shape["name"]) * 0.4)
            return QRectF((x - far) * GRID, (y - far) * GRID, 2 * far * GRID, 2 * far * GRID)
        return path_of(shape).boundingRect()

    def boundingRect(self) -> QRectF:
        extra = self.current().get("width", 2) / 2 + 8
        rect = self._box()
        for x, y in handles_of(self.current()):
            rect = rect.united(QRectF(x * GRID, y * GRID, 0.1, 0.1))
        return rect.adjusted(-extra, -extra, extra, extra)

    def shape(self) -> QPainterPath:
        shape = self.current()
        if shape["type"] in ("text", "image"):
            path = QPainterPath()
            path.addRect(self._box())
            return path
        if shape["type"] == "pin":
            (x, y) = shape["pts"][0]
            path = QPainterPath(px((x, y)))
            d = ((1, 0), (0, 1), (-1, 0), (0, -1))[shape["dir"] // 90]
            path.lineTo(px((x - d[0] * max(shape["length"], 0.5), y - d[1] * max(shape["length"], 0.5))))
        else:
            path = path_of(shape)
        stroker = QPainterPathStroker()
        stroker.setWidth(max(10, shape.get("width", 2)))
        hit = stroker.createStroke(path)
        if shape.get("fill"):
            hit = hit.united(path)
        for point in handles_of(shape) if self.isSelected() else ():
            hit.addRect(QRectF(px(point) - QPointF(5, 5), px(point) + QPointF(5, 5)))
        return hit

    def paint(self, p: QPainter, option, widget=None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        selected = self.isSelected() and not self._sheet.exporting
        paint_shape(p, self.current(), theme_color("accent") if selected and self.current()["type"] != "image" else None,
                    self._sheet.mono)
        if not selected:
            return
        if self.current()["type"] == "pin":
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(theme_color("accent")))
            p.drawRect(QRectF(px(self.current()["pts"][0]) - QPointF(3, 3), QSize(6, 6)))
        if len(self._sheet.selectedItems()) == 1 and not self._sheet.interactive:
            p.setPen(QPen(theme_color("accent"), 1.2))
            p.setBrush(QBrush(theme_color("canvas_bg")))
            for index, point in enumerate(handles_of(self.current())):
                box = QRectF(px(point) - QPointF(4, 4), px(point) + QPointF(4, 4))
                if self.current()["type"] == "path" and index >= len(self.current()["pts"]):
                    p.drawEllipse(box)          # pulls a side into a curve
                else:
                    p.drawRect(box)

    def handle_at(self, scene_pos: QPointF) -> int | None:
        if not self.isSelected() or self._sheet.interactive or len(self._sheet.selectedItems()) != 1:
            return None
        local = self.mapFromScene(scene_pos)
        found = [(math.hypot(local.x() - x * GRID, local.y() - y * GRID), i) for i, (x, y) in
                 enumerate(handles_of(self.current()))]
        return min(found)[1] if found and min(found)[0] <= 7 else None

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionChange and isinstance(value, QPointF):
            step = self._sheet.snap_step if self.shape_data["type"] != "pin" else max(1, round(self._sheet.snap_step))
            step *= GRID
            return QPointF(round(value.x() / step) * step, round(value.y() / step) * step)
        if change == QGraphicsItem.ItemSelectedChange:
            self.prepareGeometryChange()
        return super().itemChange(change, value)

    def offset(self) -> tuple[float, float]:
        return self.pos().x() / GRID, self.pos().y() / GRID

    def mousePressEvent(self, event) -> None:
        self._drag = self.handle_at(event.scenePos()) if event.button() == Qt.LeftButton else None
        if self._drag is None:
            super().mousePressEvent(event)
        else:
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag is None:
            super().mouseMoveEvent(event)
            return
        self.prepareGeometryChange()
        point = snap_point(self._sheet, self.mapFromScene(event.scenePos()))
        self._preview = with_handle(self.shape_data, self._drag, point)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is None:
            super().mouseReleaseEvent(event)
            return
        made, self._drag = self._preview, None
        if made:
            self._sheet.circuit.update_drawings({self.key: made})        # the rebuild replaces this item
        self._preview = None
        event.accept()


def refresh_drawings(scene) -> None:
    items, drawings = scene._drawings, scene.circuit.drawings
    for key in [k for k in items if k not in drawings]:
        scene.removeItem(items.pop(key))
    for order, (key, shape) in enumerate(drawings.items()):
        item = items.get(key)
        if item is not None and item.shape_data == shape and item.pos().isNull():
            item.set_order(order)
            continue
        made = DrawingItem(shape, scene, order)
        if scene.interactive:
            made.setFlag(made.GraphicsItemFlag.ItemIsMovable, False)
        scene._replace(items, key, made)


# ------------------------------------------------------------------ pictures
def image_shape(path: str | Path) -> dict:
    """The content of a picture file as a shape at 0, 0 of at most 20 by 14 grid units. ValueError if unfit."""
    path = Path(path)
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"The picture may have {MAX_IMAGE_BYTES // 1024 // 1024} MB at most.")
    data = base64.b64encode(path.read_bytes()).decode()
    picture = decode_image(image_bytes(data))
    if picture.isNull():
        raise ValueError(f"The picture cannot be read, or is larger than {MAX_SIDE} pixels.")
    scale = min(20 / picture.width(), 14 / picture.height(), 1 / GRID)
    return clean_shape({"type": "image", "data": data,
                        "pts": [[0, 0], [picture.width() * scale, picture.height() * scale]]})


# ------------------------------------------------------------------ tools
class Tool:
    """Takes over the mouse of the sheet while something is being drawn."""

    def __init__(self, scene, name: str) -> None:
        self.scene, self.name = scene, name
        self.points: list[tuple[float, float]] = []
        self.via: list = []
        self._pending_via = None
        self._preview: DrawingItem | None = None
        self._turn = 180                    # of the next pin
        self.image: dict | None = None

    def clear(self) -> None:
        self.points, self.via, self._pending_via = [], [], None
        self._show(None)

    def _show(self, shape: dict | None) -> None:
        if self._preview is not None and self._preview.scene() is self.scene:
            self.scene.removeItem(self._preview)
        self._preview = None
        if shape is None:
            return
        self._preview = DrawingItem(shape, self.scene, 10)
        self._preview.setZValue(10)
        self._preview.setOpacity(0.7)
        self._preview.setFlags(QGraphicsItem.GraphicsItemFlag(0))
        self._preview.setAcceptedMouseButtons(Qt.NoButton)
        self.scene.addItem(self._preview)

    def _point(self, pos: QPointF) -> tuple[float, float]:
        if self.name == "pin":
            return round(pos.x() / GRID), round(pos.y() / GRID)
        return snap_point(self.scene, pos)

    def shape_to(self, point) -> dict | None:
        """The shape as it would be if `point` were clicked."""
        name, pts = self.name, self.points
        style = dict(self.scene.draw_style)
        if name == "pin":
            number = 1 + sum(s["type"] == "pin" for s in self.scene.circuit.drawings.values())
            return clean_shape({"type": "pin", "pts": [list(point)], "dir": self._turn, "length": 2,
                                "name": f"P{number}", "number": str(number)})
        if not pts:
            return None
        if name in ("line", "box", "image"):
            if point == pts[0] or name != "line" and (point[0] == pts[0][0] or point[1] == pts[0][1]):
                return None
            if name == "image":
                return clean_shape({**self.image, "pts": [list(pts[0]), list(point)]})
            return clean_shape({**style, "type": name, "pts": [list(pts[0]), list(point)]})
        if name == "circle":
            (cx, cy), r = pts[0], math.dist(pts[0], point)
            return clean_shape({**style, "type": "circle", "pts": [[cx - r, cy - r], [cx + r, cy + r]]}) if r else None
        if name == "arc":
            if len(pts) == 1:
                return clean_shape({**style, "type": "line", "pts": [list(pts[0]), list(point)]}) if point != pts[0] else None
            if circle_of(pts[0], point, pts[1]) is None:
                return None
            return clean_shape({**style, "type": "arc", "pts": [list(pts[0]), list(point), list(pts[1])]})
        corners = [*pts, point] if point != pts[-1] else list(pts)
        if len(corners) < 2:
            return None
        via = [*self.via, self._pending_via] if len(corners) > len(pts) else list(self.via)
        return clean_shape({**style, "type": "path", "pts": [list(p) for p in corners],
                            "via": [*via, *[None] * (len(corners) - len(via))]})

    def move(self, pos: QPointF) -> None:
        if self.name != "text":
            self._show(self.shape_to(self._point(pos)))

    def _commit(self, shape: dict | None) -> None:
        self.clear()
        if shape is not None:
            self.scene.circuit.add_drawings([shape])

    def press(self, pos: QPointF, modifiers=Qt.NoModifier) -> None:
        point = self._point(pos)
        name = self.name
        if name == "pin":
            self._commit(self.shape_to(point))
        elif name == "text":
            values = self.scene.ask_text(None)
            if values:
                self.scene.circuit.add_drawings([{**self.scene.draw_style, "width": 0, "fill": "",
                                                  **values, "type": "text", "pts": [list(point)]}])
        elif name == "path":
            if modifiers & Qt.ControlModifier and self.points:
                self._pending_via = list(point)
            elif len(self.points) >= 2 and math.dist(point, self.points[0]) <= 0.3:
                self.close()
            elif not self.points or point != self.points[-1]:
                if self.points:
                    self.via.append(self._pending_via)
                    self._pending_via = None
                self.points.append(point)
        elif not self.points or name == "arc" and len(self.points) == 1:
            if not self.points or point != self.points[0]:
                self.points.append(point)
        else:
            self._commit(self.shape_to(point))

    def release(self, pos: QPointF, dragged: bool) -> None:
        """A line, box, circle or picture can also be drawn with the button held down."""
        if dragged and self.name in ("line", "box", "circle", "image") and len(self.points) == 1:
            shape = self.shape_to(self._point(pos))
            if shape is not None:
                self._commit(shape)

    def close(self) -> None:
        if len(self.points) < 2 or len(self.points) == 2 and not any((*self.via, self._pending_via)):
            return
        via = [*self.via, self._pending_via]
        self._commit(clean_shape({**self.scene.draw_style, "type": "path", "pts": [list(p) for p in self.points],
                                  "via": via}))

    def double(self, pos: QPointF) -> None:
        self.close() if self.name == "path" else self.press(pos)

    def key(self, event) -> bool:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.name == "path":
            self.close()
        elif event.key() == Qt.Key_Backspace and self.points:
            self.points.pop()
            del self.via[max(0, len(self.points) - 1):]
            self._pending_via = None
            self._show(None)
        else:
            return False
        return True

    def rotate(self) -> None:
        self._turn = (self._turn + 90) % 360
        if self._preview is not None and self.name == "pin":
            x, y = self._preview.shape_data["pts"][0]
            self._show(self.shape_to((x, y)))


class BlockTool:
    """Move or copy the selection as one block: an outline follows the mouse, a click sets it down."""

    def __init__(self, scene, ids: list[str], copy: bool) -> None:
        self.scene, self.ids, self.name = scene, ids, "block"
        self.clip = None
        circuit = scene.circuit
        if copy:
            self.clip = circuit.copy_selection([i for i in ids if i in circuit.components],
                                               [i for i in ids if i in circuit.wires or i in circuit.buses],
                                               [i for i in ids if i in circuit.drawings])
        items = [it for key in ids for group in (scene._items, scene._wires, scene._buses, scene._probes, scene._drawings)
                 if (it := group.get(key)) is not None]
        self.area = QRectF()
        for item in items:
            self.area = self.area.united(item.sceneBoundingRect())
        self.origin = block_centre(circuit, ids)
        self.outline = scene.addRect(self.area, QPen(theme_color("accent"), 1.5, Qt.DashLine))
        self.outline.setZValue(20)

    def _offset(self, pos: QPointF) -> tuple[int, int]:
        step = max(1, round(self.scene.snap_step))
        return tuple(round((v / GRID - o) / step) * step for v, o in zip((pos.x(), pos.y()), self.origin))

    def move(self, pos: QPointF) -> None:
        dx, dy = self._offset(pos)
        self.outline.setPos(dx * GRID, dy * GRID)

    def press(self, pos: QPointF, modifiers=Qt.NoModifier) -> None:
        offset = self._offset(pos)
        scene = self.scene
        self.clear()
        scene.tool = None
        if self.clip is None:
            transform(scene.circuit, self.ids, "move", offset)
        else:
            scene._clipboard = self.clip
            scene.paste_selection(offset)
        scene.status_message.emit("")

    def release(self, pos, dragged) -> None:
        pass

    def double(self, pos) -> None:
        pass

    def key(self, event) -> bool:
        return False

    def clear(self) -> None:
        if self.outline is not None and self.outline.scene() is self.scene:
            self.scene.removeItem(self.outline)
        self.outline = None


class StampTool(BlockTool):
    """Set down the shapes of a symbol of the library."""

    def __init__(self, scene, shapes: list[dict]) -> None:
        self.scene, self.name, self.ids, self.shapes = scene, "symbol", [], shapes
        left, top, right, bottom = bounds(shapes) or (0, 0, 0, 0)
        self.area = QRectF(left * GRID, top * GRID, (right - left) * GRID, (bottom - top) * GRID)
        self.origin = (round((left + right) / 2), round((top + bottom) / 2))
        self.outline = scene.addRect(self.area, QPen(theme_color("accent"), 1.5, Qt.DashLine))
        self.outline.setZValue(20)
        self.outline.setVisible(False)

    def move(self, pos: QPointF) -> None:
        self.outline.setVisible(True)
        super().move(pos)

    def press(self, pos: QPointF, modifiers=Qt.NoModifier) -> None:
        offset = self._offset(pos)
        self.scene.circuit.add_drawings([moved(s, *offset) for s in self.shapes])


# ------------------------------------------------------------------ the panel
class GraphicsPanel(QWidget):
    """Tools and styles, shown in the object selector while something is drawn or selected."""

    def __init__(self, window) -> None:
        super().__init__()
        self.window_ = window
        self.tools = QListWidget()
        self.tools.setObjectName("drawingTools")
        self.tools.setIconSize(QSize(20, 20))
        for name, title in TOOLS:
            item = QListWidgetItem(title)
            item.setData(Qt.UserRole, name)
            item.setSizeHint(QSize(0, 26))
            self.tools.addItem(item)
        self.tools.setMinimumHeight(120)
        self.tools.setMaximumHeight(26 * len(TOOLS) + 6)
        self.tools.itemClicked.connect(lambda item: window.draw(item.data(Qt.UserRole)))
        self.width_box = QDoubleSpinBox()
        self.width_box.setRange(0, 40)
        self.width_box.setSingleStep(0.5)
        self.width_box.setDecimals(1)
        self.width_box.setValue(DEFAULT_STYLE["width"])
        self.width_box.valueChanged.connect(lambda v: window.set_draw_style(width=v))
        self.dash_box = QComboBox()
        self.dash_box.addItems(["solid", "dashed", "dotted", "dash-dot"])
        self.dash_box.activated.connect(lambda i: window.set_draw_style(dash=DASHES[i]))
        self.color_button = self._choice("color", (("As the sheet", ""),), "Line and text colour")
        self.fill_button = self._choice("fill", (("No fill", ""), ("As parts", "sheet")), "Fill colour")
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("Width", self.width_box)
        form.addRow("Dashes", self.dash_box)
        form.addRow("Colour", self.color_button)
        form.addRow("Fill", self.fill_button)
        buttons = QGridLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        for index, (text, slot, tip) in enumerate((
                ("To front", lambda: window.order_selection(True), "Draw the selected graphics over everything"),
                ("To back", lambda: window.order_selection(False), "Draw the selected graphics behind everything"),
                ("Make Device...", window.make_device_dialog, "Turn the selected drawing and pins into a device"),
                ("Make Symbol...", window.make_symbol_dialog, "Keep the selected drawing as a symbol of your library"))):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _=False, run=slot: run())
            buttons.addWidget(button, index // 2 if index < 2 else index - 1, index % 2 if index < 2 else 0,
                              1, 1 if index < 2 else 2)
        self.symbols = QListWidget()
        self.symbols.setObjectName("userSymbols")
        self.symbols.setToolTip("Your symbols: click one, then the sheet")
        self.symbols.setMaximumHeight(78)
        self.symbols.itemClicked.connect(lambda item: window.place_symbol(item.text()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tools, 3)
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addWidget(self.symbols, 1)
        layout.addStretch(0)
        self.symbols.hide()                 # until the library has one

    def _choice(self, key: str, fixed, title: str) -> QPushButton:
        button = QPushButton()
        button.setToolTip(title)
        button.setText(fixed[0][0])
        menu = QMenu(button)

        def choose(text, value):
            button.setText(text)
            self.window_.set_draw_style(**{key: value})

        def custom():
            color = QColorDialog.getColor(QColor(self.window_.scene.draw_style[key] or "#1467d8"), self, title)
            if color.isValid():
                choose(color.name(), color.name())
        for text, value in fixed:
            menu.addAction(text).triggered.connect(lambda _=False, t=text, v=value: choose(t, v))
        for text, value in (("Red", "#c0392b"), ("Green", "#1e8449"), ("Blue", "#2471a3"), ("Yellow", "#f4d03f"),
                            ("Grey", "#808b96")):
            menu.addAction(text).triggered.connect(lambda _=False, t=text, v=value: choose(t, v))
        menu.addAction("Other...").triggered.connect(lambda _=False: custom())
        button.setMenu(menu)
        return button

    def show_tool(self, name: str | None) -> None:
        self.tools.clearSelection()
        for row, (tool, _title) in enumerate(TOOLS):
            self.tools.item(row).setIcon(tool_icon("text2d" if tool == "text" else tool))
            if tool == name:
                self.tools.setCurrentRow(row)


__all__ = ["BlockTool", "DEFAULT_STYLE", "DrawingItem", "GraphicsPanel", "HINTS", "StampTool", "TOOLS", "Tool",
           "handles_of", "image_shape", "refresh_drawings", "snap_point", "with_handle"]
