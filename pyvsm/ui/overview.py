"""A schematic overview that navigates the main view without becoming an editor, and pictures of single symbols."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPen, QPicture, QPixmap
from PySide6.QtWidgets import QWidget

from ..model import create_component
from .themes import active_theme, theme_color

_pictures: dict[tuple, QPixmap] = {}


def paint_symbol(painter: QPainter, kind, area: QRectF, rotation: int = 0, device: str = "") -> None:
    """Draw a new part of `kind` as large as fits into `area`, without its reference and value."""
    from .graphics_items import ComponentItem
    item = ComponentItem(create_component(kind, "X1", (0, 0), rotation, device=device), None)
    picture = QPicture()                    # it knows how far the strokes reach
    recorder = QPainter(picture)
    recorder.setRenderHint(QPainter.Antialiasing)
    recorder.rotate(rotation)
    item.paint_symbol(recorder)
    recorder.end()
    box = QRectF(picture.boundingRect()).adjusted(-1, -1, 1, 1)
    scale = min(area.width() / box.width(), area.height() / box.height(), 1.6)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(area.center())
    painter.scale(scale, scale)
    painter.translate(-box.center())
    painter.drawPicture(0, 0, picture)
    painter.restore()


def symbol_pixmap(kind, width: int, height: int, ratio: float = 2.0, device: str = "") -> QPixmap:
    key = (kind, width, height, active_theme().name, device)
    pix = _pictures.get(key)
    if pix is None:
        pix = QPixmap(round(width * ratio), round(height * ratio))
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        paint_symbol(painter, kind, QRectF(1, 1, width - 2, height - 2), device=device)
        painter.end()
        _pictures[key] = pix
    return pix


class Overview(QWidget):
    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view
        self.setMinimumHeight(140)
        self.setMaximumHeight(185)
        self.setToolTip("Click or drag the overview to pan the schematic")
        self.setCursor(Qt.CrossCursor)
        self._source = QRectF()
        self._target = QRectF()
        self._dragging = False
        self._part = None
        self._sheet: tuple | None = None       # (content, size, theme, picture): the sheet as last drawn
        view.viewport_changed.connect(self.update)
        view.scene().circuit.add_listener(self._changed)

    def _changed(self) -> None:
        self._sheet = None
        self.update()

    def show_part(self, kind, device: str = "") -> None:
        part = None if kind is None else (kind, device)
        if part != self._part:
            self._part = part
            self.update()

    def _picture(self, scene, content: QRectF, scale: float) -> QPixmap:
        """The sheet is drawn once per change; panning and zooming only move the frame on it."""
        size = (max(1, round(content.width() * scale)), max(1, round(content.height() * scale)))
        ratio = self.devicePixelRatioF()
        key = (content, size, ratio, active_theme().name)
        if self._sheet is None or self._sheet[0] != key:
            pix = QPixmap(round(size[0] * ratio), round(size[1] * ratio))
            pix.setDevicePixelRatio(ratio)
            pix.fill(scene.backgroundBrush().color())
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.Antialiasing)
            grid, scene.show_grid = scene.show_grid, False
            try:
                scene.render(painter, QRectF(0, 0, *size), content)
            finally:
                scene.show_grid = grid
            painter.end()
            self._sheet = (key, pix)
        return self._sheet[1]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        scene = self.view.scene()
        painter.fillRect(self.rect(), scene.backgroundBrush().color())
        if self._part is not None:
            self._target = QRectF()
            kind, device = self._part
            paint_symbol(painter, kind, QRectF(self.rect()).adjusted(14, 14, -14, -14), scene.place_rotation, device)
        else:
            self._paint_sheet(painter, scene)
        painter.setPen(QPen(theme_color("border"), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def _paint_sheet(self, painter: QPainter, scene) -> None:
        visible = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        content = scene.itemsBoundingRect().adjusted(-100, -100, 100, 100)
        self._source = content.united(visible)
        if self._source.isEmpty():
            self._source = QRectF(0, 0, 640, 480)
        scale = min((self.width() - 12) / self._source.width(),
                    (self.height() - 12) / self._source.height())
        size = self._source.size() * scale
        self._target = QRectF((self.width() - size.width()) / 2,
                              (self.height() - size.height()) / 2,
                              size.width(), size.height())
        where = self._target.topLeft() + (content.topLeft() - self._source.topLeft()) * scale
        painter.drawPixmap(where, self._picture(scene, content, scale))
        painter.setPen(QPen(theme_color("focus"), 1.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(self._target.topLeft() + (visible.topLeft() - self._source.topLeft()) * scale,
                                visible.size() * scale))

    def _pan_to(self, position) -> None:
        if self._target.isEmpty():
            return
        scale = self._source.width() / self._target.width()
        pos = self._source.topLeft() + (position - self._target.topLeft()) * scale
        self.view.centerOn(pos)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or self._target.isEmpty():
            return
        self._dragging = True
        self._pan_to(event.position())
        self.view.setFocus()

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.LeftButton):
            self._pan_to(event.position())

    def mouseReleaseEvent(self, event):
        self._dragging = False
