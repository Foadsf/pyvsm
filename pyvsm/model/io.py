"""JSON project persistence (schema v1, human readable)."""

from __future__ import annotations

import json
from pathlib import Path

from . import hierarchy
from .circuit import CircuitGraph
from .sheets import SCHEMA, absolute_firmware, flatten, load_sheets, read_project, relative_firmware, unique_refs


def save_project(circuit: CircuitGraph, path: str | Path, keep_from: str | Path | None = "") -> None:
    """`keep_from` is the file whose reference results go into the new one: by default the file that is
    overwritten; give the previous file name for "save as", or None for none."""
    directory = Path(path).resolve().parent
    data = {"schema": SCHEMA, "generator": "pyvsm", **relative_firmware(circuit.to_dict(), directory)}
    source = path if keep_from == "" else keep_from
    if source is not None:
        try:
            previous = json.loads(Path(source).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if isinstance(previous, dict) and "reference" in previous:
            data["reference"] = previous["reference"]
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_project(path: str | Path) -> CircuitGraph:
    """The first sheet of a project."""
    data, circuit = read_project(path), CircuitGraph()
    try:
        circuit.load_dict(absolute_firmware(data, Path(path).resolve().parent))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"{Path(path).name} is damaged: {type(exc).__name__} {exc}") from exc
    return circuit


def load_complete_circuit(path: str | Path) -> CircuitGraph:
    """All sheets of a project as one circuit, for simulation without the editor."""
    first = load_project(path)                  # checks the schema
    sheets = load_sheets(path)
    if len(sheets) == 1 and not hierarchy.needed(sheets):
        return first
    return flatten(unique_refs(sheets)[0])
