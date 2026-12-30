"""The schematic side of buses, sheet symbols and numbered labels: items and the drawing tools of the scene."""

from __future__ import annotations

import re

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import QGraphicsPathItem

from ..model import ComponentKind as K, Point
from ..model.buses import Lines, is_bus_label
from .graphics_items import WireItem, to_px
from .sheet_symbol import BUS_WIDTH
from .themes import theme_color

BUS, SHEET = "BUS", "SHEET"        # pseudo-kinds of the drawing tools


class BusItem(WireItem):
    """A thick line; it takes no voltage colour."""

    def _apply_pen(self) -> None:
        pen = QPen(theme_color("accent" if self.isSelected() else "label"), BUS_WIDTH)
        pen.setCapStyle(Qt.RoundCap)
        self.setPen(pen)

    def set_color(self, color) -> None:
        self._apply_pen()

    def shape(self) -> QPainterPath:
        path = QPainterPath(self.line().p1())
        path.lineTo(self.line().p2())
        stroker = QPainterPathStroker()
        stroker.setWidth(BUS_WIDTH + 6)
        return stroker.createStroke(path)


class BusDot(QGraphicsPathItem):
    def __init__(self, pt: Point) -> None:
        super().__init__()
        path = QPainterPath()
        path.addEllipse(to_px(pt), BUS_WIDTH, BUS_WIDTH)
        self.setPath(path)
        self.setBrush(QBrush(theme_color("label")))
        self.setPen(QPen(Qt.NoPen))
        self.setZValue(2)


def entry_route(a: Point, b: Point, lines: Lines, segments: dict) -> list[Point]:
    """The way of a wire from `a` into the bus clicked at `b`: straight, then 45 degrees into the line."""
    found = lines.at(b)
    seg = segments[found[0]]
    u, v = (0, 1) if seg.start[0] == seg.end[0] else (1, 0)      # across and along the bus

    def point(across, along):
        return (across, along) if u == 0 else (along, across)

    side = 1 if b[u] > a[u] else -1         # the wire comes from below or left of the bus
    lean = -1 if a[v] > b[v] else 1
    end = point(b[u], b[v] + lean)
    if not lines.at(end):
        lean, end = -lean, point(b[u], b[v] - lean)
    bend = point(b[u] - side, b[v])
    if a[v] == b[v] or abs(bend[u] - a[u]) <= 1:
        path = [a, point(a[u], b[v]), bend, end]
    else:
        path = [a, point(bend[u] - side, a[v]), point(bend[u] - side, b[v]), bend, end]
    return [p for i, p in enumerate(path) if i == 0 or p != path[i - 1]]


def next_label(text: str) -> str | None:
    """D0 -> D1, A[3] -> nothing: only a name that ends in a number counts on."""
    found = re.fullmatch(r"(.*?)(\d+)", text)
    return f"{found[1]}{int(found[2]) + 1}" if found else None


