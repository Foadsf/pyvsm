"""Drawing without a mouse: place parts where they touch nothing and route wires that join only what was asked.

Every change is checked against the connectivity that the netlist extractor sees. A person may open the result, so a
part goes next to the pin it is joined to, every ground connection gets a symbol of its own, and wires go around parts."""

from __future__ import annotations

from ..model import CircuitGraph, ComponentKind as K, WireSegment, create_component, pins_of, rotate_point
from ..model.hierarchy import size
from ..netlist import extract_netlist

_SYMBOLS = {K.GND: (0, -1), K.POWER_RAIL: (0, 1), K.NET_LABEL: (-1, 0)}      # one pin, and the side it is on
_GROUND_NEAR = 6        # a ground symbol within this distance is used again


def nets(circuit: CircuitGraph) -> set[frozenset[str]]:
    """Connectivity as a set of groups of pins."""
    groups: dict[str, set[str]] = {}
    for pin, node in extract_netlist(circuit, everything=True).pin_to_node.items():
        groups.setdefault(node, set()).add(pin)
    return {frozenset(group) for group in groups.values()}


def point_of(circuit: CircuitGraph, pin: str) -> tuple[int, int]:
    ref, _, name = pin.partition(".")
    comp = circuit.components.get(ref)
    if comp is None:
        raise ValueError(f"no part {ref!r} on this sheet; parts: {', '.join(circuit.components) or 'none'}")
    if name not in [p.name for p in comp.pins]:
        raise ValueError(f"{ref} has no pin {name!r}; its pins: {', '.join(p.name for p in comp.pins)}")
    return comp.pin_world(name)


# ------------------------------------------------------------------------------ places
def _box(points, side=None) -> tuple[float, float, float, float]:
    """The body of a part with pins at these points (left, top, right, bottom), without the lines of its pins."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    if side:                                        # a symbol: its body is opposite to its pin
        x, y = xs[0] - side[0], ys[0] - side[1]
        return x - 1, y - 1, x + 1, y + 1
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    sides = _sides(points)
    return (left + (0.5 if (-1, 0) in sides else -1), top + (0.5 if (0, -1) in sides else -1),
            right - (0.5 if (1, 0) in sides else -1), bottom - (0.5 if (0, 1) in sides else -1))


def _sides(points) -> dict[tuple[int, int], list]:
    """The sides of a part with pins, and these pins. A pin at a corner belongs to the longer row."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    if left == right or top == bottom:                      # a line of pins: only its ends count
        rows = {(-1, 0): [(left, top)], (1, 0): [(right, top)]} if left != right else {(0, -1): [(left, top)], (0, 1): [(left, bottom)]}
        return rows if len(points) > 1 else {}
    rows = {(-1, 0): [p for p in points if p[0] == left], (1, 0): [p for p in points if p[0] == right],
            (0, -1): [p for p in points if p[1] == top], (0, 1): [p for p in points if p[1] == bottom]}
    corners = {(x, y) for x in (left, right) for y in (top, bottom)}
    if any(set(rows[side]) - corners for side in ((-1, 0), (1, 0))) or not any(set(rows[side]) - corners for side in ((0, -1), (0, 1))):
        rows[0, -1], rows[0, 1] = ([p for p in rows[side] if p not in corners] for side in ((0, -1), (0, 1)))
    else:
        rows[-1, 0], rows[1, 0] = ([p for p in rows[side] if p not in corners] for side in ((-1, 0), (1, 0)))
    return {side: pins for side, pins in rows.items() if pins}


def _turned(side, rotation: int):
    return rotate_point(side, rotation) if side else None


def _boxes(circuit: CircuitGraph) -> list[tuple]:
    out = []
    for c in circuit.components.values():
        if c.kind == K.SHEET_SYMBOL:                        # a rectangle, with or without ports
            (x, y), (width, height) = c.grid_pos, size(c.params)
            out.append((x + 0.5, y + 0.5, x + width - 0.5, y + height - 0.5))
        else:
            out.append(_box(list(c.world_pins().values()), _turned(_SYMBOLS.get(c.kind), c.rotation_deg)))
    return out


def _crosses(p, q, box) -> bool:
    """Whether the wire from p to q runs through a body."""
    left, top, right, bottom = box
    return min(p[0], q[0]) < right and max(p[0], q[0]) > left and min(p[1], q[1]) < bottom and max(p[1], q[1]) > top


