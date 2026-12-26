"""A schematic overview that navigates the main view without becoming an editor."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class Overview(QWidget):
    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view
        self.setMinimumHeight(150)
        self.setMaximumHeight(185)
        self.setToolTip("Click or drag the overview to pan the schematic")
        self.setCursor(Qt.CrossCursor)
        self._source = QRectF()
        self._target = QRectF()
        self._dragging = False
        view.viewport_changed.connect(self.update)
        view.scene().circuit.add_listener(self.update)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        scene = self.view.scene()
        bg = scene.backgroundBrush().color()
        painter.fillRect(self.rect(), bg)
        visible = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        content = scene.itemsBoundingRect()
        self._source = content.adjusted(-100, -100, 100, 100).united(visible)
        if self._source.isEmpty():
            self._source = QRectF(0, 0, 640, 480)
        scale = min((self.width() - 12) / self._source.width(),
                    (self.height() - 12) / self._source.height())
        size = self._source.size() * scale
        self._target = QRectF((self.width() - size.width()) / 2,
                             (self.height() - size.height()) / 2,
                             size.width(), size.height())
        scene.render(painter, self._target, self._source)
        painter.setPen(QPen(QColor("#3ddc84") if bg.lightness() < 128 else QColor("#4e77a2"), 1.4))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(self._target.topLeft() + (visible.topLeft() - self._source.topLeft()) * scale,
                                visible.size() * scale))
        painter.setPen(QPen(QColor("#323e4d") if bg.lightness() < 128 else QColor("#a4a9ab"), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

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
