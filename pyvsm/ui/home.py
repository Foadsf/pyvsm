"""Home page: recent projects and sample circuits with a picture of each sheet."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout)

from ..model import CircuitGraph
from .themes import active_theme

_PICTURE = QSize(212, 128)


def sheet_picture(circuit: CircuitGraph, size: QSize = _PICTURE, ratio: float = 2.0) -> QPixmap:
    from .canvas_scene import CircuitScene
    scene = CircuitScene(circuit)
    scene.show_grid = False
    theme = active_theme()
    scene.set_theme_colors(theme.canvas_bg, theme.grid_color)
    pix = QPixmap(size * ratio)
    pix.setDevicePixelRatio(ratio)
    pix.fill(scene.backgroundBrush().color())
    painter = QPainter(pix)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
    scene.render(painter, QRectF(4, 4, size.width() - 8, size.height() - 8),
                 scene.itemsBoundingRect().adjusted(-20, -20, 20, 20))
    painter.end()
    return pix


class HomeDialog(QDialog):
    def __init__(self, window) -> None:
        super().__init__(window)
        self.setWindowTitle("PyVSM Home")
        self.resize(1010, 660)
        self._window = window
        self._open = None           # what to do once the page has closed
        title = QLabel("PyVSM")
        title.setStyleSheet("font-size:20pt; font-weight:600;")
        sub = QLabel("Circuits and firmware, simulated together")
        sub.setObjectName("Hint")
        self.recent = QListWidget()
        for path in window._recent_files:
            item = QListWidgetItem(window.short_path(path))
            item.setToolTip(path)
            item.setData(Qt.UserRole, path)
            if not Path(path).is_file():
                item.setFlags(Qt.NoItemFlags)
                item.setToolTip(f"{path}\nnot found")
            self.recent.addItem(item)
        self.recent.itemActivated.connect(lambda it: self._leave(lambda: window.open_or_tell(it.data(Qt.UserRole))))
        left = QVBoxLayout()
        left.addWidget(title)
        left.addWidget(sub)
        left.addSpacing(10)
        for text, slot in (("New Schematic", window.new_project), ("Open Project...", window.open_dialog),
                           ("Import KiCad Schematic...", window.import_kicad_dialog)):
            button = QPushButton(text)
            button.clicked.connect(lambda _=False, run=slot: self._leave(run))
            left.addWidget(button)
        left.addSpacing(10)
        left.addWidget(QLabel("Recent projects" if window._recent_files else "No recent projects yet"))
        left.addWidget(self.recent, 1)

        self.search = QLineEdit()
        self.search.setPlaceholderText("Search samples: LED, sensor, filter, STM32 ...")
        self.search.setAccessibleName("Search samples")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.gallery = QListWidget()
        self.gallery.setViewMode(QListWidget.IconMode)
        self.gallery.setResizeMode(QListWidget.Adjust)
        self.gallery.setMovement(QListWidget.Static)
        self.gallery.setIconSize(_PICTURE)
        self.gallery.setGridSize(QSize(_PICTURE.width() + 16, _PICTURE.height() + 52))
        self.gallery.setWordWrap(True)
        self.gallery.setSpacing(4)
        blank = QPixmap(_PICTURE)
        blank.fill(active_theme().canvas_bg)
        for group, loaders in window.samples().items():
            for name, load in loaders.items():
                item = QListWidgetItem(QIcon(blank), name)
                item.setToolTip(f"{group}: {name}")
                item.setData(Qt.UserRole, load)
                self.gallery.addItem(item)
        self.gallery.itemActivated.connect(lambda it: self._leave(it.data(Qt.UserRole)))
        self.gallery.itemClicked.connect(lambda it: self._leave(it.data(Qt.UserRole)))
        right = QVBoxLayout()
        right.addWidget(self.search)
        right.addWidget(self.gallery, 1)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(16)
        lay.addLayout(left, 1)
        lay.addLayout(right, 3)
        self._next = 0
        self._timer = QTimer(self)          # one picture at a time, so the page can be used at once
        self._timer.timeout.connect(self._draw_next)
        self._timer.start(0)

    def _draw_next(self) -> None:
        if self._next >= self.gallery.count():
            self._timer.stop()
            return
        item = self.gallery.item(self._next)
        self._next += 1
        circuit = self._window.sample_circuit(item.text())
        if circuit is not None:
            item.setIcon(QIcon(sheet_picture(circuit)))

    def _filter(self, text: str) -> None:
        words = text.casefold().split()
        for i in range(self.gallery.count()):
            item = self.gallery.item(i)
            item.setHidden(not all(word in item.toolTip().casefold() for word in words))

    def _leave(self, then) -> None:
        self._open = then
        self.accept()

    def run(self) -> None:
        chosen = self.exec() == QDialog.Accepted
        self._timer.stop()
        self.deleteLater()              # it is a child of the window and would stay with all its pictures
        if chosen and self._open is not None:
            self._open()
