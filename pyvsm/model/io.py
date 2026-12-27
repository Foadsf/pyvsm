"""JSON project persistence (schema v1, human readable)."""

from __future__ import annotations

import json
from pathlib import Path

from .circuit import CircuitGraph
from .sheets import absolute_firmware, flatten, load_sheets, relative_firmware, unique_refs

SCHEMA = 1


def save_project(circuit: CircuitGraph, path: str | Path) -> None:
    directory = Path(path).resolve().parent
    data = {"schema": SCHEMA, "generator": "pyvsm", **relative_firmware(circuit.to_dict(), directory)}
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_project(path: str | Path) -> CircuitGraph:
    """The first sheet of a project."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError(f"unsupported project schema {data.get('schema')!r} (expected {SCHEMA})")
    circuit = CircuitGraph()
    circuit.load_dict(absolute_firmware(data, Path(path).resolve().parent))
    return circuit


def load_complete_circuit(path: str | Path) -> CircuitGraph:
    """All sheets of a project as one circuit, for simulation without the editor."""
    first = load_project(path)                  # checks the schema
    sheets = load_sheets(path)
    return flatten(unique_refs(sheets)[0]) if len(sheets) > 1 else first