def _side(points, own) -> tuple[int, int]:
    """The direction in which a pin leaves its part."""
    return next((side for side, pins in _sides(points).items() if own in pins), (1, 0))


class _Sheet:
    """What a new part must not touch."""

    def __init__(self, circuit: CircuitGraph) -> None:
        self.boxes = _boxes(circuit)
        self.pins = {p for c in circuit.components.values() for p in c.world_pins().values()}
        self.wires = [(w.start, w.end) for w in circuit.wires.values()]

    def free(self, points, side, gap: float) -> bool:
        left, top, right, bottom = _box(points, side)
        tall = gap + 1.5 if side is None else gap           # names and values are above and below
        wide = left - gap, top - tall, right + gap, bottom + tall
        return not (any(b[0] < wide[2] and b[2] > wide[0] and b[1] < wide[3] and b[3] > wide[1] for b in self.boxes)
                    or any(wide[0] < x < wide[2] and wide[1] < y < wide[3] for x, y in self.pins)
                    or any(_crosses(p, q, (left - 0.5, top - 0.5, right + 0.5, bottom + 0.5)) for p, q in self.wires)
                    or any(min(p[0], q[0]) <= x <= max(p[0], q[0]) and min(p[1], q[1]) <= y <= max(p[1], q[1])
                           for x, y in points for p, q in self.wires))


def _offsets(kind: K, rotation: int, params: dict | None = None) -> dict[str, tuple[int, int]]:
    return {pin.name: rotate_point(pin.rel, rotation) for pin in pins_of(kind, params)}


def free_position(circuit: CircuitGraph, kind: K, rotation: int = 0, params: dict | None = None) -> tuple[int, int]:
    """A place for a part that is not joined to anything yet: to the right of the others, or below them."""
    offsets, side, sheet = list(_offsets(kind, rotation, params).values()), _turned(_SYMBOLS.get(kind), rotation), _Sheet(circuit)
    if not sheet.boxes:
        return 0, 0
    left, top = min(b[0] for b in sheet.boxes), min(b[1] for b in sheet.boxes)
    box = _box(offsets, side)
    first = round(left - box[0]), round(top - box[1])
    for index in range(100_000):
        row, column = divmod(index, 24)
        x, y = first[0] + 4 * column, first[1] + 4 * row
        if sheet.free([(x + dx, y + dy) for dx, dy in offsets], side, 4):
            return x, y
    raise ValueError("no free place on this sheet")


def places_near(circuit: CircuitGraph, kind: K, joins: dict[str, str], rotation: int | None, params: dict | None = None):
    """Places for a part next to the pins that it gets joined to, the best first: (position, rotation).

    `joins` gives the pin or "GND" for own pins. Without a rotation, the part is turned so that its wires are short."""
    sheet = _Sheet(circuit)
    targets, grounded = [], [own for own, target in joins.items() if target == "GND"]
    for own, target in joins.items():
        if target != "GND":
            comp = circuit.components[target.partition(".")[0]]
            points = list(comp.world_pins().values())
            side = _turned(_SYMBOLS.get(comp.kind), comp.rotation_deg) or _side(points, point_of(circuit, target))
            targets.append((own, point_of(circuit, target), side))
    if not targets:
        return
    ranked = []
    for turn in (0, 90, 180, 270) if rotation is None else (rotation,):
        offsets = _offsets(kind, turn, params)
        symbol = _turned(_SYMBOLS.get(kind), turn)
        points = list(offsets.values())
        turned = 0 if rotation is not None else 3 * (turn != 0) if len(points) == 2 else 40 * (turn != 0)
        turned += sum(12 for own in grounded if len(points) == 2 and _side(points, offsets[own]) != (0, 1))
        own, at, _ = targets[0]
        for dx in range(-24, 25):
            for dy in range(-24, 25):
                x, y = at[0] + dx - offsets[own][0], at[1] + dy - offsets[own][1]
                cost = turned
                for name, goal, side in targets:
                    here = x + offsets[name][0], y + offsets[name][1]
                    ex, ey = here[0] - goal[0], here[1] - goal[1]
                    along = ex * side[0] + ey * side[1]
                    away = symbol or _side(points, offsets[name])
                    cost += abs(ex) + abs(ey) + 3 * (ex != 0 and ey != 0) + 8 * (along < 1)
                    cost += 2 * max(0, 3 - max(abs(ex), abs(ey)))                       # room for a net name
                    cost += 10 * ((ex * away[0] + ey * away[1]) > 0)                    # the wire would go through the part
                ranked.append((cost, x, y, turn))
    ranked.sort()
    for _, x, y, turn in ranked:
        if sheet.free([(x + dx, y + dy) for dx, dy in _offsets(kind, turn, params).values()], _turned(_SYMBOLS.get(kind), turn),
                      1 if kind in _SYMBOLS else 2):
            yield (x, y), turn


