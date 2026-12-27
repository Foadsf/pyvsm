"""Real ngspice Parametric Sweep and Monte Carlo tolerance analyses."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from ..model import CircuitGraph, ComponentKind as K, format_si, parse_spice_value
from ..netlist import NetlistCompiler
from .base import SimulationEngine, SimulationError


@dataclass
class FamilySweepResult:
    title: str
    x_label: str
    x_unit: str
    y_label: str
    y_unit: str
    log_x: bool
    curves: dict[str, tuple[list[float], list[float]]]
    summary: str = ""


def _clone_circuit(circuit: CircuitGraph) -> CircuitGraph:
    clone = CircuitGraph()
    clone.load_dict(circuit.to_dict())
    return clone


def _pick_target_node(circuit: CircuitGraph, ext, node_map: dict[str, list],
                      target_probe: str | None = None) -> tuple[str, str]:
    probes = list(circuit.probes.values())
    if target_probe:
        for probe in probes:
            if probe.label == target_probe:
                node = ext.point_to_node.get(probe.grid_pos)
                if node and node in node_map:
                    return probe.label, node
    # Prefer an output-named probe (e.g. VOUT/OUT), else the last probe on the sheet.
    ordered = sorted(probes, key=lambda p: (0 if "out" in p.label.lower() else 1))
    for probe in ordered:
        node = ext.point_to_node.get(probe.grid_pos)
        if node and node in node_map:
            return probe.label, node
    for node in sorted(node_map):
        if node != "0":
            return node, node
    raise SimulationError("no non-ground node available for sweep output")


def run_parametric_sweep(
    engine: SimulationEngine,
    circuit: CircuitGraph,
    ref: str,
    param_name: str,
    values: list[str],
    analysis: str = "ac",
    f_start: float = 10.0,
    f_stop: float = 1e6,
    points: int = 20,
    t_step: float = 1e-4,
    t_stop: float = 10e-3,
    ac_source: str = "auto",
) -> FamilySweepResult:
    """Sweep one component parameter across `values` using real ngspice runs."""
    if ref not in circuit.components:
        raise SimulationError(f"component {ref!r} not found")
    if not values:
        raise SimulationError("parametric sweep needs at least one value")
    compiler = NetlistCompiler()
    curves: dict[str, tuple[list[float], list[float]]] = {}
    out_label = "V"
    for val in values:
        c = _clone_circuit(circuit)
        c.set_param(ref, param_name, val, record=False)
        ext = compiler.extract(c)
        if ext.has_errors:
            raise SimulationError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
        if analysis == "ac":
            deck = compiler.to_spice(c, ext, ac_source=ac_source)
            res = engine.run_ac(deck, "dec", points, f_start, f_stop)
            out_label, node = _pick_target_node(c, ext, res.node_complex)
            curves[f"{ref}={val} ({out_label})"] = (list(res.freq_hz), res.mag_db(node))
        else:
            deck = compiler.to_spice(c, ext)
            res = engine.run_transient(deck, t_step, t_stop, uic=False)
            out_label, node = _pick_target_node(c, ext, res.node_voltages)
            curves[f"{ref}={val} ({out_label})"] = (list(res.time_s), list(res.node_voltages[node]))
    if analysis == "ac":
        return FamilySweepResult(
            title=f"Parametric AC Sweep ({ref}.{param_name})",
            x_label="frequency", x_unit="Hz", y_label="magnitude", y_unit="dB",
            log_x=True, curves=curves,
            summary=f"Swept {ref}.{param_name} across {len(values)} values ({', '.join(values)})",
        )
    return FamilySweepResult(
        title=f"Parametric Transient Sweep ({ref}.{param_name})",
        x_label="time", x_unit="s", y_label="voltage", y_unit="V",
        log_x=False, curves=curves,
        summary=f"Swept {ref}.{param_name} across {len(values)} values ({', '.join(values)})",
    )


def run_monte_carlo(
    engine: SimulationEngine,
    circuit: CircuitGraph,
    tolerance_pct: float = 5.0,
    runs: int = 8,
    seed: int = 42,
    analysis: str = "ac",
    f_start: float = 10.0,
    f_stop: float = 1e6,
    points: int = 20,
    t_step: float = 1e-4,
    t_stop: float = 10e-3,
    ac_source: str = "auto",
) -> FamilySweepResult:
    """Run real ngspice Monte Carlo tolerance trials on all passive components (R/C/L)."""
    if tolerance_pct <= 0 or tolerance_pct > 50:
        raise SimulationError("tolerance must be in (0, 50] %")
    if runs < 2 or runs > 100:
        raise SimulationError("Monte Carlo runs must be between 2 and 100")
    passives = [
        (c.ref, parse_spice_value(c.params["value"]))
        for c in circuit.components.values()
        if c.kind in (K.RESISTOR, K.CAPACITOR, K.INDUCTOR)
    ]
    if not passives:
        raise SimulationError("Monte Carlo requires at least one R, C, or L component")

    rng = random.Random(seed)
    compiler = NetlistCompiler()
    curves: dict[str, tuple[list[float], list[float]]] = {}
    end_vals: list[float] = []
    for trial in range(runs):
        c = _clone_circuit(circuit)
        if trial > 0:
            for ref, nom in passives:
                # Truncated Gaussian (+/- tolerance at 2-sigma)
                delta = max(-tolerance_pct / 100.0, min(tolerance_pct / 100.0, rng.gauss(0.0, tolerance_pct / 200.0)))
                perturbed = max(1e-15, nom * (1.0 + delta))
                c.set_param(ref, "value", f"{perturbed:.6g}", record=False)
        ext = compiler.extract(c)
        if ext.has_errors:
            raise SimulationError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
        label = "Nominal" if trial == 0 else f"Trial {trial}"
        if analysis == "ac":
            deck = compiler.to_spice(c, ext, ac_source=ac_source)
            res = engine.run_ac(deck, "dec", points, f_start, f_stop)
            _lbl, node = _pick_target_node(c, ext, res.node_complex)
            y = res.mag_db(node)
            curves[label] = (list(res.freq_hz), y)
            end_vals.append(y[len(y) // 2])
        else:
            deck = compiler.to_spice(c, ext)
            res = engine.run_transient(deck, t_step, t_stop, uic=False)
            _lbl, node = _pick_target_node(c, ext, res.node_voltages)
            y = list(res.node_voltages[node])
            curves[label] = (list(res.time_s), y)
            end_vals.append(y[-1])

    spread = max(end_vals) - min(end_vals) if end_vals else 0.0
    unit = "dB" if analysis == "ac" else "V"
    summary = (
        f"Monte Carlo (+/-{tolerance_pct:g}%, {runs} runs, {len(passives)} passives) | "
        f"spread={format_si(spread, unit) if math.isfinite(spread) else '--'}"
    )
    if analysis == "ac":
        return FamilySweepResult(
            title=f"Monte Carlo AC (+/-{tolerance_pct:g}%)",
            x_label="frequency", x_unit="Hz", y_label="magnitude", y_unit="dB",
            log_x=True, curves=curves, summary=summary,
        )
    return FamilySweepResult(
        title=f"Monte Carlo Transient (+/-{tolerance_pct:g}%)",
        x_label="time", x_unit="s", y_label="voltage", y_unit="V",
        log_x=False, curves=curves, summary=summary,
    )


def run_temperature_sweep(
    engine: SimulationEngine,
    circuit: CircuitGraph,
    temps_c: list[float],
    analysis: str = "dc",
    source: str | None = None,
    v_start: float = 0.0,
    v_stop: float = 5.0,
    v_step: float = 0.25,
    f_start: float = 10.0,
    f_stop: float = 1e6,
    points: int = 20,
    t_step: float = 1e-4,
    t_stop: float = 10e-3,
    ac_source: str = "auto",
) -> FamilySweepResult:
    """Run real ngspice temperature sweep (.option temp=T) across `temps_c`."""
    if not temps_c:
        raise SimulationError("temperature sweep requires at least one temperature (C)")
    compiler = NetlistCompiler()
    ext = compiler.extract(circuit)
    if ext.has_errors:
        raise SimulationError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
    curves: dict[str, tuple[list[float], list[float]]] = {}
    if analysis == "dc":
        src = source or next((c.ref for c in circuit.components.values() if c.kind == K.V_SOURCE), None)
        if not src:
            raise SimulationError("DC temperature sweep requires a V_SOURCE")
    for temp in temps_c:
        base_deck = compiler.to_spice(circuit, ext, ac_source=ac_source if analysis == "ac" else None)
        deck_lines = [ln for ln in base_deck.splitlines() if ln.strip().lower() != ".end"]
        deck = "\n".join(deck_lines + [f".option temp={float(temp):.6g}", ".end"]) + "\n"
        lbl = f"T={temp:g} C"
        if analysis == "ac":
            res = engine.run_ac(deck, "dec", points, f_start, f_stop)
            _p, node = _pick_target_node(circuit, ext, res.node_complex)
            curves[lbl] = (list(res.freq_hz), res.mag_db(node))
        elif analysis == "tran":
            res = engine.run_transient(deck, t_step, t_stop, uic=False)
            _p, node = _pick_target_node(circuit, ext, res.node_voltages)
            curves[lbl] = (list(res.time_s), list(res.node_voltages[node]))
        else:
            res = engine.run_dc_sweep(deck, src, v_start, v_stop, v_step)
            _p, node = _pick_target_node(circuit, ext, res.node_voltages)
            curves[lbl] = (list(res.sweep_values), list(res.node_voltages[node]))
    summary = f"Temperature sweep across {len(temps_c)} points ({min(temps_c):g}..{max(temps_c):g} C)"
    if analysis == "ac":
        return FamilySweepResult("Temperature Sweep (AC)", "frequency", "Hz", "magnitude", "dB", True, curves, summary)
    if analysis == "tran":
        return FamilySweepResult("Temperature Sweep (Transient)", "time", "s", "voltage", "V", False, curves, summary)
    return FamilySweepResult("Temperature Sweep (DC)", src, "V", "voltage", "V", False, curves, summary)
