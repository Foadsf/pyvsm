"""Subcircuit sheets: a sheet symbol (a part with ports) stands for a child sheet.

The project keeps one list of sheets. A child sheet is marked as such and is named after its circuit; every sheet
symbol with that circuit name is one instance of it. For simulation each instance becomes a copy of the child:

* its parts get the names of the sheet symbols on the way as a suffix (R1 in AMP of STAGE1 is R1_STAGE1_AMP);
* its net labels and probes are local to the instance (`STAGE1/OUT`), but ground symbols, power rails and labels
  that carry the name of a power rail are global, unless a port of the circuit has that name;
* a net label with the name of a port connects to the wire at that port of the sheet symbol; a port with a bus name
  connects member by member to the bus that ends at it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .buses import is_bus_label, members
from .types import ComponentInstance, ComponentKind as K, Pin

SIDES = "LRTB"
DIRECTIONS = ("in", "out", "bidir")
MAX_PORTS = 256
MAX_SIZE = 200              # grid units
MAX_INSTANCES = 500


@dataclass(frozen=True)
class Port:
    name: str
    direction: str
    side: str
    offset: int


def parse_ports(text: str) -> list[Port]:
    """`name:direction:side:offset;...`. Entries that make no sense are left out."""
    out: list[Port] = []
    seen: set[str] = set()
    for entry in str(text).split(";")[:MAX_PORTS]:
        parts = [p.strip() for p in entry.split(":")]
        if len(parts) != 4 or not parts[0] or parts[0] in seen or parts[1] not in DIRECTIONS or parts[2] not in SIDES:
            continue
        try:
            offset = max(0, min(int(parts[3]), MAX_SIZE))
        except ValueError:
            continue
        seen.add(parts[0])
        out.append(Port(parts[0], parts[1], parts[2], offset))
    return out


def format_ports(ports) -> str:
    return ";".join(f"{p.name}:{p.direction}:{p.side}:{p.offset}" for p in ports) or "none"


def check_port_name(name: str) -> str:
    name = str(name).strip()
    if not name or any(c in name for c in ";:\n"):
        raise ValueError("a port name must not be empty or contain ; or :")
    if is_bus_label(name):
        members(name)
    return name


def ports_as_text(ports) -> str:
    sides = {"L": "left", "R": "right", "T": "top", "B": "bottom"}
    return "\n".join(f"{p.name}  {p.direction}  {sides[p.side]}  {p.offset}" for p in ports)


def ports_from_text(text: str, width: int, height: int) -> list[Port]:
    """One port per line: name, then in/out/bidir, side and position along it, which may all be left out."""
    ports: list[Port] = []
    used: dict[str, list[int]] = {}
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        name, direction, side, offset = check_port_name(words[0]), "bidir", None, None
        for word in words[1:]:
            low = word.lower()
            if low in ("in", "input"):
                direction = "in"
            elif low in ("out", "output"):
                direction = "out"
            elif low in ("bidir", "io", "bidirectional"):
                direction = "bidir"
            elif low in ("left", "right", "top", "bottom"):
                side = low[0].upper()
            elif low.isdigit():
                offset = int(low)
            else:
                raise ValueError(f"port {name}: {word!r} is none of in, out, bidir, left, right, top, bottom or a number")
        side = side or ("R" if direction == "out" else "L")
        if offset is None:
            offset = next(n for n in range(2, 1000, 2) if n not in used.get(side, []))
        if any(p.name == name for p in ports):
            raise ValueError(f"port {name} is listed twice")
        if offset > (height if side in "LR" else width):
            raise ValueError(f"port {name}: the symbol is too small for position {offset}; make it larger")
        used.setdefault(side, []).append(offset)
        ports.append(Port(name, direction, side, offset))
    return ports


def size(params) -> tuple[int, int]:
    def number(key, default):
        try:
            return max(4, min(int(float(params.get(key, default))), MAX_SIZE))
        except (ValueError, OverflowError):
            return default
    return number("width", 12), number("height", 10)


def port_point(port: Port, width: int, height: int) -> tuple[int, int]:
    """Offset of a port from the upper left corner of its sheet symbol."""
    if port.side in "LR":
        return (0 if port.side == "L" else width, min(port.offset, height))
    return (min(port.offset, width), 0 if port.side == "T" else height)


def port_pins(params) -> tuple[Pin, ...]:
    width, height = size(params)
    return tuple(Pin(p.name, port_point(p, width, height)) for p in parse_ports(params.get("ports", "")))


def circuit_of(params) -> str:
    return str(params.get("circuit", "")).strip()


# ------------------------------------------------------------------------------ the project
def is_child(data) -> bool:
    return bool(data.get("child"))


def needed(sheets) -> bool:
    return any(is_child(data) or any(c.get("kind") == K.SHEET_SYMBOL.value for c in data.get("components", []))
               for _name, data in sheets)


def _members(label: str) -> list[str]:
    try:
        return members(label)
    except ValueError:
        return [label]


def used_circuits(data) -> set[str]:
    return {circuit_of(c.get("params", {})) for c in data.get("components", []) if c.get("kind") == K.SHEET_SYMBOL.value}


def reaches(sheets, start: str, target: str) -> bool:
    """Whether circuit `start` is `target` or contains it at some depth."""
    children = {name: data for name, data in sheets if is_child(data)}
    seen, todo = set(), [start]
    while todo:
        name = todo.pop()
        if name == target:
            return True
        if name not in seen and name in children:
            seen.add(name)
            todo += used_circuits(children[name])
    return False


def _global_names(sheets) -> set[str]:
    rails = {str(c.get("params", {}).get("rail", "")).strip() for _n, data in sheets for c in data.get("components", [])
             if c.get("kind") == K.POWER_RAIL.value}
    return rails


def _is_global(name: str, global_names: set[str]) -> bool:
    return name in global_names or name.upper() in ("GND", "0")


def scoped(label: str, scope: str, global_names: set[str]) -> str:
    """The name of a net label of a child instance in the whole project."""
    if not scope:
        return label
    if not is_bus_label(label):
        return label if _is_global(label.strip(), global_names) else scope + label.strip()
    try:
        return ",".join(name if _is_global(name, global_names) else scope + name for name in members(label))
    except ValueError:
        return scope + label             # the bus check reports it


def expand(sheets):
    """One sheet per root sheet and per child instance.

    Returns the sheets, `places` ((index of the project sheet, path of symbol names) -> (index, suffix)) and problems."""
    children = {}
    for index, (name, data) in enumerate(sheets):
        if is_child(data):
            children.setdefault(name, (index, data))
    rails = _global_names(sheets)
    flat: list = []
    places: dict = {}
    problems: list = []
    reached: set[str] = set()
    count = 0

    def visit(index, name, data, path, chain, global_names):
        nonlocal count
        suffix = "".join("_" + part for part in path)
        scope = "".join(part + "/" for part in path)
        places[index, path] = (len(flat), suffix)
        out = {**data, "components": [], "tags": [], "probes": [], "current_probes": []}
        out.pop("child", None)
        flat.append(("/".join(path) or name, out))
        symbols = []
        for c in data.get("components", []):
            if c.get("kind") == K.SHEET_SYMBOL.value:
                symbols.append(c)
                continue
            made = {**c, "ref": c["ref"] + suffix}
            if scope and c.get("kind") == K.NET_LABEL.value:
                label = str(c.get("params", {}).get("label", "")).strip()
                made["params"] = {**c["params"], "label": scoped(label, scope, global_names)}
            out["components"].append(made)
        for p in data.get("probes", []):
            out["probes"].append({**p, "label": scope + p["label"]})
        for p in data.get("current_probes", []):
            out["current_probes"].append({**p, "label": scope + p["label"], "component_ref": p["component_ref"] + suffix})
        for c in symbols:
            ref, circuit = c["ref"], circuit_of(c.get("params", {}))
            child = children.get(circuit)
            count += 1
            if child is None:
                problems.append(["error", "ERC_NO_CHILD_SHEET", f"{ref}{suffix}: there is no child sheet for circuit {circuit!r}.",
                                 [ref + suffix]])
            elif circuit in chain:
                problems.append(["error", "ERC_RECURSIVE_SHEET",
                                 f"{ref}{suffix}: circuit {circuit} contains itself ({' > '.join((*chain, circuit))}).",
                                 [ref + suffix]])
            elif count > MAX_INSTANCES:
                if count == MAX_INSTANCES + 1:
                    problems.append(["error", "ERC_TOO_MANY_SHEETS",
                                     f"More than {MAX_INSTANCES} subcircuit instances; the rest is left out.", []])
            else:
                reached.add(circuit)
                symbol = ComponentInstance.from_dict(c)
                # A port is a name of its own, also where another sheet has a rail of that name. A rail on the
                # child sheet itself wins, because it stands on the same wires.
                ports = {name for pin in symbol.world_pins() for name in _members(pin)}
                own_rails = _global_names([("", child[1])])
                inner = rails - (ports - own_rails)
                if shared := sorted(ports & own_rails):
                    problems.append(["warning", "ERC_PORT_IS_RAIL",
                                     f"{ref}{suffix}: circuit {circuit} has a port and a power terminal named {', '.join(shared)}; "
                                     "the port is joined to that supply of the whole project.", [ref + suffix]])
                labels = {str(x.get("params", {}).get("label", "")).strip() for x in child[1].get("components", [])
                          if x.get("kind") == K.NET_LABEL.value}
                for pin, (x, y) in symbol.world_pins().items():
                    out["tags"].append([x, y, scoped(pin, scope + ref + "/", inner)])
                    if pin not in labels and not (is_bus_label(pin) and set(_members(pin)) <= labels):
                        problems.append(["warning", "ERC_PORT_NO_TERMINAL",
                                         f"{ref}{suffix}: circuit {circuit} has no terminal named {pin}.", [ref + suffix]])
                visit(child[0], circuit, child[1], (*path, ref), (*chain, circuit), inner)

    for index, (name, data) in enumerate(sheets):
        if not is_child(data):
            visit(index, name, data, (), (), rails)
    for name, (_index, data) in children.items():
        if name not in reached and data.get("components"):
            problems.append(["warning", "ERC_UNUSED_CIRCUIT", f"No sheet symbol uses circuit {name}; its parts are not simulated.", []])
    taken: set[str] = set()
    for _name, data in flat:
        for i, part in enumerate(data["components"]):
            ref = part["ref"]
            while ref in taken:
                ref += "_2"
            if ref != part["ref"]:
                problems.append(["error", "ERC_DUPLICATE_REF",
                                 f"{part['ref']} is used by a part and by a part of a subcircuit; rename one.", [part["ref"]]])
                data["components"][i] = {**part, "ref": ref}
            taken.add(ref)
    return flat, places, problems


def locate(places: dict, ref: str) -> tuple[int, tuple, str] | None:
    """(project sheet, path, reference on that sheet) of a reference of the flat circuit; the longest suffix wins."""
    for (index, path), (_area, suffix) in sorted(places.items(), key=lambda item: -len(item[1][1])):
        if suffix and ref.endswith(suffix):
            return index, path, ref[:-len(suffix)]
    return None


def valid_name(name: str) -> bool:
    return re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) is not None


__all__ = ["DIRECTIONS", "MAX_INSTANCES", "Port", "SIDES", "check_port_name", "circuit_of", "expand", "format_ports", "is_child",
           "locate", "needed", "parse_ports", "port_pins", "port_point",
           "ports_as_text", "ports_from_text", "reaches", "scoped", "size", "used_circuits", "valid_name"]
