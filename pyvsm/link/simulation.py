"""A firmware in its circuit, advanced step by step: native CPU plus ngspice.

Inputs of the CPU are sampled at the beginning of a step, the circuit is solved for the same
interval afterwards. CPU and circuit therefore see each other with a delay of one step.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
import hashlib
import math
from pathlib import Path
from typing import Any

from ..engine import best_engine
from ..mcu.common import MCUError
from ..mcu.networks import extract_circuit, gpio_inputs, stamp_gpio
from ..model import MCU_KINDS, ComponentKind as K, chip_name, parse_spice_value
from ..tempdirs import TemporaryDirectory
from ..model.io import load_complete_circuit
from ..netlist import element_name
from .mapping import LineParser, apply_rules, format_command
from .profile import Profile, Signal, SignalError, _as_list, load_profile

DESCRIPTION_FORMAT = "board-link-description/1"
_ADC_CHANNELS = 6
_CACHED_SOLUTIONS = 256
_MAX_LINE = 4096


class _AvrAdapter:
    supply_pins = ("VCC", "GND")
    label = "libsimavr"

    def __init__(self, firmware, clock_hz, workdir, supply_v):
        from ..mcu.avr_session import AvrSession
        self.session = AvrSession(firmware, clock_hz, workdir, supply_v=supply_v)
        self.cycle_hz = clock_hz
        self._analog = None

    def advance(self, cycles, inputs):
        analog = {ch: inputs[f"PC{ch}"] for ch in range(_ADC_CHANNELS) if f"PC{ch}" in inputs}
        if analog != self._analog:                      # every request is a round trip to the bridge
            self.session.set_adc_voltages(analog)
            self._analog = analog
        return self.session.advance(cycles, inputs)

    def send_uart(self, data):
        # One request line holds 1000 bytes, the bridge buffers 1023.
        accepted = 0
        for start in range(0, len(data), 512):
            block = data[start:start + 512]
            count = self.session.send_uart(block)
            accepted += count
            if count < len(block):
                break
        return accepted

    def close(self):
        self.session.close()


class _PicAdapter:
    supply_pins = ("VDD", "VSS")
    label = "gpsim"

    def __init__(self, kind, firmware, clock_hz, workdir, supply_v):
        from ..mcu.pic18_session import Pic16F84Session, Pic18Session
        session = Pic16F84Session if kind == K.PIC16F84A else Pic18Session
        self.session = session(firmware, clock_hz, workdir, supply_v=supply_v)
        self.session.keep_log = False
        self.cycle_hz = clock_hz / 4

    def advance(self, cycles, inputs):
        from dataclasses import replace
        snapshot = self.session.advance(cycles, {"P" + key[1:]: volts for key, volts in inputs.items()})
        return replace(snapshot, pins={"R" + key[1:]: drive for key, drive in snapshot.pins.items()})

    def send_uart(self, data):
        raise SignalError("unsupported", "the UART of this controller is not simulated")

    def close(self):
        self.session.close()


# Parts whose state or waveform would start again with every step.
_UNSUPPORTED = {K.NE555, K.DCLOCK, K.CD4518, K.MCU_PLACEHOLDER}


class LinkSimulation:
    """Not thread safe; the server calls it from one thread."""

    def __init__(self, plant: str | Path, engine=None, firmware: str | Path | None = None,
                 step_s: float | None = None):
        self.plant = Path(plant).resolve()
        self.engine = engine or best_engine()
        if self.engine is None:
            raise MCUError("a real ngspice engine is required; `pyvsm --check-backends` shows what was found")
        self.circuit = load_complete_circuit(self.plant).for_simulation()
        mcus = [c for c in self.circuit.components.values() if c.kind in MCU_KINDS]
        if len(mcus) != 1:
            raise MCUError(f"the plant must contain exactly one microcontroller, found {len(mcus)}")
        self.comp = mcus[0]
        if self.comp.kind == K.PIC12F629:
            raise MCUError("PIC12F629 runs inside of a batch analysis of ngspice and cannot run continuously")
        if self.comp.kind == K.ATMEGA328P and chip_name(self.comp) != "ATmega328P":
            raise MCUError(f"{self.comp.ref}: a plant for hardware in the loop runs the ATmega328P, not the {chip_name(self.comp)}")
        if self.comp.kind in (K.PIC18F452, K.PIC16F84A) and chip_name(self.comp) != self.comp.kind.value:
            raise MCUError(f"{self.comp.ref}: a plant for hardware in the loop runs the {self.comp.kind.value}, "
                           f"not the {chip_name(self.comp)}")
        self._refuse_unsupported_parts()
        self.firmware = self._find_firmware(firmware)
        self.clock_hz = int(parse_spice_value(self.comp.params["clock_hz"]))
        self.profile: Profile = load_profile(self.plant, self.circuit, self.comp)
        self.step_s = step_s or self.profile.step_s
        self.compiler, self.ext = extract_circuit(self.circuit)
        self._reactive = [c for c in self.circuit.components.values() if c.kind in (K.CAPACITOR, K.INDUCTOR)]
        self._parameters = {ref: dict(c.params) for ref, c in self.circuit.components.items()}
        self._inputs = self.profile.inputs()
        self._outputs = self.profile.outputs()
        self._aux_outputs = self.profile.auxiliary_outputs()
        fields = {s.name: s.source["uart"] for s in self._outputs.values() if "uart" in s.source}
        lines = [s.name for s in self._outputs.values() if "uart_line" in s.source]
        self._parser = LineParser(self.profile.uart.get("line", {}), fields, lines)
        self._poll = self.profile.uart.get("poll", "").encode("ascii")
        self._poll_s = float(self.profile.uart.get("poll_s", 0))
        self._tmpdir = TemporaryDirectory(prefix="pyvsm_link_", ignore_cleanup_errors=True)
        self._cpu = None
        self._closed = False
        self._generation = 0
        try:
            self.reset()
        except BaseException:
            self.close()
            raise

    def _refuse_unsupported_parts(self):
        for comp in self.circuit.components.values():
            waveform = comp.kind == K.V_SOURCE and comp.params.get("waveform", "DC") != "DC"
            if comp.kind in _UNSUPPORTED or waveform:
                raise MCUError(f"{comp.ref} ({comp.kind.value}{' with a waveform' if waveform else ''}) cannot run "
                               "continuously: its state would start again with every step")

    def _find_firmware(self, override) -> Path:
        raw = str(override or self.comp.params.get("firmware", ""))
        if not raw:
            raise MCUError(f"{self.comp.ref}: the plant names no firmware file")
        path = Path(raw).expanduser()
        candidates = [path if path.is_absolute() else self.plant.parent / path]
        if not override:
            candidates.append(self.plant.parent / path.name)
        found = next((c.resolve() for c in candidates if c.is_file()), None)
        if found is None:
            raise MCUError(f"firmware file not found: {candidates[0]}")
        return found

    # ------------------------------------------------------------- lifecycle
    def reset(self) -> None:
        """Power cycle: controller, circuit, simulated time and all inputs start again."""
        if self._cpu is not None:
            self._cpu.close()
            self._cpu = None
        for ref, params in self._parameters.items():
            self.circuit.components[ref].params = dict(params)
        self._external: dict[str, float] = {}
        self._tx_text = ""
        self._rx = bytearray()
        self.uart_tx = bytearray()
        self.sim_time_s, self.cycles, self._last_poll = 0.0, 0, -math.inf
        self._solutions: OrderedDict[str, Any] = OrderedDict()
        self.duty: dict[str, float] = {}
        self.values = {name: s.initial for name, s in self._outputs.items() if s.type != "bytes"}
        self.auxiliary_values = {name: s.initial for name, s in self._aux_outputs.items() if s.type != "bytes"}
        self.input_values = {name: s.initial for name, s in self._inputs.items() if s.initial is not None}

        operating_point = self.engine.run_dc_op(self._deck({}))
        supply_pins = _AvrAdapter.supply_pins if self.comp.kind == K.ATMEGA328P else _PicAdapter.supply_pins
        vdd, vss = (operating_point.v(self._node(pin)) for pin in supply_pins)
        self.supply_v = vdd - vss
        if not math.isfinite(self.supply_v) or not 1.0 <= self.supply_v <= 5.5:
            raise MCUError(f"{self.comp.ref}: the supply must be within 1..5.5 V, measured {self.supply_v:g} V")
        # The circuit starts in its operating point with the controller in reset.
        self._state = {c.ref: self._reactive_state(c, operating_point) for c in self._reactive}
        self._electrical = operating_point
        for name, signal in self._inputs.items():
            if signal.initial is not None:
                for sink in signal.sinks:
                    if "pin" in sink or "param" in sink:
                        self._apply(signal, sink, signal.initial)

        self._generation += 1
        workdir = Path(self._tmpdir.name) / str(self._generation)
        if self.comp.kind == K.ATMEGA328P:
            self._cpu = _AvrAdapter(self.firmware, self.clock_hz, workdir, self.supply_v)
        else:
            self._cpu = _PicAdapter(self.comp.kind, self.firmware, self.clock_hz, workdir, self.supply_v)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            if self._cpu is not None:
                self._cpu.close()
            self._tmpdir.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @property
    def backend(self) -> str:
        return f"{self._cpu.label} + {self.engine.name}"

    def describe(self) -> dict[str, Any]:
        uart = {key: self.profile.uart[key] for key in ("baud", "poll", "poll_s", "line") if key in self.profile.uart}
        capabilities = list(self.profile.board.capabilities) + ["time", "control"]
        if self.profile.safe_values() or self.profile.watchdog_s is not None:
            capabilities.append("safe")
        if self.profile.auxiliary:
            capabilities.append("auxiliary")
        return {
            "format": DESCRIPTION_FORMAT,
            "title": self.profile.title or self.plant.stem,
            "board": self.profile.board.to_dict(self.supply_v, self.clock_hz),
            "plant": self.plant.name,
            "firmware": {"name": self.firmware.name, "sha256": hashlib.sha256(self.firmware.read_bytes()).hexdigest()},
            "execution": "firmware in the loop: real firmware, simulated controller and circuit, not real time",
            "backend": self.backend,
            "step_s": self.step_s,
            **({"watchdog_s": self.profile.watchdog_s} if self.profile.watchdog_s is not None else {}),
            "capabilities": capabilities,
            **({"uart": uart} if uart else {}),
            "signals": [s.to_dict() for s in self.profile.signals],
            **({"auxiliary": [s.to_dict() for s in self.profile.auxiliary]} if self.profile.auxiliary else {}),
        }

    # ---------------------------------------------------------------- inputs
    def check(self, values: dict[str, Any]) -> dict[str, Any]:
        """Validate all values first, so a request is applied completely or not at all."""
        checked = {}
        for name, value in values.items():
            signal = self._inputs.get(name)
            if signal is None:
                if name in self._outputs:
                    raise SignalError("read_only", f"{name} is an output of the board", name)
                raise SignalError("unknown_signal", f"there is no input {name!r}", name)
            checked[name] = signal.convert(value)
        return checked

    def write(self, checked: dict[str, Any]) -> None:
        """Apply values returned by `check`, in the order of the profile."""
        self.input_values.update(checked)
        for name, signal in self._inputs.items():
            if name in checked:
                for sink in signal.sinks:
                    self._apply(signal, sink, checked[name])

    def _apply(self, signal: Signal, sink: dict[str, Any], value: Any) -> None:
        if "map" in sink:
            key = {True: "true", False: "false"}.get(value, value) if isinstance(value, bool) else value
            for item in _as_list(sink["map"].get(str(key), [])):
                self._apply(signal, item, value)
        elif "pin" in sink:
            level = sink.get("value", value)
            if "bit" in sink:
                level = bool(int(value) >> sink["bit"] & 1)
            if isinstance(level, bool) or "value" in sink:
                level = self.supply_v if level else 0.0
            self._external[self.profile.board.pin(sink["pin"]).mcu] = float(level)
        elif "param" in sink:
            ref, _, parameter = sink["param"].partition(".")
            self.circuit.components[ref].params[parameter] = value if isinstance(value, bool) else (
                float(value) if parameter == "alpha" else f"{float(value):.9g}")
        elif "uart_bytes" in sink:
            self._rx.extend(base64.b64decode(value))
        elif "uart" in sink:
            if "mask" in sink:
                value = int(value) & sink["mask"]
            self._rx.extend(format_command(sink["uart"], value, self.input_values,
                                           sink.get("scale", 1.0)).encode("ascii"))

    def queue_uart(self, data: bytes) -> None:
        self._rx.extend(data)

    # ------------------------------------------------------------------ step
    def step(self, dt_s: float | None = None) -> None:
        """Advance controller and circuit by one interval."""
        dt = self.step_s if dt_s is None else float(dt_s)
        if self._closed:
            raise MCUError("the simulation is closed")
        if self._poll and self.sim_time_s - self._last_poll >= self._poll_s - 1e-9:
            self._last_poll = self.sim_time_s
            self._rx.extend(self._poll)
        if self._rx:
            del self._rx[:self._cpu.send_uart(bytes(self._rx))]
        if self.profile.min_cycles:
            cycles = max(self.profile.min_cycles, min(2_000_000, round(dt * self._cpu.cycle_hz)))
        else:
            # Absolute targets, so the rounding of single steps does not add up.
            cycles = max(1, round((self.sim_time_s + dt) * self._cpu.cycle_hz) - self.cycles)
        snapshot = self._advance_cpu(cycles)
        self.cycles = snapshot.cycles
        self.duty = {pin: snapshot.high.get(pin, float(drive.level or 0)) for pin, drive in snapshot.pins.items()
                     if drive.level is not None}
        self._receive(snapshot.uart_tx)
        self._solve(snapshot.pins, dt)
        self.sim_time_s += dt
        self._refresh_values()

    def _advance_cpu(self, cycles: int):
        inputs = gpio_inputs(self.comp, self.ext, self._electrical)
        inputs.update(self._external)
        return self._cpu.advance(cycles, inputs)

    def _receive(self, data: bytes) -> None:
        if not data:
            return
        self.uart_tx.extend(data)
        if not (self._parser.fields or self._parser.line_signals):
            return
        self._tx_text += data.decode("ascii", errors="replace")
        *lines, self._tx_text = self._tx_text.split("\n")
        self._tx_text = self._tx_text[-_MAX_LINE:]
        for line in lines:
            parsed = self._parser.parse(line)
            if parsed is not None:
                self.values.update(parsed)

    def _node(self, pin: str) -> str:
        return self.ext.pin_to_node[f"{self.comp.ref}.{pin}"]

    def _deck(self, drives, state=None) -> str:
        # min_cycles marks the profiles of the old server, whose circuit saw the level at the end of a step.
        average = None if self.profile.min_cycles else getattr(self, "duty", {})
        lines = stamp_gpio(self.comp, self.ext, drives, average)
        for pin, volts in self._external.items():
            node = self._node(pin)
            if node != "0":
                lines.append(f"Vhil_{pin} {node} 0 DC {volts:.4f}")
        return self.compiler.to_spice(self.circuit, self.ext, initial_conditions=state,
                                      mcu_lines={self.comp.ref: lines})

    def _solve(self, drives, dt: float) -> None:
        if self._reactive:
            deck = self._deck(drives, self._state)
            self._electrical = self.engine.run_transient(deck, dt / 10.0, dt, uic=True)
            self._state = {c.ref: self._reactive_state(c, self._electrical) for c in self._reactive}
            return
        # Without capacitors and inductors the solution depends on the deck alone.
        deck = self._deck(drives)
        solution = self._solutions.pop(deck, None) or self.engine.run_dc_op(deck)
        self._solutions[deck] = solution
        if len(self._solutions) > _CACHED_SOLUTIONS:
            self._solutions.popitem(last=False)
        self._electrical = solution

    def _reactive_state(self, comp, result) -> float:
        if comp.kind == K.CAPACITOR:
            return result.v(self.ext.pin_to_node[f"{comp.ref}.A"]) - result.v(self.ext.pin_to_node[f"{comp.ref}.B"])
        return result.i(element_name(comp.kind, comp.ref))

    def pin_voltage(self, pin: str) -> float:
        node = self._node(self.profile.board.pin(pin).mcu)
        return 0.0 if node == "0" else round(float(self._electrical.v(node)), 4)

    def _refresh_values(self) -> None:
        self._refresh_target(self._outputs, self.values)
        if self._aux_outputs:
            self._refresh_target(self._aux_outputs, self.auxiliary_values)

    def _refresh_target(self, signals: dict[str, Signal], target: dict[str, Any]) -> None:
        rules = []
        for name, signal in signals.items():
            source = signal.source
            if "pin" in source:
                volts = self.pin_voltage(source["pin"])
                target[name] = volts >= self.supply_v / 2 if signal.type == "bool" else (
                    int(volts >= self.supply_v / 2) if signal.type == "int" else volts)
            elif "pwm" in source:
                target[name] = round(self.duty.get(self.profile.board.pin(source["pwm"]).mcu, 0.0), 4)
            elif "probe" in source:
                target[name] = self._probe(source["probe"])
            elif "rules" in source:
                rules.append((name, source["rules"]))
        for name, items in rules:
            target[name] = apply_rules(items, self.values)

    def _probe(self, label: str) -> float:
        probe = next(p for p in self.circuit.probes.values() if p.label == label)
        volts = self._electrical.v(self.ext.point_to_node[probe.grid_pos])
        if probe.reference is not None:
            volts -= self._electrical.v(self.ext.point_to_node[probe.reference])
        return round(float(volts), 4)
