"""Time-sliced interactive runner: Play / Pause / Step with live actuator changes.

Each slice regenerates the deck from the *current* circuit (so a toggled switch or moved pot takes effect
immediately) and seeds capacitor voltages / inductor currents from the end of the previous slice."""

from __future__ import annotations

import math

import numpy as np

from ..model import CircuitGraph, ComponentKind as K, parse_spice_value
from ..netlist import ExtractedNetlist, NetlistCompiler, element_name, sense_name
from .base import ACResult, DCSweepResult, NoiseResult, SimulationEngine, SimulationError, SimulationResult

MAX_HISTORY = 20000


class SimulationCoordinator:
    def __init__(self, engine: SimulationEngine, compiler: NetlistCompiler | None = None,
                 substeps: int = 20) -> None:
        self.engine = engine
        self.compiler = compiler or NetlistCompiler()
        if not isinstance(substeps, int) or substeps < 1:
            raise ValueError("substeps must be a positive integer")
        self.substeps = substeps
        self.reset()

    def reset(self) -> None:
        self.current_time_s = 0.0
        self.state: dict[str, float] = {}
        self.latest_node_voltages: dict[str, float] = {}
        self.latest_currents: dict[str, float] = {}
        self.extracted: ExtractedNetlist | None = None
        self.history_t: list[float] = []
        self.history_v: dict[str, list[float]] = {}
        self.history_i: dict[str, list[float]] = {}
        self.last_deck: str = ""
        self.last_log: str = ""
        self._topology = None

    def _prepare(self, circuit: CircuitGraph) -> ExtractedNetlist:
        # Node labels can be reused for a different electrical net after a structural edit.
        topology = (
            tuple((c.ref, c.kind, tuple(c.world_pins().items())) for c in circuit.components.values()),
            tuple((w.start, w.end) for w in circuit.wires.values()),
        )
        if self._topology is not None and topology != self._topology:
            self.reset()
        self._topology = topology
        self.extracted = None
        self.latest_node_voltages.clear()
        self.latest_currents.clear()
        return self._extract(circuit)

    @staticmethod
    def _validate_result(res: SimulationResult, ext: ExtractedNetlist) -> None:
        expected = set(ext.pin_to_node.values()) - {"0"}
        missing = expected - set(res.node_voltages)
        if not res.time_s or missing:
            raise SimulationError(f"simulation returned no samples or missing nodes: {sorted(missing)}")
        series = [res.time_s, *res.node_voltages.values(), *res.branch_currents.values()]
        if any(len(values) != len(res.time_s) or any(not math.isfinite(x) for x in values)
               for values in series):
            raise SimulationError("simulation returned invalid or unequal-length samples")

    # ------------------------------------------------------------------ API
    def publish_capture(self, circuit: CircuitGraph, result: SimulationResult,
                        extracted: ExtractedNetlist, deck: str = "") -> None:
        """Publish a completed native MCU capture, never a partial worker result."""
        self.reset()
        self._validate_result(result, extracted)
        self.current_time_s = result.time_s[-1]
        self._publish(result, extracted)
        self.history_t = list(result.time_s)
        self.history_v = {n: list(v) for n, v in result.node_voltages.items()}
        self.history_i = {n: list(v) for n, v in result.branch_currents.items()}
        self.last_deck = deck
        self.last_log = result.raw_log

    def publish_live(self, store, extracted: ExtractedNetlist) -> None:
        """Show the rolling history of a live run (see `pyvsm.live.LiveStore`); arrays, not lists."""
        self.extracted = extracted
        self.current_time_s = store.time
        self.latest_node_voltages, self.latest_currents = store.volts, store.shown_currents
        self.history_t = store.times()
        self.history_v, self.history_i = store.series("v"), store.series("i")

    def run_ac(self, circuit: CircuitGraph, sweep_mode: str = "dec", points: int = 20,
               f_start: float = 1.0, f_stop: float = 1e6,
               ac_source: str = "auto") -> tuple[ACResult, ExtractedNetlist]:
        circuit = circuit.for_simulation()
        ext = self._extract(circuit)
        deck = self.compiler.to_spice(circuit, ext, ac_source=ac_source)
        self.last_deck = deck
        res = self.engine.run_ac(deck, sweep_mode, points, f_start, f_stop)
        self.last_log = res.raw_log
        return res, ext

    def run_dc_sweep(self, circuit: CircuitGraph, source: str,
                     v_start: float, v_stop: float, v_step: float) -> tuple[DCSweepResult, ExtractedNetlist]:
        circuit = circuit.for_simulation()
        ext = self._extract(circuit)
        deck = self.compiler.to_spice(circuit, ext)
        self.last_deck = deck
        res = self.engine.run_dc_sweep(deck, source, v_start, v_stop, v_step)
        self.last_log = res.raw_log
        return res, ext

    def run_noise(self, circuit: CircuitGraph, out_node: str, source: str,
                  sweep_mode: str = "dec", points: int = 20,
                  f_start: float = 10.0, f_stop: float = 1e6) -> tuple[NoiseResult, ExtractedNetlist]:
        circuit = circuit.for_simulation()
        ext = self._extract(circuit)
        deck = self.compiler.to_spice(circuit, ext, ac_source=source)
        self.last_deck = deck
        res = self.engine.run_noise(deck, out_node, source, sweep_mode, points, f_start, f_stop)
        self.last_log = res.raw_log
        return res, ext

    def solve_dc(self, circuit: CircuitGraph) -> SimulationResult:
        circuit = circuit.for_simulation()
        ext = self._prepare(circuit)
        deck = self.compiler.to_spice(circuit, ext)
        self.last_deck = deck
        res = self.engine.run_dc_op(deck)
        self.last_log = res.raw_log
        self._validate_result(res, ext)
        self._capture_state(circuit, ext, res, [c for c in circuit.components.values()
                            if c.kind in (K.CAPACITOR, K.INDUCTOR)])
        self._publish(res, ext)
        return res

    def step_slice(self, circuit: CircuitGraph, dt_s: float) -> SimulationResult:
        from .capture import requires_full_transient
        circuit = circuit.for_simulation()
        if requires_full_transient(circuit):
            raise SimulationError("waveform and stateful device circuits require a full native transient capture")
        if not math.isfinite(dt_s) or dt_s <= 0:
            raise SimulationError("slice duration must be finite and positive")
        ext = self._prepare(circuit)
        reactive = [c for c in circuit.components.values()
                    if c.kind in (K.CAPACITOR, K.INDUCTOR)]
        compiler = NetlistCompiler(mechanics=False)     # a slice cannot carry the speed of a motor
        if not reactive:
            deck = compiler.to_spice(circuit, ext)
            self.last_deck = deck
            res = self.engine.run_dc_op(deck)
            self.last_log = res.raw_log
            self._validate_result(res, ext)
            res.time_s = [self.current_time_s + dt_s]
            res.node_voltages = {k: v[-1:] for k, v in res.node_voltages.items()}
            res.branch_currents = {k: v[-1:] for k, v in res.branch_currents.items()}
        else:
            ic = {c.ref: self.state.get(c.ref, 0.0) for c in reactive}
            deck = compiler.to_spice(circuit, ext, None, ic)
            self.last_deck = deck
            res = self.engine.run_transient(deck, dt_s / self.substeps, dt_s, uic=True)
            self.last_log = res.raw_log
            self._validate_result(res, ext)
            if abs(res.time_s[-1] - dt_s) > max(dt_s * 1e-8, 1e-15):
                raise SimulationError("ngspice returned a partial transient before the requested stop time")
            res.time_s = [self.current_time_s + t for t in res.time_s]
            self._capture_state(circuit, ext, res, reactive)
        self.current_time_s += dt_s
        self._publish(res, ext)
        self._append_history(res)
        return res

    # ------------------------------------------------------------ internals
    def _extract(self, circuit: CircuitGraph) -> ExtractedNetlist:
        if not circuit.components:
            raise SimulationError("no components to simulate")
        ext = self.compiler.extract(circuit)
        if ext.has_errors:
            raise SimulationError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
        return ext

    def _capture_state(self, circuit, ext, res, reactive) -> None:
        state = {}
        for comp in reactive:
            if comp.kind == K.CAPACITOR:
                a, b = ext.pin_to_node[f"{comp.ref}.A"], ext.pin_to_node[f"{comp.ref}.B"]
                state[comp.ref] = res.v(a) - res.v(b)
            else:
                try:
                    state[comp.ref] = res.i(element_name(comp.kind, comp.ref))
                except (KeyError, IndexError) as exc:
                    raise SimulationError(f"missing inductor current for {comp.ref}") from exc
        self.state.update(state)

    def _publish(self, res: SimulationResult, ext: ExtractedNetlist) -> None:
        self.extracted = ext
        self.latest_node_voltages = {n: res.v(n) for n in res.node_voltages}
        self.latest_node_voltages["0"] = 0.0
        self.latest_currents = {k: v[-1] for k, v in res.branch_currents.items()}

    def _append_history(self, res: SimulationResult) -> None:
        previous = len(self.history_t)
        self.history_t.extend(res.time_s)
        for node in self.history_v.keys() | res.node_voltages.keys():
            buf = self.history_v.setdefault(node, [math.nan] * previous)
            buf.extend(res.node_voltages.get(node, [math.nan] * len(res.time_s)))
        del self.history_t[:-MAX_HISTORY]
        for k in self.history_v:
            del self.history_v[k][:-MAX_HISTORY]
        for name in self.history_i.keys() | res.branch_currents.keys():
            buf = self.history_i.setdefault(name, [math.nan] * previous)
            buf.extend(res.branch_currents.get(name, [math.nan] * len(res.time_s)))
            del buf[:-MAX_HISTORY]

    # ------------------------------------------------------------- queries
    def probe_voltage(self, circuit: CircuitGraph, probe_id: str) -> float:
        ext = self.extracted
        if ext is None:
            return math.nan
        node = ext.point_to_node.get(circuit.probes[probe_id].grid_pos)
        value = self.latest_node_voltages.get(node, math.nan) if node else math.nan
        reference = circuit.probes[probe_id].reference
        if reference is not None:
            other = ext.point_to_node.get(reference)
            value -= self.latest_node_voltages.get(other, math.nan)
        return value

    def probe_series(self, circuit: CircuitGraph, probe_id: str) -> list[float]:
        ext = self.extracted
        node = ext.point_to_node.get(circuit.probes[probe_id].grid_pos) if ext else None
        values = self._node_series(node)
        reference = circuit.probes[probe_id].reference
        if reference is not None:
            other = self._node_series(ext.point_to_node.get(reference) if ext else None)
            if isinstance(self.history_t, np.ndarray):
                return np.asarray(values) - np.asarray(other) if len(values) == len(other) else []
            return [a - b for a, b in zip(values, other)]
        return values

    def _node_series(self, node):
        if isinstance(self.history_t, np.ndarray):
            return np.zeros(len(self.history_t)) if node == "0" else self.history_v.get(node, np.empty(0))
        return [0.0] * len(self.history_t) if node == "0" else list(self.history_v.get(node, []))

    def current_probe_series(self, circuit: CircuitGraph, probe_id: str) -> list[float]:
        probe = circuit.current_probes[probe_id]
        if self.extracted is None or probe_id not in circuit.for_simulation().current_probes:
            return []
        comp = circuit.components[probe.component_ref]
        if comp.kind == K.RESISTOR:
            a, b = (self.extracted.pin_to_node[f"{comp.ref}.{pin}"] for pin in ("A", "B"))
            resistance = parse_spice_value(comp.params["value"])
            if isinstance(self.history_t, np.ndarray):
                return probe.direction * (np.asarray(self._node_series(a)) - np.asarray(self._node_series(b))) / resistance
            values = [(va - vb) / resistance for va, vb in zip(self._node_series(a), self._node_series(b))]
        else:
            name = sense_name(comp.ref) if comp.kind == K.LED else element_name(comp.kind, comp.ref)
            values = self.history_i.get(f"i({(name + self.extracted.suffix).lower()})", [])   # suffix: a child sheet
            if isinstance(values, np.ndarray):
                return probe.direction * values
        return [probe.direction * value for value in values]

    def led_current(self, ref: str) -> float:
        return self.latest_currents.get(f"i({sense_name(ref).lower()})", math.nan)