class SchematicTools:
    """Part of `CircuitScene`: the bus and sheet symbol tools, bus items and counting labels."""

    def _init_tools(self) -> None:
        self._buses: dict[str, BusItem] = {}
        self._bus_lines: Lines = Lines(())
        self._bus_start: Point | None = None
        self._bus_once = False              # started at a port: back to selection when it ends
        self._corner: Point | None = None   # first corner of a new sheet symbol
        self.counting = False               # the next label gets the next number
        self.last_label_ref: str | None = None

    def on_bus(self, pt: Point) -> bool:
        return bool(self._bus_lines.at(pt))

    def _refresh_buses(self) -> None:
        buses = self.circuit.buses
        self._bus_lines = Lines(buses.values())
        self._drop_missing(self._buses, buses)
        for bid, seg in buses.items():
            item = self._buses.get(bid)
            if item is None or item.ends != (seg.start, seg.end):
                self._replace(self._buses, bid, BusItem(bid, seg.start, seg.end))
            else:
                item._apply_pen()
        ends: dict[Point, int] = {}
        for seg in buses.values():
            for p in (seg.start, seg.end):
                ends[p] = ends.get(p, 0) + 1
        for p, count in ends.items():
            if count >= 3 or len(self._bus_lines.at(p)) > count:
                dot = BusDot(p)
                self.addItem(dot)
                self._junctions.append(dot)

    def bus_port_at(self, pt: Point) -> bool:
        return any(comp.kind == K.SHEET_SYMBOL and any(is_bus_label(name) and at == pt for name, at in comp.world_pins().items())
                   for comp in self.circuit.components.values())

    def start_bus_at(self, pt: Point) -> None:
        self.begin_placement(BUS)
        self._bus_start, self._bus_once = pt, True
        self.status_message.emit("Bus: click to bend or finish - Esc cancels")

    def symbol_at(self, pt: Point):
        """The sheet symbol at a point and the nearest of its sides there, as (part, side, offset, on the edge)."""
        for comp in self.circuit.components.values():
            if comp.kind != K.SHEET_SYMBOL:
                continue
            width, height = _size(comp)
            x, y = pt[0] - comp.grid_pos[0], pt[1] - comp.grid_pos[1]
            if 0 <= x <= width and 0 <= y <= height:
                distance, side = min((x, "L"), (width - x, "R"), (y, "T"), (height - y, "B"))
                return comp, side, y if side in "LR" else x, distance <= 1
        return None

    def _bus_click(self, pt: Point) -> None:
        start = self._bus_start
        if start is None:
            self._bus_start = pt
            self.status_message.emit("Bus: click to bend or finish - right-click ends it")
            return
        ends_here = pt == start or self.on_bus(pt) or self.bus_port_at(pt)
        once = self._bus_once
        if pt != start:
            self.circuit.add_bus_path(self._route(start, pt))       # the refresh ends the preview
        if not ends_here:
            self._bus_start, self._bus_once = pt, once
        elif once:
            self.begin_placement(None)
            self.placement_finished.emit()
        else:
            self._cancel_wiring()

    def _sheet_click(self, pt: Point) -> None:
        if self._corner is None:
            found = self.symbol_at(pt)
            if found is not None:
                comp, side, offset, edge = found
                if edge:
                    self.port_requested.emit(comp.ref, side, offset)
                else:
                    self.status_message.emit("Click the edge of a sheet symbol for a port, or an empty place for a new one")
                return
            self._corner = pt
            self.status_message.emit("Sheet symbol: click the opposite corner")
            return
        a, self._corner = self._corner, None
        x, y = min(a[0], pt[0]), min(a[1], pt[1])
        width, height = abs(pt[0] - a[0]), abs(pt[1] - a[1])
        self._update_ghost(None)
        if width >= 4 and height >= 4:
            self.symbol_requested.emit((x, y, width, height))
        else:
            self.status_message.emit("A sheet symbol is at least 4 by 4 grid steps")

    def _tool_move(self, pt: Point) -> None:
        start = self._bus_start if self.placing == BUS else self._corner
        if self._ghost is not None and self._ghost.scene() is self:
            self.removeItem(self._ghost)
        path = QPainterPath()
        if start is None:
            path.addEllipse(to_px(pt), 4, 4)
        elif self.placing == BUS:
            path.moveTo(to_px(start))
            for p in self._route(start, pt)[1:]:
                path.lineTo(to_px(p))
        else:
            path.addRect(QRectF(to_px(start), to_px(pt)).normalized())
        width = BUS_WIDTH if self.placing == BUS and start is not None else 1.5
        self._ghost = self.addPath(path, QPen(theme_color("label"), width, Qt.SolidLine if width > 2 else Qt.DashLine))
        self._ghost.setOpacity(.5)
        self._ghost.setZValue(10)

    def _placed_label(self, ref: str, pt: Point) -> None:
        """After a label has been placed: count on, or ask for the name of a bus."""
        self.last_label_ref = ref
        text = str(self.circuit.components[ref].params["label"])
        if self.counting and (following := next_label(text)) is not None:
            self.place_params = {**self.place_params, "label": following}
            self.status_message.emit(f"Click for label {following} - Esc ends")
        elif self.on_bus(pt) and not is_bus_label(text):
            self.bus_label_requested.emit(ref)


def _size(comp) -> tuple[int, int]:
    from ..model.hierarchy import size
    return size(comp.params)


__all__ = ["BUS", "BusItem", "SHEET", "SchematicTools", "entry_route", "next_label"]
