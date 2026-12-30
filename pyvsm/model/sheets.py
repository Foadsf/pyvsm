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

from . import hierarchy
from .circuit import CircuitGraph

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
    return out


def unique_refs(sheets: Iterable[Sheet]) -> tuple[list[Sheet], dict[str, dict[str, str]]]:
    """Renumber parts whose reference was already used on an earlier sheet.

    Returns the sheets and, per sheet name, the changed references."""
    out: list[Sheet] = []
    changes: dict[str, dict[str, str]] = {}
    sheets = list(sheets)
    taken = {c["ref"] for _name, circuit in sheets for c in circuit.get("components", [])}
    used: set[str] = set()
    for name, circuit in sheets:
        names = {}
        for comp in circuit.get("components", []):
            ref = comp["ref"]
            if ref in used:
                prefix = ref.rstrip("0123456789") or "U"
                number = 1
                while f"{prefix}{number}" in taken:
                    number += 1
                names[ref] = f"{prefix}{number}"
                taken.add(names[ref])
        used |= {names.get(c["ref"], c["ref"]) for c in circuit.get("components", [])}
        if names:
            changes[name] = names
        out.append((name, _rename(circuit, names) if names else circuit))
    return out, changes


def flatten(sheets: list[Sheet]) -> CircuitGraph:
    """One circuit with the parts of all sheets. References must be unique (see `unique_refs`).

    Child sheets are copied once per sheet symbol (`hierarchy.py`)."""
    circuit = CircuitGraph()
    if hierarchy.needed(sheets):
        flat, places, problems = hierarchy.expand(sheets)
        data = _combine(flat)
        data["problems"] = problems
        circuit.load_dict(data)
        circuit.places = places
    elif len(sheets) == 1:
        circuit.load_dict(sheets[0][1])
    else:
        circuit.load_dict(_combine(sheets))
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
            if ref.endswith(suffix):
                pins[f"{ref[:-len(suffix)]}.{pin}"] = node
    view = type(extracted)(pin_to_node=pins, diagnostics=extracted.diagnostics, has_ground=extracted.has_ground,
                           suffix=suffix)
    view.point_to_node = {(x - index * SHEET_PITCH, y): node for (x, y), node in extracted.point_to_node.items()
                          if low <= x < low + SHEET_PITCH}
    view.wire_to_node = {w[len(prefix):]: node for w, node in extracted.wire_to_node.items() if w.startswith(prefix)}
    return view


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
