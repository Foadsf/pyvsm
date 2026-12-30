"""Original line icons on a 24 x 24 grid, drawn in the colours of the active theme; no vendor artwork."""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .themes import active_theme

# {i} icon colour, {a} accent, {g} run, {r} stop and delete, {y} pause. Shapes without a fill are strokes.
_SHAPES: dict[str, str] = {
    # simulation
    "run": '<path d="M7 4.5v15l12-7.5z" fill="{g}" stroke="{g}"/>',
    "step": '<path d="M5 5v14l9.5-7z" fill="{a}" stroke="{a}"/><path d="M18.5 5v14" stroke="{a}" stroke-width="2.6"/>',
    "pause": '<path d="M8 5v14M16 5v14" stroke="{y}" stroke-width="3.6"/>',
    "stop": '<rect x="5.5" y="5.5" width="13" height="13" rx="1.5" fill="{r}" stroke="{r}"/>',
    "capture": '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3.6" fill="{r}" stroke="{r}"/>',
    "replay": '<path d="M5 12a7 7 0 1 0 2.2-5.1"/><path d="M4.5 4v4h4"/><path d="M10.5 9v6l4.5-3z" fill="{a}" stroke="{a}"/>',
    # files
    "new": '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><path d="M12 11v6M9 14h6" stroke="{a}"/>',
    "open": '<path d="M3 19V5h6l2 2.5h8V10"/><path d="M3 19l3-9h16l-3 9z" stroke="{a}"/>',
    "save": '<path d="M4 4h13l3 3v13H4z"/><path d="M8 4v5h7V4"/><rect x="7.5" y="13" width="9" height="7" stroke="{a}"/>',
    "home": '<path d="M4 11.5L12 4l8 7.5"/><path d="M6.5 10v10h11V10"/><path d="M10 20v-6h4v6" stroke="{a}"/>',
    # editing
    "undo": '<path d="M8 5L4 9l4 4"/><path d="M4 9h10a5.5 5.5 0 0 1 0 11h-4"/>',
    "redo": '<path d="M16 5l4 4-4 4"/><path d="M20 9H10a5.5 5.5 0 0 0 0 11h4"/>',
    "cut": '<circle cx="7" cy="18" r="2.6"/><circle cx="17" cy="18" r="2.6"/><path d="M8.4 15.8L16 4M15.6 15.8L8 4"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="1.5"/><path d="M16 5V4H4v12h1" stroke="{a}"/>',
    "paste": '<path d="M8 5H5v16h14V5h-3"/><rect x="8.5" y="3" width="7" height="4" rx="1"/><path d="M8.5 12h7M8.5 16h5" stroke="{a}"/>',
    "duplicate": '<rect x="4" y="4" width="10" height="10" rx="1.5"/><rect x="10" y="10" width="10" height="10" rx="1.5" stroke="{a}"/>',
    "rotate": '<path d="M19 12a7 7 0 1 1-2.2-5.1"/><path d="M19.5 3.5v4.2h-4.2"/><rect x="9.5" y="9.5" width="5" height="5" stroke="{a}"/>',
    "mirror_x": '<path d="M12 3v18" stroke="{a}" stroke-dasharray="2.4 2.2"/><path d="M9 6v12L3 18z"/><path d="M15 6v12l6 0z"/>',
    "mirror_y": '<path d="M3 12h18" stroke="{a}" stroke-dasharray="2.4 2.2"/><path d="M6 9h12L18 3z"/><path d="M6 15h12l0 6z"/>',
    "delete": '<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13" stroke="{r}"/><path d="M10.5 11v5.5M13.5 11v5.5" stroke="{r}"/>',
    "find": '<circle cx="10.5" cy="10.5" r="6"/><path d="M15 15l5.5 5.5" stroke="{a}" stroke-width="2.4"/>',
    "properties": '<path d="M4 7h9M17 7h3M4 12h3M11 12h9M4 17h9M17 17h3"/><circle cx="15" cy="7" r="2" stroke="{a}"/><circle cx="9" cy="12" r="2" stroke="{a}"/><circle cx="15" cy="17" r="2" stroke="{a}"/>',
    "align": '<path d="M4 3v18" stroke="{a}"/><rect x="7" y="6" width="12" height="4"/><rect x="7" y="14" width="7" height="4"/>',
    # view
    "zoom_in": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/><path d="M10.5 7.8v5.4M7.8 10.5h5.4" stroke="{a}"/>',
    "zoom_out": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L21 21"/><path d="M7.8 10.5h5.4" stroke="{a}"/>',
    "fit": '<path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/><rect x="8.5" y="8.5" width="7" height="7" stroke="{a}"/>',
    "zoom_area": '<rect x="3.5" y="3.5" width="13" height="10" stroke-dasharray="2.6 2"/><circle cx="14.5" cy="14.5" r="4" stroke="{a}"/><path d="M17.5 17.5L21 21" stroke="{a}"/>',
    "center": '<circle cx="12" cy="12" r="5"/><path d="M12 3v5M12 16v5M3 12h5M16 12h5" stroke="{a}"/>',
    "grid": '<path d="M8.5 3.5v17M15.5 3.5v17M3.5 8.5h17M3.5 15.5h17"/>',
    "theme": '<circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 1 0 16z" fill="{i}"/>',
    # tools
    "pick": '<rect x="4" y="4" width="11" height="14" rx="1"/><path d="M4 8h11"/><path d="M17.5 13v8M13.5 17h8" stroke="{a}" stroke-width="2.2"/>',
    "library": '<path d="M5 4h4v16H5zM9 4h4v16H9z"/><path d="M14 5l3.8-1 3.6 15-3.8 1z" stroke="{a}"/>',
    "check": '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M8 12.5l3 3 5.5-7" stroke="{g}" stroke-width="2.2"/>',
    "bom": '<path d="M5 3h14v18H5z"/><path d="M8.5 8h1M8.5 12h1M8.5 16h1"/><path d="M12 8h4M12 12h4M12 16h4" stroke="{a}"/>',
    "netlist": '<circle cx="6" cy="6" r="2.4"/><circle cx="6" cy="18" r="2.4"/><circle cx="18" cy="12" r="2.4" stroke="{a}"/><path d="M8.4 6H12v12H8.4M12 12h3.6"/>',
    "message_ok": '<circle cx="12" cy="12" r="8" stroke="{g}"/><path d="M8.5 12.3l2.5 2.5 4.6-5.4" stroke="{g}"/>',
    "message_warning": '<path d="M12 4l9 16H3z" stroke="{y}"/><path d="M12 10v4.5M12 17v.4" stroke="{y}" stroke-width="2"/>',
    "message_error": '<circle cx="12" cy="12" r="8" stroke="{r}"/><path d="M12 7.5v6M12 16.4v.4" stroke="{r}" stroke-width="2.2"/>',
    # schematic modes
    "select": '<path d="M6 3l12 10.5h-6.2l3.4 6.3-2.7 1.4-3.3-6.5L6 18.6z" fill="{i}"/>',
    "device": '<rect x="7.5" y="4" width="9" height="16"/><path d="M3 8h4.5M3 12h4.5M3 16h4.5M16.5 8H21M16.5 12H21M16.5 16H21" stroke="{a}"/>',
    "bus": '<path d="M3 17h18" stroke="{a}" stroke-width="4.4"/><path d="M6 5v7l3.5 4M12 5v7l3.5 4"/>',
    "sheet": '<rect x="6.5" y="4.5" width="11" height="15"/><path d="M2.5 9h4M2.5 15h4M17.5 12h4" stroke="{a}"/>',
    "label": '<path d="M3 18.5h18" stroke="{g}" stroke-width="2.2"/><path d="M8 14l2.6-9h2.8l2.6 9M9 11h6"/>',
    "text": '<path d="M4 5h16M4 9.5h16M4 14h11M4 18.5h7"/><path d="M20.5 13l-5.6 6.5-2 .7.5-2.1 5.6-6.4z" stroke="{a}"/>',
    "terminal": '<path d="M3 8h9l5 4-5 4H3z"/><path d="M17 12h4.5" stroke="{a}"/>',
    "ground": '<path d="M12 3v8"/><path d="M4 11h16M7.2 15h9.6M10.2 19h3.6" stroke="{a}"/>',
    "graph": '<path d="M4 3.5V20h16.5"/><path d="M5 15.5c3 0 3-9 6-9s3 8 6 8c1.4 0 2.2-1.4 3-3" stroke="{a}"/>',
    "generator": '<circle cx="12" cy="12" r="8.4"/><path d="M7 12c1.2-5 3.8-5 5 0s3.8 5 5 0" stroke="{a}"/>',
    "probe": '<path d="M4 20l6-6"/><path d="M9 11l4 4 6.5-6.5-4-4z"/><path d="M3 21l2.4-.8-1.6-1.6z" fill="{a}" stroke="{a}"/>',
    "instrument": '<rect x="3" y="4.5" width="18" height="15" rx="1.8"/><path d="M5.5 11.5h2V8.5h2.6v6h2.6v-3h1.4" stroke="{a}"/><path d="M17.6 8.5v.3M17.6 12v.3M17.6 15.5v.3" stroke-width="2.4"/>',
    # 2D graphics and printing
    "line": '<path d="M5 19L19 5"/><circle cx="5" cy="19" r="1.6" fill="{a}" stroke="{a}"/><circle cx="19" cy="5" r="1.6" fill="{a}" stroke="{a}"/>',
    "box": '<rect x="4" y="6" width="16" height="12"/>',
    "circle": '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="1" fill="{a}" stroke="{a}"/>',
    "arc": '<path d="M4 17a9 9 0 0 1 16 0"/><circle cx="4" cy="17" r="1.6" fill="{a}" stroke="{a}"/><circle cx="20" cy="17" r="1.6" fill="{a}" stroke="{a}"/>',
    "path": '<path d="M4 19L6 7l8-3c6 2 8 9 5 14z"/><circle cx="6" cy="7" r="1.5" fill="{a}" stroke="{a}"/>',
    "text2d": '<path d="M5 7V5h14v2M12 5v14M9 19h6"/><path d="M4 21.5h16" stroke="{a}"/>',
    "image": '<rect x="3.5" y="5" width="17" height="14" rx="1"/><path d="M4 17l5-5 4 4 3-3 4 4" stroke="{a}"/><circle cx="16" cy="9" r="1.4"/>',
    "pin": '<path d="M3 12h12" stroke="{a}" stroke-width="2"/><rect x="1.8" y="10.5" width="3" height="3" fill="{a}" stroke="{a}"/><path d="M15 4v16h6"/>',
    "print": '<path d="M7 8V4h10v4"/><path d="M7 17H4V8h16v9h-3"/><rect x="7" y="14" width="10" height="6" stroke="{a}"/>',
}
_FIXED = {False: {"g": "#238a45", "r": "#c43d35", "y": "#c78a12"}, True: {"g": "#4cc38a", "r": "#f0736a", "y": "#e9b949"}}


