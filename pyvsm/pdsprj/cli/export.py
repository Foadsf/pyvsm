"""Deterministic waveform / log exporters (CSV and JSON).

Fixed float precision (6 decimal places); ISO timestamps derived from
``state.time``; output is byte-deterministic for identical input.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from ..kernel.simulator import SimState


def _iso_timestamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def _format_value(value: float) -> str:
    return f"{value:.6f}"


def write_waves(path: str, states: list[SimState], fmt: str = "csv") -> None:
    """Write ``states`` to ``path`` in ``fmt`` (``csv`` or ``json``).

    Output is deterministic for identical ``states``.
    """
    fmt = fmt.lower()
    if fmt == "csv":
        _write_csv(path, states)
    elif fmt == "json":
        _write_json(path, states)
    else:
        raise ValueError(f"cli.export: unsupported format {fmt!r}")


def _write_csv(path: str, states: list[SimState]) -> None:
    # Deterministic column order: time first, then sorted port names.
    port_names: list[str] = []
    for state in states:
        for name in state.ports:
            if name not in port_names:
                port_names.append(name)
    port_names.sort()

    header = ["time"] + port_names
    lines = [",".join(header)]
    for state in states:
        row = [_iso_timestamp(state.time)] + [
            _format_value(state.ports.get(name, 0.0)) for name in port_names
        ]
        lines.append(",".join(row))
    data = "\n".join(lines) + "\n"
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(data)


def _write_json(path: str, states: list[SimState]) -> None:
    payload = [
        {
            "time": state.time,
            "timestamp": _iso_timestamp(state.time),
            "ports": {name: state.ports.get(name, 0.0) for name in sorted(state.ports)},
        }
        for state in states
    ]
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
