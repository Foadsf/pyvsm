"""Workbench & schematic theme definitions (Modern Light, Proteus Dark, Blueprint)."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor


@dataclass(frozen=True)
class WorkbenchTheme:
    name: str
    stylesheet: str
    canvas_bg: str
    grid_color: str
    ink: str
    body: str
    accent: str
    label: str
    wire_idle: str


LIGHT_QSS = """
QMainWindow, QDockWidget, QDialog { background:#e9ecee; color:#27363e; }
QWidget { color:#27363e; font-family:"Segoe UI"; font-size:9pt; }
QListWidget, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget, QPlainTextEdit {
    background:white; color:#1f2d35; border:1px solid #b4bdc3; padding:3px;
}
QHeaderView::section { background:#dfe5ea; color:#27363e; padding:4px; border:1px solid #c2cbd1; }
QListWidget::item { padding:4px; }
QListWidget::item:selected { background:#d0e1ee; color:#173750; }
QToolBar { background:#eef0f2; border:1px solid #c9ced1; spacing:2px; padding:2px; }
QToolButton { padding:4px; border:1px solid transparent; }
QToolButton:hover { background:#deebf4; border-color:#98b8cd; }
QToolButton:checked { background:#c6deed; border-color:#6c9bb9; }
QToolButton:disabled { color:#92999d; }
QMenuBar, QMenu { background:#f3f4f5; color:#27363e; }
QMenu::item:selected { background:#d0e1ee; }
QStatusBar { background:#e3e7ea; border-top:1px solid #bbc3c9; }
QDockWidget::title { background:#d9e0e5; padding:5px; font-weight:bold; }
QPushButton { background:#edf0f2; border:1px solid #a9b4bc; padding:5px 10px; }
QPushButton:hover { background:#deebf4; }
QLabel#SheetHeader { background:#dbe6ee; padding:6px 10px; color:#254660; font-weight:bold; }
"""

DARK_QSS = """
QMainWindow, QDockWidget, QDialog { background:#181e26; color:#dce4ee; }
QWidget { color:#dce4ee; font-family:"Segoe UI"; font-size:9pt; }
QListWidget, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget, QPlainTextEdit {
    background:#11161c; color:#e6edf5; border:1px solid #323e4d; padding:3px;
}
QHeaderView::section { background:#232c37; color:#dce4ee; padding:4px; border:1px solid #323e4d; }
QListWidget::item { padding:4px; }
QListWidget::item:selected { background:#27496d; color:#ffffff; }
QToolBar { background:#1f2731; border:1px solid #2e3947; spacing:2px; padding:2px; }
QToolButton { color:#dce4ee; padding:4px; border:1px solid transparent; }
QToolButton:hover { background:#2a3848; border-color:#4b6b8f; }
QToolButton:checked { background:#264b73; border-color:#69a1dc; }
QToolButton:disabled { color:#627080; }
QMenuBar, QMenu { background:#1f2731; color:#dce4ee; }
QMenu::item:selected { background:#27496d; }
QStatusBar { background:#141a21; border-top:1px solid #2e3947; color:#b8c6d6; }
QDockWidget::title { background:#222c37; color:#e6edf5; padding:5px; font-weight:bold; }
QPushButton { background:#26313e; color:#e6edf5; border:1px solid #3f5064; padding:5px 10px; }
QPushButton:hover { background:#314254; }
QTabBar::tab { background:#1f2731; color:#b8c6d6; padding:5px 10px; border:1px solid #2e3947; }
QTabBar::tab:selected { background:#28384a; color:#ffffff; }
QScrollBar:vertical, QScrollBar:horizontal { background:#141a21; border:none; width:10px; height:10px; }
QScrollBar::handle:vertical, QScrollBar::handle:horizontal { background:#324152; border-radius:4px; min-height:20px; min-width:20px; }
QScrollBar::handle:hover { background:#455b73; }
QScrollBar::add-line, QScrollBar::sub-line { background:none; border:none; }
QLabel#SheetHeader { background:#203042; padding:6px 10px; color:#8ec5fc; font-weight:bold; }
"""

THEMES: dict[str, WorkbenchTheme] = {
    "Modern Light": WorkbenchTheme(
        name="Modern Light",
        stylesheet=LIGHT_QSS,
        canvas_bg="#ffffef",
        grid_color="#c8c9b6",
        ink="#243b9b",
        body="#f8f8e7",
        accent="#c05d16",
        label="#6b183c",
        wire_idle="#187b35",
    ),
    "Proteus Dark": WorkbenchTheme(
        name="Proteus Dark",
        stylesheet=DARK_QSS,
        canvas_bg="#101720",
        grid_color="#253445",
        ink="#68b5ff",
        body="#1b2634",
        accent="#ffb86c",
        label="#f1c453",
        wire_idle="#3ddc84",
    ),
    "Classic Blueprint": WorkbenchTheme(
        name="Classic Blueprint",
        stylesheet=LIGHT_QSS,
        canvas_bg="#0e2542",
        grid_color="#1f4473",
        ink="#e8f4ff",
        body="#133359",
        accent="#ffbe55",
        label="#8ce0ff",
        wire_idle="#5cf29c",
    ),
}


def apply_canvas_palette(theme: WorkbenchTheme) -> None:
    """Update graphics_items module colors so all items repaint cleanly in the active theme."""
    from . import graphics_items as gi
    gi.INK = QColor(theme.ink)
    gi.BODY = QColor(theme.body)
    gi.ACCENT = QColor(theme.accent)
    gi.LABEL = QColor(theme.label)
    gi.WIRE_IDLE = QColor(theme.wire_idle)
