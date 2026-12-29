"""Clean-room KiCad 6/7/8 (.kicad_sch) S-expression importer into PyVSM CircuitGraph."""

from __future__ import annotations

from pathlib import Path
import re

from .catalog import chip_part
from .circuit import CircuitGraph
from .types import ComponentKind as K

_TOKEN_RE = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


def _parse_sexp(text: str):
    stack: list[list] = [[]]
    for m in _TOKEN_RE.finditer(text):
        lp, rp, quoted, atom = m.groups()
        if lp:
            node: list = []
            stack[-1].append(node)
            stack.append(node)
        elif rp:
            if len(stack) > 1:
                stack.pop()
        elif quoted is not None:
            stack[-1].append(quoted.replace('\\"', '"').replace("\\\\", "\\"))
        elif atom is not None:
            stack[-1].append(atom)
    return stack[0][0] if stack[0] else []


def _find_child(node: list, tag: str):
    for item in node[1:]:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def _find_all(node: list, tag: str) -> list[list]:
    return [item for item in node[1:] if isinstance(item, list) and item and item[0] == tag]


def _prop(node: list, key: str, default: str = "") -> str:
    for item in _find_all(node, "property"):
        if len(item) >= 3 and item[1] == key:
            return str(item[2])
    return default


def _to_grid(x_mm: float, y_mm: float) -> tuple[int, int]:
    # KiCad default grid is 1.27 mm (50 mil); map 2.54 mm -> 2 PyVSM grid units
    return (int(round(x_mm / 1.27)), int(round(y_mm / 1.27)))


def _map_kicad_kind(lib_id: str, ref: str, value: str) -> tuple[K, dict]:
    lid = f"{lib_id} {value}".upper()
    prefix = re.match(r"^[A-Za-z]+", ref or "")
    pfx = prefix.group(0).upper() if prefix else ""
    if "GND" in lid or ref.upper().startswith("#PWR") and "GND" in value.upper():
        return K.GND, {}
    if ref.upper().startswith("#PWR") or "POWER:" in lib_id.upper():
        m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*V", value.upper())
        v = m.group(1) if m else "5"
        return K.POWER_RAIL, {"rail": value or "VCC", "voltage": v, "drive_dc": True}
    if "LED" in lid:
        return K.LED, {}
    if "ZENER" in lid:
        return K.ZENER, {}
    if "SCHOTTKY" in lid:
        return K.SCHOTTKY, {}
    if "POT" in lid or pfx == "RV":
        return K.POTENTIOMETER, {"value": value or "10k"}
    if pfx == "R" or ":R" in lid:
        return K.RESISTOR, {"value": value or "1k"}
    if pfx == "C" or ":C" in lid:
        return K.CAPACITOR, {"value": value or "1u"}
    if pfx == "L" or ":L" in lid:
        return K.INDUCTOR, {"value": value or "1m"}
    if pfx == "D" or ":D" in lid:
        return K.DIODE, {}
    if "NMOS" in lid:
        return K.NMOS, {}
    if "PMOS" in lid:
        return K.PMOS, {}
    if "PNP" in lid:
        return K.PNP, {}
    if pfx == "Q" or "NPN" in lid:
        return K.NPN, {}
    if pfx == "V" or "VSOURCE" in lid or "BATTERY" in lid:
        m = re.search(r"([+-]?\d+(?:\.\d+)?)", value or "5")
        return K.V_SOURCE, {"dc": m.group(1) if m else "5"}
    if "SW" in pfx or "SWITCH" in lid:
        return K.SWITCH, {}
    if "555" in lid:
        return K.NE555, {}
    if "741" in lid or "OPAMP" in lid:
        return K.OPAMP, {}
    if "7805" in lid:
        return K.REGULATOR_7805, {}
    if "RELAY" in lid:
        return K.RELAY_SPDT, {}
    chip = chip_part(lid)
    if chip:
        return chip
    return K.RESISTOR, {"value": "1k"}


def load_kicad_schematic(path: str | Path) -> CircuitGraph:
    """Import a KiCad S-expression schematic (.kicad_sch) into a PyVSM CircuitGraph."""
    text = Path(path).read_text(encoding="utf-8")
    tree = _parse_sexp(text)
    if not tree or tree[0] != "kicad_sch":
        raise ValueError(f"{path}: not a valid KiCad S-expression schematic (.kicad_sch)")
    circuit = CircuitGraph()

    # Collect placed symbols
    for sym in _find_all(tree, "symbol"):
        lib_node = _find_child(sym, "lib_id")
        at_node = _find_child(sym, "at")
        if not lib_node or not at_node or len(at_node) < 3:
            continue
        lib_id = str(lib_node[1])
        ref = _prop(sym, "Reference", "")
        val = _prop(sym, "Value", "")
        gx, gy = _to_grid(float(at_node[1]), float(at_node[2]))
        rot = int(round(float(at_node[3]))) % 360 if len(at_node) >= 4 else 0
        rot = ((rot + 45) // 90 * 90) % 360
        kind, params = _map_kicad_kind(lib_id, ref, val)
        clean_ref = re.sub(r"[^A-Za-z0-9_]", "", ref)
        if not clean_ref or not clean_ref[0].isalpha() or clean_ref in circuit.components:
            clean_ref = circuit.next_ref(kind)
        try:
            circuit.add_component(kind, (gx, gy), rotation_deg=rot, params=params, ref=clean_ref)
        except ValueError:
            circuit.add_component(kind, (gx, gy), rotation_deg=rot, ref=circuit.next_ref(kind))

    # Collect wires
    for wire in _find_all(tree, "wire"):
        pts = _find_child(wire, "pts")
        if not pts:
            continue
        xys = _find_all(pts, "xy")
        if len(xys) >= 2:
            points = [_to_grid(float(p[1]), float(p[2])) for p in xys]
            for a, b in zip(points, points[1:]):
                if a != b:
                    circuit.add_wire_path([a, b])

    # Collect net labels
    for tag in ("label", "global_label"):
        for lbl in _find_all(tree, tag):
            if len(lbl) < 2:
                continue
            name = str(lbl[1]).strip()
            at_node = _find_child(lbl, "at")
            if name and at_node and len(at_node) >= 3:
                gx, gy = _to_grid(float(at_node[1]), float(at_node[2]))
                circuit.add_component(K.NET_LABEL, (gx, gy), params={"label": name})

    circuit.clear_history()
    return circuit
