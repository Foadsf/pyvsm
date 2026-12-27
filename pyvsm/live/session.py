"""One uninterrupted ngspice transient that can be edited while it runs.

libngspice stops at a time breakpoint, element values are changed with `alter`, and `resume`
continues the same analysis. All internal state (charges, digital nodes, oscillators, phase of
every source) therefore survives, unlike in a chain of short analyses.

An edit that only changes values is applied in place. An edit of the topology starts a new
analysis from the present node voltages; controllers keep running through it.
"""

from __future__ import annotations

from collections import deque
import ctypes
import math
from pathlib import Path
import re
import sys
import time

import numpy as np

from ..engine.base import SimulationError, normalize_vector
from ..engine.ngspice_lib import _LOCK, LibNgspiceEngine
from ..model import CircuitGraph, ComponentKind as K, parse_spice_value
from ..netlist import NetlistCompiler
from .cores import CORES, LiveCore, PinState, make_core

# Stored doubles after which the analysis restarts from its own state, to bound the memory (32 MB).
# Logic parts would lose their state, so their one analysis gets more (320 MB).
MAX_DOUBLES = 4_000_000
HARD_MAX_DOUBLES = 40_000_000
STATEFUL = {K.CD4518, K.DFF, K.SN7448}
_ERRORS = ("timestep too small", "fatal error", "error on line", "singular matrix", "no such vector", "aborted",
           "unknown subckt", "can't find model", "unable to find definition")


class LiveError(SimulationError):
    """The continuous simulation could not start or go on."""


def live_support(circuit: CircuitGraph) -> str:
    """Why a circuit cannot run live, or an empty string."""
    for comp in circuit.components.values():
        if comp.kind == K.PIC12F629:
            return f"{comp.ref}: the PIC12F629 backend works in batch captures only"
    return ""


def _source_periods(circuit: CircuitGraph):
    """Shortest time scale of every waveform source; bounds the internal time step."""
    value = parse_spice_value
    for c in circuit.components.values():
        p = c.params
        if c.kind in (K.V_SOURCE, K.I_SOURCE):
            if p["waveform"] == "SIN" and value(p["amplitude"]):
                yield 1 / value(p["frequency"])
            elif p["waveform"] == "PULSE":
                yield value(p["period"])
        elif c.kind == K.SIGNAL_GEN:
            yield 1 / value(p["frequency"])
        elif c.kind in (K.DCLOCK, K.PATTERN_GEN):
            yield 2 / value(p["frequency"])


def _free_memory() -> int:
    """Free physical memory in bytes. ngspice cannot go on after asking for more than that."""
    try:
        if sys.platform == "win32":
            status = (ctypes.c_ulonglong * 8)()
            ctypes.cast(status, ctypes.POINTER(ctypes.c_ulong))[0] = 64
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            return status[2]
        with open("/proc/meminfo", encoding="ascii") as info:
            return next(int(line.split()[1]) * 1024 for line in info if line.startswith("MemAvailable"))
    except (OSError, StopIteration, ValueError):
        return 2 << 30


def _top_level(lines: list[str], letter: str) -> list[str]:
    """Two-terminal elements of one type outside of subcircuit definitions."""
    out, depth = [], 0
    for line in lines:
        word = line.split()[0].lower() if line.strip() else ""
        depth += (word == ".subckt") - (word == ".ends")
        if not depth and line[:1].upper() == letter and len(line.split()) == 4:
            out.append(line)
    return out


_WAVEFORM = re.compile(r"\b(SIN|PULSE|SFFM|PWL)\s*\((.*?)\)", re.I)
_DELAY_INDEX = {"SIN": 3, "PULSE": 2, "SFFM": 5}


def _shift_waveform(line: str, origin: float) -> str:
    """ngspice counts waveform time from the start of an analysis; keep the phase in a later one."""
    match = _WAVEFORM.search(line) if line[:1] in "VvIi" else None
    if not match or not origin:
        return line
    shape = match[1].upper()
    if shape == "PWL":
        return f"{line} td={-origin:.12g}"
    values = match[2].split()
    values[_DELAY_INDEX[shape]] = f"{parse_spice_value(values[_DELAY_INDEX[shape]]) - origin:.12g}"
    return f"{line[:match.start(2)]}{' '.join(values)}{line[match.end(2):]}"


