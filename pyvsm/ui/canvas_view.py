"""Graphics view: wheel zoom at cursor, middle-drag pan, F5/F6/F7/F8 helpers."""

from __future__ import annotations

from PySide6.QtCore import QLineF, QPoint, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QGraphicsView, QRubberBand

from .graphics_items import ComponentItem
from ..model.types import ComponentKind
from .themes import theme_color

WHEEL_IN_A_RUN = {ComponentKind.ROTARY_ENCODER, ComponentKind.TMP36, ComponentKind.LDR}       # while editing the wheel zooms


class CircuitView(QGraphicsView):
    viewport_changed = Signal()
    cursor_moved = Signal(object)
    ZOOM_STEP = 1.25

    def __init__(self, scene) -> None:
        super().__init__(scene)
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self._follow = True             # keep the drawing fitted until the user zooms or pans
        self._panning = False
        self._pan_last = QPoint()
        self._zoom_area_mode = False
        self._crosshair = False
        self._mouse = None                  # scene position under the mouse
        self._origin = None                 # false origin, in grid units
        self._zoom_origin = QPoint()
        self._zoom_band = QRubberBand(QRubberBand.Rectangle, self.viewport())
        self.centerOn(240, 160)
        self.horizontalScrollBar().valueChanged.connect(self.viewport_changed)
        self.verticalScrollBar().valueChanged.connect(self.viewport_changed)

    def zoom(self, factor: float) -> None:
        current = self.transform().m11()
        self._follow = False
        if 0.15 < current * factor < 6.0:
            self.scale(factor, factor)
            self.viewport_changed.emit()

    def zoom_in(self) -> None:
        self.zoom(self.ZOOM_STEP)

    def zoom_out(self) -> None:
        self.zoom(1 / self.ZOOM_STEP)

    def fit_all(self) -> None:
        self._follow = True
        rect = self.scene().itemsBoundingRect()
        if rect.isNull():
            self.resetTransform()
            self.centerOn(240, 160)
            return
        self.fitInView(rect.adjusted(-60, -60, 60, 60), Qt.KeepAspectRatio)
        if self.transform().m11() > 1.8:
            self.scale(1.8 / self.transform().m11(), 1.8 / self.transform().m11())
        self.viewport_changed.emit()

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        if self._follow and self.isVisible() and self.scene().items():
            self.fit_all()              # an instrument panel opened or the window changed
            return
        self.viewport_changed.emit()

    def center_on_cursor(self) -> None:
        self.centerOn(self.mapToScene(self.mapFromGlobal(self.cursor().pos())))

    def begin_zoom_area(self) -> None:
        self._zoom_area_mode = True
        self.setCursor(Qt.CrossCursor)

    def wheelEvent(self, ev) -> None:
        at = ev.position().toPoint()
        item = self.itemAt(at)
        item = self.scene().operated_under(self.mapToScene(at), item) or item
        if isinstance(item, ComponentItem) and (item.comp.kind == ComponentKind.POTENTIOMETER
                                                or item.comp.kind in WHEEL_IN_A_RUN and self.scene().interactive):
            super().wheelEvent(ev)       # the part handles the wheel itself
            return
        self.zoom(self.ZOOM_STEP if ev.angleDelta().y() > 0 else 1 / self.ZOOM_STEP)

    def mousePressEvent(self, ev) -> None:
        if self._zoom_area_mode and ev.button() == Qt.LeftButton:
            self._zoom_origin = ev.position().toPoint()
            self._zoom_band.setGeometry(QRect(self._zoom_origin, QSize()))
            self._zoom_band.show()
            ev.accept()
            return
        if ev.button() == Qt.MiddleButton:
            self._panning, self._follow = True, False
            self._pan_last = ev.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            ev.accept()
            return
        super().mousePressEvent(ev)

    def set_crosshair(self, on: bool) -> None:
        self._crosshair = bool(on)
        self.viewport().update()

    def set_origin(self, point) -> None:
        self._origin = point
        self.viewport().update()

    def drawForeground(self, painter: QPainter, rect) -> None:
        super().drawForeground(painter, rect)
        grid = 20
        if self._origin is not None:
            x, y = self._origin[0] * grid, self._origin[1] * grid
            painter.setPen(QPen(theme_color("accent"), 0))
            painter.drawLine(QLineF(x - 14, y, x + 14, y))
            painter.drawLine(QLineF(x, y - 14, x, y + 14))
            painter.drawEllipse(QPointF(x, y), 6, 6)
        if self._crosshair and self._mouse is not None:
            step = getattr(self.scene(), "snap_step", 1.0) * grid
            x, y = round(self._mouse.x() / step) * step, round(self._mouse.y() / step) * step
            painter.setPen(QPen(theme_color("focus"), 0))
            painter.drawLine(QLineF(rect.left(), y, rect.right(), y))
            painter.drawLine(QLineF(x, rect.top(), x, rect.bottom()))

    def mouseMoveEvent(self, ev) -> None:
        self._mouse = self.mapToScene(ev.position().toPoint())
        if self._crosshair:
            self.viewport().update()
        self.cursor_moved.emit(self._mouse)
        if self._zoom_area_mode and self._zoom_band.isVisible():
            self._zoom_band.setGeometry(QRect(self._zoom_origin, ev.position().toPoint()).normalized())
            ev.accept()
            return
        if self._panning:
            pos = ev.position().toPoint()
            delta = pos - self._pan_last
            self._pan_last = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        if self._zoom_area_mode and ev.button() == Qt.LeftButton and self._zoom_band.isVisible():
            rect = self._zoom_band.geometry()
            self._zoom_band.hide()
            self._zoom_area_mode = False
            self.setCursor(Qt.ArrowCursor)
            if rect.width() > 8 and rect.height() > 8:
                self._follow = False
                scene_rect = self.mapToScene(rect).boundingRect()
                self.fitInView(scene_rect, Qt.KeepAspectRatio)
                self.viewport_changed.emit()
            ev.accept()
            return
        if ev.button() == Qt.MiddleButton and self._panning:
            self._panning = False
            self.setCursor(Qt.ArrowCursor)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)
