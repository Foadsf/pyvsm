"""Drawing without a mouse: place parts where they touch nothing and route wires that join only what was asked.

Every change is checked against the connectivity that the netlist extractor sees."""

from __future__ import annotations

from ..model import SPECS, CircuitGraph, ComponentKind as K, WireSegment, rotate_point
from ..netlist import extract_netlist

_CELL, _COLUMNS = 28, 6


def nets(circuit: CircuitGraph) -> set[frozenset[str]]:
    """Connectivity as a set of groups of pins."""
    groups: dict[str, set[str]] = {}
    for pin, node in extract_netlist(circuit).pin_to_node.items():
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


def _occupied(circuit: CircuitGraph, point) -> bool:
    x, y = point
    for comp in circuit.components.values():
        if point in comp.world_pins().values():
            return True
    for w in circuit.wires.values():
        (ax, ay), (bx, by) = w.start, w.end
        if point in (w.start, w.end) or ax == bx == x and min(ay, by) <= y <= max(ay, by) \
                or ay == by == y and min(ax, bx) <= x <= max(ax, bx):
            return True
    return False


def free_position(circuit: CircuitGraph, offsets) -> tuple[int, int]:
    """The first cell of a grid without pins and wires. `offsets` are the pin places of the new part."""
    for index in range(100_000):
        row, column = divmod(index, _COLUMNS)
        origin = (column * _CELL, row * _CELL)
        half = _CELL // 2
        near = any(abs(p[0] - origin[0]) < half and abs(p[1] - origin[1]) < half
                   for c in circuit.components.values() for p in (c.grid_pos, *c.world_pins().values()))
        if not near and not any(_occupied(circuit, (origin[0] + dx, origin[1] + dy)) for dx, dy in offsets):
            return origin
    raise ValueError("no free place on this sheet")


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


def _wire(circuit: CircuitGraph, first: str, second: str) -> None:
    before = nets(circuit)
    one = next(g for g in before if first in g)
    two = next(g for g in before if second in g)
    if one == two:
        return
    expected = (before - {one, two}) | {one | two}
    a, b = point_of(circuit, first), point_of(circuit, second)
    for path in _routes(a, b):
        segments = [(p, q) for p, q in zip(path, path[1:]) if p != q]
        saved = dict(circuit.wires)
        for k, (p, q) in enumerate(segments):
            circuit.wires[f"try{k}"] = WireSegment(f"try{k}", p, q)
        good = nets(circuit) == expected
        circuit.wires = saved
        if good:
            circuit.add_wire_path(path)
            return
    raise ValueError(f"no wire from {first} to {second} avoids the other parts; move one with component_set")


def connect(circuit: CircuitGraph, pins: list[str]) -> None:
    for pin in pins:
        point_of(circuit, pin)
    for pin in pins[1:]:
        _wire(circuit, pins[0], pin)


def disconnect(circuit: CircuitGraph, pin: str) -> None:
    """Take one pin off its net; the other pins of the net stay joined."""
    point_of(circuit, pin)
    ext = extract_netlist(circuit)
    node = ext.pin_to_node[pin]
    others = sorted(p for p, n in ext.pin_to_node.items() if n == node and p != pin)
    if not others:
        return
    saved = circuit.to_dict()
    try:
        probes = [(probe, name) for probe in circuit.probes.values() for name in ("grid_pos", "reference")
                  if getattr(probe, name) is not None and ext.point_to_node.get(getattr(probe, name)) == node]
        for wire_id, on in ext.wire_to_node.items():
            if on == node:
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


def add_part(circuit: CircuitGraph, kind: K, params: dict | None, ref: str | None, position, rotation: int) -> str:
    """Add a part; without a position it goes to a free place, where it touches nothing."""
    if position is None:
        position = free_position(circuit, [rotate_point(pin.rel, rotation) for pin in SPECS[kind].pins])
    return circuit.add_component(kind, (int(position[0]), int(position[1])), rotation, params, ref)


__all__ = ["add_part", "connect", "disconnect", "free_position", "nets", "point_of"]
