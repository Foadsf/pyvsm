"""Workbench and schematic themes. One set of colours per theme; widgets, icons and symbols all take theirs here."""

from __future__ import annotations

from dataclasses import dataclass
from string import Template

from PySide6.QtGui import QColor, QPalette


@dataclass(frozen=True)
class WorkbenchTheme:
    name: str
    # Sheet
    canvas_bg: str
    grid_color: str
    ink: str            # outlines and leads of parts
    body: str           # fill of parts
    accent: str         # selection
    label: str          # reference and value
    wire_idle: str
    probe: str
    pin: str            # pin without a voltage
    supply: str         # power rails and plus signs
    # Window
    window: str
    panel: str          # lists, editors
    raised: str         # tool bars, titles
    border: str
    text: str
    muted: str
    highlight: str      # selected item, pressed tool
    hover: str
    focus: str
    icon: str
    icon_accent: str

    @property
    def dark(self) -> bool:
        return QColor(self.window).lightness() < 128

    @property
    def stylesheet(self) -> str:
        return _QSS.substitute({k: v for k, v in vars(self).items() if isinstance(v, str)})


# Combo boxes, spin boxes, check boxes and scroll arrows keep their native drawing with the palette of
# `qt_palette`: a style sheet that sets their border removes the arrows.
_QSS = Template("""
QWidget { font-family:"Segoe UI"; font-size:9pt; }
QMainWindow, QDialog { background:$window; color:$text; }
QMainWindow::separator { background:$window; width:5px; height:5px; }
QMainWindow::separator:hover { background:$focus; }
QListWidget, QTreeWidget, QTableWidget, QPlainTextEdit, QTextEdit { background:$panel; color:$text; border:1px solid $border; border-radius:4px; }
QLineEdit { background:$panel; color:$text; border:1px solid $border; border-radius:4px; padding:4px 6px; selection-background-color:$focus; selection-color:#ffffff; }
QLineEdit:focus { border-color:$focus; }
QListWidget::item { padding:4px 3px; border-radius:3px; }
QListWidget::item:hover { background:$hover; }
QListWidget::item:selected { background:$highlight; color:$text; }
QHeaderView::section { background:$raised; color:$text; padding:4px; border:none; border-right:1px solid $border; border-bottom:1px solid $border; }
QToolBar { background:$raised; border:none; border-bottom:1px solid $border; spacing:1px; padding:3px 4px; }
QToolBar#ModesToolbar { border-bottom:none; border-right:1px solid $border; padding:4px 3px; spacing:2px; }
QToolBar#SimToolbar { border-bottom:none; border-top:1px solid $border; }
QToolBar::separator:horizontal { background:$border; width:1px; margin:4px 5px; }
QToolBar::separator:vertical { background:$border; height:1px; margin:5px 4px; }
QToolButton { color:$text; padding:4px; border:1px solid transparent; border-radius:5px; }
QToolButton:hover { background:$hover; }
QToolButton:pressed, QToolButton:checked { background:$highlight; border-color:$focus; }
QToolButton:disabled { color:$muted; }
QToolButton#runButton, QToolButton#stopButton, QToolButton#pauseButton, QToolButton#stepButton { padding:5px 9px; border:1px solid $border; background:$panel; }
QToolButton#runButton:hover, QToolButton#stopButton:hover, QToolButton#pauseButton:hover, QToolButton#stepButton:hover { background:$hover; border-color:$focus; }
QToolButton#runButton:disabled, QToolButton#stopButton:disabled, QToolButton#pauseButton:disabled, QToolButton#stepButton:disabled { background:$raised; }
QMenuBar { background:$raised; color:$text; border-bottom:1px solid $border; padding:1px 4px; }
QMenuBar::item { padding:4px 9px; border-radius:4px; background:transparent; }
QMenuBar::item:selected { background:$hover; }
QMenu { background:$panel; color:$text; border:1px solid $border; padding:4px; }
QMenu::item { padding:5px 26px 5px 24px; border-radius:4px; }
QMenu::item:selected { background:$highlight; }
QMenu::item:disabled { color:$muted; }
QMenu::separator { height:1px; background:$border; margin:4px 8px; }
QMenu::icon { padding-left:5px; }
QStatusBar { background:$raised; color:$text; border-top:1px solid $border; }
QStatusBar::item { border:none; }
QStatusBar QLabel { color:$text; padding:0 7px; }
QToolBar#SimToolbar QToolButton[popupMode="1"] { padding-right:24px; }
QToolBar#SimToolbar QToolButton::menu-button { width:18px; border:none; border-left:1px solid $border; border-top-right-radius:5px; border-bottom-right-radius:5px; }
QToolBar#SimToolbar QToolButton::menu-button:hover { background:$highlight; }
QToolButton#messagesButton { padding:1px 8px; }
QDockWidget { color:$text; font-weight:600; }
QDockWidget::title { background:$raised; padding:6px 8px; border-bottom:1px solid $border; }
QPushButton { background:$panel; color:$text; border:1px solid $border; border-radius:5px; padding:5px 12px; }
QPushButton:hover { background:$hover; border-color:$focus; }
QPushButton:pressed, QPushButton:checked { background:$highlight; }
QPushButton:default { border-color:$focus; }
QPushButton:disabled { color:$muted; background:$raised; }
QPushButton#selectorButton { padding:2px 0; min-width:24px; max-width:24px; font-weight:bold; }
QPushButton#addSheetBtn { padding:3px 9px; border:none; background:transparent; color:$muted; }
QPushButton#addSheetBtn:hover { color:$text; background:$hover; }
QTabBar { background:transparent; }
QTabBar::tab { background:transparent; color:$muted; padding:6px 13px; border:none; border-bottom:2px solid transparent; }
QTabBar::tab:hover { color:$text; background:$hover; }
QTabBar::tab:selected { color:$text; border-bottom:2px solid $focus; font-weight:600; }
QTabWidget::pane { border:1px solid $border; }
QScrollBar:vertical, QScrollBar:horizontal { background:transparent; border:none; width:11px; height:11px; margin:0; }
QScrollBar::handle { background:$border; border-radius:4px; margin:2px; min-height:28px; min-width:28px; }
QScrollBar::handle:hover { background:$muted; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:none; }
QAbstractScrollArea::corner { background:$window; }
QGraphicsView { border:1px solid $border; }
QLabel#SheetHeader { color:$muted; padding:4px 10px; }
QLabel#SelectorTitle { font-weight:600; letter-spacing:1px; }
QLabel#Hint { color:$muted; }
QToolTip { background:$panel; color:$text; border:1px solid $border; padding:4px; }
""")