# ------------------------------------------------------------------------------ wires
def _routes(a, b):
    """Candidate paths from a to b, the shortest and tidiest first."""
    (ax, ay), (bx, by) = a, b
    if ax == bx or ay == by:
        yield [a, b]
    yield [a, (bx, ay), b]
    yield [a, (ax, by), b]
    for k in range(1, 40):
        for y in (min(ay, by) - k, max(ay, by) + k, (ay + by) // 2 + k, (ay + by) // 2 - k):
            yield [a, (ax, y), (bx, y), b]
        for x in (min(ax, bx) - k, max(ax, bx) + k, (ax + bx) // 2 + k, (ax + bx) // 2 - k):
            yield [a, (x, ay), (x, by), b]
    for k in range(1, 40):              # diagonal wires join only at their ends
        yield [a, ((ax + bx) // 2 + k, (ay + by) // 2 + 2 * k + 1), b]


def _find_path(circuit: CircuitGraph, first: str, second: str, ways=(True, False)) -> list | None:
    """A path that joins the nets of two pins and nothing else, [] if they are one net already.

    It goes between the nearest pins of the two nets, around the parts (True in `ways`) or across them (False)."""
    before = nets(circuit)
    one = next(g for g in before if first in g)
    two = next(g for g in before if second in g)
    if one == two:
        return []
    expected = (before - {one, two}) | {one | two}
    where = {pin: point_of(circuit, pin) for pin in one | two}
    pairs = sorted((abs(where[p][0] - where[q][0]) + abs(where[p][1] - where[q][1]), (p, q) != (first, second), p, q)
                   for p in one for q in two)[:6]
    boxes = _boxes(circuit)
    for tidy in ways:
        for *_, p, q in pairs:
            for path in _routes(where[p], where[q]):
                segments = [(a, b) for a, b in zip(path, path[1:]) if a != b]
                if tidy and any(_crosses(a, b, box) for a, b in segments for box in boxes):
                    continue
                saved = dict(circuit.wires)
                for k, (a, b) in enumerate(segments):
                    circuit.wires[f"try{k}"] = WireSegment(f"try{k}", a, b)
                good = nets(circuit) == expected
                circuit.wires = saved
                if good:
                    return path
    return None


def _wire(circuit: CircuitGraph, first: str, second: str) -> None:
    path = _find_path(circuit, first, second)
    if path is None:
        raise ValueError(f"no wire from {first} to {second} avoids the other parts; move one with component_set")
    if path:
        circuit.add_wire_path(path)


def ground(circuit: CircuitGraph, pin: str) -> None:
    """Join a pin to ground: with a symbol nearby, or with one of its own."""
    x, y = point_of(circuit, pin)
    grounds = [c for c in circuit.components.values() if c.kind == K.GND]
    if any(pin in group and f"{c.ref}.G" in group for group in nets(circuit) for c in grounds):
        return
    near = [c for c in grounds if abs(c.grid_pos[0] - x) + abs(c.grid_pos[1] - y) <= _GROUND_NEAR]
    if not near:
        ref = add_part(circuit, K.GND, {}, None, None, 0, {"G": pin})
        near = [circuit.components[ref]]
    _wire(circuit, pin, f"{near[0].ref}.G")


def connect(circuit: CircuitGraph, pins: list[str]) -> None:
    """Join pins, or "GND"."""
    named = [pin for pin in pins if pin != "GND"]
    for pin in named:
        point_of(circuit, pin)
    if len(named) < len(pins):
        for pin in named:
            ground(circuit, pin)
        return
    for pin in named[1:]:
        _wire(circuit, named[0], pin)


def _on(point, wire) -> bool:
    (ax, ay), (bx, by), (x, y) = wire.start, wire.end, point
    return (bx - ax) * (y - ay) == (by - ay) * (x - ax) and min(ax, bx) <= x <= max(ax, bx) and min(ay, by) <= y <= max(ay, by)


def _cluster(circuit: CircuitGraph, pin: str) -> tuple[set[str], set[str]]:
    """The wires that lead to a pin, and the other pins on them. Parts joined only by a name are not among them."""
    places = {f"{c.ref}.{name}": at for c in circuit.components.values() for name, at in c.world_pins().items()}
    points, wires = {places[pin]}, set()
    while True:
        more = {k for k, w in circuit.wires.items() if k not in wires
                and (any(_on(p, w) for p in points) or any(_on(end, circuit.wires[o]) for o in wires for end in (w.start, w.end)))}
        if not more:
            break
        wires |= more
        points |= {end for k in more for end in (circuit.wires[k].start, circuit.wires[k].end)}
        points |= {at for at in places.values() if any(_on(at, circuit.wires[k]) for k in more)}
    return wires, {name for name, at in places.items() if at in points and name != pin}


def disconnect(circuit: CircuitGraph, pin: str) -> None:
    """Take one pin off its net; the other pins of the net stay joined."""
    point_of(circuit, pin)
    ext = extract_netlist(circuit, everything=True)
    node = ext.pin_to_node[pin]
    if not any(n == node and p != pin for p, n in ext.pin_to_node.items()):
        return
    wires, others = _cluster(circuit, pin)
    others = sorted(others)
    saved = circuit.to_dict()
    try:
        here = point_of(circuit, pin)
        probes = [(probe, name) for probe in circuit.probes.values() for name in ("grid_pos", "reference")
                  if others and (at := getattr(probe, name)) is not None and (at == here or any(_on(at, circuit.wires[k]) for k in wires))]
        for wire_id in wires:
            circuit.remove_wire(wire_id)
        for other in others[1:]:
            _wire(circuit, others[0], other)
        for probe, name in probes:
            setattr(probe, name, point_of(circuit, others[0]))
        if frozenset((pin,)) not in nets(circuit):
            raise ValueError(f"{pin} stays connected: it shares its place, ground or net name with another part; "
                             "remove that part instead")
    except Exception:
        circuit.load_dict(saved)
        raise


def _best_place(circuit: CircuitGraph, kind: K, joins: dict[str, str], rotation: int | None, params: dict | None = None):
    """The nearest place from which tidy wires lead to all pins, or else the nearest free one."""
    best, trial, tried = None, "?", set()
    for position, turn in places_near(circuit, kind, joins, rotation, params):
        area = position[0] // 4, position[1] // 4, turn         # neighbours fail for the same reason
        if area in tried:
            continue
        tried.add(area)
        if len(tried) > 60:
            break
        best = best or (position, turn)
        letter = (params or {}).get("@unit", "")
        circuit.components[trial] = create_component(kind, "X1" + (":" + letter if letter else ""), position, turn,
                                                     {k: v for k, v in (params or {}).items() if k != "@unit"})
        circuit.components[trial].ref = trial + (":" + letter if letter else "")
        try:
            if all(_find_path(circuit, f"{circuit.components[trial].ref}.{own}", pin, (True,)) is not None for own, pin in joins.items() if pin != "GND"):
                return position, turn
        finally:
            del circuit.components[trial]
    return best or (None, rotation)


def add_part(circuit: CircuitGraph, kind: K, params: dict | None, ref: str | None, position, rotation: int | None,
             joins: dict[str, str] | None = None) -> str:
    """Add a part. Without a position it goes next to the pins that `joins` names, or to a free place."""
    letter = (ref or "").partition(":")[2]
    if letter:                                          # only the pins of this unit take room
        params = {**(params or {}), "@unit": letter}
    if position is None:
        position, rotation = _best_place(circuit, kind, joins, rotation, params) if joins else (None, rotation)
        position = position or free_position(circuit, kind, rotation or 0, params)
    params = {k: v for k, v in (params or {}).items() if k != "@unit"}
    return circuit.add_component(kind, (int(position[0]), int(position[1])), rotation or 0, params, ref)


__all__ = ["add_part", "connect", "disconnect", "free_position", "ground", "nets", "places_near", "point_of"]
