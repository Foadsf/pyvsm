"""The way of a wire between two points of a sheet: around the parts, and never over a pin or along another wire,
which would join nets that nobody asked to join."""

from __future__ import annotations

import heapq
import math
from typing import Iterable, Mapping

from .types import ComponentInstance, ComponentKind, Point

Ranges = Mapping[int, list[tuple[int, int]]]
Box = tuple[float, float, float, float]

_TURN, _CROSS, _BODY = 3, 1, 40      # in grid steps: a bend, a wire that is crossed, a step through a part
_ROOM = 14                           # how far a way may lead outside the two points


def body(comp: ComponentInstance) -> Box | None:
    """Where the drawing of a part is, without the lines to its pins. A symbol with one pin has none."""
    if comp.kind == ComponentKind.SHEET_SYMBOL:
        from .hierarchy import size
        (x, y), (width, height) = comp.grid_pos, size(comp.params)
        return x + 0.5, y + 0.5, x + width - 0.5, y + height - 0.5
    pins = list(comp.world_pins().values())
    if len(pins) < 2:
        return None
    xs, ys = [p[0] for p in pins], [p[1] for p in pins]
    left, right, top, bottom = min(xs), max(xs), min(ys), max(ys)
    sideways = all(x in (left, right) for x in xs) and right - left > 1        # the pins leave to the left and right
    upright = not sideways and all(y in (top, bottom) for y in ys) and bottom - top > 1
    dx, dy = (-0.9 if upright else 0.5), (-0.9 if sideways else 0.5)
    return left + dx, top + dy, right - dx, bottom - dy


class Obstacles:
    """What is on the sheet: `ends` are pins and wire ends, `rows` and `columns` the ranges of the wires."""

    def __init__(self, ends: Iterable[Point], rows: Ranges, columns: Ranges, bodies: Iterable[Box]) -> None:
        self.ends = ends
        # A step from p to q is looked up as p + q, twice its middle.
        self._wired: set[Point] = set()             # steps along a wire
        self._crossed: set[Point] = set()           # points of a wire between its ends
        self._inside: set[Point] = set()            # steps through a part
        for y, ranges in rows.items():
            for low, high in ranges:
                self._wired.update((2 * x + 1, 2 * y) for x in range(low, high))
                self._crossed.update((x, y) for x in range(low + 1, high))
        for x, ranges in columns.items():
            for low, high in ranges:
                self._wired.update((2 * x, 2 * y + 1) for y in range(low, high))
                self._crossed.update((x, y) for y in range(low + 1, high))
        for left, top, right, bottom in bodies:
            for x in range(math.floor(2 * left) + 1, math.ceil(2 * right)):
                self._inside.update((x, y) for y in range(math.floor(2 * top) + 1, math.ceil(2 * bottom)) if (x + y) % 2)

    def _blocked(self, p: Point, q: Point) -> bool:
        middle = p[0] + q[0], p[1] + q[1]
        return middle in self._wired or middle in self._inside

    def _clean(self, path: list[Point]) -> bool:
        """Nothing is touched between the ends, and no part is crossed."""
        goal = path[-1]
        for corner in path[1:-1]:
            if corner in self.ends or corner in self._crossed:
                return False
        for p, q in zip(path, path[1:]):
            step = ((q[0] > p[0]) - (q[0] < p[0]), (q[1] > p[1]) - (q[1] < p[1]))
            while p != q:
                after = p[0] + step[0], p[1] + step[1]
                if (after in self.ends and after != goal) or self._blocked(p, after):
                    return False
                p = after
        return True

    def route(self, a: Point, b: Point) -> list[Point]:
        """Corners from a to b. An L, across first, where that is free; it is also the answer when there is no way."""
        plain = [a, b] if a[0] == b[0] or a[1] == b[1] else [a, (b[0], a[1]), b]
        for path in (plain, [a, (a[0], b[1]), b]):
            if len(path) == 2 or len(plain) == 3:
                if self._clean(path):
                    return path
        return self._search(a, b) or plain

    def _search(self, a: Point, b: Point) -> list[Point] | None:
        left, right = min(a[0], b[0]) - _ROOM, max(a[0], b[0]) + _ROOM
        top, bottom = min(a[1], b[1]) - _ROOM, max(a[1], b[1]) + _ROOM
        ends, wired, crossed, inside = self.ends, self._wired, self._crossed, self._inside
        best: dict[tuple[Point, int], float] = {}
        came: dict[tuple[Point, int], tuple[Point, int] | None] = {}
        queue: list[tuple[float, float, Point, int, tuple[Point, int] | None]] = [(0.0, 0.0, a, way, None) for way in range(4)]
        while queue:
            _, cost, p, way, before = heapq.heappop(queue)
            if (p, way) in came:
                continue
            came[p, way] = before
            if p == b:
                return self._corners(came, (p, way))
            for turn, (dx, dy) in enumerate(((1, 0), (0, 1), (-1, 0), (0, -1))):
                if turn != way and (p == a or (turn - way) % 4 == 2 or p in crossed):      # a bend on a wire joins it
                    continue
                q, middle = (p[0] + dx, p[1] + dy), (2 * p[0] + dx, 2 * p[1] + dy)
                if not (left <= q[0] <= right and top <= q[1] <= bottom) or (q in ends and q != b) or middle in wired:
                    continue
                new = cost + 1 + _TURN * (turn != way) + _BODY * (middle in inside) + _CROSS * (q != b and q in crossed)
                if new < best.get((q, turn), float("inf")):
                    best[q, turn] = new
                    # Twice the distance: a way that is good enough, found while the mouse moves.
                    guess = new + 2 * (abs(q[0] - b[0]) + abs(q[1] - b[1]))
                    heapq.heappush(queue, (guess, new, q, turn, (p, way)))
        return None

    @staticmethod
    def _corners(came: dict, state: tuple[Point, int] | None) -> list[Point]:
        points = []
        while state is not None:
            points.append(state[0])
            state = came[state]
        points.reverse()
        return [p for i, p in enumerate(points) if i in (0, len(points) - 1)
                or not (points[i - 1][0] == p[0] == points[i + 1][0] or points[i - 1][1] == p[1] == points[i + 1][1])]