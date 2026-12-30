"""Connectivity extraction: grid points -> electrical nodes, plus electrical-rule diagnostics (ERC)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from ..model import BUILT_IN_MCUS, DEVICE_KINDS, CircuitGraph, ComponentKind, Point
from ..model import buses as bus_rules
from ..model import packages, parameters
from ..model.catalog import SPECS
from ..model.units import reads_as_milli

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
    suffix: str = ""        # of the child instance that is shown (`sheets.sheet_view`)
    values: dict[str, dict] = field(default_factory=dict)   # of parts whose values come from their instance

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


class _PointIndex:
    """Points by row and by column: which of them a wire runs over, without a look at all the others."""

    def __init__(self, points) -> None:
        self.rows: dict[int, list] = {}
        self.columns: dict[int, list] = {}
        for x, y in points:
            self.rows.setdefault(y, []).append(x)
            self.columns.setdefault(x, []).append(y)
        for line in (*self.rows.values(), *self.columns.values()):
            line.sort()

    def inside(self, a: Point, b: Point) -> list[Point]:
        """Every point for which `_strictly_inside` holds."""
        if a[0] == b[0]:
            line, (low, high) = self.columns.get(a[0], ()), sorted((a[1], b[1]))
            return [(a[0], y) for y in line[bisect_right(line, low):bisect_left(line, high)]]
        if a[1] == b[1]:
            line, (low, high) = self.rows.get(a[1], ()), sorted((a[0], b[0]))
            return [(x, a[1]) for x in line[bisect_right(line, low):bisect_left(line, high)]]
        return []


def extract_netlist(circuit: CircuitGraph, everything: bool = False) -> ExtractedNetlist:
    """The nets that the simulation sees; with `everything` also the pins of parts that it leaves out, for editing."""
    if not everything:
        circuit = circuit.for_simulation()
    bus = bus_rules.analyse(circuit) if circuit.buses else None
    uf = _UnionFind()
    pin_points: dict[str, Point] = {}
    gnd_points: list[Point] = []
    for comp in circuit.components.values():
        if bus and comp.ref in bus.label_parts:     # names a bus, not a net
            continue
        for name, pt in comp.world_pins().items():
            pin_points[f"{comp.ref}.{name}"] = pt
            uf.add(pt)
            if comp.kind == ComponentKind.GND:
                gnd_points.append(pt)
    supplies = _supply_pins(circuit, pin_points)
    for pt, *_rest in supplies:
        uf.add(pt)
    for w in circuit.wires.values():
        uf.add(w.start)
        uf.add(w.end)
        uf.union(w.start, w.end)
    # T-junctions: any known point landing in the interior of a wire joins that wire.
    along = _PointIndex(uf.parent)
    for w in circuit.wires.values():
        for p in along.inside(w.start, w.end):
            uf.union(p, w.start)
    for g in gnd_points[1:]:  # every ground symbol is the same net
        uf.union(g, gnd_points[0])

    # Named net labels and power rails connect electrically across the sheet by name.
    named_groups: dict[str, list[Point]] = {}
    for comp in circuit.components.values():
        if comp.kind == ComponentKind.NET_LABEL and not (bus and comp.ref in bus.label_parts):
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
    for index, (x, y, name) in enumerate(circuit.tags):      # names at a sheet port
        if bus and index in bus.tag_points:
            continue
        uf.add((x, y))
        for w in circuit.wires.values():
            if _strictly_inside((x, y), w.start, w.end):
                uf.union((x, y), w.start)
        if name.upper() in ("GND", "0"):
            gnd_points.append((x, y))
        else:
            named_groups.setdefault(name, []).append((x, y))
    grounded = bool(gnd_points)             # by a symbol or a terminal, not only by a hidden supply pin
    for pt, net, _key, _ref in supplies:
        ground = net.upper() in ("GND", "0") or net == "VSS" and "VSS" not in named_groups   # VSS is ground by custom
        if ground and grounded:
            gnd_points.append(pt)
        elif net:
            named_groups.setdefault("GND" if ground else net, []).append(pt)
    if len(gnd_points) > 1:
        for g in gnd_points[1:]:
            uf.union(g, gnd_points[0])
    if bus and bus.aliases:     # members that a bus joins under two names
        named_groups = _joined(named_groups, bus.aliases)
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

    out = ExtractedNetlist(has_ground=grounded, values=circuit.resolved)
    for key, pt in pin_points.items():
        out.pin_to_node[key] = names[uf.find(pt)]
    for p in uf.parent:
        out.point_to_node[p] = names[uf.find(p)]
    for wid, w in circuit.wires.items():
        out.wire_to_node[wid] = names[uf.find(w.start)]
    if supplies:
        _check_supplies(circuit, out, supplies)
        for pt, *_rest in supplies:
            if pt[1] == _HIDDEN:
                out.point_to_node.pop(pt, None)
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
    if bus or circuit.tags:
        _drop_bare_labels(circuit, out)
    out.diagnostics += [Diagnostic(*p) for p in circuit.problems]
    out.diagnostics += [Diagnostic(*p) for p in packages.check(circuit)]
    if not circuit.child:
        out.diagnostics += _unknown_parameters(circuit)
    if bus:
        out.diagnostics += [Diagnostic(*p) for p in _check_buses(circuit, bus, out)]
    _run_erc(circuit, out, roots_with_pins, names, {key for _pt, _net, key, _ref in supplies})
    return out


_HIDDEN = -10**8        # no wire is there: the row of the pins that the sheet does not show


def _supply_pins(circuit: CircuitGraph, pin_points: dict[str, Point]) -> list[tuple[Point, str, str, str]]:
    """(point, net, "U1:A.V+", reference) of the supply pins of the units, which join their nets by name."""
    out = []
    for ref, comp in circuit.components.items():
        if ":" not in ref or comp.kind not in packages.KINDS:
            continue
        for pin, net in zip(packages.supply_pin_names(comp.kind, comp.params), packages.supply_nets(comp)):
            key = f"{ref}.{pin}"
            pt = pin_points.setdefault(key, (len(out), _HIDDEN))
            out.append((pt, net, key, ref))
    return out


def _check_supplies(circuit: CircuitGraph, out: ExtractedNetlist, supplies: list) -> None:
    """A supply net that nothing drives is reported. The pins of a logic chip are not part of its model, so they
    are only listed on nets that something else is on."""
    hidden = {key for _pt, _net, key, _ref in supplies}
    wired: set[str] = set()         # nodes with something on them that the solver knows
    driven: set[str] = set()
    for key, node in out.pin_to_node.items():
        if key in hidden:
            continue
        comp = circuit.components[key.partition(".")[0]]
        if comp.kind == ComponentKind.NET_LABEL:
            continue
        wired.add(node)
        if comp.kind not in (ComponentKind.CAPACITOR, ComponentKind.GND, ComponentKind.POWER_RAIL):
            driven.add(node)
        elif comp.kind == ComponentKind.POWER_RAIL and comp.params.get("drive_dc"):
            driven.add(node)
    if out.has_ground:
        driven.add(GROUND)
    said: set[tuple[str, str]] = set()
    for _pt, net, key, ref in supplies:
        node = out.pin_to_node[key]
        base = packages.base_of(ref)
        if node not in driven and (base, net) not in said:
            said.add((base, net))
            out.diagnostics.append(Diagnostic("warning", "ERC_SUPPLY_NOT_DRIVEN",
                f"{base}: nothing drives the net {net or '(no name)'} of its supply pin. Place a power terminal {net or 'VCC'}, "
                "or change the net in its properties.", [ref]))
        if node != GROUND and node not in wired and circuit.components[ref].kind == ComponentKind.LOGIC_IC:
            del out.pin_to_node[key]


def _unknown_parameters(circuit: CircuitGraph) -> list[Diagnostic]:
    out = []
    for ref, comp in circuit.components.items():
        for value in comp.params.values():
            if parameters.uses(value):
                names = ", ".join(parameters.PLACEHOLDER.findall(value))
                out.append(Diagnostic("error", "ERC_UNKNOWN_PARAMETER",
                    f"{ref}: {value} uses the parameter {names}, which no subcircuit sheet declares here.", [ref]))
    return out


def _joined(groups: dict[str, list[Point]], aliases) -> dict[str, list[Point]]:
    same: dict[str, str] = {}

    def root(name):
        while same.setdefault(name, name) != name:
            same[name] = same[same[name]]
            name = same[name]
        return name

    for a, b in aliases:
        same[root(a)] = root(b)
    out: dict[str, list[Point]] = {}
    for name, points in groups.items():
        out.setdefault(root(name), []).extend(points)
    return out


def _drop_bare_labels(circuit: CircuitGraph, out: ExtractedNetlist) -> None:
    """A terminal of a child sheet with nothing on it must not ask the solver for its net."""
    labels = {f"{c.ref}.P" for c in circuit.components.values() if c.kind == ComponentKind.NET_LABEL}
    solved = {node for pin, node in out.pin_to_node.items() if pin not in labels} | {GROUND}
    for pin in labels:
        if out.pin_to_node.get(pin, GROUND) not in solved:
            del out.pin_to_node[pin]


def _check_buses(circuit: CircuitGraph, bus, out: ExtractedNetlist) -> list:
    node_labels: dict[str, list[str]] = {}
    used: list[str] = []
    named = [(c.pin_world("P"), str(c.params.get("label", "")).strip()) for c in circuit.components.values()
             if c.kind == ComponentKind.NET_LABEL and c.ref not in bus.label_parts]
    named += [((x, y), name) for index, (x, y, name) in enumerate(circuit.tags) if index not in bus.tag_points]
    for point, name in named:
        node_labels.setdefault(out.point_to_node.get(point), []).append(name)
    used = [name for _point, name in named]
    return bus_rules.check(circuit, bus, out.point_to_node, node_labels, used)


def _run_erc(circuit: CircuitGraph, out: ExtractedNetlist,
             roots_with_pins: dict[Point, list[str]], names: dict[Point, str], supply: set[str]) -> None:
    diags = out.diagnostics
    if not circuit.components:
        return
    if not out.has_ground:
        diags.append(Diagnostic("error", "ERC_NO_GROUND", "No GND symbol: SPICE needs a reference node."))
    for ref, comp in circuit.components.items():
        if comp.kind in SPECS:
            for spec in SPECS[comp.kind].params:
                text = comp.params.get(spec.name)
                if spec.kind in ("value", "number") and reads_as_milli(text):
                    number = text.strip()[:-1].strip()
                    diags.append(Diagnostic("warning", "ERC_MILLI", f"{ref}: {text} means {number} milli, as in SPICE. "
                                            f"Write {number}Meg for a million, or {number}m to end this message.", [ref]))
    pins_per_node: dict[str, int] = {}
    for node in out.pin_to_node.values():
        pins_per_node[node] = pins_per_node.get(node, 0) + 1
    for key, node in out.pin_to_node.items():
        if key in supply:
            continue
        ref, pin = key.split(".", 1)
        kind = circuit.components[ref].kind
        # Unused placeholder pins, virtual instrument channels, and power rails are normal.
        if kind == ComponentKind.SHEET_SYMBOL or kind in (ComponentKind.GND, ComponentKind.POWER_RAIL, ComponentKind.NET_LABEL,
                    ComponentKind.MCU_PLACEHOLDER, ComponentKind.OSCILLOSCOPE,
                    ComponentKind.LOGIC_ANALYSER, ComponentKind.VIRTUAL_TERMINAL,
                    ComponentKind.PATTERN_GEN, ComponentKind.COUNTER_TIMER,
                    ComponentKind.I2C_DEBUGGER, ComponentKind.SPI_DEBUGGER,
                    ComponentKind.LED_BARGRAPH, ComponentKind.LCD_16X2,
                    ComponentKind.KEYPAD_4X4, ComponentKind.DIP_SWITCH_4,
                    ComponentKind.SPICE_SUBCKT, ComponentKind.CAN_TRANSCEIVER,
                    ComponentKind.LOGIC_IC) or kind in BUILT_IN_MCUS:            # unused gates and outputs stay open
            continue
        # A peripheral part needs its supply; other pins may stay open.
        if kind in DEVICE_KINDS and pin not in ("VCC", "GND"):
            continue
        # The 7448's active-low controls are TTL inputs that float high when left open, as drawn.
        if kind == ComponentKind.SN7448 and pin in ("BI/RBO", "RBI", "LT"):
            continue
        if kind in (ComponentKind.RELAY_SPDT, ComponentKind.RELAY) and pin.startswith(("NO", "NC", "COM")):
            continue
        if pins_per_node[node] == 1:
            diags.append(Diagnostic("warning", "ERC_FLOATING_PIN", f"{key} is not connected to anything.", [ref]))
    for comp in circuit.components.values():
        if comp.kind in (ComponentKind.V_SOURCE, ComponentKind.SIGNAL_GEN, ComponentKind.WAVE_SOURCE) and out.pin_to_node[f"{comp.ref}.+"] == out.pin_to_node[f"{comp.ref}.-"]:
            diags.append(Diagnostic("error", "ERC_VOLTAGE_SHORT",
                                    f"{comp.ref}: both terminals are on the same node (short circuit).", [comp.ref]))