def icon_names() -> tuple[str, ...]:
    return tuple(_SHAPES)


# The program itself: a chip with a wave on it. Small sizes leave out every second pin and draw thicker.
_APP = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs><linearGradient id="g" x2="0" y2="1">
<stop stop-color="#2f7fd6"/><stop offset="1" stop-color="#174a94"/></linearGradient></defs>
<g stroke="#8fa3b8" stroke-width="{pin}" stroke-linecap="round">{pins}</g>
<rect x="11" y="11" width="42" height="42" rx="8" fill="url(#g)"/>
<path d="M18 32c4.5-17 9.5-17 14 0s9.5 17 14 0" fill="none" stroke="#fff" stroke-width="{line}"
stroke-linecap="round" stroke-linejoin="round"/></svg>"""


def app_picture(px: int) -> QPixmap:
    places = (22, 42) if px < 40 else (19, 32, 45)
    pins = "".join(f'<path d="M{at} 5v54M5 {at}h54"/>' for at in places)
    pix = QPixmap(px, px)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    svg = _APP.format(pins=pins, pin=6 if px < 40 else 4, line=6 if px < 40 else 4)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, px, px))
    p.end()
    return pix


def app_icon() -> QIcon:
    icon = QIcon()
    for px in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(app_picture(px))
    return icon


def _picture(name: str, px: int, colors: dict[str, str], opacity: float) -> QPixmap:
    shape = _SHAPES[name]
    for key, value in colors.items():
        shape = shape.replace("{" + key + "}", value)
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><g fill="none" stroke-width="1.7" '
           f'stroke-linecap="round" stroke-linejoin="round" stroke="{colors["i"]}">{shape}</g></svg>')
    pix = QPixmap(px, px)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setOpacity(opacity)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, px, px))
    p.end()
    return pix


_made: dict[tuple[str, str], QIcon] = {}


def tool_icon(name: str) -> QIcon:
    theme = active_theme()
    if (name, theme.name) not in _made:
        _made[name, theme.name] = _draw(name, theme)
    return _made[name, theme.name]


def _draw(name: str, theme) -> QIcon:
    colors = {"i": QColor(theme.icon).name(), "a": QColor(theme.icon_accent).name(), **_FIXED[theme.dark]}
    icon = QIcon()
    for px in (24, 48):
        icon.addPixmap(_picture(name, px, colors, 1.0), QIcon.Normal)
        icon.addPixmap(_picture(name, px, colors, 0.32), QIcon.Disabled)
    return icon
