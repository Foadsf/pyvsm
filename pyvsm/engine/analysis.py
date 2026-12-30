"""One way to run any analysis of a circuit and to look up its signals by stable names. No Qt.

Net names like "n3" change with every edit, so a signal is named by what the user sees: a probe label,
a net label, a pin ("R1.B"), a difference "V(R1.A,R1.B)" or the current of a part "I(R1)"."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
import re
import time

import numpy as np

from ..live.capture import capture_runner
from ..live.client import LiveClient
from ..live.session import live_support
from ..model import BUILT_IN_MCUS, DEVICE_KINDS, MCU_KINDS, CircuitGraph, ComponentKind as K, parse_spice_value
from ..netlist import NetlistCompiler, element_name, sense_name
from . import best_engine
from .base import SimulationError
from .capture import TransientRunner
from .coordinator import SimulationCoordinator
from ..model.buses import is_bus_label
from .foreign_code import without_scripts

# Controllers and parts whose behaviour only a live simulation has.
PROGRAMMED = MCU_KINDS | DEVICE_KINDS | BUILT_IN_MCUS
MAX_LIVE_SAMPLES = 2_000_000
_SENSE = {K.AMMETER: "vsense_am_", K.WATTMETER: "vsense_wm_", K.DC_MOTOR: "vsense_mot_", K.OPTOCOUPLER: "vsense_ok_"}


# ------------------------------------------------------------------ signals
def net_labels(circuit: CircuitGraph) -> dict[str, str]:
    """Name of every net label and power rail, mapped to one of its pins."""
    out = {}
    for comp in circuit.components.values():
        key = "label" if comp.kind == K.NET_LABEL else "rail" if comp.kind == K.POWER_RAIL else None
        if key and not (circuit.buses and is_bus_label(str(comp.params[key]))):      # the name of a bus is no net
            out.setdefault(str(comp.params[key]).strip(), f"{comp.ref}.P")
    return out


def _node(circuit, ext, name: str) -> str:
    name = name.strip()
    if name.upper() in ("0", "GND"):
        return "0"
    for probe in circuit.probes.values():
        if probe.label == name:
            node = ext.point_to_node.get(probe.grid_pos)
            if node is None:
                raise ValueError(f"probe {name} is not connected")
            return node
    for key in (name, net_labels(circuit).get(name)):
        if key in ext.pin_to_node:
            return ext.pin_to_node[key]
    if name in ext.pin_to_node.values():
        return name
    raise ValueError(f"unknown signal {name!r}; use a probe label, a net label, a pin like R1.A, or I(R1)")


def signal(circuit: CircuitGraph, ext, spec: str):
    """(unit, function(node_voltages, branch_currents) -> samples) of one signal name."""

    def voltage(node):
        def get(volts, _amps):
            if node == "0":
                return 0.0
            if node not in volts:
                raise ValueError(f"signal {spec}: the net was not solved in this analysis")
            return np.asarray(volts[node])
        return get

    def difference(a, b, factor=1.0):
        first, second = voltage(a), voltage(b)

        def get(volts, amps):
            size = len(next(iter(volts.values())))
            return factor * (np.broadcast_to(first(volts, amps), size) - np.broadcast_to(second(volts, amps), size))
        return get

    def branch(name, factor=1.0):
        def get(_volts, amps):
            key = f"i({name.lower()})"
            if key not in amps:
                raise ValueError(f"signal {spec}: this analysis records no current for it")
            return factor * np.asarray(amps[key])
        return get

    for probe in circuit.probes.values():
        if probe.label == spec:
            points = (probe.grid_pos, probe.reference)
            if any(p is not None and p not in ext.point_to_node for p in points):
                raise ValueError(f"probe {spec} is not connected")
            other = "0" if probe.reference is None else ext.point_to_node[probe.reference]
            return "V", difference(ext.point_to_node[probe.grid_pos], other)
    current = next(((p.component_ref, p.direction) for p in circuit.current_probes.values() if p.label == spec), None)
    match = re.fullmatch(r"\s*[Ii]\((.+)\)\s*", spec)
    if current is None and match:
        current = (match[1].strip(), 1)
    if current:
        ref, direction = current
        comp = circuit.components.get(ref)
        if comp is None:
            raise ValueError(f"signal {spec}: no part {ref}")
        if comp.kind == K.RESISTOR:
            a, b = (ext.pin_to_node[f"{ref}.{pin}"] for pin in ("A", "B"))
            return "A", difference(a, b, direction / parse_spice_value(comp.params["value"]))
        if comp.kind in (K.V_SOURCE, K.INDUCTOR):
            return "A", branch(element_name(comp.kind, ref), direction)
        if comp.kind == K.LED:
            return "A", branch(sense_name(ref), direction)
        if comp.kind in _SENSE:
            return "A", branch(_SENSE[comp.kind] + ref, direction)
        raise ValueError(f"signal {spec}: currents are available for resistors, voltage sources, inductors, LEDs and meters")
    match = re.fullmatch(r"\s*[Vv]\(([^,()]+)(?:,([^,()]+))?\)\s*", spec)
    names = (match[1], match[2] or "0") if match else (spec, "0")
    return "V", difference(_node(circuit, ext, names[0]), _node(circuit, ext, names[1]))


def default_signals(circuit: CircuitGraph, ext, limit: int = 30) -> list[str]:
    """The probes; without any, the net labels; without those, one pin of every net except ground."""
    names = [p.label for p in [*circuit.probes.values(), *circuit.current_probes.values()]]
    names = names or [n for n in net_labels(circuit) if n.upper() not in ("GND", "0")]
    if not names:
        first: dict[str, str] = {}
        for pin, node in ext.pin_to_node.items():
            if node != "0":
                first.setdefault(node, pin)
        names = list(first.values())
    return names[:limit]


# ------------------------------------------------------------------ analyses
def normalize(circuit: CircuitGraph, analysis: dict | None) -> dict:
    """Complete and check the settings of an analysis, so that a later run repeats it exactly."""
    given = dict(analysis or {})
    programmed = any(c.kind in PROGRAMMED for c in circuit.components.values())
    kind = given.pop("type", None) or ("live" if programmed and not live_support(circuit) else "tran")
    out: dict = {"type": kind}

    def number(name, default=None, positive=False):
        value = given.pop(name, None)
        value = default if value is None else value
        if value is None:
            raise ValueError(f"the {kind} analysis needs {name}")
        value = parse_spice_value(value)
        if positive and value <= 0:
            raise ValueError(f"{name} must be positive")
        out[name] = value
        return value

    if kind in ("tran", "live"):
        duration = number("duration_s", circuit.simulation.get("duration_s", 0.01), True)
        if duration > 60:
            raise ValueError("duration_s is limited to 60 s")
        stored = parse_spice_value(circuit.simulation.get("max_step_s", duration / 2000))
        fits = 0 < stored <= duration <= 200_000 * stored       # it belongs to the duration that is stored with it
        step = number("max_step_s", stored if fits else duration / 2000, True)
        if step > duration or duration / step > 200_000:
            raise ValueError("max_step_s must be at most duration_s and at least duration_s / 200000")
        if kind == "tran":
            uic = given.pop("uic", None)
            out["uic"] = bool(circuit.simulation.get("uic", False) if uic is None else uic)
    elif kind == "ac":
        out["source"] = str(given.pop("source", None) or "auto")
        points = int(number("points_per_decade", 20, True))
        out["points_per_decade"] = points
        low, high = number("f_start", 1, True), number("f_stop", 1e6, True)
        if low >= high or points < 2 or points * math.log10(high / low) > 20000:
            raise ValueError("AC needs f_start < f_stop, 2 or more points per decade and at most 20000 points")
    elif kind == "dc":
        out["source"] = str(given.pop("source", None) or "")
        start, stop, step = number("start"), number("stop"), number("step")
        if not step or (stop - start) / step <= 0 or (stop - start) / step > 20000:
            raise ValueError("DC sweep needs a step that leads from start to stop in at most 20000 points")
    elif kind != "op":
        raise ValueError(f"unknown analysis {kind!r}: use tran, live, ac, dc or op")
    if given:
        raise ValueError(f"the {kind} analysis has no setting {', '.join(sorted(given))}")
    return out


@dataclass
class Capture:
    """Result of one analysis. `x` is time, frequency or the swept value."""
    analysis: dict
    circuit: CircuitGraph
    x: np.ndarray
    volts: dict
    amps: dict
    extracted: object
    backend: str
    digital: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    def signal(self, spec: str) -> tuple[str, np.ndarray]:
        unit, get = signal(self.circuit, self.extracted, spec)
        return unit, np.broadcast_to(get(self.volts, self.amps), len(self.x))


def _source(circuit, ref, kinds, what):
    comp = circuit.components.get(ref)
    if comp is None or comp.kind not in kinds:
        have = [c.ref for c in circuit.components.values() if c.kind in kinds]
        raise ValueError(f"{what}: source must be one of {', '.join(have) or '(no suitable source in the circuit)'}")
    return comp


def run(circuit: CircuitGraph, analysis: dict | None = None, base_dir=".") -> Capture:
    """Run one analysis. File parameters of the circuit must be absolute or relative to `base_dir`."""
    circuit = circuit.for_simulation()
    circuit.base_dir = base_dir
    a = normalize(circuit, analysis)
    kind = a["type"]
    if kind == "live":
        live = LiveRun(circuit, base_dir, a["max_step_s"])
        try:
            live.step(a["duration_s"])
            x, volts, amps, ext = live.joined()
            return Capture(a, circuit, x, volts, amps, ext, "ngspice, continuous live run", live.digital(),
                           sorted(live.messages))
        finally:
            live.close()
    if kind == "tran":
        runner = capture_runner(circuit)
        kwargs = {"duration_s": a["duration_s"], "max_step_s": a["max_step_s"]}
        if isinstance(runner, TransientRunner):
            kwargs["uic"] = a["uic"]
        elif type(runner).__name__ == "LiveCaptureRunner":
            kwargs["base_dir"] = base_dir
        result = runner.run(circuit, **kwargs)
        sim = result.simulation
        return Capture(a, circuit, np.asarray(sim.time_s), sim.node_voltages, sim.branch_currents, result.extracted,
                       result.backend)
    engine = best_engine()
    if engine is None:
        raise SimulationError("no ngspice engine found; `pyvsm --check-backends` shows what was searched")
    coordinator = SimulationCoordinator(engine)
    if kind == "op":
        result = coordinator.solve_dc(circuit)
        return Capture(a, circuit, np.zeros(1), {n: v[-1:] for n, v in result.node_voltages.items()},
                       {n: v[-1:] for n, v in result.branch_currents.items()}, coordinator.extracted, engine.name)
    if kind == "ac":
        source = a["source"]
        if source != "auto":
            _source(circuit, source, (K.V_SOURCE, K.SIGNAL_GEN, K.WAVE_SOURCE), "AC")
        elif not any(c.kind in (K.V_SOURCE, K.SIGNAL_GEN, K.WAVE_SOURCE) for c in circuit.components.values()):
            raise ValueError("AC needs a voltage source or signal generator")
        result, ext = coordinator.run_ac(circuit, "dec", a["points_per_decade"], a["f_start"], a["f_stop"], source)
        return Capture(a, circuit, np.asarray(result.freq_hz), result.node_complex, {}, ext, engine.name)
    comp = _source(circuit, a["source"], (K.V_SOURCE, K.I_SOURCE), "DC sweep")
    result, ext = coordinator.run_dc_sweep(circuit, element_name(comp.kind, comp.ref), a["start"], a["stop"], a["step"])
    return Capture(a, circuit, np.asarray(result.sweep_values), result.node_voltages, result.branch_currents, ext,
                   engine.name)


def check_compiles(circuit: CircuitGraph) -> str:
    """The SPICE deck of a circuit; controllers appear as comments, neither they nor Python parts are run."""
    circuit = without_scripts(circuit)
    stubs = {c.ref: [f"* {c.ref}: firmware controller, simulated outside of SPICE"]
             for c in circuit.components.values() if c.kind in MCU_KINDS}
    compiler = NetlistCompiler()
    return compiler.to_spice(circuit, compiler.extract(circuit), mcu_lines=stubs)


# ------------------------------------------------------------------ live runs
def plain(value):
    """A value of a device display as JSON data; long binary contents as length and hash."""
    if isinstance(value, (bytes, bytearray)):
        data = bytes(value)
        if len(data) > 64:
            return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()[:16]}
        return data.hex()
    if isinstance(value, (list, tuple)):
        if value and all(isinstance(v, (bytes, bytearray)) for v in value):     # rows of a text display
            return [bytes(v).decode("latin-1") for v in value]
        return [plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class LiveRun:
    """A paused live simulation in a process of its own that advances only when asked."""

    def __init__(self, circuit: CircuitGraph, base_dir=".", max_step: float | None = None, timeout: float = 600.0) -> None:
        reason = live_support(circuit)
        if reason:
            raise SimulationError(reason)
        self.timeout = timeout
        self.circuit = self._copy(circuit)
        self.time = 0.0
        self.steps = 0
        self.segments: list = []            # (time, node voltages, branch currents, connectivity, circuit)
        self.uart: dict[str, bytearray] = {}
        self.cores: dict = {}
        self.devices: dict = {}
        self.volts: dict = {}
        self.extracted = None
        self.halt = None
        self.messages: set[str] = set()
        self.rejected: list[str] = []
        self.client = LiveClient(circuit, base_dir, run=False, max_step=max_step)
        try:
            self._advance(0.0)
        except BaseException:
            self.client.close()
            raise

    @staticmethod
    def _copy(circuit):
        copy = CircuitGraph()
        copy.load_dict(circuit.to_dict())
        return copy

    def _frame(self, frame: dict) -> None:
        self.time, self.volts, self.extracted = frame["time"], frame["volts"], frame["extracted"]
        self.halt = frame["halt"] or self.halt
        self.cores, self.devices = frame["cores"], frame["devices"]
        if len(frame["t"]):
            self.segments.append((frame["t"], frame["v"], frame["i"], frame["extracted"], self.circuit))
            total = sum(len(s[0]) for s in self.segments)
            while total > MAX_LIVE_SAMPLES and len(self.segments) > 1:
                total -= len(self.segments.pop(0)[0])
        for ref, core in frame["cores"].items():
            self.uart.setdefault(ref, bytearray()).extend(core["uart"])
        for ref, data in frame["serial"].items():
            self.uart.setdefault(ref, bytearray()).extend(data)
        for unit in (frame["cores"], frame["devices"]):
            self.messages |= {f"{ref}: {text}" for ref, state in unit.items() for text in state["messages"]}

    def _advance(self, duration: float) -> None:
        self.client.step(duration)
        self.steps += 1
        end = time.monotonic() + self.timeout
        while time.monotonic() < end:
            done = False
            for message in self.client.poll(0.05):
                if message[0] == "error":
                    raise SimulationError(message[1])
                if message[0] in ("rejected", "notice"):
                    self.rejected.append(message[1])
                elif message[0] == "frame":
                    self._frame(message[1])
                    done = message[1]["steps"] >= self.steps
            if done:
                return
        raise SimulationError("the simulation process did not answer in time")

    def step(self, duration: float) -> None:
        """Simulate `duration` seconds more (or up to a breakpoint)."""
        if not (math.isfinite(duration) and 0 < duration <= 60):
            raise SimulationError("a step must be between 0 and 60 s")
        self.halt = None
        start = self.time
        pieces = max(1, math.ceil(duration / 0.05))
        for k in range(pieces):
            left = start + duration - self.time
            if self.halt or left <= 1e-12:
                break
            self._advance(left / (pieces - k))

    def update(self, circuit: CircuitGraph) -> str:
        """Take over an edited circuit. Returns why it was refused, or an empty string."""
        previous, self.circuit = self.circuit, self._copy(circuit)
        self.rejected = []
        self.client.update(circuit)
        self._advance(0.0)
        if self.rejected:
            self.circuit = previous
        return "; ".join(self.rejected)

    def send_uart(self, ref: str | None, data: bytes) -> str:
        self.rejected = []
        self.client.send_uart(ref, data)
        self._advance(0.0)
        return "; ".join(self.rejected)

    def joined(self, since: float = 0.0):
        """(time, node voltages, branch currents, connectivity) of the samples after the last change of the nets."""
        if not self.segments:
            raise SimulationError("the live run has no samples yet")
        last = self.segments[-1]
        same = [last]
        for segment in reversed(self.segments[:-1]):
            if segment[3].pin_to_node != last[3].pin_to_node or segment[1].keys() != last[1].keys():
                break
            same.insert(0, segment)
        t = np.concatenate([s[0] for s in same])
        first = int(np.searchsorted(t, since - 1e-12))
        data = [{n: np.concatenate([s[k][n] for s in same])[first:] for n in last[k]} for k in (1, 2)]
        return t[first:], data[0], data[1], last[3]

    def series(self, spec: str, since: float = 0.0) -> tuple[str, np.ndarray, np.ndarray]:
        """(unit, time, values) of one signal over the whole run, also across edits of the circuit."""
        times, values, unit, unknown = [], [], "V", None
        for t, volts, amps, ext, circuit in self.segments:
            if t[-1] < since:
                continue
            try:
                unit, get = signal(circuit, ext, spec)
                samples = np.broadcast_to(get(volts, amps), len(t))
            except ValueError as exc:               # a probe or part that was added or removed during the run
                unknown = exc
                continue
            keep = t >= since - 1e-12
            times.append(t[keep])
            values.append(samples[keep])
        if not times and unknown:
            raise unknown
        if not times:
            raise SimulationError(f"no samples of {spec} yet")
        return unit, np.concatenate(times), np.concatenate(values)

    def digital(self) -> dict:
        """UART text of controllers and terminals, what the peripheral parts show, and the registers."""
        return {"uart": {ref: bytes(data).decode("latin-1") for ref, data in self.uart.items() if data},
                "devices": {ref: {"status": state["status"], "display": plain(state["display"])}
                            for ref, state in self.devices.items()},
                "registers": {ref: plain(core["registers"]) for ref, core in self.cores.items()}}

    def close(self) -> None:
        self.client.close()


__all__ = ["Capture", "LiveRun", "check_compiles", "default_signals", "net_labels", "normalize", "plain", "run", "signal"]
