"""Schematic scene: grid snap, placement, modeless green-snap wiring, selection/delete/rotate,
and the bridge that paints simulation results onto wires, probes, LEDs and pins."""

from __future__ import annotations

import math

from pathlib import Path

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtSvg import QSvgGenerator
from PySide6.QtWidgets import (QApplication, QGraphicsEllipseItem, QGraphicsPathItem, QGraphicsScene, QMenu)

from ..model import DEVICE_KINDS, CircuitGraph, ComponentKind, Point, format_si, groups, packages, parse_spice_value
from ..model.block import transform
from ..model.circuit import ALWAYS_USED
from ..model.drawing import centre, mirrored, moved, rotated, sheet_frame
from ..model.types import ComponentKind as K
from ..model.part_numbers import RELAYS
from ..model.routing import Obstacles, body
from .buses import BUS, SHEET, SchematicTools, entry_route
from .device_symbols import symbol_rect
from .drawing import DEFAULT_STYLE, DrawingItem, refresh_drawings
from .graphics_items import (GRID, OPERATED, ComponentItem, JunctionDot, ProbeItem, WireItem,
                             led_level_from_current, lit_segments, to_px, voltage_color)
from .themes import readable, theme_color

PROBE = "PROBE"  # pseudo-kind used by the palette


class _Connections:
    """Where wires can start and end, looked up without walking through the whole circuit."""

    def __init__(self, circuit: CircuitGraph) -> None:
        self.ends: dict[Point, int] = {}                        # pins and wire ends at a point
        self._rows: dict[int, list[tuple[int, int]]] = {}       # y -> x ranges of horizontal wires
        self._columns: dict[int, list[tuple[int, int]]] = {}    # x -> y ranges of vertical wires
        self.pins: set[Point] = set()
        self._parts = tuple(circuit.components.values())
        self._obstacles: Obstacles | None = None
        for comp in circuit.components.values():
            for p in comp.world_pins().values():
                self.pins.add(p)
                self.ends[p] = self.ends.get(p, 0) + 1
        for w in circuit.wires.values():
            a, b = w.start, w.end
            self.ends[a] = self.ends.get(a, 0) + 1
            self.ends[b] = self.ends.get(b, 0) + 1
            if a[1] == b[1]:
                self._rows.setdefault(a[1], []).append((min(a[0], b[0]), max(a[0], b[0])))
            elif a[0] == b[0]:
                self._columns.setdefault(a[0], []).append((min(a[1], b[1]), max(a[1], b[1])))

    def route(self, a: Point, b: Point) -> list[Point]:
        """The corners of a new wire, see `model.routing`."""
        if self._obstacles is None:                             # not needed until somebody draws a wire
            self._obstacles = Obstacles(self.ends, self._rows, self._columns, filter(None, map(body, self._parts)))
        return self._obstacles.route(a, b)

    def on_wire(self, p: Point) -> bool:
        """Between the two ends of a wire."""
        return (any(low < p[0] < high for low, high in self._rows.get(p[1], ()))
                or any(low < p[1] < high for low, high in self._columns.get(p[0], ())))


def _shape_of(comp) -> tuple:
    """What an item takes over from its part only when it is made."""
    room = symbol_rect(comp).getRect() if comp.kind in DEVICE_KINDS else ()
    if comp.kind in (ComponentKind.NET_LABEL, ComponentKind.SHEET_SYMBOL):     # their size follows their texts
        room = tuple(comp.params.values())
    return (comp.kind, comp.rotation_deg, comp.mirror_x, comp.mirror_y, tuple((p.name, p.rel) for p in comp.pins), room,
            comp.device, comp.simulated)


