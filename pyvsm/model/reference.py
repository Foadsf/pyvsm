"""Reference results of a project: record them once, compare after every change. No Qt.

The reference lives in the project JSON under "reference": the analysis settings, the chosen signals,
compact waveforms, digital results and the tolerances. Programs that do not know the key ignore it."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np

from .io import load_complete_circuit
from .measure import compact, envelope

KEY = "reference"
VERSION = 1
MAX_POINTS = 20000
TOLERANCE = {"rel": 0.01, "abs_v": 0.02, "abs_a": 2e-5, "abs_db": 0.2, "abs_deg": 2.0}


def _round(values) -> list[float]:
    return [float(f"{v:.10g}") for v in values]


def _allowed(values, unit: str, tolerance: dict) -> np.ndarray:
    return tolerance["abs_v" if unit == "V" else "abs_a"] + tolerance["rel"] * np.abs(values)


def _edge_width(analysis: dict, tolerance: dict) -> float:
    """How far an edge may move along the x axis."""
    if analysis["type"] in ("tran", "live"):
        return tolerance.get("time_s", analysis["duration_s"] / 1000)
    return abs(analysis["step"]) / 100 if analysis["type"] == "dc" else 0.0


def _compact(x, y, allowed, name):
    index = compact(x, y, 0.25 * allowed)
    if len(index) > MAX_POINTS:
        raise ValueError(f"{name}: more than {MAX_POINTS} points are needed; record a shorter time")
    return index


def make(circuit, base_dir=".", analysis: dict | None = None, signals: list[str] | None = None,
         tolerance: dict | None = None, digital: bool = True, registers: list[str] = ()) -> dict:
    """Run the analysis and return its reference. `registers` are names like "U1.R16" (live only)."""
    from ..engine import analysis as runs
    unknown = set(tolerance or {}) - {*TOLERANCE, "time_s"}
    if unknown:
        raise ValueError(f"unknown tolerance {', '.join(sorted(unknown))}")
    tolerances = {**TOLERANCE, **{k: float(v) for k, v in (tolerance or {}).items()}}
    if any(not math.isfinite(v) or v < 0 for v in tolerances.values()):
        raise ValueError("tolerances must be finite and not negative")
    capture = runs.run(circuit, analysis, base_dir)
    probed = capture.circuit.probes or capture.circuit.current_probes
    # Without probes, a run with UART text or displays is checked by those, not by the waveform of every net.
    spoken = digital and bool(capture.digital.get("uart") or capture.digital.get("devices"))
    names = signals or ([] if spoken and not probed else runs.default_signals(capture.circuit, capture.extracted))
    kind = capture.analysis["type"]
    stored = []
    for name in names:
        unit, y = capture.signal(name)
        x = capture.x
        if kind == "ac":
            db = 20 * np.log10(np.maximum(np.abs(y), 1e-12))
            deg = np.degrees(np.unwrap(np.angle(y)))
            index = np.union1d(_compact(np.log10(x), db, np.full(len(x), tolerances["abs_db"]), name),
                               _compact(np.log10(x), deg, np.full(len(x), tolerances["abs_deg"]), name))
            stored.append({"name": name, "unit": unit, "x": _round(x[index]), "db": _round(db[index]),
                           "deg": _round(deg[index])})
            continue
        y = np.real(np.asarray(y, complex))
        if kind == "dc" and x[0] > x[-1]:
            x, y = x[::-1], y[::-1]
        index = _compact(x, y, _allowed(y, unit, tolerances), name) if len(x) > 1 else [0]
        stored.append({"name": name, "unit": unit, "x": _round(x[index]), "y": _round(y[index])})
    if not stored and not capture.digital.get("uart") and not capture.digital.get("devices"):
        raise ValueError("there is nothing to record: add a probe or name a signal")
    out = {"version": VERSION, "analysis": capture.analysis, "tolerance": tolerances, "signals": stored}
    if kind == "live":
        kept = {}
        if digital:
            kept = {key: capture.digital[key] for key in ("uart", "devices") if capture.digital.get(key)}
        for item in registers:
            ref, _, name = item.partition(".")
            values = capture.digital.get("registers", {}).get(ref, {})
            if name not in values:
                raise ValueError(f"no register {item}; {ref} has: {', '.join(values) or 'none'}")
            kept.setdefault("registers", {}).setdefault(ref, {})[name] = values[name]
        if kept:
            out["digital"] = kept
    return out


def _worst(name, what, x, expected, low, high, allowed, unit) -> dict:
    """Compare expected values with the band [low, high] of the other waveform."""
    distance = np.maximum(np.maximum(low - expected, expected - high), 0.0)
    k = int(np.argmax(distance - allowed))
    actual = low[k] if expected[k] < low[k] else high[k] if expected[k] > high[k] else expected[k]
    return {"name": name, "quantity": what, "passed": bool(distance[k] <= allowed[k]), "unit": unit,
            "deviation": float(distance[k]), "allowed": float(allowed[k]), "at": float(x[k]),
            "expected": float(expected[k]), "actual": float(actual)}


def _compare_wave(entry, x, y, analysis, tolerance) -> dict:
    """Both directions: the old waveform must lie near the new one, and the new one near the old one,
    so that a new spike between two stored points is found too."""
    name, unit = entry["name"], entry["unit"]
    rx, ry = np.asarray(entry["x"], float), np.asarray(entry["y"], float)
    width = _edge_width(analysis, tolerance)
    if analysis["type"] == "op":
        return _worst(name, "value", rx, ry, y[:1], y[:1], _allowed(ry, unit, tolerance), unit)
    if x[0] > x[-1]:
        x, y = x[::-1], y[::-1]
    slack = max(width, 1e-9 * abs(rx[-1]) + 1e-15)
    if x[0] > rx[0] + slack or x[-1] < rx[-1] - slack:
        return {"name": name, "quantity": "range", "passed": False, "unit": unit,
                "expected": [float(rx[0]), float(rx[-1])], "actual": [float(x[0]), float(x[-1])]}
    low, high = envelope(x, y, rx, width)
    first = _worst(name, "value", rx, ry, low, high, _allowed(ry, unit, tolerance), unit)
    inside = (x >= rx[0]) & (x <= rx[-1])
    if not inside.any():
        return first
    low, high = envelope(rx, ry, x[inside], width)
    # The stored waveform is compacted to a quarter of the tolerance.
    second = _worst(name, "value", x[inside], y[inside], low, high, 1.25 * _allowed(y[inside], unit, tolerance), unit)
    if not second["passed"]:
        second["expected"], second["actual"] = second["actual"], second["expected"]
    return min((first, second), key=lambda r: (r["passed"], r["allowed"] - r["deviation"]))


def _compare_ac(entry, x, y, tolerance) -> list[dict]:
    name = entry["name"]
    rx = np.asarray(entry["x"], float)
    if x[0] > rx[0] * (1 + 1e-6) or x[-1] < rx[-1] * (1 - 1e-6):
        return [{"name": name, "quantity": "range", "passed": False, "unit": "Hz",
                 "expected": [float(rx[0]), float(rx[-1])], "actual": [float(x[0]), float(x[-1])]}]
    db = 20 * np.log10(np.maximum(np.abs(y), 1e-12))
    deg = np.degrees(np.unwrap(np.angle(y)))
    new_db, new_deg = np.interp(np.log10(rx), np.log10(x), db), np.interp(np.log10(rx), np.log10(x), deg)
    old_db, old_deg = np.asarray(entry["db"]), np.asarray(entry["deg"])
    new_deg += 360 * np.round((old_deg - new_deg) / 360)
    new_deg = np.where(old_db < -120, old_deg, new_deg)         # the phase of nothing means nothing
    return [_worst(name, "gain", rx, old_db, new_db, new_db, np.full(len(rx), tolerance["abs_db"]), "dB"),
            _worst(name, "phase", rx, old_deg, new_deg, new_deg, np.full(len(rx), tolerance["abs_deg"]), "deg")]


def check(circuit, reference: dict, base_dir=".") -> dict:
    """Run the analysis of a reference again. Returns {"passed", "analysis", "signals", "digital"}."""
    from ..engine import analysis as runs
    if not isinstance(reference, dict) or reference.get("version") != VERSION:
        raise ValueError(f"unsupported reference (expected version {VERSION}); record it again")
    tolerance = {**TOLERANCE, **reference.get("tolerance", {})}
    capture = runs.run(circuit, reference["analysis"], base_dir)
    signals: list[dict] = []
    for entry in reference.get("signals", []):
        try:
            _unit, y = capture.signal(entry["name"])
        except ValueError as exc:
            signals.append({"name": entry["name"], "passed": False, "problem": str(exc)})
            continue
        if capture.analysis["type"] == "ac":
            signals += _compare_ac(entry, capture.x, y, tolerance)
        else:
            signals.append(_compare_wave(entry, capture.x, np.real(np.asarray(y, complex)), capture.analysis, tolerance))
    digital = []
    for group, wanted in reference.get("digital", {}).items():
        for ref, expected in wanted.items():
            actual = capture.digital.get(group, {}).get(ref, "" if group == "uart" else None)
            if group == "registers":
                actual = {name: (actual or {}).get(name) for name in expected}
            digital.append({"name": f"{group} {ref}", "passed": actual == expected, "expected": expected,
                            "actual": actual})
        if group == "uart":
            digital += [{"name": f"uart {ref}", "passed": False, "expected": "", "actual": text}
                        for ref, text in capture.digital.get("uart", {}).items() if ref not in wanted]
    return {"passed": all(item["passed"] for item in [*signals, *digital]), "analysis": capture.analysis,
            "signals": signals, "digital": digital}


def report_text(report: dict) -> str:
    lines = [f"Reference check ({report['analysis']['type']}): {'PASS' if report['passed'] else 'FAIL'}"]
    for item in report["signals"]:
        head = f"  {'ok  ' if item['passed'] else 'FAIL'} {item['name']}"
        if "problem" in item:
            lines.append(f"{head}: {item['problem']}")
        elif item["quantity"] == "range":
            lines.append(f"{head}: the run covers {item['actual']}, the reference {item['expected']}")
        else:
            detail = f" {item['quantity']}: deviation {item['deviation']:.4g} {item['unit']}, allowed {item['allowed']:.4g}"
            if not item["passed"]:
                detail += f" (at {item['at']:.6g}: expected {item['expected']:.6g}, got {item['actual']:.6g})"
            lines.append(head + detail)
    for item in report["digital"]:
        detail = "" if item["passed"] else f": expected {item['expected']!r}, got {item['actual']!r}"
        lines.append(f"  {'ok  ' if item['passed'] else 'FAIL'} {item['name']}{detail}")
    return "\n".join(lines)


# ------------------------------------------------------------------ project files
def stored(path: str | Path) -> dict | None:
    """The reference of a project file, or None."""
    return json.loads(Path(path).read_text(encoding="utf-8")).get(KEY)


def store(path: str | Path, reference: dict) -> None:
    """Write a reference into a project file; everything else stays as it is."""
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data[KEY] = reference
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def save_reference(path: str | Path, analysis: dict | None = None, signals: list[str] | None = None,
                   tolerance: dict | None = None, registers: list[str] | None = None,
                   circuit=None) -> dict:
    """Record the reference of a saved project. What is not given stays as in the previous reference.

    `circuit` overrides the circuit of the file, for unsaved edits."""
    path = Path(path)
    old = stored(path) or {}
    if circuit is None:
        circuit = load_complete_circuit(path)
    analysis = analysis or old.get("analysis")
    signals = signals or [s["name"] for s in old.get("signals", [])] or None
    tolerance = {**old.get("tolerance", {}), **(tolerance or {})}
    if registers is None:
        registers = [f"{ref}.{name}" for ref, names in old.get("digital", {}).get("registers", {}).items() for name in names]
    reference = make(circuit, path.resolve().parent, analysis, signals, tolerance, registers=registers)
    store(path, reference)
    return reference


def check_reference(path: str | Path, circuit=None) -> dict:
    path = Path(path)
    reference = stored(path)
    if reference is None:
        raise ValueError(f"{path.name} has no reference results; record them with --save-reference")
    if circuit is None:
        circuit = load_complete_circuit(path)
    return check(circuit, reference, path.resolve().parent)


__all__ = ["check", "check_reference", "make", "report_text", "save_reference", "store", "stored"]
