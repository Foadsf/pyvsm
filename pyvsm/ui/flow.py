"""A row of controls that continues on the next line when the panel is narrow."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QFrame, QLayout, QScrollArea, QWidget


def scrollable(widget: QWidget, minimum_width: int = 260) -> QScrollArea:
    """Let a panel be narrower or lower than its contents."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setMinimumWidth(minimum_width)
    area.setWidget(widget)
    return area


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    # QHBoxLayout calls that have no meaning here
    def addStretch(self, _stretch: int = 0) -> None:
        pass

    def addWidget(self, widget, _stretch: int = 0) -> None:
        super().addWidget(widget)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), move=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._place(rect, move=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect: QRect, move: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        rows: list[list] = [[]]
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            if x > rect.x() and x + hint.width() > rect.right() + 1:
                x, y, line = rect.x(), y + line + self.spacing(), 0
                rows.append([])
            rows[-1].append((item, x, y, hint))
            x += hint.width() + self.spacing()
            line = max(line, hint.height())
            if move:
                for placed, px, py, size in rows[-1]:
                    placed.setGeometry(QRect(QPoint(px, py + (line - size.height()) // 2), size))
        return y + line - rect.y()


__all__ = ["FlowLayout", "scrollable"]