_Synchronise = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_double, ctypes.POINTER(ctypes.c_double), ctypes.c_double,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
_TIME_EPS = 1e-11       # two moments that are the same
_EDGE = 1e-8            # an edge is recorded as two samples this far apart


class LiveSession:
    """Not thread safe, and one per process: libngspice is a singleton."""

    # Whether `stop when time ge T` lands on T. Recent ngspice places a breakpoint of its own there; version 42
    # (Ubuntu 24.04) stops at the first step after T instead.
    _exact_stop: bool | None = None
    _synchronise = None                         # the callback; ngspice keeps only its address
    _current: "LiveSession | None" = None       # who receives it

    def __init__(self, circuit: CircuitGraph, base_dir: str | Path = ".", engine: LibNgspiceEngine | None = None,
                 coupling_s: float | None = None, max_step: float | None = None, only_connected: bool = False) -> None:
        """With `only_connected`, controller pins without a wire, a probe or another part are not solved.

        That makes a part with many pins faster. `voltages` still reports their level, `samples` does not.
        """
        reason = live_support(circuit)
        if reason:
            raise LiveError(reason)
        self.engine = engine or LibNgspiceEngine()
        if not self.engine.is_available():
            raise LiveError("the live simulation needs the ngspice shared library; `pyvsm --check-backends` shows what was found")
        self._lib = self.engine._ensure_loaded()
        self._lib.ngSpice_SetBkpt.argtypes, self._lib.ngSpice_SetBkpt.restype = [ctypes.c_double], ctypes.c_bool
        self.base_dir = Path(base_dir)
        self.compiler = NetlistCompiler(live=True)
        self.circuit = circuit
        self.cores: dict[str, LiveCore] = {}
        self.time = 0.0
        self.rebuilds = 0
        self.log: list[str] = []
        self._coupling, self._step_limit = coupling_s, max_step or math.inf
        self._volts: dict[str, float] = {}
        self._currents: dict[str, float] = {}
        self._pin_states: dict[str, dict[str, PinState]] = {}
        self._running = False
        self._stuck_at = -1.0
        self.failed = False                     # the analysis is lost, not only an edit
        self._pending: list = []
        # Pin changes that ngspice applies on its way: (time, ref, {pin: state}).
        self._edges: deque[tuple[float, str, dict[str, PinState]]] = deque()
        self._settle = math.inf                 # end of the short step that shows an edge
        self._jump = False                      # the next step may go to the next edge at once
        self._long_steps = True
        self._until = 0.0
        self._edge_error = ""
        self.only_connected = only_connected
        self._hidden: dict[str, set[str]] = {}  # the pins left out for only_connected
        self._probe_stop()
        try:
            self._make_cores()
            self._start({})
        except Exception:
            self.close()
            raise

    # ----------------------------------------------------------------- build
    def _make_cores(self) -> None:
        wanted = {c.ref: c for c in self.circuit.components.values() if c.kind in CORES}
        for ref in list(self.cores):
            old = self.cores[ref].comp
            if ref not in wanted or (old.kind, old.params) != (wanted[ref].kind, wanted[ref].params):
                self.cores.pop(ref).close()
                self._pin_states.pop(ref, None)
        for ref, comp in wanted.items():
            if ref not in self.cores:
                self.cores[ref] = make_core(comp, self.base_dir)
                self._pin_states[ref] = self.cores[ref].pins()
            else:
                self.cores[ref].comp = comp

    def _core_lines(self, ext) -> dict[str, list[str]]:
        """Every pin is a pair of resistances to the supply rails, so its current comes from the supply."""
        out = {}
        hidden = self._find_hidden(ext)
        for ref, core in self.cores.items():
            vdd, vss = (ext.pin_to_node[f"{ref}.{name}"] for name in core.supply)
            lines = [f"R{ref}_supply {vdd} {vss} 1k"]
            for pin, state in self._pin_states[ref].items():
                if pin in hidden[ref]:
                    continue
                node = ext.pin_to_node[f"{ref}.{pin}"]
                lines += [f"R{ref}_{pin}_hi {vdd} {node} {state.high:.9g}", f"R{ref}_{pin}_lo {node} {vss} {state.low:.9g}",
                          f"R{ref}_{pin}_in {node} {vss} 10Meg"]
            out[ref] = lines
        return out

    def _find_hidden(self, ext) -> dict[str, set[str]]:
        """Pins of controllers without a wire, a probe or another part. Solving them would cost time for nothing."""
        # A probe on such a pin starts a new analysis, which logic parts would not survive.
        if not self.only_connected or any(c.kind in STATEFUL for c in self.circuit.components.values()):
            return {ref: set() for ref in self.cores}
        used = [*ext.pin_to_node.values(), *ext.wire_to_node.values()]
        for probe in self.circuit.probes.values():
            used += [ext.point_to_node.get(p) for p in (probe.grid_pos, probe.reference) if p is not None]
        single = {node for node in used if node and used.count(node) == 1}
        return {ref: {pin for pin in core.io_pins if ext.pin_to_node[f"{ref}.{pin}"] in single} for ref, core in self.cores.items()}

    def _hidden_volts(self) -> dict[str, float]:
        """Levels of the pins that are not solved: nothing loads them."""
        out, nodes = {}, self.ext.pin_to_node
        for ref, pins in self._hidden.items():
            if ref not in self.cores:
                continue
            vdd, vss = (self._volts.get(nodes[f"{ref}.{name}"], 0.0) for name in self.cores[ref].supply)
            states = self._pin_states[ref]
            for pin in pins:
                up, down = 1 / states[pin].high, 1 / states[pin].low + 1e-7         # with the 10 Mohm of an input
                out[nodes[f"{ref}.{pin}"]] = vss + up / (up + down) * (vdd - vss)
        return out

    def _compile(self, circuit: CircuitGraph):
        if not circuit.components:
            raise LiveError("no components to simulate")
        ext = self.compiler.extract(circuit)
        if ext.has_errors:
            raise LiveError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
        return ext, self.compiler.to_spice(circuit, ext, mcu_lines=self._core_lines(ext))

    def _command(self, text: str, runs: bool = False) -> str:
        log = LibNgspiceEngine._log
        log.clear()
        code = self._lib.ngSpice_Command(text.encode())
        output = "\n".join(line.removeprefix("stderr ").removeprefix("stdout ") for line in log)
        # An analysis may warn on its way (a floating part makes the matrix singular until ngspice adds a
        # leakage); it is good when it reached the time it was asked for.
        bad = "condition met" not in output if runs else code or any(word in output.lower() for word in _ERRORS)
        if bad:
            self._running = False
            self.failed = True
            self.log.append(output)
            raise LiveError(f"ngspice stopped at t = {self.time:.6g} s: " + (output.strip()[-600:] or text))
        return output

    def _start(self, initial: dict[str, float]) -> None:
        self.ext, deck = self._compile(self.circuit)
        self._deck_lines = deck.splitlines()
        self._hidden = self._find_hidden(self.ext)
        periods = list(_source_periods(self.circuit))
        reactive = any(c.kind in (K.CAPACITOR, K.INDUCTOR, K.TRANSFORMER, K.DC_MOTOR, K.STEPPER_MOTOR, K.NE555, K.LM741)
                       for c in self.circuit.components.values())
        self.max_step = max(1e-9, min([self._step_limit, 1e-3 if reactive or self.cores else 5e-3, *(p / 40 for p in periods)]))
        self.interval = self._coupling or (20e-6 if len(self.cores) > 1
                                           else min((core.interval for core in self.cores.values()), default=1e-3))
        hidden = {self.ext.pin_to_node[f"{ref}.{pin}"] for ref, pins in self._hidden.items() for pin in pins}
        nodes = sorted(set(self.ext.pin_to_node.values()) - {"0"} - hidden)
        if not nodes:
            raise LiveError("circuit has no non-ground nodes to solve")
        extra = self.compiler.live_nodes(self.circuit)
        # Inductors carry state too, also those inside motors, relays and transformers.
        coils = [ln.split()[0].lower() for ln in _top_level(self._deck_lines, "L")]
        currents = list(dict.fromkeys(self.compiler.live_currents(self.circuit) + coils))
        cards = [f".ic v({n})={initial[n]:.9g}" for n in nodes + extra if n in initial]
        self._digital = any(c.kind in STATEFUL for c in self.circuit.components.values())
        # Between two pin changes the integrator may try the whole distance in one step, unless something
        # else (a waveform, an event-driven model) has moments of its own. Its error control stays in charge.
        self._may_jump = not periods and not any(ln[:1] in "aA" for ln in self._deck_lines)
        self._settle, self._jump = math.inf, False
        # ngspice reserves the memory for the whole analysis at its start, so the stop time follows from the
        # budget. No step is longer than max_step: the budget is always spent before the stop time.
        vectors = 1 + len(nodes) + len(extra) + len(currents)
        budget = min(HARD_MAX_DOUBLES if self._digital else MAX_DOUBLES, _free_memory() // 32)
        self._max_points = max(1000, budget // vectors)
        stop = 1.05 * self._max_points * self.max_step
        body = [_shift_waveform(ln, self.time) for ln in self._deck_lines if ln.strip().lower() != ".end"]
        body, self._release = self._hold_state(body, initial)
        # Gear integration damps the ringing that the trapezoidal rule shows after switching. The leakage keeps
        # a part that is not connected yet (an edit in progress) from making the equations unsolvable.
        body += [".options method=gear rshunt=1e12", *cards, f".tran {self.max_step:.6g} {stop:.9g} 0 {self.max_step:.6g}", ".end"]
        lines = [ln for ln in "\n".join(body).splitlines() if ln.strip()]
        with _LOCK:
            if self._running:
                self._command("delete all")
            self._lib.ngSpice_Command(b"destroy all")
            LibNgspiceEngine._log.clear()
            deck_array = (ctypes.c_char_p * (len(lines) + 1))(*[ln.encode() for ln in lines], None)
            code = self._lib.ngSpice_Circ(deck_array)
            output = "\n".join(LibNgspiceEngine._log)
            if code or any(word in output.lower() for word in _ERRORS):
                self.failed = True
                raise LiveError("ngspice rejected the circuit: " + output[-800:])
        # The library ignores .save cards. Without the command it stores every node inside the models too.
        self._save = "save " + " ".join([*nodes, *extra, *(f"{name}#branch" for name in currents)])
        self.log.append(output)
        self._origin = self.time
        self._first = True
        self._running = True
        self._vectors: dict[str, tuple[str, str]] = {}
        self._read_from, self._length = int(self._origin > 0), 0     # a restart repeats the last instant
        self._wanted = {*nodes, *extra}

    def _hold_state(self, body: list[str], initial: dict[str, float]) -> tuple[list[str], list[str]]:
        """Fix the charges and coil currents while ngspice solves the operating point.

        Run means power-on: capacitors are empty and coils carry no current. A restart continues from
        the last node voltages (.ic) and coil currents. Returns the deck and the commands that let go.
        The `uic` option would do this too, but it skips the operating point, and transistor models
        rarely converge from zero.
        """
        out, release = [], []
        coils, capacitors = _top_level(body, "L"), [] if initial else _top_level(body, "C")
        for line in body:
            if line in coils:
                name, a, b, value = line.split()
                current = self._currents.get(f"i({name.lower()})", 0.0)
                out += [f"{name} {name}_hold {b} {value}", f"R{name}_hold {a} {name}_hold 1G",
                        f"I{name}_hold {a} {name}_hold {current:.9g}"]
                release += [f"alter r{name}_hold = 1u".lower(), f"alter i{name}_hold = 0".lower()]
                continue
            out.append(line)
            if line in capacitors:
                name, a, b = line.split()[:3]
                out.append(f"R{name}_hold {a} {b} 1m")
                release.append(f"alter r{name}_hold = 1e12".lower())
        return out, release

    # ------------------------------------------------------------------- edits
    def update(self, circuit: CircuitGraph) -> bool:
        """Adopt an edited circuit. Returns True if the analysis had to restart."""
        reason = live_support(circuit)
        if reason:
            raise LiveError(reason)
        previous, self.circuit = self.circuit, circuit
        try:
            self._make_cores()
            ext, deck = self._compile(circuit)
        except Exception:                       # an unfinished edit: the previous circuit goes on
            self.circuit = previous
            self._make_cores()
            raise
        commands = self._alterations(deck.splitlines())
        if commands is not None and ext.pin_to_node == self.ext.pin_to_node:
            self.ext = ext
            self._deck_lines = deck.splitlines()
            self._hidden = self._find_hidden(ext)
            if commands and not self._first:
                for command in commands:
                    self._command(command)
                return False
            if not commands:
                return False
        # Carry the state over by pins: net names may have changed.
        initial = {}
        for pin, node in ext.pin_to_node.items():
            old = self.ext.pin_to_node.get(pin)
            if node != "0" and node not in initial and old in self._volts:
                initial[node] = self._volts[old]
        initial.update({n: self._volts[n] for n in self.compiler.live_nodes(circuit) if n in self._volts})
        self.rebuilds += 1
        self._pending = []
        self._start(initial)
        return True

    def _alterations(self, new: list[str]) -> list[str] | None:
        """`alter` commands that turn the running deck into `new`, or None if that is impossible."""
        old = self._deck_lines
        if len(old) != len(new):
            return None
        commands = []
        for a, b in zip(old, new):
            if a == b:
                continue
            x, y = a.split(), b.split()
            if not x or not y or x[0] != y[0] or x[1:3] != y[1:3]:
                return None
            name, kind = x[0].lower(), x[0][0].upper()
            if kind in "RCL" and len(x) == len(y) == 4:
                commands.append(f"alter {name} = {parse_spice_value(y[3]):.12g}")
            elif kind in "VI":
                wave_a, wave_b = _WAVEFORM.search(a), _WAVEFORM.search(b)
                if bool(wave_a) != bool(wave_b) or wave_a and wave_a[1].upper() != wave_b[1].upper():
                    return None
                if x[3:5] != y[3:5]:
                    if [t.upper() for t in (x[3], y[3])] != ["DC", "DC"]:
                        return None
                    commands.append(f"alter {name} dc = {parse_spice_value(y[4]):.12g}")
                if wave_a and wave_a[2] != wave_b[2]:
                    if wave_a[1].upper() == "PWL" or min(_source_periods(self.circuit), default=1) / 20 < self.max_step:
                        return None                         # needs new breakpoints or a finer time step
                    values = " ".join(f"{parse_spice_value(v):.12g}" for v in _WAVEFORM.search(_shift_waveform(b, self._origin))[2].split())
                    commands.append(f"alter @{name}[{wave_a[1].lower()}] = [ {values} ]")
            else:
                return None
        return commands

    def _apply_edge(self, ref: str, delta: dict[str, PinState]) -> None:
        for pin, state in delta.items():
            old = self._pin_states[ref][pin]
            self._pin_states[ref][pin] = state
            for side, before, after in (("hi", old.high, state.high), ("lo", old.low, state.low)):
                if before != after and self._lib.ngSpice_Command(f"alter r{ref}_{pin}_{side} = {after:.9g}".lower().encode()):
                    self._edge_error = f"ngspice could not change the pin {ref}.{pin}"

    def _connect(self) -> None:
        """Have ngspice ask before every time step. It calls from within `run`, in this thread."""
        if LiveSession._synchronise is None:
            def callback(time_s, step, _old, _redo, _ident, location, _user):
                session = LiveSession._current
                if location or session is None:         # 1, 2: a step was accepted or rejected
                    return 0
                try:
                    session._before_step(time_s, step)
                except Exception as exc:                # must not unwind through ngspice
                    session._edge_error = f"{type(exc).__name__}: {exc}"
                return 0

            LiveSession._synchronise = _Synchronise(callback)
            self._lib.ngSpice_Init_Sync.argtypes = [ctypes.c_void_p, ctypes.c_void_p, _Synchronise, ctypes.c_void_p, ctypes.c_void_p]
            self._lib.ngSpice_Init_Sync(None, None, LiveSession._synchronise, None, None)
            LibNgspiceEngine._has_step_callback = True

    def _before_step(self, local: float, step) -> None:
        """Apply the pin changes that are due and make the next step end at the next one.

        This is the state in which a stopped analysis would be, without the cost of stopping: a
        PWM of 8 kHz has 16 000 edges per second.
        """
        now = self._origin + local
        edges = self._edges
        while edges and edges[0][0] <= now + _TIME_EPS:
            _, ref, delta = edges.popleft()
            self._apply_edge(ref, delta)
            self._settle = now + _EDGE
        # A step that ends one rounding error before `_until` would miss the stop there.
        target = self._until + max(1e-13, 4 * math.ulp(self._until))
        if self._settle <= now + _TIME_EPS:
            self._settle, self._jump = math.inf, True
        if self._settle < target:
            target = self._settle
        if edges and edges[0][0] < target:
            target = edges[0][0]
        gap = target - now
        if gap <= 0:
            return
        if step[0] > gap or self._jump and self._may_jump and self._long_steps:
            step[0] = min(gap, self.max_step)
        self._jump = False

    # ----------------------------------------------------------------- advance
    def _run_analog(self, until: float) -> None:
        """Continue the transient to exactly `until`."""
        # An analysis of a long pause may take several budgets.
        if not self._first and self._length >= self._max_points:
            self._restart()
        if self._first:
            # A few short steps let go of the held state. Not shorter: ngspice begins with 1 % of this time,
            # and femtoseconds with microfarads leave no significant digits.
            self._resume(self.time + 0.01 * self.max_step)
        if until > self.time + 1e-12:
            try:
                self._resume(until)
            except LiveError:
                # The integrator got stuck. A new analysis from the last good state usually gets past it.
                if self._digital or self.time <= self._stuck_at + 10 * self.max_step:
                    raise
                self._stuck_at, self.failed, self._long_steps = self.time, False, False
                self._restart()
                self._resume(self.time + 0.01 * self.max_step)
                if until > self.time + 1e-12:
                    self._resume(until)

    def _resume(self, until: float) -> None:
        local = until - self._origin
        self._command("delete all")
        if self._first:
            self._command(self._save)
        if LiveSession._exact_stop:
            self._command(f"stop when time ge {local:.17g}")
        else:
            # The breakpoint makes the integrator land there. Rounding may leave it just short of `local`.
            if not self._first:
                self._lib.ngSpice_SetBkpt(local)
            self._command(f"stop when time > {local - 1e-12:.17g}")
        self._until, self._jump = until, not self._first
        # Only now: the callback stays installed for every later analysis in this process.
        LiveSession._current = self if self.cores else None
        try:
            self._command("run" if self._first else "resume", runs=True)
        finally:
            LiveSession._current = None
        if self._edge_error:
            self.failed = True
            raise LiveError(self._edge_error)
        if self._first:
            self._first = False
            self._map_vectors()
            for command in self._release:
                self._command(command)
        self._latch()

    def _probe_stop(self) -> None:
        """Find out once per process how this ngspice stops, see `_exact_stop`."""
        if LiveSession._exact_stop is not None:
            return
        deck = ["stop probe", "V1 1 0 1", "R1 1 0 1k", ".tran 1m 20m 0 1m", ".end"]
        array = (ctypes.c_char_p * (len(deck) + 1))(*[line.encode() for line in deck], None)
        with _LOCK:
            self._lib.ngSpice_Circ(array)
            for command in ("stop when time ge 1e-5", "run", "delete all", "stop when time ge 4.321e-3", "resume"):
                self._lib.ngSpice_Command(command.encode())
            info = self._info("time")
            LiveSession._exact_stop = abs(info.v_realdata[info.v_length - 1] - 4.321e-3) < 1e-12
            for command in (b"delete all", b"destroy all", b"remcirc"):
                self._lib.ngSpice_Command(command)

    def _info(self, name: str):
        pointer = self._lib.ngGet_Vec_Info(name.encode())
        if not pointer or not pointer.contents.v_realdata:
            raise LiveError(f"ngspice has no vector {name}")
        return pointer.contents

    def _map_vectors(self) -> None:
        plot = self._lib.ngSpice_CurPlot()
        names, k = self._lib.ngSpice_AllVecs(plot), 0
        self._vectors = {}
        while names and names[k]:
            raw = names[k].decode()
            k += 1
            norm = normalize_vector(raw, "time" if raw == "time" else "")
            if norm:
                self._vectors[norm[1]] = (f"{plot.decode()}.{raw}", norm[0])
        if "time" not in self._vectors:
            raise LiveError("ngspice produced no time vector")

    def _latch(self) -> None:
        """Keep the last sample of everything; the data itself stays in ngspice until `samples`."""
        for name, (raw, kind) in self._vectors.items():
            info = self._info(raw)
            value = info.v_realdata[info.v_length - 1]
            if not math.isfinite(value):
                raise LiveError(f"ngspice returned a non-finite value for {name}")
            if kind == "time":
                self.time, self._length = self._origin + value, info.v_length
            elif kind == "v":
                self._volts[name] = value
            else:
                self._currents[name] = value

    def voltages(self) -> dict[str, float]:
        return {**self._volts, **self._hidden_volts(), "0": 0.0}

    def currents(self) -> dict[str, float]:
        return dict(self._currents)

    def _restart(self) -> None:
        if self._digital:
            raise LiveError("the stored waveforms used up their memory. Logic parts cannot be restarted without losing "
                            "their state; press Stop and Run to go on from the beginning")
        self._pending.append(self._collect())
        self._start({n: v for n, v in self._volts.items() if n in self._wanted})

    def samples(self) -> tuple[np.ndarray, dict[str, np.ndarray], dict[str, np.ndarray]]:
        """Everything computed since the previous call: (time, node voltages, branch currents)."""
        parts = [part for part in (*self._pending, self._collect()) if len(part[0])]
        self._pending = []
        if not parts:
            return np.empty(0), {}, {}
        if len(parts) == 1:
            return parts[0]
        return (np.concatenate([p[0] for p in parts]),
                *({n: np.concatenate([p[k][n] for p in parts]) for n in parts[-1][k]} for k in (1, 2)))

    def _collect(self) -> tuple[np.ndarray, dict[str, np.ndarray], dict[str, np.ndarray]]:
        first, last = self._read_from, self._length
        if not self._vectors or last <= first:
            return np.empty(0), {}, {}

        def tail(raw: str) -> np.ndarray:
            data = self._info(raw).v_realdata
            address = ctypes.addressof(data.contents) + 8 * first
            return np.frombuffer((ctypes.c_double * (last - first)).from_address(address), dtype=float).copy()

        self._read_from = last
        by_kind = {kind: {n: tail(raw) for n, (raw, k) in self._vectors.items() if k == kind} for kind in "vi"}
        return self._origin + tail(self._vectors["time"][0]), by_kind["v"], by_kind["i"]

    def advance(self, duration: float) -> float:
        """Advance circuit and controllers by `duration`; returns the simulated time."""
        end = self.time + duration
        if not self.cores:
            self._run_analog(end)
            return self.time
        self._connect()
        if self._first:
            self._run_analog(self.time)
        while end - self.time > 1e-12:
            start = self.time
            horizon = min(end, start + self.interval)
            changes, reached = [], horizon
            volts = {**self._volts, **self._hidden_volts()}
            for ref, core in self.cores.items():
                vdd_node, vss_node = (self.ext.pin_to_node[f"{ref}.{n}"] for n in core.supply)
                vss = self._volts.get(vss_node, 0.0)
                vdd = self._volts.get(vdd_node, 0.0) - vss
                inputs = {pin: volts.get(self.ext.pin_to_node[f"{ref}.{pin}"], 0.0) - vss for pin in core.io_pins}
                stop, events = core.advance(start, reached, inputs, vdd)
                reached = min(reached, stop)
                changes += [(at, ref, delta) for at, delta in events]
            last = -math.inf
            for at, ref, delta in sorted(changes, key=lambda item: item[0]):
                hidden = self._hidden[ref]
                shown = {pin: state for pin, state in delta.items() if pin not in hidden}
                if len(shown) < len(delta):
                    self._pin_states[ref].update({pin: state for pin, state in delta.items() if pin in hidden})
                if shown:
                    self._edges.append((at, ref, shown))
                    last = at
            # The circuit gets a moment to settle before an input is read.
            self._run_analog(max(reached, self.time + 1e-9 if reached < horizon else 0.0, last + _EDGE + 1e-9))
        return self.time

    def advance_wall(self, duration: float, budget_s: float) -> float:
        """Advance up to `duration`, but return after about `budget_s` of computing."""
        end, started = self.time + duration, time.perf_counter()
        piece = getattr(self, "_piece", min(duration, 1e-3))
        external = [core for core in self.cores.values() if core.external]
        while end - self.time > 1e-12:
            t0 = time.perf_counter()
            if external:
                piece = max(piece, self.interval)
            left, begin = end - self.time, self.time
            self.advance(left if left < 1.5 * piece else piece)      # no tiny remainder
            now = time.perf_counter()
            if now - t0 < budget_s / 8:
                piece *= 1.6
            elif now - t0 > budget_s / 3:
                piece = max(piece / 2, 1e-7)
            self._piece = piece
            if external and not self._coupling and len(self.cores) == 1:
                # An exchange with another process costs the same however short it is. Exchange less
                # often when that keeps the pace of real time, up to 8 ms.
                behind = now - t0 > 0.9 * (self.time - begin)
                self.interval = min(8e-3, self.interval * 1.2) if behind else max(1e-3, self.interval / 1.05)
            if now - started > budget_s:
                break
        return self.time

    def close(self) -> None:
        for core in self.cores.values():
            core.close()
        self.cores.clear()
        if self._running:
            self._running = False
            self._lib.ngSpice_Command(b"delete all")
            self._lib.ngSpice_Command(b"destroy all")
            self._lib.ngSpice_Command(b"remcirc")

    def __enter__(self) -> "LiveSession":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()