class CircuitScene(SchematicTools, QGraphicsScene):
    status_message = Signal(str)
    edit_properties_requested = Signal(str)   # component ref
    edit_probe_requested = Signal(str)
    selection_refs_changed = Signal(list)
    placement_finished = Signal()
    sheet_menu_requested = Signal(object, object, object)       # screen position, grid point, wire id or None
    drawing_edit_requested = Signal(str)
    child_requested = Signal(str)              # sheet symbol to go into
    symbol_requested = Signal(object)          # (x, y, width, height) of a new sheet symbol
    port_requested = Signal(str, str, int)     # sheet symbol, side, position
    bus_label_requested = Signal(str)          # a label was placed on a bus

    def __init__(self, circuit: CircuitGraph) -> None:
        super().__init__(-4000, -3000, 8000, 6000)
        self.circuit = circuit
        self.interactive = False             # True while a simulation session is alive
        self.placing: ComponentKind | str | None = None
        self.place_rotation = 0
        self.place_params: dict = {}
        self.last_placed: tuple | None = None       # what the Repeat command places again
        self._wire_start: Point | None = None
        self._ghost: QGraphicsPathItem | ComponentItem | None = None
        self._snap_marker: QGraphicsEllipseItem | None = None
        self._results: dict | None = None
        self._items: dict[str, ComponentItem] = {}
        self._wires: dict[str, WireItem] = {}
        self._probes: dict[str, ProbeItem] = {}
        self._current_markers = {}
        self._op_badges: list = []
        self._flow_arrows: list = []
        self._note_items: dict[str, object] = {}
        self._title_block_items: list = []
        self._highlighted_node: str | None = None
        self._last_ext = None
        self._clipboard: dict | None = None
        self._junctions: list[JunctionDot] = []
        self._extras: list = []              # dashed lines of differential probes
        self._index: _Connections | None = None
        self._group_cache: tuple = (None, {})   # the groups of the circuit -> {group: members}
        self._whole: set[str] = set()           # groups that were selected last time
        self._expanding = False
        self._drawings: dict = {}            # 2D graphics and pins (`drawing.py`)
        self.tool = None                     # a drawing or block tool that takes over the mouse
        self.draw_style = dict(DEFAULT_STYLE)
        self.snap_step = 1.0                 # of graphics, in grid units; parts use whole units
        self.mono = self.exporting = False   # while printing or exporting
        self._press_at = None
        self._init_tools()
        self.show_grid = True
        self.grid_style = "dots"             # dots | lines
        self.show_op_annotations = False
        self.show_current_arrows = True
        self.show_title_block = False
        self._grid_color = theme_color("grid_color")
        self.setBackgroundBrush(QBrush(theme_color("canvas_bg")))
        circuit.add_listener(self.refresh)
        self.selectionChanged.connect(self._tell_selection)
        self.refresh()

    def _tell_selection(self) -> None:
        if self._expanding:
            return
        if self.circuit.groups:
            self._select_groups()
        self.selection_refs_changed.emit(self.selected_refs())

    # ------------------------------------------------------------- groups
    def _groups(self) -> dict[str, list[str]]:
        if self._group_cache[0] is not self.circuit.groups:
            members: dict[str, list[str]] = {}
            for leaf, gid in groups.outermost(self.circuit.groups).items():
                members.setdefault(gid, []).append(leaf)
            self._group_cache = (self.circuit.groups, members)
        return self._group_cache[1]

    def _item(self, key: str):
        for group in (self._items, self._wires, self._buses, self._probes, self._drawings):
            if key in group:
                return group[key]
        return None

    def _select_groups(self) -> None:
        """A group is selected as a whole. Ctrl+click on a member of a selected one takes all of it off."""
        toggling = bool(QApplication.keyboardModifiers() & Qt.ControlModifier)
        whole: set[str] = set()
        self._expanding = True
        blocked = self.blockSignals(True)           # one signal for the whole group, not one for each member
        try:
            for gid, members in self._groups().items():
                items = [item for item in map(self._item, members) if item is not None]
                chosen = sum(item.isSelected() for item in items)
                if not chosen:
                    continue
                wanted = not (toggling and gid in self._whole and chosen < len(items))
                for item in items:
                    item.setSelected(wanted)
                if wanted:
                    whole.add(gid)
        finally:
            self._expanding = False
            self.blockSignals(blocked)
        self._whole = whole
        self.viewport_update()

    def viewport_update(self) -> None:
        self.update()

    def _grouped(self, ids) -> bool:
        members = {m for group in self._groups().values() for m in group} if self.circuit.groups else ()
        return any(i in members for i in ids)

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        """A dashed frame around each selected group."""
        super().drawForeground(painter, rect)
        if self.exporting or not self.circuit.groups:
            return
        painter.save()
        painter.setPen(QPen(theme_color("accent"), 1, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        for gid, members in self._groups().items():
            items = [item for item in map(self._item, members) if item is not None]
            if items and all(item.isSelected() for item in items):
                area = QRectF()
                for item in items:
                    area = area.united(item.sceneBoundingRect())
                painter.drawRoundedRect(area.adjusted(-4, -4, 4, 4), 6, 6)
        painter.restore()

    def _values(self, comp) -> dict:
        """The parameters of a part, with those of the instance that a run shows."""
        return self._results["ext"].values.get(comp.ref, comp.params)

    def set_show_current_arrows(self, on: bool) -> None:
        self.show_current_arrows = bool(on)
        self._rebuild_flow_arrows()

    def set_show_title_block(self, on: bool) -> None:
        self.show_title_block = bool(on)
        self._rebuild_title_block()

    def highlight_net_for_wire(self, wire_id: str | None, ext=None) -> str:
        """Highlight every wire segment on the same electrical net as `wire_id` and return a summary.

        `ext`: the nets of the sheet as it is, if the caller has them already."""
        from ..netlist import extract_netlist
        if self._results:
            ext = self._results["ext"]
        elif wire_id and ext is None:
            ext = extract_netlist(self.circuit)
        node = ext.wire_to_node.get(wire_id) if wire_id else None
        self._highlighted_node = node
        highlight_col = QColor("#ffbe0b")
        for wid, item in self._wires.items():
            if node and ext.wire_to_node.get(wid) == node:
                item.set_color(highlight_col)
            elif self._results:
                volts = self._results["v"]
                vmax = max([abs(v) for v in volts.values() if math.isfinite(v)] + [1.0])
                wn = ext.wire_to_node.get(wid)
                item.set_color(voltage_color(volts[wn], vmax) if wn in volts else None)
            else:
                item.set_color(None)
        if not node:
            return ""
        pins = sorted(k for k, n in ext.pin_to_node.items() if n == node)
        v_txt = ""
        if self._results and node in self._results["v"]:
            v_txt = f" | {format_si(self._results['v'][node], 'V')}"
        return f"Net {node} ({len(pins)} pins: {', '.join(pins[:6])}){v_txt}"

    def set_theme_colors(self, canvas_bg: str, grid_color: str) -> None:
        self._grid_color = QColor(grid_color)
        self.setBackgroundBrush(QBrush(QColor(canvas_bg)))
        for w in self._wires.values():
            if not self._results:
                w.set_color(None)
        self.refresh()
        self.invalidate(self.sceneRect(), QGraphicsScene.AllLayers)

    def set_show_op_annotations(self, on: bool) -> None:
        self.show_op_annotations = bool(on)
        self._rebuild_op_badges()
        self._rebuild_flow_arrows()

    def hover_net_text(self, pt: Point) -> str:
        """Return live net name and simulated voltage at grid point `pt`, or empty string."""
        if not self._results:
            return ""
        ext = self._results["ext"]
        volts = self._results["v"]
        node = ext.point_to_node.get(pt)
        if node is None:
            for wid, w in self.circuit.wires.items():
                if self._on_interior(pt, w):
                    node = ext.wire_to_node.get(wid)
                    break
        if node is None:
            return ""
        v = 0.0 if node == "0" else volts.get(node)
        if v is None or not math.isfinite(v):
            return f"Net {node}"
        return f"Net {node}: {format_si(v, 'V')}"

    def export_schematic(self, path: str | Path) -> Path:
        """Export the schematic sheet as crisp vector SVG, PDF, or high-DPI PNG."""
        out = Path(path)
        rect = self.itemsBoundingRect().adjusted(-40, -40, 40, 40)
        if rect.isEmpty():
            rect = QRectF(-200, -150, 400, 300)
        self.exporting = True               # without the handles of selected graphics
        try:
            self._export(out, rect)
        finally:
            self.exporting = False
        return out

    def content_rect(self) -> QRectF:
        """What is drawn, without the frame and title block."""
        rect = QRectF()
        for group in (self._items, self._wires, self._probes, self._drawings, self._note_items):
            for item in group.values():
                rect = rect.united(item.sceneBoundingRect())
        return rect

    def _export(self, out: Path, rect: QRectF) -> None:
        ext = out.suffix.lower()
        if ext == ".svg":
            gen = QSvgGenerator()
            gen.setFileName(str(out))
            gen.setSize(rect.size().toSize())
            gen.setViewBox(QRectF(0, 0, rect.width(), rect.height()))
            p = QPainter(gen)
            try:
                p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
                self.render(p, QRectF(0, 0, rect.width(), rect.height()), rect)
            finally:
                p.end()
        elif ext == ".pdf":
            printer = QPrinter(QPrinter.HighResolution)
            printer.setResolution(self.views()[0].logicalDpiY() if self.views() else 96)      # or the texts outgrow the parts
            printer.setOutputFormat(QPrinter.PdfFormat)
            printer.setOutputFileName(str(out))
            p = QPainter(printer)
            try:
                p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
                target = QRectF(printer.pageRect(QPrinter.DevicePixel))
                self.render(p, target, rect)
            finally:
                p.end()
        else:
            scale = 2.0
            img = QImage(int(rect.width() * scale), int(rect.height() * scale), QImage.Format_ARGB32)
            img.fill(self.backgroundBrush().color())
            p = QPainter(img)
            try:
                p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
                self.render(p, QRectF(0, 0, img.width(), img.height()), rect)
            finally:
                p.end()
            img.save(str(out))

    def set_grid_style(self, style: str) -> None:
        self.grid_style = style
        self.invalidate(self.sceneRect(), QGraphicsScene.BackgroundLayer)

    def set_show_grid(self, on: bool) -> None:
        self.show_grid = bool(on)
        self.invalidate(self.sceneRect(), QGraphicsScene.BackgroundLayer)

    # --------------------------------------------------------------- helpers
    @staticmethod
    def snap(pos: QPointF) -> Point:
        return (round(pos.x() / GRID), round(pos.y() / GRID))

    def _connectable(self, pt: Point) -> bool:
        index = self._index or _Connections(self.circuit)
        return pt in index.ends or index.on_wire(pt)

    def selected_refs(self) -> list[str]:
        out = []
        for it in self.selectedItems():
            if isinstance(it, ComponentItem):
                out.append(it.ref)
            elif isinstance(it, WireItem):      # and bus segments
                out.append(it.wire_id)
            elif isinstance(it, ProbeItem):
                out.append(it.probe_id)
            elif isinstance(it, DrawingItem) and it.key:
                out.append(it.key)
        return out

    # ------------------------------------------------------------- rebuilding
    def refresh(self) -> None:
        if self.circuit.last_change == "live" and self._items:
            for it in self._items.values():  # repaint in place so an ongoing drag is not interrupted
                it.update()
            return
        self._cancel_wiring(silent=True)
        if self._snap_marker is not None and self._snap_marker.scene() is self:
            self.removeItem(self._snap_marker)
        self._snap_marker = None
        for item in (*self._junctions, *self._extras, *self._current_markers.values(), *self._op_badges,
                     *self._flow_arrows, *self._note_items.values()):
            if item.scene() is self:
                self.removeItem(item)
        for group in (self._junctions, self._extras, self._current_markers, self._op_badges, self._flow_arrows,
                      self._note_items):
            group.clear()
        self._index = _Connections(self.circuit)
        self._refresh_wires()
        self._refresh_parts()
        self._refresh_probes()
        self._add_junctions()
        refresh_drawings(self)
        self._refresh_buses()
        for nid, note in self.circuit.notes.items():
            item = self.addSimpleText(note.text, QFont("Segoe UI", note.font_size, QFont.Bold))
            item.setBrush(QBrush(readable(note.color, self.backgroundBrush().color())))
            item.setPos(to_px(note.grid_pos))
            item.setZValue(6)
            self._note_items[nid] = item
        self._rebuild_title_block()
        if self._results:
            self._paint_results()

    # An edit usually touches one part of many, so items whose part did not change stay in the scene. A new item
    # takes the selection over from the one it replaces.
    def _replace(self, group: dict, key: str, item) -> None:
        old = group.get(key)
        selected = old is not None and old.isSelected()
        if old is not None:
            self.removeItem(old)
        self.addItem(item)
        group[key] = item
        if selected:
            item.setSelected(True)

    def _drop_missing(self, group: dict, present) -> None:
        for key in [k for k in group if k not in present]:
            self.removeItem(group.pop(key))

    def _refresh_wires(self) -> None:
        self._drop_missing(self._wires, self.circuit.wires)
        for wid, w in self.circuit.wires.items():
            item = self._wires.get(wid)
            if item is None or item.ends != (w.start, w.end):
                self._replace(self._wires, wid, WireItem(wid, w.start, w.end))
            elif not self._results:
                item.set_color(None)

    def _refresh_parts(self) -> None:
        self._drop_missing(self._items, self.circuit.components)
        for ref, comp in self.circuit.components.items():
            old, shape = self._items.get(ref), _shape_of(comp)
            if old is not None and old.made_for == shape:
                old.adopt(comp)
                continue
            item = ComponentItem(comp, self)
            item.made_for = shape
            if old is not None and old.comp.kind == comp.kind:
                item.device = old.device        # a display keeps its picture until the next frame
            if self.interactive:
                item.setFlag(item.GraphicsItemFlag.ItemIsMovable, False)
            self._replace(self._items, ref, item)

    def _refresh_probes(self) -> None:
        self._drop_missing(self._probes, self.circuit.probes)
        for pid, pr in self.circuit.probes.items():
            old = self._probes.get(pid)
            if old is None or old.label != pr.label or old.pauses != bool(pr.pause) or old.pos() != to_px(pr.grid_pos):
                self._replace(self._probes, pid, ProbeItem(pid, pr.label, pr.grid_pos, bool(pr.pause)))
            elif not self._results:
                old.set_reading(None)
            if pr.reference is not None:
                path = QPainterPath(to_px(pr.grid_pos))
                side = max(pr.grid_pos[0], pr.reference[0]) + 3
                for point in ((side, pr.grid_pos[1]), (side, pr.reference[1]), pr.reference):
                    path.lineTo(to_px(point))
                marker = self.addPath(path, QPen(theme_color("probe"), 1, Qt.DashLine))
                marker.setZValue(-1)
                self._extras.append(marker)
        for probe in self.circuit.current_probes.values():
            component = self.circuit.components[probe.component_ref]
            marker = self.addSimpleText(f"{'→' if probe.direction == 1 else '←'} {probe.label}",
                                        QFont("Consolas", 8))
            marker.setBrush(theme_color("probe"))
            marker.setPos(to_px((component.grid_pos[0] + 2, component.grid_pos[1] - 2)))
            marker.setZValue(4)
            self._current_markers[probe.probe_id] = marker

    def _rebuild_title_block(self) -> None:
        for item in self._title_block_items:
            if item.scene() is self:
                self.removeItem(item)
        self._title_block_items.clear()
        if not self.show_title_block:
            return
        pen = QPen(QColor("#5b6e82"), 2)
        page = sheet_frame(self.circuit.sheet_info)
        if page:                            # a chosen sheet size: the paper edge, and the frame 10 mm inside
            paper = QRectF(*(v * GRID for v in page))
            edge = self.addRect(paper, QPen(QColor("#5b6e82"), 1))
            edge.setZValue(-2)
            self._title_block_items.append(edge)
            frame = paper.adjusted(-1, -1, 1, 1).adjusted(80, 80, -80, -80)
        else:
            bounds = self.itemsBoundingRect()
            if bounds.isEmpty():
                bounds = QRectF(0, 0, 960, 600)
            frame = bounds.adjusted(-80, -80, 120, 120)
            if frame.width() < 900:
                frame.setWidth(900)
            if frame.height() < 600:
                frame.setHeight(600)
        outer = self.addRect(frame, pen)
        outer.setZValue(-2)
        self._title_block_items.append(outer)
        box = QRectF(frame.right() - 280, frame.bottom() - 78, 280, 78)
        tb = self.addRect(box, pen, QBrush(QColor(245, 248, 250, 210) if self.backgroundBrush().color().lightness() > 128 else QColor(24, 34, 46, 220)))
        tb.setZValue(-1)
        self._title_block_items.append(tb)
        info = self.circuit.sheet_info
        text_col = QColor("#123a63") if self.backgroundBrush().color().lightness() > 128 else QColor("#dce4ee")
        lines = [
            f"TITLE: {info.get('title', 'Untitled')}",
            f"REV: {info.get('revision', 'Rev 1.0')}  |  SIZE: {info.get('size', 'A4')}",
            f"AUTHOR: {info.get('author') or '--'}  |  DATE: {info.get('date') or '--'}",
        ]
        for idx, ln in enumerate(lines):
            ti = self.addSimpleText(ln, QFont("Consolas", 8, QFont.Bold if idx == 0 else QFont.Normal))
            ti.setBrush(QBrush(text_col))
            ti.setPos(box.left() + 8, box.top() + 8 + idx * 22)
            ti.setZValue(0)
            self._title_block_items.append(ti)

    def _add_junctions(self) -> None:
        for p, n in self._index.ends.items():
            if n >= 3 or self._index.on_wire(p):
                dot = JunctionDot(p)
                self.addItem(dot)
                self._junctions.append(dot)

    @staticmethod
    def _on_interior(p: Point, w) -> bool:
        a, b = w.start, w.end
        return (a[0] == b[0] == p[0] and min(a[1], b[1]) < p[1] < max(a[1], b[1])) or \
               (a[1] == b[1] == p[1] and min(a[0], b[0]) < p[0] < max(a[0], b[0]))

    # --------------------------------------------------------------- results
    def set_interactive(self, on: bool) -> None:
        self.interactive = on
        if on:
            self._end_tool()
        for it in (*self._items.values(), *self._drawings.values()):
            it.setFlag(it.GraphicsItemFlag.ItemIsMovable, not on)

    def apply_results(self, extracted, node_voltages: dict[str, float], currents: dict[str, float]) -> None:
        volts, amps = dict(node_voltages), dict(currents)
        if sfx := extracted.suffix.lower():         # a child sheet: also under the names that it uses
            for end in ("_w", "_x", "_lat", "_d"):       # nodes inside a part that its symbol shows
                volts.update({k[:-len(sfx + end)] + end: v for k, v in node_voltages.items() if k.endswith(sfx + end)})
            amps.update({k[:-len(sfx) - 1] + ")": v for k, v in currents.items() if k.endswith(sfx + ")")})
        self._results = {"ext": extracted, "v": volts, "i": amps}
        self._paint_results()

    def show_devices(self, states: dict[str, dict]) -> None:
        """Present state of the peripheral parts; only those that changed are painted again."""
        for ref, state in states.items():
            item = self.item_of(ref)
            if item is not None and item.device != state:
                item.device = state
                item.setToolTip("\n".join(state["messages"]))
                item.update()

    def local_ref(self, ref: str) -> str:
        """The name on this sheet of a part of the simulated circuit."""
        sfx = self._results["ext"].suffix if self._results else ""
        return ref[:-len(sfx)] if sfx and ref.endswith(sfx) else ref

    def item_of(self, ref: str):
        return self._items.get(self.local_ref(ref))

    def clear_results(self) -> None:
        self._results = None
        for w in self._wires.values():
            w.set_color(None)
        for it in self._items.values():
            it.led_level = 0.0
            it.pin_colors = {}
            it.segments = {}
            it.meter_text = ""
            it.logic_level = None
            it.relay_energized = False
            it.motor_rpm = 0.0
            it.motor_angle = 0.0
            it.buzzer_active = False
            it.bar_levels = [False, False, False, False]
            it.lcd_lines = ("", "")
            it.device = None
            it.update()
        for pr in self._probes.values():
            pr.set_reading(None)
        for pid, marker in self._current_markers.items():
            probe = self.circuit.current_probes[pid]
            marker.setText(f"{'→' if probe.direction == 1 else '←'} {probe.label}")
        self._clear_op_badges()
        self._clear_flow_arrows()

    def _clear_flow_arrows(self) -> None:
        for item in self._flow_arrows:
            if item.scene() is self:
                self.removeItem(item)
        self._flow_arrows.clear()

    def _rebuild_flow_arrows(self) -> None:
        self._clear_flow_arrows()
        if not self.show_current_arrows or not self._results:
            return
        ext = self._results["ext"]
        volts = self._results["v"]
        for ref, item in self._items.items():
            comp = item.comp
            if comp.kind == K.RESISTOR:
                na = ext.pin_to_node.get(f"{ref}.A")
                nb = ext.pin_to_node.get(f"{ref}.B")
                if na in volts and nb in volts:
                    r_val = parse_spice_value(self._values(comp)["value"])
                    amps = (volts[na] - volts[nb]) / max(r_val, 1e-12)
                    if abs(amps) > 1e-6:
                        pa = to_px(comp.pin_world("A"))
                        pb = to_px(comp.pin_world("B"))
                        mid = QPointF((pa.x() + pb.x()) / 2.0, (pa.y() + pb.y()) / 2.0)
                        dx, dy = (pb.x() - pa.x(), pb.y() - pa.y()) if amps > 0 else (pa.x() - pb.x(), pa.y() - pb.y())
                        ang = math.atan2(dy, dx)
                        p_tip = QPointF(mid.x() + 18 * math.cos(ang), mid.y() + 18 * math.sin(ang))
                        p_l = QPointF(p_tip.x() - 7 * math.cos(ang - 0.55), p_tip.y() - 7 * math.sin(ang - 0.55))
                        p_r = QPointF(p_tip.x() - 7 * math.cos(ang + 0.55), p_tip.y() - 7 * math.sin(ang + 0.55))
                        path = QPainterPath(p_l)
                        path.lineTo(p_tip)
                        path.lineTo(p_r)
                        arr = self.addPath(path, QPen(QColor("#e0532c"), 2.2))
                        arr.setZValue(7)
                        self._flow_arrows.append(arr)

    def _clear_op_badges(self) -> None:
        for item in self._op_badges:
            if item.scene() is self:
                self.removeItem(item)
        self._op_badges.clear()

    def _rebuild_op_badges(self) -> None:
        self._clear_op_badges()
        if not self.show_op_annotations or not self._results:
            return
        ext = self._results["ext"]
        volts = self._results["v"]
        placed_nodes: set[str] = {"0"}
        font = QFont("Consolas", 7, QFont.Bold)
        for pt, node in sorted(ext.point_to_node.items()):
            if node in placed_nodes or node not in volts or not math.isfinite(volts[node]):
                continue
            placed_nodes.add(node)
            label = self.addSimpleText(f"{node}:{format_si(volts[node], 'V')}", font)
            dark = self.backgroundBrush().color().lightness() < 128
            label.setBrush(QBrush(QColor("#73f0a8") if dark else QColor("#0f5132")))
            label.setPos(to_px(pt) + QPointF(6, -16))
            label.setZValue(8)
            self._op_badges.append(label)

    def _paint_results(self) -> None:
        r = self._results
        if not r:
            return
        ext = r["ext"]
        volts = {node: value for node, value in r["v"].items() if math.isfinite(value)}
        nets = set(ext.pin_to_node.values())        # the solver reports internal nodes too
        vmax = max([abs(v) for node, v in volts.items() if node in nets] + [1.0])
        for wid, item in self._wires.items():
            node = ext.wire_to_node.get(wid)
            item.set_color(voltage_color(volts[node], vmax) if node in volts else None)
        for ref, item in self._items.items():
            before = item.look()
            item.pin_colors = {}
            for pin in item.comp.pins:
                node = ext.pin_to_node.get(f"{ref}.{pin.name}")
                if node in volts:
                    item.pin_colors[pin.name] = voltage_color(volts[node], vmax)
            if item.comp.kind == K.LED:
                item.led_level = led_level_from_current(r["i"].get(f"i(vsense_{ref.lower()})", 0.0))
            elif item.comp.kind in (K.SEVEN_SEG, K.SEVEN_SEG_CA):
                item.segments = lit_segments(item.comp, ext.pin_to_node, volts)
            elif item.comp.kind == K.LAMP:
                item.led_level = min(1.0, max(0.0, volts.get(f"{ref.lower()}_x", 0.0)))       # filament temperature
            elif item.comp.kind == K.FUSE:
                item.relay_energized = volts.get(f"{ref.lower()}_lat", 0.0) > 0.5             # blown
            elif item.comp.kind == K.RELAY:
                row, coil = RELAYS[item.comp.params["part"]], volts.get(f"{ref.lower()}_d", 0.0)
                item.relay_energized = coil > (row["drop"] if item.relay_energized else row["pull"])
            elif item.comp.kind == K.VOLTMETER:
                np_node = ext.pin_to_node.get(f"{ref}.+")
                nm_node = ext.pin_to_node.get(f"{ref}.-")
                if np_node in volts and nm_node in volts:
                    dv = volts[np_node] - volts[nm_node]
                    item.meter_text = format_si(dv, "V")
                else:
                    item.meter_text = "-- V"
            elif item.comp.kind == K.AMMETER:
                amps = r["i"].get(f"i(vsense_am_{ref.lower()})", math.nan)
                item.meter_text = format_si(amps, "A") if math.isfinite(amps) else "-- A"
            elif item.comp.kind == K.WATTMETER:
                vp_node = ext.pin_to_node.get(f"{ref}.V+")
                vm_node = ext.pin_to_node.get(f"{ref}.V-")
                amps = r["i"].get(f"i(vsense_wm_{ref.lower()})", math.nan)
                if vp_node in volts and vm_node in volts and math.isfinite(amps):
                    watts = (volts[vp_node] - volts[vm_node]) * amps
                    item.meter_text = format_si(watts, "W")
                else:
                    item.meter_text = "-- W"
            elif item.comp.kind == K.LOGIC_PROBE:
                in_node = ext.pin_to_node.get(f"{ref}.IN")
                thr = parse_spice_value(item.comp.params.get("threshold", "2.5"))
                item.logic_level = (1 if volts[in_node] >= thr else 0) if in_node in volts else None
            elif item.comp.kind == K.RELAY_SPDT:
                cp = ext.pin_to_node.get(f"{ref}.COIL+")
                cm = ext.pin_to_node.get(f"{ref}.COIL-")
                v_pull = parse_spice_value(item.comp.params.get("v_pull", "3.5"))
                if cp in volts and cm in volts:
                    item.relay_energized = abs(volts[cp] - volts[cm]) >= v_pull
            elif item.comp.kind == K.DC_MOTOR:
                mp = ext.pin_to_node.get(f"{ref}.+")
                mm = ext.pin_to_node.get(f"{ref}.-")
                kv = parse_spice_value(self._values(item.comp).get("kv", "300"))
                if mp in volts and mm in volts:
                    dv = volts[mp] - volts[mm]
                    # A continuous run solves the mechanics; elsewhere the motor is taken as settled.
                    speed = volts.get(f"{ref.lower()}_w")
                    item.motor_rpm = dv * kv if speed is None else speed * 30 / math.pi
                    item.motor_angle = (item.motor_angle + item.motor_rpm * 0.04) % 360.0
            elif item.comp.kind == K.BUZZER:
                bp = ext.pin_to_node.get(f"{ref}.+")
                bm = ext.pin_to_node.get(f"{ref}.-")
                vth = parse_spice_value(item.comp.params.get("v_thresh", "1.5"))
                item.buzzer_active = (bp in volts and bm in volts and abs(volts[bp] - volts[bm]) >= vth)
            elif item.comp.kind == K.OPTOCOUPLER:
                item.led_level = led_level_from_current(r["i"].get(f"i(vsense_ok_{ref.lower()})", 0.0))
            elif item.comp.kind == K.LED_BARGRAPH:
                com = ext.pin_to_node.get(f"{ref}.COM")
                v_com = volts.get(com, 0.0)
                item.bar_levels = [
                    (volts.get(ext.pin_to_node.get(f"{ref}.IN{i}"), 0.0) - v_com) > 1.0
                    for i in range(4)
                ]
            elif item.comp.kind == K.STEPPER_MOTOR:
                va = volts.get(ext.pin_to_node.get(f"{ref}.A+"), 0.0) - volts.get(ext.pin_to_node.get(f"{ref}.A-"), 0.0)
                vb = volts.get(ext.pin_to_node.get(f"{ref}.B+"), 0.0) - volts.get(ext.pin_to_node.get(f"{ref}.B-"), 0.0)
                if abs(va) > 0.2 or abs(vb) > 0.2:
                    item.stepper_angle = math.degrees(math.atan2(vb, va)) % 360.0
            if item.look() != before:
                item.update()
        for pid, item in self._probes.items():
            probe = self.circuit.probes[pid]
            node = ext.point_to_node.get(probe.grid_pos)
            value = volts.get(node) if node else None
            if probe.reference is not None:
                other = ext.point_to_node.get(probe.reference)
                value = value - volts.get(other, math.nan) if value is not None else None
            item.set_reading(value)
        for pid, marker in self._current_markers.items():
            probe = self.circuit.current_probes[pid]
            comp = self.circuit.components[probe.component_ref]
            if f"{comp.ref}.{comp.pins[0].name}" not in ext.pin_to_node:      # left out of the simulation
                value = math.nan
            elif comp.kind == K.RESISTOR:
                a, b = (ext.pin_to_node[f"{comp.ref}.{pin}"] for pin in ("A", "B"))
                value = (volts.get(a, math.nan) - volts.get(b, math.nan)) / parse_spice_value(self._values(comp)["value"])
            else:
                name = f"vsense_{comp.ref}" if comp.kind == K.LED else comp.ref
                value = r["i"].get(f"i({name.lower()})", math.nan)
            marker.setText(f"{'→' if probe.direction == 1 else '←'} {probe.label}: {format_si(probe.direction * value, 'A')}")
        self._rebuild_op_badges()
        self._rebuild_flow_arrows()

    # ---------------------------------------------------------------- tools
    def _end_tool(self) -> None:
        if self.tool is not None:
            self.tool.clear()
            self.tool = None

    def begin_placement(self, what: ComponentKind | str | None, params: dict | None = None) -> None:
        self._end_tool()
        self._cancel_wiring()
        self.place_params = dict(params or {})
        self.counting, self._bus_once = False, False
        if what is not None and what not in (BUS, SHEET):
            self.last_placed = (what, self.place_params)
        # Qt's item-data transport turns a str Enum into a plain string.
        # Restore the model type before creating a component.
        self.placing = ComponentKind(what) if what not in (None, PROBE, BUS, SHEET) else what
        self.place_rotation = 0
        self._update_ghost(None)
        self.status_message.emit("" if what is None else
                                 "Click to place - R rotates - Esc / right-click cancels")

    def _cancel_wiring(self, silent: bool = False) -> None:
        self._wire_start = self._bus_start = self._corner = None
        if self._ghost is not None and self._ghost.scene() is self:
            self.removeItem(self._ghost)
        self._ghost = None
        if self._snap_marker is not None and self._snap_marker.scene() is self:
            self._snap_marker.setVisible(False)
        if not silent:
            self.status_message.emit("")

    def _update_ghost(self, pt: Point | None) -> None:
        if self._ghost is not None and self._ghost.scene() is self:
            self.removeItem(self._ghost)
        self._ghost = None
        if pt is None or self.placing is None:
            return
        if self.placing in (BUS, SHEET):
            self._tool_move(pt)
            return
        path = QPainterPath()
        if self.placing == PROBE:
            path.addEllipse(to_px(pt), 4, 4)
            self._ghost = self.addPath(path, QPen(theme_color("probe"), 1.5, Qt.DashLine), QBrush(Qt.NoBrush))
        else:
            from ..model import create_component
            ref = self.circuit.next_part_ref(self.placing, self.place_params)
            comp = create_component(self.placing, ref, pt, self.place_rotation, self.place_params or None)
            if ":" in ref:
                self.status_message.emit(self.unit_hint(ref, comp))
            self._ghost = ComponentItem(comp, self)
            self._ghost.setFlags(self._ghost.GraphicsItemFlag(0))
            self._ghost.setAcceptedMouseButtons(Qt.NoButton)
            self._ghost.setOpacity(.45)
            self.addItem(self._ghost)
        self._ghost.setZValue(10)

    def unit_hint(self, ref: str, comp) -> str:
        """Says which unit a click places, and of which package: the next free one of this device comes first."""
        base, letter = packages.split(ref)
        name = packages.part_name(comp.kind, comp.params)
        which = f"the next free unit of the {name} {base}" if self.circuit.siblings(base) else f"a new {name} package"
        return f"Click to place {ref}, {which} - R rotates - Esc / right-click cancels"

    def _update_wire_preview(self, pt: Point) -> None:
        if self._wire_start is None:
            return
        if self._ghost is not None and self._ghost.scene() is self:
            self.removeItem(self._ghost)
        path = QPainterPath(to_px(self._wire_start))
        for p in self._route(self._wire_start, pt)[1:]:
            path.lineTo(to_px(p))
        self._ghost = self.addPath(path, QPen(theme_color("wire"), 2, Qt.DashLine))
        self._ghost.setZValue(10)

    def _route(self, a: Point, b: Point) -> list[Point]:
        """Across and then down where that is free, else around what is there. A wire enters a bus at 45 degrees."""
        if self._wire_start is not None and self.on_bus(b):
            return entry_route(a, b, self._bus_lines, self.circuit.buses)
        return (self._index or _Connections(self.circuit)).route(a, b) if a != b else [a, b]

    def _show_snap(self, pt: Point | None) -> None:
        if self._snap_marker is None:
            self._snap_marker = self.addEllipse(-7, -7, 14, 14, QPen(theme_color("wire"), 2))
            self._snap_marker.setZValue(11)
        if pt is None:
            self._snap_marker.setVisible(False)
        else:
            self._snap_marker.setPos(to_px(pt))
            self._snap_marker.setVisible(True)

    # ----------------------------------------------------------- mouse input
    def _part_point(self, pos: QPointF) -> Point:
        """Where a part is set down: on the grid, or on the coarser snap step."""
        step = max(1, round(self.snap_step))
        return (round(pos.x() / GRID / step) * step, round(pos.y() / GRID / step) * step)

    def _on_handle(self, pos: QPointF) -> bool:
        return any(isinstance(it, DrawingItem) and it.handle_at(pos) is not None for it in self.selectedItems())

    def mouseMoveEvent(self, ev):
        pt = self.snap(ev.scenePos())
        if self.tool is not None:
            self.tool.move(ev.scenePos())
            ev.accept()
            return
        if ev.buttons() & Qt.LeftButton and self.mouseGrabberItem() is not None:
            super().mouseMoveEvent(ev)      # dragging an item or a handle
            return
        if self.placing is not None:
            self._update_ghost(self._part_point(ev.scenePos()))
        elif self._wire_start is not None:
            self._update_wire_preview(pt)
            self._show_snap(pt if self._connectable(pt) or self.on_bus(pt) else None)
        else:
            near_pin = self._connectable(pt) and (ev.scenePos() - to_px(pt)).manhattanLength() < 12
            self._show_snap(pt if near_pin else None)
            for v in self.views():
                v.viewport().setCursor(Qt.CrossCursor if near_pin else Qt.ArrowCursor)
        super().mouseMoveEvent(ev)

    def mousePressEvent(self, ev):
        pt = self.snap(ev.scenePos())
        if ev.button() == Qt.RightButton:
            if self.placing is not None or self._wire_start is not None or self.tool is not None:
                self.begin_placement(None)
                self._cancel_wiring()
                self.placement_finished.emit()
                ev.accept()
                return
            super().mousePressEvent(ev)
            return
        if ev.button() != Qt.LeftButton:
            super().mousePressEvent(ev)
            return
        if self.tool is not None:
            self._press_at = ev.scenePos()
            self.tool.press(ev.scenePos(), ev.modifiers())
            ev.accept()
            return
        if self.placing == BUS:
            self._bus_click(pt)
            ev.accept()
            return
        if self.placing == SHEET:
            self._sheet_click(pt)
            ev.accept()
            return
        if self.placing is not None:
            self._commit_placement(self._part_point(ev.scenePos()))
            ev.accept()
            return
        if self._on_handle(ev.scenePos()):
            super().mousePressEvent(ev)
            return
        if self._wire_start is not None:
            self._extend_wire(pt)
            ev.accept()
            return
        near_pin = self._connectable(pt) and (ev.scenePos() - to_px(pt)).manhattanLength() < 12
        if near_pin and not self.interactive and self.bus_port_at(pt):
            self.start_bus_at(pt)
            ev.accept()
            return
        if near_pin and not self.interactive and not self.on_bus(pt):     # a label on a bus is picked, not wired from
            self._wire_start = pt
            self.status_message.emit("Wiring: click to bend/finish - Esc cancels")
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self.tool is not None and ev.button() == Qt.LeftButton:
            dragged = self._press_at is not None and (ev.scenePos() - self._press_at).manhattanLength() > GRID / 2
            self.tool.release(ev.scenePos(), dragged)
            ev.accept()
            return
        super().mouseReleaseEvent(ev)
        if ev.button() == Qt.LeftButton and not self.interactive:
            moves = {ref: it.grid_position() for ref, it in self._items.items()
                     if it.grid_position() != self.circuit.components[ref].grid_pos}
            shapes = {key: moved(it.shape_data, *it.offset()) for key, it in self._drawings.items() if not it.pos().isNull()}
            if self.circuit.groups and self._grouped([*moves, *shapes]):    # wires and probes of it go along
                ref = next(iter(moves), None)
                offset = self._items[ref].grid_position() if ref else None
                at = self.circuit.components[ref].grid_pos if ref else None
                dx, dy = (offset[0] - at[0], offset[1] - at[1]) if ref else (round(v) for v in next(
                    it.offset() for it in self._drawings.values() if not it.pos().isNull()))
                for item in self._drawings.values():
                    item.setPos(0, 0)
                chosen = self.selected_refs()
                transform(self.circuit, chosen, "move", (dx, dy))
                return
            if moves or shapes:
                with self.circuit.edit("move"):
                    self.circuit.move_components(moves)
                    self.circuit.update_drawings(shapes)

    def operated_under(self, pos: QPointF, item) -> ComponentItem | None:
        """During a run, the switch, button ... below the label, ground or supply symbol that is on top at this place."""
        if not self.interactive or not isinstance(item, ComponentItem) or item.comp.kind not in (K.NET_LABEL, K.GND, K.POWER_RAIL):
            return None
        return next((other for other in self.items(pos) if isinstance(other, ComponentItem) and other.comp.kind in OPERATED), None)

    def mouseDoubleClickEvent(self, ev):
        if self.tool is not None:
            self.tool.double(ev.scenePos())
            ev.accept()
            return
        item = self.itemAt(ev.scenePos(), self.views()[0].transform()) if self.views() else None
        if isinstance(item, DrawingItem) and item.key and self.placing is None:
            self.drawing_edit_requested.emit(item.key)
            ev.accept()
            return
        if isinstance(item, ProbeItem) and self.placing is None and self._wire_start is None:
            self.edit_probe_requested.emit(item.probe_id)
            ev.accept()
            return
        item = self.operated_under(ev.scenePos(), item) or item
        if isinstance(item, ComponentItem) and self.interactive and item.comp.kind in OPERATED:
            super().mouseDoubleClickEvent(ev)       # two quick clicks operate the part twice
            return
        if isinstance(item, ComponentItem) and self.placing is None and self._wire_start is None:
            signal = self.child_requested if item.comp.kind == K.SHEET_SYMBOL else self.edit_properties_requested
            signal.emit(item.ref)
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)

    def _commit_placement(self, pt: Point) -> None:
        if self.placing == PROBE:
            self.circuit.add_probe(pt)
        else:
            counting = self.counting
            ref = self.circuit.add_component(self.placing, pt, self.place_rotation, self.place_params or None,
                                             self.circuit.next_part_ref(self.placing, self.place_params), auto_split_wire=True)
            self.counting = counting
            if self.placing == K.NET_LABEL:
                self._placed_label(ref, pt)
        self._update_ghost(pt)

    def _extend_wire(self, pt: Point) -> None:
        start = self._wire_start
        assert start is not None
        if pt == start:
            self._cancel_wiring()
            return
        route = self._route(start, pt)
        into_bus = self.on_bus(pt)
        self.circuit.add_wire_path(route)
        # refresh() (via listener) cleared wiring state; continue the chain from empty ground points
        if not into_bus and not self._connectable_before_last(pt):
            self._wire_start = pt
        else:
            self.status_message.emit("")

    def _connectable_before_last(self, pt: Point) -> bool:
        """True when `pt` touches a pin or an existing wire other than the segments just added."""
        for comp in self.circuit.components.values():
            if pt in comp.world_pins().values():
                return True
        n_touching = sum(1 for w in self.circuit.wires.values() if pt in (w.start, w.end) or self._on_interior(pt, w))
        return n_touching > 1

    # ------------------------------------------------------------- keyboard
    def keyPressEvent(self, ev):
        if self._operate(ev, True):
            return
        if self.tool is not None and self.tool.key(ev):
            ev.accept()
            return
        if ev.key() == Qt.Key_Escape:
            self.begin_placement(None)
            self._cancel_wiring()
            self.placement_finished.emit()
            ev.accept()
            return
        super().keyPressEvent(ev)

    def _turn_drawings(self, fn) -> None:
        """Selected graphics turn about their common middle."""
        shapes = {r: self.circuit.drawings[r] for r in self.selected_refs() if r in self.circuit.drawings}
        if shapes:
            middle = centre(shapes.values(), 0.5 if self.snap_step < 1 else 1)
            self.circuit.update_drawings({key: fn(shape, middle) for key, shape in shapes.items()})
            for key in shapes:
                self._drawings[key].setSelected(True)

    def rotate_selection(self) -> None:
        if self.tool is not None and getattr(self.tool, "name", "") == "pin":
            self.tool.rotate()
            return
        if self.placing is not None and self.placing != PROBE:
            self.place_rotation = (self.place_rotation + 90) % 360
            self._update_ghost(None)
            return
        if self._turn_group("rotate"):
            return
        refs = [r for r in self.selected_refs() if r in self.circuit.components]
        with self.circuit.edit("rotate"):
            for r in refs:
                self.circuit.rotate_component(r)
            self._turn_drawings(rotated)

    def _turn_group(self, operation: str) -> bool:
        """A selection with a group in it turns as one block; False if there is none."""
        ids = self.selected_refs()
        if not self.circuit.groups or not self._grouped(ids):
            return False
        try:
            transform(self.circuit, ids, operation)
        except ValueError as exc:
            self.status_message.emit(str(exc))
        return True

    def mirror_selection(self, axis: str = "x") -> None:
        if self._turn_group(f"mirror_{axis}"):
            return
        refs = [r for r in self.selected_refs() if r in self.circuit.components]
        with self.circuit.edit("mirror"):
            for r in refs:
                self.circuit.mirror_component(r, axis)
            self._turn_drawings(lambda shape, middle: mirrored(shape, axis, middle))

    def copy_selection(self) -> int:
        comps = [r for r in self.selected_refs() if r in self.circuit.components]
        wires = [r for r in self.selected_refs() if r in self.circuit.wires or r in self.circuit.buses]
        drawings = [r for r in self.selected_refs() if r in self.circuit.drawings]
        if not comps and not wires and not drawings:
            return 0
        self._clipboard = self.circuit.copy_selection(comps, wires, drawings)
        also = f" and {len(drawings)} graphic(s)" if drawings else ""
        self.status_message.emit(f"Copied {len(comps)} component(s) and {len(wires)} wire(s){also}")
        return len(comps) + len(wires) + len(drawings)

    def paste_selection(self, offset: Point = (4, 4)) -> list[str]:
        if not self._clipboard:
            return []
        new_refs, new_wids = self.circuit.paste_clipboard(self._clipboard, offset=offset)
        self.clearSelection()
        for ref in new_refs:
            if ref in self._items:
                self._items[ref].setSelected(True)
        for wid in new_wids:
            if item := self._wires.get(wid) or self._buses.get(wid):
                item.setSelected(True)
        for key in self.circuit.pasted_drawings:
            self._drawings[key].setSelected(True)
        return new_refs

    def duplicate_selection(self, offset: Point = (4, 4)) -> list[str]:
        if self.copy_selection():
            return self.paste_selection(offset=offset)
        return []

    def delete_selection(self) -> None:
        with self.circuit.edit("delete"):
            for r in self.selected_refs():
                if r in self.circuit.components:
                    self.circuit.remove_component(r)
                elif r in self.circuit.wires or r in self.circuit.buses:
                    self.circuit.remove_wire(r)
                elif r in self.circuit.probes:
                    self.circuit.remove_probe(r)
                elif r in self.circuit.drawings:
                    self.circuit.remove_drawings([r])

    def cut_selection(self) -> None:
        if self.copy_selection():
            self.delete_selection()

    def select_all(self) -> None:
        self.blockSignals(True)         # one change of the selection, not one for each item
        try:
            for item in (*self._items.values(), *self._wires.values(), *self._buses.values(), *self._probes.values(),
                         *self._drawings.values()):
                item.setSelected(True)
        finally:
            self.blockSignals(False)
        self.selectionChanged.emit()

    def select_refs(self, refs) -> None:
        self.clearSelection()
        for ref in refs:
            if ref in self._items:
                self._items[ref].setSelected(True)

    def align_selection(self, edge: str) -> None:
        """Put the origins of the selected parts on one line: left, right, top or bottom."""
        parts = {r: self.circuit.components[r].grid_pos for r in self.selected_refs() if r in self.circuit.components}
        if len(parts) < 2:
            self.status_message.emit("Select two or more parts to align them")
            return
        axis = 0 if edge in ("left", "right") else 1
        line = (min if edge in ("left", "top") else max)(pos[axis] for pos in parts.values())
        self.circuit.move_components({r: (line, pos[1]) if axis == 0 else (pos[0], line) for r, pos in parts.items()})

    # ------------------------------------------------------------ operating switches from the keyboard
    _ACTUATORS = {K.SWITCH: "closed", K.PUSHBUTTON: "pressed", K.LOGIC_STATE: "high"}

    def actuators(self) -> list[str]:
        """Switches, buttons and logic inputs of the sheet; the keys 1 to 9 operate them during a run."""
        return [ref for ref, comp in self.circuit.components.items() if comp.kind in self._ACTUATORS][:9]

    def _operate(self, ev, down: bool) -> bool:
        index = ev.key() - Qt.Key_1
        refs = self.actuators()
        if not self.interactive or ev.modifiers() & ~Qt.KeypadModifier or not 0 <= index < len(refs):
            return False
        if not ev.isAutoRepeat():
            comp = self.circuit.components[refs[index]]
            name = self._ACTUATORS[comp.kind]
            if comp.kind == K.PUSHBUTTON:
                self.circuit.set_param(comp.ref, name, down, record=False)
            elif down:
                self.circuit.set_param(comp.ref, name, not comp.params[name], record=False)
        ev.accept()
        return True

    def keyReleaseEvent(self, ev):
        if not self._operate(ev, False):
            super().keyReleaseEvent(ev)

    def contextMenuEvent(self, ev):
        item = self.itemAt(ev.scenePos(), self.views()[0].transform()) if self.views() else None
        if self.placing is not None or self.tool is not None:
            return
        if isinstance(item, ProbeItem):
            menu = QMenu()
            edit, delete = menu.addAction("Edit Probe..."), menu.addAction("Delete")
            chosen = menu.exec(ev.screenPos())
            if chosen is not None and chosen is edit:
                self.edit_probe_requested.emit(item.probe_id)
            elif chosen is not None and chosen is delete:
                self.circuit.remove_probe(item.probe_id)
            ev.accept()
            return
        if not isinstance(item, ComponentItem):
            wire = item.wire_id if isinstance(item, WireItem) else None
            self.sheet_menu_requested.emit(ev.screenPos(), self.snap(ev.scenePos()), wire)
            ev.accept()
            return
        menu = QMenu()
        act_child = menu.addAction("Go to Child Sheet") if item.comp.kind == K.SHEET_SYMBOL else None
        act_prop = menu.addAction("Edit Properties...")
        act_rot = menu.addAction("Rotate 90\u00b0")
        act_mx = menu.addAction("Mirror Horizontal")
        act_my = menu.addAction("Mirror Vertical")
        act_dup = menu.addAction("Duplicate")
        act_sim = act_bom = None
        if item.comp.kind not in ALWAYS_USED:
            act_sim, act_bom = menu.addAction("Exclude from Simulation"), menu.addAction("Exclude from Parts List")
            for action, off in ((act_sim, not item.comp.simulated), (act_bom, not item.comp.listed)):
                action.setCheckable(True)
                action.setChecked(off)
        units = {}
        if ":" in item.ref:
            base, letter = packages.split(item.ref)
            swap = menu.addMenu("Change Unit To")
            for other in packages.LETTERS[:packages.unit_count(item.comp.kind, item.comp.params)]:
                if other != letter:
                    name = f"{base}:{other}"
                    taken = name in self.circuit.components
                    units[swap.addAction(f"{name}  (swap)" if taken else name)] = name
        grouped = self.circuit.groups and self._grouped([item.ref])
        if not item.isSelected():
            self.clearSelection()
            item.setSelected(True)
        act_group = menu.addAction("Group") if len(self.selected_refs()) > 1 else None
        act_ungroup = menu.addAction("Ungroup") if grouped else None
        menu.addSeparator()
        act_del = menu.addAction("Delete")
        chosen = menu.exec(ev.screenPos())
        if chosen is not None and chosen in (act_sim, act_bom):
            self.circuit.set_use(self.selected_refs(), **{"simulated" if chosen is act_sim else "listed": not chosen.isChecked()})
            return
        if chosen in units:
            self.circuit.set_unit(item.ref, units[chosen])
            return
        if chosen is not None and chosen in (act_group, act_ungroup):
            try:
                (self.circuit.group if chosen is act_group else self.circuit.ungroup)(self.selected_refs())
            except ValueError as exc:
                self.status_message.emit(str(exc))
            return
        if grouped and chosen is not None and chosen in (act_rot, act_mx, act_my, act_dup, act_del):
            {act_rot: self.rotate_selection, act_mx: lambda: self.mirror_selection("x"), act_my: lambda: self.mirror_selection("y"),
             act_dup: self.duplicate_selection, act_del: self.delete_selection}[chosen]()
            return
        if chosen is not None and chosen is act_child:
            self.child_requested.emit(item.ref)
        elif chosen is act_prop:
            self.edit_properties_requested.emit(item.ref)
        elif chosen is act_rot:
            self.circuit.rotate_component(item.ref)
        elif chosen is act_mx:
            self.circuit.mirror_component(item.ref, "x")
        elif chosen is act_my:
            self.circuit.mirror_component(item.ref, "y")
        elif chosen is act_dup:
            self.circuit.duplicate_selection([item.ref], [])
        elif chosen is act_del:
            self.circuit.remove_component(item.ref)

    # ------------------------------------------------------------ background
    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        if not self.show_grid:
            return
        # One dashed line per row instead of one point per crossing; fewer rows when zoomed out.
        scale = painter.worldTransform().m11() or 1.0
        pitch = GRID * (1 if scale > 0.45 else 5 if scale > 0.12 else 25)
        x0, y0 = math.floor(rect.left() / pitch) * pitch, math.floor(rect.top() / pitch) * pitch
        rows = range(y0, int(rect.bottom()) + pitch, pitch)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, self.grid_style == "dots")
        if self.grid_style == "lines":
            pen = QPen(self._grid_color, 0)
            painter.setPen(pen)
            painter.drawLines([QLineF(x0, y, rect.right(), y) for y in rows])
            painter.drawLines([QLineF(x, y0, x, rect.bottom()) for x in range(x0, int(rect.right()) + pitch, pitch)])
        else:
            size = 1.5 / min(scale, 1.5)
            pen = QPen(self._grid_color, size)
            pen.setCapStyle(Qt.FlatCap)
            pen.setDashPattern([1.0, pitch / size - 1.0])
            pen.setDashOffset(0.5)
            painter.setPen(pen)
            painter.drawLines([QLineF(x0, y, rect.right(), y) for y in rows])
        painter.restore()