THEMES: dict[str, WorkbenchTheme] = {
    # The colours that circuit simulators have taught people: dark red outlines, pale yellow bodies, green wires.
    "Modern Light": WorkbenchTheme(
        name="Modern Light", canvas_bg="#faf9f2", grid_color="#c6c3b2", ink="#8c2a26", body="#fff8cf",
        accent="#1467d8", label="#26437c", wire_idle="#1a7a3c", probe="#0f6e78", pin="#9a7a74", supply="#a01818",
        window="#eceef1", panel="#ffffff", raised="#f7f8f9", border="#cfd5db", text="#1f2a33", muted="#5c6974",
        highlight="#d3e5f8", hover="#e6eef6", focus="#2f7fd0", icon="#3d4f5e", icon_accent="#2f7fd0"),
    "Modern Dark": WorkbenchTheme(
        name="Modern Dark", canvas_bg="#141a21", grid_color="#33404d", ink="#e39a83", body="#262f39",
        accent="#ffb454", label="#a9c7f2", wire_idle="#4cc38a", probe="#5ccfe0", pin="#7d8b98", supply="#ff8f86",
        window="#11161b", panel="#1a2129", raised="#1f2730", border="#35414d", text="#e2e8ee", muted="#8b99a6",
        highlight="#28486a", hover="#2a3541", focus="#4d9be6", icon="#c3ced8", icon_accent="#6cb2f2"),
    "Classic Blueprint": WorkbenchTheme(
        name="Classic Blueprint", canvas_bg="#0e2542", grid_color="#2a5283", ink="#e8f4ff", body="#163a63",
        accent="#ffbe55", label="#8ce0ff", wire_idle="#5cf29c", probe="#ffd98a", pin="#86a9cf", supply="#ff9d94",
        window="#0a1b31", panel="#102a4a", raised="#123054", border="#2c5180", text="#e8f1fb", muted="#8fb0d3",
        highlight="#235389", hover="#1b426f", focus="#6db7ff", icon="#cfe2f7", icon_accent="#ffbe55"),
}
OLD_NAMES = {"Proteus Dark": "Modern Dark"}

