"""A schematic overview that navigates the main view without becoming an editor."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget


class Overview(QWidget):
    def __init__(self, view, parent=None):
        super().__init__(parent)
        self.view = view
        self.setMinimumHeight(150)
        self.setMaximumHeight(185)
        self.setToolTip("Click the overview to center the sheet at that point")
        self.setCursor(Qt.CrossCursor)
        self._source = QRectF()
        self._target = QRectF()
        view.viewport_changed.connect(self.update)
        view.scene().circuit.add_listener(self.update)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#ffffef"))
        scene = self.view.scene()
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
        painter.setPen(QPen(QColor("#4e77a2"), 1.2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(self._target.topLeft() + (visible.topLeft() - self._source.topLeft()) * scale,
                                visible.size() * scale))
        painter.setPen(QPen(QColor("#a4a9ab"), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or self._target.isEmpty():
            return
        scale = self._source.width() / self._target.width()
        pos = self._source.topLeft() + (event.position() - self._target.topLeft()) * scale
        self.view.centerOn(pos)
        self.view.setFocus()
