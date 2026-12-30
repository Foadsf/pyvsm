"""Projects of several sheets.

Reference designators are unique in the whole project. For simulation all sheets become one circuit:
each sheet is moved to its own area of the plane, so sheets connect only through net labels, power
rails and ground symbols of the same name.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable

from . import hierarchy, packages, user_devices
from .catalog import SPECS
from .circuit import CircuitGraph
from .types import ComponentKind

SCHEMA = 1                      # of a project file
SHEET_PITCH = 1_000_000         # grid units between two sheets in the common plane

Sheet = tuple[str, dict[str, Any]]


def _shift(point, k: int):
    return [point[0] + k * SHEET_PITCH, point[1]]


def _rename(circuit: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    out = dict(circuit)
    out["components"] = [{**c, "ref": names.get(c["ref"], c["ref"])} for c in circuit.get("components", [])]
    out["current_probes"] = [{**p, "component_ref": names.get(p["component_ref"], p["component_ref"])}
                             for p in circuit.get("current_probes", [])]
    if circuit.get("groups"):
        out["groups"] = [{**g, "members": [names.get(m, m) for m in g["members"]]} for g in circuit["groups"]]
    return out


def unique_refs(sheets: Iterable[Sheet]) -> tuple[list[Sheet], dict[str, dict[str, str]]]:
    """Renumber parts whose reference was already used on an earlier sheet. Units of one package may be on
    several sheets; a unit that is there twice goes to a new package.

    Returns the sheets and, per sheet name, the changed references."""
    out: list[Sheet] = []
    changes: dict[str, dict[str, str]] = {}
    sheets = list(sheets)
    taken = {packages.base_of(c["ref"]) for _name, circuit in sheets for c in circuit.get("components", [])}
    used: set[str] = set()                  # references
    whole: set[str] = set()                 # those of parts that are no unit, and the packages
    split: set[str] = set()
    for name, circuit in sheets:
        names: dict[str, str] = {}
        moved: dict[str, str] = {}          # package on this sheet -> its new reference
        for comp in circuit.get("components", []):
            ref = comp["ref"]
            base, letter = packages.split(ref)
            if ref in used or base in whole or (not letter and base in split):
                new = moved.get(base) if letter else None
                if new is None:
                    prefix = base.rstrip("0123456789") or "U"
                    number = 1
                    while f"{prefix}{number}" in taken:
                        number += 1
                    new = f"{prefix}{number}"
                    taken.add(new)
                    if letter:
                        moved[base] = new
                names[ref] = new + (":" + letter if letter else "")
        for comp in circuit.get("components", []):
            ref = names.get(comp["ref"], comp["ref"])
            used.add(ref)
            (split if ":" in ref else whole).add(packages.base_of(ref))
        if names:
            changes[name] = names
        out.append((name, _rename(circuit, names) if names else circuit))
    return out, changes


def flatten(sheets: list[Sheet]) -> CircuitGraph:
    """One circuit with the parts of all sheets. References must be unique (see `unique_refs`).

    Child sheets are copied once per sheet symbol (`hierarchy.py`)."""
    circuit = CircuitGraph()
    resolved: dict = {}
    if hierarchy.needed(sheets):
        flat, places, problems = hierarchy.expand(sheets, resolved)
        data = _combine(flat)
        data["problems"] = problems
        circuit.load_dict(data)
        circuit.places, circuit.resolved = places, resolved
    elif len(sheets) == 1:
        circuit.load_dict(sheets[0][1])
    else:
        sheets = [(name, {**data, "components": list(data.get("components", []))}) for name, data in sheets]
        problems = hierarchy.dedupe(sheets)
        data = _combine(sheets)
        if problems:
            data["problems"] = problems
        circuit.load_dict(data)
    return circuit


def _combine(sheets: list[Sheet]) -> dict[str, Any]:
    """Every sheet in its own area of the plane."""
    data: dict[str, Any] = {"components": [], "wires": [], "probes": [], "current_probes": [], "buses": [], "tags": [],
                            "simulation": dict(sheets[0][1].get("simulation", {})) if sheets else {}}
    labels: set[str] = set()

    def label(probe: dict, sheet: str) -> str:
        text, n = probe["label"], 2
        if text in labels:
            text = f"{probe['label']} ({sheet})"
        while text in labels:
            text, n = f"{probe['label']} ({sheet} {n})", n + 1
        labels.add(text)
        return text

    for k, (name, source) in enumerate(sheets):
        data["components"] += [{**c, "grid_pos": _shift(c["grid_pos"], k)} for c in source.get("components", [])]
        data["wires"] += [{**w, "wire_id": f"s{k}:{w['wire_id']}", "start": _shift(w["start"], k),
                           "end": _shift(w["end"], k)} for w in source.get("wires", [])]
        data["buses"] += [{**w, "wire_id": f"s{k}:{w['wire_id']}", "start": _shift(w["start"], k),
                           "end": _shift(w["end"], k)} for w in source.get("buses", [])]
        data["tags"] += [[x + k * SHEET_PITCH, y, text] for x, y, text in source.get("tags", [])]
        for p in source.get("probes", []):
            moved = {**p, "probe_id": f"s{k}:{p['probe_id']}", "grid_pos": _shift(p["grid_pos"], k), "label": label(p, name)}
            if p.get("reference") is not None:
                moved["reference"] = _shift(p["reference"], k)
            data["probes"].append(moved)
        data["current_probes"] += [{**p, "probe_id": f"s{k}:{p['probe_id']}", "label": label(p, name)}
                                   for p in source.get("current_probes", [])]
    return data


def sheet_view(extracted, index: int, count: int, suffix: str = ""):
    """Connectivity of the flat circuit with the points and wires of one sheet in its own coordinates.

    For a child instance, `suffix` is its name suffix: its pins are also found under the names on the child sheet."""
    if count == 1 and not suffix or extracted is None:
        return extracted
    prefix, low = f"s{index}:", index * SHEET_PITCH - SHEET_PITCH // 2
    pins = extracted.pin_to_node
    if suffix:
        pins = dict(pins)
        for key, node in extracted.pin_to_node.items():
            ref, _, pin = key.partition(".")
            if (local := packages.without_suffix(ref, suffix)) is not None:
                pins[f"{local}.{pin}"] = node
    view = type(extracted)(pin_to_node=pins, diagnostics=extracted.diagnostics, has_ground=extracted.has_ground,
                           suffix=suffix)
    view.point_to_node = {(x - index * SHEET_PITCH, y): node for (x, y), node in extracted.point_to_node.items()
                          if low <= x < low + SHEET_PITCH}
    view.values = {packages.without_suffix(ref, suffix) or ref: params for ref, params in extracted.values.items()}
    view.wire_to_node = {w[len(prefix):]: node for w, node in extracted.wire_to_node.items() if w.startswith(prefix)}
    return view


# --------------------------------------------------------------------- packages
def _scope(sheets: list[Sheet], index: int) -> list[int]:
    """The other sheets whose units share packages with sheet `index`: the root sheets among each other."""
    if hierarchy.is_child(sheets[index][1]):
        return []
    return [i for i, (_name, data) in enumerate(sheets) if i != index and not hierarchy.is_child(data)]


def units_elsewhere(sheets: list[Sheet], index: int) -> dict[str, tuple]:
    """`CircuitGraph.reserved_units` for sheet `index`."""
    return {c["ref"]: (ComponentKind(c["kind"]), dict(c.get("params", {})))
            for i in _scope(sheets, index) for c in sheets[i][1].get("components", []) if ":" in c["ref"]}


def shared_values(sheets: list[Sheet], index: int, base: str, values: dict) -> dict[int, dict]:
    """The other sheets with units of the package `base`, with the values that sheet `index` gave its units."""
    out = {}
    for i in _scope(sheets, index):
        data = sheets[i][1]
        if any(":" in c["ref"] and packages.base_of(c["ref"]) == base for c in data.get("components", [])):
            out[i] = {**data, "components": [{**c, "params": {**c["params"], **values}}
                                             if ":" in c["ref"] and packages.base_of(c["ref"]) == base else c
                                             for c in data["components"]]}
    return out


# --------------------------------------------------------------------- annotation
_UNNUMBERED = {k.value for k in (ComponentKind.SHEET_SYMBOL, ComponentKind.GND, ComponentKind.NET_LABEL, ComponentKind.POWER_RAIL)}


def annotate(sheets: list[Sheet]) -> list[tuple[Sheet, dict[str, str]]]:
    """References anew, sheet by sheet in reading order (rows from the top, each from the left), and units packed
    into as few packages as their devices and values allow. Returns every sheet with its old -> new references.

    Sheet symbols keep their names: nets of their instances carry them."""
    numbers: dict[str, int] = {}
    taken = {c["ref"] for _name, data in sheets for c in data.get("components", []) if c["kind"] in _UNNUMBERED}
    open_packages: dict[tuple, tuple[str, list[str]]] = {}      # what is shared -> reference, free letters

    def number(prefix: str) -> str:
        while True:
            numbers[prefix] = numbers.get(prefix, 0) + 1
            if f"{prefix}{numbers[prefix]}" not in taken:
                return f"{prefix}{numbers[prefix]}"

    out = []
    for name, data in sheets:
        names: dict[str, str] = {}
        for c in sorted(data.get("components", []), key=lambda c: (c["grid_pos"][1], c["grid_pos"][0], c["ref"])):
            if c["kind"] in _UNNUMBERED:
                continue
            kind, device = ComponentKind(c["kind"]), c.get("device", "")
            prefix = user_devices.definition(device)["prefix"] if device else SPECS[kind].prefix
            if ":" not in c["ref"]:
                names[c["ref"]] = number(prefix)
                continue
            key = (name if hierarchy.is_child(data) else "", kind, tuple(sorted(c.get("params", {}).items())))
            base, free = open_packages.get(key, ("", []))
            if not free:
                base = number(prefix)
                free = list(packages.LETTERS[:packages.unit_count(kind, c.get("params", {}))]) or ["A"]
            names[c["ref"]] = f"{base}:{free[0]}"
            open_packages[key] = base, free[1:]
        names = {old: new for old, new in names.items() if old != new}
        out.append(((name, _rename(data, names) if names else data), names))
    return out


# --------------------------------------------------------------------- firmware paths
def relative_firmware(circuit: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _firmware(circuit, lambda path: Path(os.path.relpath(path, directory)).as_posix() if path.is_absolute() else None)


def absolute_firmware(circuit: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _firmware(circuit, lambda path: None if path.is_absolute() else str((directory / path).resolve()))


def _firmware(circuit: dict[str, Any], convert) -> dict[str, Any]:
    components = []
    for comp in circuit.get("components", []):
        for key in ("firmware", "image"):       # the program of a controller, the contents of a memory
            name = str(comp.get("params", {}).get(key) or "")
            try:
                changed = convert(Path(name)) if name else None
            except ValueError:                  # another Windows drive cannot be relative
                changed = None
            if changed:
                comp = {**comp, "params": {**comp["params"], key: changed}}
        components.append(comp)
    return {**circuit, "components": components}


def read_project(path: str | Path) -> dict:
    """The contents of a project file. ValueError, with the name of the file, if it is something else."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:                               # no JSON, or not even text
        raise ValueError(f"{path.name} is not a PyVSM project, or it is damaged: {exc}") from exc
    if not isinstance(data, dict) or "schema" not in data:
        raise ValueError(f"{path.name} is not a PyVSM project")
    if data["schema"] != SCHEMA:
        raise ValueError(f"{path.name} has the project schema {data['schema']!r}; this version of PyVSM reads {SCHEMA}")
    return data


def load_sheets(path: str | Path) -> list[Sheet]:
    """All sheets of a project file, checked, with absolute firmware paths."""
    path = Path(path)
    data = read_project(path)
    try:
        return _sheets_of(data, path.resolve().parent)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"{path.name} is damaged: {type(exc).__name__} {exc}") from exc


def _sheets_of(data: dict, directory: Path) -> list[Sheet]:
    entries = data.get("sheets") or [{"name": "ROOT SHEET 1", "circuit": data}]
    if not isinstance(entries, list) or any(not isinstance(e, dict) or "name" not in e or
                                            not isinstance(e.get("circuit"), dict) for e in entries):
        raise ValueError("the sheet list of the project is damaged")
    sheets = []
    for entry in entries:
        checked = CircuitGraph()
        checked.load_dict(absolute_firmware(entry["circuit"], directory))
        sheets.append((str(entry["name"]), checked.to_dict()))
    return sheets


__all__ = ["Sheet", "absolute_firmware", "flatten", "load_sheets", "read_project", "relative_firmware", "sheet_view", "unique_refs"]
