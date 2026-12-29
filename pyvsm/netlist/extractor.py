"""Connectivity extraction: grid points -> electrical nodes, plus electrical-rule diagnostics (ERC)."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..model import DEVICE_KINDS, CircuitGraph, ComponentKind, Point

GROUND = "0"


@dataclass
class Diagnostic:
    severity: str          # "error" | "warning"
    code: str
    message: str
    involved_refs: list[str] = field(default_factory=list)


@dataclass
class ExtractedNetlist:
    pin_to_node: dict[str, str] = field(default_factory=dict)       # "R1.A" -> "n1"
    point_to_node: dict[Point, str] = field(default_factory=dict)
    wire_to_node: dict[str, str] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    has_ground: bool = False

    @property
    def has_fatal_short(self) -> bool:
        return any(d.code == "ERC_VOLTAGE_SHORT" for d in self.diagnostics)

    @property
    def has_errors(self) -> bool:
        return any(d.severity == "error" for d in self.diagnostics)

    def codes(self) -> set[str]:
        return {d.code for d in self.diagnostics}

    def node_names(self) -> list[str]:
        return sorted(set(self.pin_to_node.values()), key=lambda n: (n != GROUND, len(n), n))


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[Point, Point] = {}

    def add(self, p: Point) -> None:
        self.parent.setdefault(p, p)

    def find(self, p: Point) -> Point:
        self.add(p)
        root = p
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[p] != root:
            self.parent[p], p = root, self.parent[p]
        return root

    def union(self, a: Point, b: Point) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _strictly_inside(p: Point, a: Point, b: Point) -> bool:
    """p lies on the axis-aligned segment a-b, not at an end. Diagonal wires only connect at endpoints."""
    if a[0] == b[0] == p[0]:
        return min(a[1], b[1]) < p[1] < max(a[1], b[1])
    if a[1] == b[1] == p[1]:
        return min(a[0], b[0]) < p[0] < max(a[0], b[0])
    return False


def extract_netlist(circuit: CircuitGraph) -> ExtractedNetlist:
    uf = _UnionFind()
    pin_points: dict[str, Point] = {}
    gnd_points: list[Point] = []
    for comp in circuit.components.values():
        for name, pt in comp.world_pins().items():
            pin_points[f"{comp.ref}.{name}"] = pt
            uf.add(pt)
            if comp.kind == ComponentKind.GND:
                gnd_points.append(pt)
    for w in circuit.wires.values():
        uf.add(w.start)
        uf.add(w.end)
        uf.union(w.start, w.end)
    # T-junctions: any known point landing in the interior of a wire joins that wire.
    points = list(uf.parent)
    for w in circuit.wires.values():
        for p in points:
            if p not in (w.start, w.end) and _strictly_inside(p, w.start, w.end):
                uf.union(p, w.start)
    for g in gnd_points[1:]:  # every ground symbol is the same net
        uf.union(g, gnd_points[0])

    # Named net labels and power rails connect electrically across the sheet by name.
    named_groups: dict[str, list[Point]] = {}
    for comp in circuit.components.values():
        if comp.kind == ComponentKind.NET_LABEL:
            name = str(comp.params.get("label", "")).strip()
            pt = comp.pin_world("P")
            if name.upper() in ("GND", "0"):
                gnd_points.append(pt)
            elif name:
                named_groups.setdefault(name, []).append(pt)
        elif comp.kind == ComponentKind.POWER_RAIL:
            name = str(comp.params.get("rail", "")).strip()
            pt = comp.pin_world("P")
            if name.upper() in ("GND", "0"):
                gnd_points.append(pt)
            elif name:
                named_groups.setdefault(name, []).append(pt)
    if len(gnd_points) > 1:
        for g in gnd_points[1:]:
            uf.union(g, gnd_points[0])
    for pts in named_groups.values():
        for pt in pts[1:]:
            uf.union(pt, pts[0])

    roots_with_pins: dict[Point, list[str]] = {}
    for key, pt in pin_points.items():
        roots_with_pins.setdefault(uf.find(pt), []).append(key)

    names: dict[Point, str] = {}
    if gnd_points:
        names[uf.find(gnd_points[0])] = GROUND
    counter = 0
    all_roots = {uf.find(p) for p in uf.parent}
    for root in sorted(all_roots, key=lambda r: (r not in roots_with_pins, r)):
        if root not in names:
            counter += 1
            names[root] = f"n{counter}"

    out = ExtractedNetlist(has_ground=bool(gnd_points))
    for key, pt in pin_points.items():
        out.pin_to_node[key] = names[uf.find(pt)]
    for p in uf.parent:
        out.point_to_node[p] = names[uf.find(p)]
    for wid, w in circuit.wires.items():
        out.wire_to_node[wid] = names[uf.find(w.start)]
    # A voltage probe observes a net; placing one at a crossing must never create a short.
    probe_points = [(probe, p) for probe in circuit.probes.values()
                    for p in (probe.grid_pos, probe.reference) if p is not None]
    for probe, p in probe_points:
        nodes = {out.point_to_node[p]} if p in out.point_to_node else set()
        for wire in circuit.wires.values():
            if p in (wire.start, wire.end) or _strictly_inside(p, wire.start, wire.end):
                nodes.add(out.wire_to_node[wire.wire_id])
        if len(nodes) == 1:
            out.point_to_node[p] = next(iter(nodes))
        elif len(nodes) > 1:
            # A single coordinate cannot identify which of two crossing wires to measure.
            out.point_to_node.pop(p, None)
            out.diagnostics.append(Diagnostic("warning", "ERC_AMBIGUOUS_PROBE",
                f"{probe.probe_id}: probe is at a crossing of separate nets."))
        else:
            out.diagnostics.append(Diagnostic("warning", "ERC_UNCONNECTED_PROBE",
                f"{probe.probe_id}: probe is not attached to a component pin or wire."))
    _run_erc(circuit, out, roots_with_pins, names)
    return out


def _run_erc(circuit: CircuitGraph, out: ExtractedNetlist,
             roots_with_pins: dict[Point, list[str]], names: dict[Point, str]) -> None:
    diags = out.diagnostics
    if not circuit.components:
        return
    if not out.has_ground:
        diags.append(Diagnostic("error", "ERC_NO_GROUND", "No GND symbol: SPICE needs a reference node."))
    pins_per_node: dict[str, int] = {}
    for node in out.pin_to_node.values():
        pins_per_node[node] = pins_per_node.get(node, 0) + 1
    for key, node in out.pin_to_node.items():
        ref, pin = key.split(".", 1)
        kind = circuit.components[ref].kind
        # Unused placeholder pins, virtual instrument channels, and power rails are normal.
        if kind in (ComponentKind.GND, ComponentKind.POWER_RAIL, ComponentKind.NET_LABEL,
                    ComponentKind.MCU_PLACEHOLDER, ComponentKind.OSCILLOSCOPE,
                    ComponentKind.LOGIC_ANALYSER, ComponentKind.VIRTUAL_TERMINAL,
                    ComponentKind.PATTERN_GEN, ComponentKind.COUNTER_TIMER,
                    ComponentKind.I2C_DEBUGGER, ComponentKind.SPI_DEBUGGER,
                    ComponentKind.LED_BARGRAPH, ComponentKind.LCD_16X2,
                    ComponentKind.KEYPAD_4X4, ComponentKind.DIP_SWITCH_4,
                    ComponentKind.SPICE_SUBCKT, ComponentKind.AT89C51, ComponentKind.PYBOARD,
                    ComponentKind.STM32F407, ComponentKind.MSP430G2553,
                    ComponentKind.CAN_TRANSCEIVER, ComponentKind.LOGIC_IC):      # unused gates and outputs stay open
            continue
        # A peripheral part needs its supply; other pins may stay open.
        if kind in DEVICE_KINDS and pin not in ("VCC", "GND"):
            continue
        # The 7448's active-low controls are TTL inputs that float high when left open, as drawn.
        if kind == ComponentKind.SN7448 and pin in ("BI/RBO", "RBI", "LT"):
            continue
        if kind == ComponentKind.RELAY_SPDT and pin in ("NO", "NC"):
            continue
        if pins_per_node[node] == 1:
            diags.append(Diagnostic("warning", "ERC_FLOATING_PIN", f"{key} is not connected to anything.", [ref]))
    for comp in circuit.components.values():
        if comp.kind in (ComponentKind.V_SOURCE, ComponentKind.SIGNAL_GEN) and out.pin_to_node[f"{comp.ref}.+"] == out.pin_to_node[f"{comp.ref}.-"]:
            diags.append(Diagnostic("error", "ERC_VOLTAGE_SHORT",
                                    f"{comp.ref}: both terminals are on the same node (short circuit).", [comp.ref]))