LIGHT_QSS = THEMES["Modern Light"].stylesheet
_active = THEMES["Modern Light"]


def active_theme() -> WorkbenchTheme:
    return _active


def theme_color(name: str) -> QColor:
    """Colour of the active theme: wire, probe, pin, supply, ink, body, accent or label."""
    return QColor(getattr(_active, "wire_idle" if name == "wire" else name))


def _luminance(c: QColor) -> float:
    def linear(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * linear(c.redF()) + 0.7152 * linear(c.greenF()) + 0.0722 * linear(c.blueF())


def contrast(a, b) -> float:
    """Contrast ratio of two colours, 1 to 21, as WCAG 2 defines it."""
    la, lb = sorted((_luminance(QColor(a)), _luminance(QColor(b))))
    return (lb + 0.05) / (la + 0.05)


def readable(color, background, least: float = 4.5) -> QColor:
    """`color`, made lighter or darker in its own hue until it can be read on `background`."""
    c, bg = QColor(color), QColor(background)
    lighter = _luminance(bg) < 0.18
    h, s, lightness, _ = c.getHslF()
    while contrast(c, bg) < least and lightness != (1.0 if lighter else 0.0):
        lightness = min(1.0, lightness + 0.04) if lighter else max(0.0, lightness - 0.04)
        c = QColor.fromHslF(max(h, 0.0), s, lightness)
    return c


def tint(color: str) -> QColor:
    """Fill of a panel that is a light pastel on paper: on a dark sheet only a trace of it stays."""
    c = QColor(color)
    if not _active.dark:
        return c
    body = QColor(_active.body)
    return QColor(*(round(0.90 * a + 0.10 * b) for a, b in zip(body.getRgb()[:3], c.getRgb()[:3])))


def qt_palette(theme: WorkbenchTheme) -> QPalette:
    p = QPalette()
    for role, color in ((QPalette.Window, theme.window), (QPalette.WindowText, theme.text),
                        (QPalette.Base, theme.panel), (QPalette.AlternateBase, theme.raised),
                        (QPalette.Text, theme.text), (QPalette.Button, theme.raised),
                        (QPalette.ButtonText, theme.text), (QPalette.ToolTipBase, theme.panel),
                        (QPalette.ToolTipText, theme.text), (QPalette.Highlight, theme.focus),
                        (QPalette.HighlightedText, "#ffffff"), (QPalette.PlaceholderText, theme.muted),
                        (QPalette.Link, theme.focus), (QPalette.Mid, theme.border), (QPalette.Dark, theme.border)):
        p.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor(theme.muted))
    return p


def apply_canvas_palette(theme: WorkbenchTheme) -> None:
    """Make `theme` the active one and hand its colours to the symbol painters."""
    global _active
    _active = theme
    from . import device_symbols, graphics_items as gi
    gi.INK = QColor(theme.ink)
    gi.BODY = device_symbols.BODY = QColor(theme.body)
    gi.ACCENT = QColor(theme.accent)
    gi.LABEL = QColor(theme.label)
    gi.WIRE_IDLE = QColor(theme.wire_idle)
    device_symbols.WARNING = gi.WARNING = readable("#b3261e", theme.canvas_bg)
