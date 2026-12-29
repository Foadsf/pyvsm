"""Commands on a block of the sheet: parts, wires, buses, probes and drawings move, turn and mirror as one piece."""

from __future__ import annotations

from .circuit import CircuitGraph
from .drawing import bounds, mirrored, moved, rotated
from .types import ComponentKind


def _split(circuit: CircuitGraph, ids) -> tuple[list, list, list, list]:
    ids = list(ids)
    return ([i for i in ids if i in circuit.components], [i for i in ids if i in circuit.wires or i in circuit.buses],
            [i for i in ids if i in circuit.probes], [i for i in ids if i in circuit.drawings])


def block_centre(circuit: CircuitGraph, ids) -> tuple[int, int]:
    refs, wires, probes, drawings = _split(circuit, ids)
    points = [circuit.components[r].grid_pos for r in refs] + [circuit.probes[p].grid_pos for p in probes]
    lines = {**circuit.wires, **circuit.buses}
    points += [p for w in wires for p in (lines[w].start, lines[w].end)]
    box = bounds([circuit.drawings[d] for d in drawings])
    if box:
        points += [box[:2], box[2:]]
    if not points:
        return (0, 0)
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return round((min(xs) + max(xs)) / 2), round((min(ys) + max(ys)) / 2)


def transform(circuit: CircuitGraph, ids, operation: str, offset: tuple[int, int] = (0, 0)) -> None:
    """`operation` is "move", "rotate", "mirror_x" or "mirror_y". Wires that hang on a moved pin are stretched."""
    refs, wires, probes, drawings = _split(circuit, ids)
    if operation != "move" and (sheets := [r for r in refs if circuit.components[r].kind == ComponentKind.SHEET_SYMBOL]):
        raise ValueError(f"A sheet symbol cannot be turned or mirrored: {', '.join(sheets)}")
    cx, cy = block_centre(circuit, ids)
    point = {"move": lambda p: (p[0] + offset[0], p[1] + offset[1]),
             "rotate": lambda p: (cx - (p[1] - cy), cy + (p[0] - cx)),
             "mirror_x": lambda p: (2 * cx - p[0], p[1]),
             "mirror_y": lambda p: (p[0], 2 * cy - p[1])}[operation]
    shape = {"move": lambda s: moved(s, *offset), "rotate": lambda s: rotated(s, (cx, cy)),
             "mirror_x": lambda s: mirrored(s, "x", (cx, cy)), "mirror_y": lambda s: mirrored(s, "y", (cx, cy))}[operation]
    with circuit.edit(f"block {operation}"):
        remap = {}
        for ref in refs:
            comp = circuit.components[ref]
            before = comp.world_pins()
            comp.grid_pos = point(comp.grid_pos)
            if operation == "rotate":
                comp.rotation_deg = (comp.rotation_deg + 90) % 360
            elif operation != "move":       # a mirrored turn runs the other way round
                comp.rotation_deg = -comp.rotation_deg % 360
                if operation == "mirror_x":
                    comp.mirror_x = not comp.mirror_x
                else:
                    comp.mirror_y = not comp.mirror_y
            for name, new in comp.world_pins().items():
                remap[before[name]] = new
        for wid, wire in (*circuit.wires.items(), *circuit.buses.items()):
            if wid in wires:
                wire.start, wire.end = point(wire.start), point(wire.end)
            else:
                wire.start, wire.end = remap.get(wire.start, wire.start), remap.get(wire.end, wire.end)
        for pid in probes:
            probe = circuit.probes[pid]
            probe.grid_pos = point(probe.grid_pos)
            if probe.reference is not None:
                probe.reference = point(probe.reference)
        for key in drawings:
            circuit.drawings[key] = shape(circuit.drawings[key])
