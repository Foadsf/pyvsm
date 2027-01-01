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

from ..debug import DwarfError
from ..debug.dwarf import DAMAGED
from ..engine.base import SimulationError, normalize_vector
from ..engine.ngspice_lib import _LOCK, LibNgspiceEngine
from ..model import DEVICE_KINDS, CircuitGraph, ComponentKind as K, parse_spice_value
from ..model.waves import interval as wave_interval
from ..netlist import NetlistCompiler
from .cores import CORES, LiveCore, PinState, alterations, make_core, unit_volts
from .debugger import CoreDebugger, DebugError, NetCondition
from .devices import Device, make_device
from .uart import SerialLine
from .wiring import Board

# Stored doubles after which the analysis restarts from its own state, to bound the memory (32 MB).
# Logic parts would lose their state, so their one analysis gets more (320 MB).
MAX_DOUBLES = 4_000_000
HARD_MAX_DOUBLES = 40_000_000
STATEFUL = {K.CD4518, K.DFF, K.SN7448, K.LOGIC_IC}
# Analog parts with a time behaviour of their own.
WITH_MEMORY = {K.TIMER555, K.RELAY, K.LAMP, K.FUSE, K.SCR, K.TRIAC, K.DIAC, K.SHUNT_REF, K.COMPARATOR, K.REGULATOR,
               K.INAMP, K.MULTIPLIER, K.CRYSTAL, K.TLINE, K.IGBT}
# How an analysis begins: length of its first part in units of the longest step, and abstol if not as set. ngspice begins with
# 1 % of the first part. That is so short that rounding in a large capacitor's charge gives more current than ngspice's
# tolerance of 1 pA: when hardly any current flows, as in a rectifier whose diodes all block, it finds no solution.
# Then the same moment is tried again with longer steps and, where the next event is too near for them, more tolerance.
STARTS = ((0.01, 0.0), (0.1, 0.0), (1.0, 1e-10), (1.0, 1e-8))
_ERRORS = ("timestep too small", "fatal error", "error on line", "singular matrix", "no such vector", "aborted",
           "unknown subckt", "can't find model", "unable to find definition")


class LiveError(SimulationError):
    """The continuous simulation could not start or go on."""


def live_support(circuit: CircuitGraph) -> str:
    """Why a circuit cannot run live, or an empty string."""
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
        elif c.kind == K.WAVE_SOURCE:
            yield 40 * wave_interval(p)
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


