"""JSON project persistence (schema v1, human readable)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .circuit import CircuitGraph
from .types import MCU_KINDS

SCHEMA = 1


def save_project(circuit: CircuitGraph, path: str | Path) -> None:
    data = {"schema": SCHEMA, "generator": "pyvsm", **circuit.to_dict()}
    directory = Path(path).resolve().parent
    for component in data["components"]:
        if component["kind"] in MCU_KINDS and component["params"].get("firmware"):
            firmware = Path(component["params"]["firmware"])
            if firmware.is_absolute():
                try:
                    component["params"]["firmware"] = Path(os.path.relpath(firmware, directory)).as_posix()
                except ValueError:  # a different Windows drive cannot be made relative
                    pass
    Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_project(path: str | Path) -> CircuitGraph:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError(f"unsupported project schema {data.get('schema')!r} (expected {SCHEMA})")
    for component in data.get("components", []):
        if component["kind"] in MCU_KINDS and component.get("params", {}).get("firmware"):
            firmware = Path(component["params"]["firmware"])
            if not firmware.is_absolute():
                component["params"]["firmware"] = str((Path(path).resolve().parent / firmware).resolve())
    circuit = CircuitGraph()
    circuit.load_dict(data)
    return circuit