_WAVEFORM = re.compile(r"\b(SIN|PULSE|SFFM|PWL)\s*\((.*?)\)", re.I | re.S)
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
TURN = 2e-6             # controllers that share a bus with a target run in turns this long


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
        circuit = circuit.for_simulation()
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
        self.devices: dict[str, Device] = {}
        self.board = Board()                    # the digital nets between controllers and devices
        self.time = 0.0
        self.rebuilds = 0
        self._starts = 0                        # of the analysis: the vectors of ngspice begin anew
        self._serial: dict[tuple[str, str], SerialLine] = {}
        self._listened = 0, 0                   # start of the analysis and number of samples at the last look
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
        self._calm = -math.inf                  # local time before which `_before_step` has nothing to do
        self._long_steps = True
        self._until = 0.0
        self._edge_error = ""
        self.only_connected = only_connected
        self._hidden: dict[str, set[str]] = {}  # the pins left out for `only_connected`
        self._levels: tuple | None = None       # see `_hidden_volts`
        self._watched: set[str] = set()         # nets that had a breakpoint: their pins stay in the analysis
        self.halt: dict | None = None           # why the last `advance` ended early: a breakpoint or a step
        self._lines: list[tuple[str, str, int]] = []
        self._conditions: list[NetCondition] = []
        self._debuggers: dict[str, CoreDebugger | str] = {}     # or why there is none
        self._late: list = []                   # pin changes of controllers that ran past a halt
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
                self._debuggers.pop(ref, None)
                self._late = [item for item in self._late if item[1] != ref]
        for ref, comp in wanted.items():
            if ref not in self.cores:
                self.cores[ref] = make_core(comp, self.base_dir)
                self._pin_states[ref] = self.cores[ref].pins()
            else:
                self.cores[ref].comp = comp
        parts = {c.ref: c for c in self.circuit.components.values() if c.kind in DEVICE_KINDS}
        for ref in list(self.devices):
            if ref not in parts or self.devices[ref].comp.kind != parts[ref].kind:
                del self.devices[ref], self._pin_states[ref]
                self._late = [item for item in self._late if item[1] != ref]
        for ref, comp in parts.items():
            if ref not in self.devices:
                self.devices[ref] = make_device(comp, self.base_dir)
                self._pin_states[ref] = self.devices[ref].pins()
            elif self.devices[ref].params != comp.params:      # goes on with its contents
                self.devices[ref].set_params(comp)
            else:
                self.devices[ref].comp = comp

    @property
    def units(self) -> dict[str, LiveCore | Device]:
        return {**self.cores, **self.devices}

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
        for ref, device in self.devices.items():
            out[ref] = device.lines(lambda pin, ref=ref: ext.pin_to_node[f"{ref}.{pin}"], self._pin_states[ref], hidden[ref])
        return out

    def _find_hidden(self, ext) -> dict[str, set[str]]:
        """Pins that ngspice need not solve, which would cost time for nothing.

        These are pins without a wire, a probe or another part, and those on a net that joins only
        controllers, devices and pull-up resistors: its level is known without ngspice."""
        # A probe on such a pin starts a new analysis, which logic parts would not survive.
        units = self.units
        if not self.only_connected or any(c.kind in STATEFUL for c in self.circuit.components.values()):
            for net in self.board.nets:
                net.unseen = False
            return {ref: set() for ref in units}
        looked_at = [NetCondition.find(net, ext.pin_to_node) for net in self._watched]
        for probe in self.circuit.probes.values():
            looked_at += [ext.point_to_node.get(p) for p in (probe.grid_pos, probe.reference) if p is not None]
        used = [*ext.pin_to_node.values(), *ext.wire_to_node.values(), *looked_at]
        single = {node for node in used if node and used.count(node) == 1}
        single |= self.board.see(set(looked_at))
        return {ref: {pin for pin in (unit.digital_pins if unit.is_device else unit.io_pins) if ext.pin_to_node[f"{ref}.{pin}"] in single}
                for ref, unit in units.items()}

    def _hidden_volts(self) -> dict[str, float]:
        """Levels of the pins that are not solved: nothing loads them."""
        key = self._hidden, self.board.nets, self.ext
        if self._levels is None or any(a is not b for a, b in zip(self._levels[0], key)):
            self._levels = key, *self._find_levels()
        _, shared, alone = self._levels
        out = {node: net.volts for node, net in shared}
        for vdd_node, vss_node, states, pins in alone:
            vdd, vss = self._volts.get(vdd_node, 0.0), self._volts.get(vss_node, 0.0)
            for pin, node in pins:
                state = states[pin]
                up, down = 1 / state.high, 1 / state.low + 1e-7         # with the 10 Mohm of an input
                out[node] = vss + up / (up + down) * (vdd - vss)
        return out

    def _find_levels(self) -> tuple[list, list]:
        """Where `_hidden_volts` finds the levels: nets that know their own, and pins that are alone."""
        nodes, units = self.ext.pin_to_node, self.units
        shared, alone = {}, []
        for ref, pins in self._hidden.items():
            if ref not in units or not pins:
                continue
            single = []
            for pin in pins:
                net = self.board.net_of.get((ref, pin))
                if net is not None and (len(net.pins) > 1 or net.pulls):
                    shared.update(dict.fromkeys(net.nodes, net))
                else:
                    single.append((pin, nodes[f"{ref}.{pin}"]))
            alone.append((*(nodes[f"{ref}.{name}"] for name in units[ref].supply), self._pin_states[ref], single))
        return list(shared.items()), alone

    def _compile(self, circuit: CircuitGraph):
        if not circuit.components:
            raise LiveError("no components to simulate")
        circuit.base_dir = self.base_dir
        ext = self.compiler.extract(circuit)
        if ext.has_errors:
            raise LiveError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
        self.board.connect(circuit, ext.pin_to_node, self.units)
        return ext, self.compiler.to_spice(circuit, ext, mcu_lines=self._core_lines(ext))

    def _command(self, text: str, runs: bool = False) -> str:
        log = LibNgspiceEngine._log
        log.clear()
        code = self._lib.ngSpice_Command(text.encode())
        if not (log or code or runs):
            return ""
        output = "\n".join(line.removeprefix("stderr ").removeprefix("stdout ") for line in log)
        # An analysis may warn on its way (a floating part makes the matrix singular until ngspice adds a
        # leakage); it is good when it reached the time it was asked for.
        bad = "condition met" not in output if runs else code or any(word in output.lower() for word in _ERRORS)
        if bad:
            self._running = False
            self.failed = True
            self.log.append(output)
            if "is more than memory available" in output:
                raise LiveError("The computer has too little free memory for the simulation. Close other programs, then press Run again.")
            raise LiveError(f"ngspice stopped at t = {self.time:.6g} s: " + (output.strip()[-600:] or text))
        return output

    def _start(self, initial: dict[str, float], tolerance: float = 0.0) -> None:
        self._initial = initial
        self.ext, deck = self._compile(self.circuit)
        self._resolve_conditions()
        self._deck_lines = deck.splitlines()
        self._hidden = self._find_hidden(self.ext)
        periods = self._periods()
        reactive = any(c.kind in (K.CAPACITOR, K.INDUCTOR, K.TRANSFORMER, K.DC_MOTOR, K.STEPPER_MOTOR, K.NE555, K.LM741)
                       or c.kind in WITH_MEMORY for c in self.circuit.components.values())
        self.max_step = max(1e-9, min([self._step_limit, 1e-3 if reactive or self.cores or self.devices else 5e-3, *(p / 40 for p in periods)]))
        self.interval = self._coupling or (20e-6 if len(self.cores) > 1
                                           else min((core.interval for core in self.cores.values()), default=1e-3))
        if self.board.listening or self.board.driven_by_wave:
            # A device listens to parts that only ngspice knows: look at them often enough for their waveforms.
            self.interval = min(self.interval, max(20e-6, min(_source_periods(self.circuit), default=1.0) / 20))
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
        method = "" if "method" in self.circuit.simulation else "method=gear "
        # The project's own tolerance stays if it is the larger one.
        looser = f" abstol={tolerance:g}" if tolerance > float(self.circuit.simulation.get("abstol", 0)) else ""
        body += [f".options {method}rshunt=1e12{looser}", *cards, f".tran {self.max_step:.6g} {stop:.9g} 0 {self.max_step:.6g}", ".end"]
        lines = [ln for ln in "\n".join(body).splitlines() if ln.strip()]
        with _LOCK:
            if self._running:
                self._command("delete all")
            self._lib.ngSpice_Command(b"destroy all")
            if self._running:
                self._lib.ngSpice_Command(b"remcirc")       # the circuit before a change of the wiring
            LibNgspiceEngine._use_models(self._lib, "\n".join(lines))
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
        self._starts += 1
        self._read_from, self._length = int(self._origin > 0), 0     # a restart repeats the last instant
        self._wanted = {*nodes, *extra}

    def _periods(self) -> list[float]:
        return [*_source_periods(self.circuit), *(p for d in self.devices.values() if (p := getattr(d, "period", None)))]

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

    # -------------------------------------------------------------- breakpoints
    def set_breakpoints(self, lines: list[tuple[str, str, int]], conditions: list[tuple]) -> list[str]:
        """Replace all breakpoints: (controller, source file, line) and (net, kind, value, label).

        Returns what cannot be set. The rest works."""
        self._lines = list(lines)
        known = {condition.key: condition for condition in self._conditions}
        wanted = [NetCondition(*item) for item in conditions]
        self._conditions = [known.get(condition.key, condition) for condition in wanted]
        self._watched |= {condition.net for condition in self._conditions}
        problems = self._resolve_conditions()
        if self._find_hidden(self.ext) != self._hidden:
            self.update(self.circuit)                   # the pin joins the analysis
        for condition in self._conditions:
            if condition.node in self._volts and condition.is_high is None:
                condition.update(self._volts[condition.node])
        return problems + self._set_lines()

    def _set_lines(self) -> list[str]:
        problems = []
        for ref in self.cores:
            lines = [(file, line) for name, file, line in self._lines if name == ref]
            if lines or isinstance(self._debuggers.get(ref), CoreDebugger):
                try:
                    problems += [f"{ref}: {text}" for text in self.debugger(ref).set_breakpoints(lines)]
                except DAMAGED as exc:
                    problems.append(str(exc) or type(exc).__name__)
        return problems

    def _resolve_conditions(self) -> list[str]:
        return [text for condition in self._conditions if (text := condition.resolve(self.ext.pin_to_node))]

    def debugger(self, ref: str) -> CoreDebugger:
        """The debugger of a controller; its debug information is read at the first use."""
        if ref not in self._debuggers:
            core = self.cores.get(ref)
            if core is None or not core.source_level:
                self._debuggers[ref] = f"{ref}: source-level debugging works with the built-in Cortex-M, AVR, MSP430, MCS-51 and PIC cores"
            else:
                try:
                    path = core.firmware()
                    if path is None:
                        raise DwarfError("no firmware file is set")
                    self._debuggers[ref] = CoreDebugger(core.debugged(), core.load_program(path))
                except (DwarfError, OSError) as exc:
                    self._debuggers[ref] = f"{ref}: {exc}"
        found = self._debuggers[ref]
        if isinstance(found, str):
            raise DebugError(found)
        return found

    def attach_debugger(self, ref: str, debugger) -> None:
        """Let another debugger (a GDB client) stop this controller. It takes the place of the source debugger."""
        previous = self._debuggers.get(ref)
        if isinstance(previous, CoreDebugger):
            previous.cancel_step()
            previous.breakpoints = frozenset()
            previous._arm()
        self._debuggers[ref] = debugger

    def detach_debugger(self, ref: str, debugger) -> None:
        if self._debuggers.get(ref) is debugger:
            del self._debuggers[ref]
            self._set_lines()                       # the line breakpoints of the source debugger come back

    def sync_pins(self, ref: str, after_reset: bool = False) -> None:
        """Show the circuit what a debugger changed at the pins of a halted controller."""
        core = self.cores[ref]
        if after_reset:                             # edges planned ahead will not happen
            self._late = [item for item in self._late if item[1] != ref]
        state = core.pins()
        delta = {pin: s for pin, s in state.items() if self._pin_states[ref].get(pin) != s}
        if not delta:
            return
        core._last = dict(state)
        if getattr(core, "_origin", None) is not None:
            for pin in core.port.linked & delta.keys():
                core.port.drive(pin, delta[pin], core.cpu.cycles)
        self._set_pins(ref, delta)

    def start_source_step(self, ref: str, kind: str) -> None:
        try:
            self.debugger(ref).start_step(kind)
        except DAMAGED as exc:
            raise DebugError(str(exc) or type(exc).__name__) from exc

    def leave_breakpoints(self) -> None:
        """Before a run goes on from a pause: a breakpoint at the present instruction does not stop it again."""
        if self.time > 0:
            for debugger in self._debuggers.values():
                if isinstance(debugger, CoreDebugger):
                    debugger.leave()

    def cancel_steps(self) -> None:
        for debugger in self._debuggers.values():
            if isinstance(debugger, CoreDebugger):
                debugger.cancel_step()

    def source_state(self, ref: str) -> dict:
        """Source position, call stack and variables, or {"problem": text}."""
        try:
            return self.debugger(ref).state()
        except DAMAGED as exc:                      # DebugError is one of them
            return {"problem": str(exc) or type(exc).__name__}

    def _condition_met(self) -> bool:
        """Follow the conditions after ngspice stopped. True if one is met; sets `halt`."""
        met = False
        for condition in self._conditions:
            if condition.node not in self._volts:
                continue
            volts = self._volts[condition.node]
            changed, hit = condition.update(volts)
            if hit and not met and self.time >= condition.arm:
                met = True
                self.halt = {"reason": "net", "net": condition.net, "ref": "", "text": condition.text(volts)}
        return met

    # ------------------------------------------------------------------- edits
    def update(self, circuit: CircuitGraph) -> bool:
        """Adopt an edited circuit. Returns True if the analysis had to restart."""
        circuit = circuit.for_simulation()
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
            self.board.connect(previous, self.ext.pin_to_node, self.units)
            self._set_lines()
            raise
        self._set_lines()
        commands = self._alterations(deck.splitlines())
        if commands is not None and ext.pin_to_node == self.ext.pin_to_node:
            self.ext = ext
            self._resolve_conditions()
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
                    if wave_a[1].upper() == "PWL" or min(self._periods(), default=1) / 20 < self.max_step:
                        return None                         # needs new breakpoints or a finer time step
                    values = " ".join(f"{parse_spice_value(v):.12g}" for v in _WAVEFORM.search(_shift_waveform(b, self._origin))[2].split())
                    commands.append(f"alter @{name}[{wave_a[1].lower()}] = [ {values} ]")
            else:
                return None
        return commands

    def _show(self, ref: str, delta: dict[str, PinState]) -> dict[str, PinState]:
        """Note the changes of pins that are not solved; returns the others."""
        hidden = self._hidden[ref]
        self._pin_states[ref].update({pin: state for pin, state in delta.items() if pin in hidden})
        return {pin: state for pin, state in delta.items() if pin not in hidden}

    def _set_pins(self, ref: str, delta: dict[str, PinState]) -> None:
        """Change pins now, while ngspice stands still."""
        shown = self._show(ref, delta)
        if shown:
            self._apply_edge(ref, shown)
            self._settle = self.time + _EDGE

    def _apply_edge(self, ref: str, delta: dict[str, PinState]) -> None:
        for pin, state in delta.items():
            old = self._pin_states[ref][pin]
            self._pin_states[ref][pin] = state
            for command in alterations(ref, pin, old, state):
                if self._lib.ngSpice_Command(command.encode()):
                    self._edge_error = f"ngspice could not change the pin {ref}.{pin}"

    def _connect(self) -> None:
        """Have ngspice ask before every time step. It calls from within `run`, in this thread."""
        if LiveSession._synchronise is None:
            def callback(time_s, step, _old, _redo, _ident, location, _user):
                session = LiveSession._current
                # 1, 2: a step was accepted or rejected. A step that ends before anything is due stays as it is.
                if location or session is None or time_s + step[0] < session._calm:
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
            self._settle, self._jump = math.inf, not self._conditions      # a long step would find a crossing late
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
        self._calm = target - self._origin - 1e-12

    # ----------------------------------------------------------------- advance
    def _run_analog(self, until: float) -> bool:
        """Continue the transient to exactly `until`. False if a net condition was met before; `halt` tells which."""
        # An analysis of a long pause may take several budgets.
        if not self._first and self._length >= self._max_points:
            self._restart()
        if self._first and not self._begin(until):
            return False
        if until > self.time + 1e-12:
            try:
                return self._continue(until)
            except LiveError:
                # The integrator got stuck. A new analysis from the last good state usually gets past it.
                if self._digital or self.time <= self._stuck_at + 10 * self.max_step:
                    raise
                self._stuck_at, self.failed, self._long_steps = self.time, False, False
                self._restart()
                if not self._begin(until, STARTS[2:]):           # what got stuck once needs the tolerance
                    return False
                if until > self.time + 1e-12:
                    return self._continue(until)
        return True

    def _begin(self, until: float, starts=STARTS) -> bool:
        """A few short steps let go of the held state. Returns what `_continue` returns.

        They end half-way at the latest: ngspice 42 does not stop exactly in the first run, see `_exact_stop`."""
        begin, shortest = self.time, STARTS[0][0] * self.max_step
        for part, tolerance in starts:
            if (part, tolerance) != STARTS[0]:
                self.failed = False
                self._start(self._initial, tolerance)
            try:
                return self._continue(begin + max(shortest, min(part * self.max_step, (until - begin) / 2)))
            except LiveError as exc:
                if not self._first or "timestep too small" not in str(exc).lower():
                    raise
                error = exc
        raise error

    def _continue(self, until: float) -> bool:
        if self._first or not self._conditions:
            self._resume(until)
        elif self.time < self._settle < until:
            self._resume(self._settle)              # a pin has just changed: the slopes are different from here on
        else:
            self._resume(self._next_look(until))
        if not self._conditions:
            return True
        looks = 0
        while not self._condition_met():
            before = self.time
            if until <= before + 1e-12:
                return True
            # A net that rests at its limit is always about to cross it: do not go there in ever smaller steps.
            looks += 1
            target = self._next_look(until) if looks % 16 else min(until, before + 1e-3)
            self._resume(target)                    # a condition that has only ended is armed again
            if self.time <= before:
                return True
        return False

    def _next_look(self, until: float) -> float:
        """Where to stop next while net conditions are set.

        ngspice reports a crossing at the end of the time step that contains it, and a step can take 1 ms.
        Going to the crossing that the present slope predicts makes the last step a short one."""
        nearest = 2e-4 * self.max_step          # ngspice drops a breakpoint within 5e-5 of max_step from another
        target = min(until, self.time + 1e-3)
        if self._length < 2:
            return target
        t0, t1 = self._last_two("time")
        for condition in self._conditions:
            if condition.node in self._vectors and t1 > t0:
                v0, v1 = self._last_two(condition.node)
                slope = (v1 - v0) / (t1 - t0)
                left = (condition.low if condition.is_high else condition.high) - v1
                if slope * left > 0:
                    target = min(target, self.time + max(1.02 * left / slope, nearest))
        return target if until - target > nearest else until

    def _last_two(self, name: str) -> tuple[float, float]:
        info = self._info(self._vectors[name][0])
        return info.v_realdata[info.v_length - 2], info.v_realdata[info.v_length - 1]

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
        if not self._first:
            for condition in self._conditions:
                if condition.node and condition.is_high is not None:
                    self._command(condition.stop_command())
        self._until, self._jump = until, not self._first and not self._conditions
        self._calm = -math.inf
        # Only now: the callback stays installed for every later analysis in this process.
        LiveSession._current = self if self.cores or self.devices else None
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
        self._listen()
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
        """Advance circuit and controllers by `duration`, or to a breakpoint (`halt`); returns the simulated time."""
        end = self.time + duration
        self.halt = None
        if not self.cores and not self.devices:
            self._run_analog(end)
            return self.time
        self._connect()
        if self._first and not self._run_analog(self.time):
            return self.time
        while end - self.time > 1e-12 and not self.halt:
            start = self.time
            horizon = min(end, start + self.interval)
            changes, given = self._late, {}
            before = self._save_devices() if self._conditions else None
            self._late = []
            volts = self._start_volts = {**self._volts, **self._hidden_volts()}
            if self.board.nets:
                self.board.observe(volts, self._currents, start)
            for ref, core in self.cores.items():
                vdd_node, vss_node = (self.ext.pin_to_node[f"{ref}.{n}"] for n in core.supply)
                vss = self._volts.get(vss_node, 0.0)
                vdd = self._volts.get(vdd_node, 0.0) - vss
                inputs = {pin: volts.get(self.ext.pin_to_node[f"{ref}.{pin}"], 0.0) - vss for pin in core.io_pins}
                inputs.update({pin: unit_volts(core, pin) for pin in core.port.linked})
                given[ref] = core.snapshot() if self._conditions else None, inputs, vdd
            reached, stopped, made = self._run_cores(start, horizon, given)
            changes = changes + made + self._run_devices(reached)
            changes.sort(key=lambda item: item[0])
            # A controller may be ahead of the one that stopped, and the edges of a serial byte are planned ahead.
            self._late = [item for item in changes if item[0] > reached + 1e-10]
            changes = changes[:len(changes) - len(self._late)]
            if self._conditions:
                on_the_way = self._replay_watching(changes, start, reached, horizon, given, before)
            else:
                on_the_way = self._replay(changes, reached, horizon)
            if on_the_way and stopped:
                reason = self._debuggers[stopped].take_stop()
                self.halt = {"reason": reason, "ref": stopped, "net": "", "text": f"{stopped}: {reason}"}
            self._listen()
            if any(device.rewire for device in self.devices.values()):
                self._rewire()
        return self.time

    def _run_cores(self, start: float, end: float, given: dict, least: dict[str, float] | None = None) -> tuple[float, str, list]:
        """Run the controllers from `start` towards `end`: (time reached, the one at a breakpoint, pin changes).

        While one of them is a target, they take short turns, targets first: their program then is at least as far as
        the edges that they hear. The circuit is not solved between turns, so a program that reads an input after it
        has changed an output ends the run here as it does without turns. `least` repeats an earlier run, in which
        nobody stops before `end`, and each controller goes on up to its own time."""
        targets = self._targets() if len(self.cores) > 1 else []
        order, changes, stopped, until = [ref for ref in self.cores if ref in given], [], "", end

        def run(ref: str, begin: float, to: float, first: bool) -> float:
            nonlocal stopped, changes
            core, (_, inputs, vdd) = self.cores[ref], given[ref]
            if first:
                stop, events = core.advance(begin, to, inputs, vdd)
            else:
                stop, events = core.advance(begin, to, {**inputs, **{pin: unit_volts(core, pin) for pin in core.port.linked}}, vdd, False)
            if core.stopped:                            # earlier than the one before: controllers never pass `reached`
                if stopped or least is not None:
                    self._debuggers[ref if least is not None else stopped].postpone()
                stopped = ref
            changes += [(at, ref, delta) for at, delta in events]
            return min(to, stop) if least is None else to

        if targets:
            for ref in order:
                if not self.cores[ref].takes_turns:
                    until = run(ref, start, until, True)
            order = [ref for ref in (*targets, *(ref for ref in order if ref not in targets)) if ref in given and self.cores[ref].takes_turns]
        reached = until
        turns = max(1, math.ceil((reached - start) / TURN)) if targets else 1
        span = (reached - start) / turns
        for turn in range(turns):
            begin, goal = start + turn * span, reached if turn == turns - 1 else start + (turn + 1) * span
            until = goal
            for ref in order:
                until = run(ref, begin, until, not turn)
            if stopped and least is None or until < goal - 1e-12:
                break
            until = goal
        for ref, to in (least or {}).items():           # the circuit has pin changes of these up to a later time
            if to > until and ref in given:
                run(ref, until, to, False)
        for ref in targets:
            if ref in given:
                changes += [(at, ref, delta) for at, delta in self.cores[ref].drain()]
        return until, stopped, changes

    def _targets(self) -> list[str]:
        """Controllers that are an I2C or SPI target at present."""
        return [ref for ref, core in self.cores.items() if getattr(core, "targets", None) and core.targets()]

    def _listen(self) -> None:
        """Hardware receivers get the bytes that the waveform of their line carries: from another controller, through
        an optocoupler, a transceiver ... The bytes of a peripheral part arrive without this, see `Board.serial`."""
        for ref, core in self.cores.items():
            for pin in core.receivers:
                baud = core.receiver_baud(pin)
                node = self.ext.pin_to_node[f"{ref}.{pin}"]
                raw = self._vectors.get(node, ("", ""))[0]
                if not baud or not raw or self.board.fed(ref, pin) or pin in self._hidden.get(ref, ()):
                    self._serial.pop((ref, pin), None)
                    continue
                line = self._serial.get((ref, pin))
                if line is None or line.node != node:
                    line = self._serial[ref, pin] = SerialLine(node, *self._listened)     # switched on in this piece of time
                begin = line.read if line.start == self._starts else 0
                if self._length > begin:
                    t, v = (np.array(np.ctypeslib.as_array(self._info(name).v_realdata, (self._length,))[begin:])
                            for name in (self._vectors["time"][0], raw))
                    high, low = (self._volts.get(self.ext.pin_to_node[f"{ref}.{name}"], 0.0) for name in core.supply)
                    decoder = line.decoder
                    decoder.bit, decoder.bits, decoder.threshold = 1 / baud, core.receiver_bits(pin), (high + low) / 2
                    failed = decoder.framing_errors
                    frames = decoder.frames(self._origin + t, v)
                    for value in frames:
                        core.arrived(pin, value)
                    if decoder.framing_errors > max(failed, 2):     # one or two may come from switching on
                        core.baud_note = f"{pin}: {decoder.framing_errors} serial frames without a stop bit; compare baud rate and format of both ends"
                    elif frames:
                        core.baud_note = ""
                line.start, line.read = self._starts, self._length
        self._listened = self._starts, self._length

    def _run_devices(self, until: float) -> list:
        """Let the devices do what they planned up to `until`; returns all changes of their pins."""
        if not self.devices:
            return []
        self.board.run(until)
        return [(at, ref, delta) for ref, device in self.devices.items() for at, delta in device.take_changes()]

    def _rewire(self) -> None:
        """A device changed an element that cannot be altered on the way (the signal of a generator)."""
        for device in self.devices.values():
            device.rewire = False
        pending = [*self._pending, self._collect()]
        self.update(self.circuit)
        self._pending = pending

    def _save_devices(self):
        return self.board.snapshot(), {ref: device.snapshot() for ref, device in self.devices.items()}, list(self._late)

    def _replay(self, changes: list, reached: float, horizon: float) -> bool:
        """Solve up to `reached`; ngspice applies the pin changes on its way."""
        last = -math.inf
        for at, ref, delta in changes:
            shown = self._show(ref, delta)
            if shown:
                self._edges.append((at, ref, shown))
                last = at
        # The circuit gets a moment to settle before an input is read.
        return self._run_analog(max(reached, self.time + 1e-9 if reached < horizon else 0.0, last + _EDGE + 1e-9))

    def _replay_watching(self, changes: list, start: float, reached: float, horizon: float, given: dict, before: tuple) -> bool:
        """The same with net conditions, one pin change after the other. False if a condition was met."""
        met, done = False, {}
        while changes and not met:
            at, ref, delta = changes[0]
            met = at - self.time > 1e-10 and not self._run_analog(at)
            if not met:
                changes.pop(0)
                done[ref] = at
                self._set_pins(ref, delta)
        if met or not self._run_analog(max(reached, self.time + 1e-9) if reached < horizon else reached):
            self._go_back(start, given, changes, done, before)
            return False
        return True

    def _go_back(self, start: float, given: dict, changes: list, done: dict[str, float], before: tuple) -> None:
        """A net condition was met while the controllers were already ahead: repeat their run up to the present time.

        One that cannot go back stays ahead, and its remaining pin changes follow later."""
        self.cancel_steps()
        board, devices, planned = before
        kept = {id(item) for item in planned}               # planned in an earlier interval: nobody repeats these
        self._late = [item for item in (*changes, *self._late) if given.get(item[1], (None,))[0] is None and item[1] not in self.devices
                      or id(item) in kept]
        self.board.restore(board)
        for ref, state in devices.items():
            self.devices[ref].restore(state)
        if self.board.nets:
            self.board.observe({**self._start_volts}, self._currents, start)
        given = {ref: item for ref, item in given.items() if item[0] is not None}
        for ref, (state, _, _) in given.items():
            self.cores[ref].restore(state)
        # The circuit already has the pin changes up to `done`: the instruction that made the last one is over.
        least = {ref: done.get(ref, start) + 1 / self.cores[ref].cycle_hz for ref in given}
        again = self._run_cores(start, self.time, given, least)[2] + self._run_devices(self.time)
        for at, ref, delta in sorted(again, key=lambda item: item[0]):
            if at > self.time + 1e-10 and at > done.get(ref, start):
                self._late.append((at, ref, delta))
            elif at > done.get(ref, -math.inf):
                self._set_pins(ref, {pin: state for pin, state in delta.items() if state != self._pin_states[ref][pin]})
        self._late.sort(key=lambda item: item[0])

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
            if self.halt:
                break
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
