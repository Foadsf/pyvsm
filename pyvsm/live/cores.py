"""Microcontrollers of a live session behind one small interface.

A core runs ahead of the circuit by at most one coupling interval and returns its pin changes
with their exact times; the session replays them in the analog transient. Cores that support
lockstep stop earlier, namely before they read an input after changing an output.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
import tempfile

from ..model import ComponentKind as K, parse_spice_value
from ..mcu.common import Drive, MCUError

R_DRIVE, R_PULL, R_OFF = 100.0, 20e3, 1e9


@dataclass(frozen=True)
class PinState:
    """Conductances of a pin to its supply rails, as resistances."""
    high: float = R_OFF
    low: float = R_OFF


HIGH, LOW, FLOATING = PinState(high=R_DRIVE), PinState(low=R_DRIVE), PinState()
PULL_UP, PULL_DOWN = PinState(high=R_PULL), PinState(low=R_PULL)
# MCS-51 ports 1-3 pull up weakly and sink strongly.
QUASI_HIGH = PinState(high=R_PULL)


def drive_state(level: int | None, pull: int = 0) -> PinState:
    if level is not None:
        return HIGH if level else LOW
    return PULL_UP if pull > 0 else PULL_DOWN if pull < 0 else FLOATING


class LiveCore:
    supply = ("VCC", "GND")
    label = ""
    interval = 1e-3         # longest time between two looks at the input pins
    external = False        # runs in another process, so every exchange has a fixed cost
    source_level = False    # the CPU can stop at an address and show its registers and memory
    stopped = False         # the debugger ended the last `advance`

    def __init__(self, comp, base_dir: Path) -> None:
        self.comp = comp
        self.ref = comp.ref
        self.io_pins = [p.name for p in comp.pins if p.name not in self.supply]
        self.uart_out = bytearray()
        self.base_dir = base_dir

    def firmware(self) -> Path | None:
        raw = str(self.comp.params.get("firmware", "")).strip()
        if not raw:
            return None
        path = Path(raw).expanduser()
        for candidate in (path, self.base_dir / path):
            if candidate.is_file():
                return candidate.resolve()
        raise MCUError(f"{self.ref}: firmware file not found: {raw}")

    # Interface -----------------------------------------------------------------
    def advance(self, start: float, end: float, volts: dict[str, float], vdd: float):
        """Run from `start` towards `end`; returns (time reached, [(time, {pin: PinState})])."""
        raise NotImplementedError

    def pins(self) -> dict[str, PinState]:
        raise NotImplementedError

    def send_uart(self, data: bytes) -> None:
        raise MCUError(f"{self.ref}: this controller has no simulated UART input")

    def registers(self) -> dict[str, int]:
        return {}

    def memory(self) -> bytes:
        return b""

    def messages(self) -> list[str]:
        return []

    def snapshot(self):
        """State to go back to with `restore`, or None if this controller cannot go back."""
        return None

    def restore(self, state) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


def _put_back(current, saved):
    """Restore containers in place: decoded instructions hold references to them."""
    if type(current) is not type(saved) or not isinstance(current, (list, dict, set, bytearray)):
        return saved
    if isinstance(current, (list, bytearray)):
        current[:] = saved
    else:
        current.clear()
        current.update(saved)
    return current


class _Recorder(list):
    """Event list of a CPU that also records the pin states at the moment of each event."""

    def __init__(self, core: "_CycleCore") -> None:
        super().__init__()
        self.core = core

    def append(self, item) -> None:
        super().append(item)
        self.core.record(item[0])


class _CycleCore(LiveCore):
    """A built-in CPU with `cycles`, `run_until`, `lockstep` and an event list."""
    event_list = "pin_events"
    # Not part of a snapshot: constant, or a cache of constant contents. `advance` empties the event lists.
    constant = {"flash", "rom", "watch", "pin_events", "port_events", "_code", "_code_it", "_ops"}

    def __init__(self, comp, base_dir: Path, cpu, cycle_hz: float) -> None:
        super().__init__(comp, base_dir)
        self.cpu, self.cycle_hz = cpu, cycle_hz
        cpu.lockstep = True
        self._origin: float | None = None
        self._last: dict[str, PinState] = {}
        self._changes: list[tuple[int, dict[str, PinState]]] = []

    def attach(self) -> None:
        """Call once the firmware is loaded: from here on pin changes are recorded."""
        setattr(self.cpu, self.event_list, _Recorder(self))
        self._last = self.pins()

    def record(self, cycle: int) -> None:
        state = self.pins()
        delta = {pin: s for pin, s in state.items() if self._last.get(pin) != s}
        if delta:
            self._last = state
            self._changes.append((cycle, delta))

    def set_inputs(self, volts: dict[str, float], vdd: float) -> None:
        raise NotImplementedError

    def advance(self, start, end, volts, vdd):
        cpu = self.cpu
        if self._origin is None:
            self._origin = start - cpu.cycles / self.cycle_hz
        getattr(cpu, self.event_list).clear()           # the circuit has caught up
        self._changes.clear()
        self.set_inputs(volts, vdd)
        target = round((end - self._origin) * self.cycle_hz)
        cpu.run_until(target)
        self.stopped = getattr(cpu, "stopped", False)
        if cpu.uart_tx:
            self.uart_out += cpu.uart_tx
            cpu.uart_tx.clear()
        when = lambda cycle: max(start, min(end, self._origin + cycle / self.cycle_hz))
        reached = end if cpu.cycles >= target and not self.stopped else when(cpu.cycles)
        return reached, [(when(cycle), delta) for cycle, delta in self._changes]

    def send_uart(self, data):
        self.cpu.send_uart(data)

    def registers(self):
        return self.cpu.registers()

    def snapshot(self):
        cpu = {name: bytearray(value) if type(value) is bytearray else copy.deepcopy(value)
               for name, value in vars(self.cpu).items() if name not in self.constant}
        return cpu, len(self.uart_out), dict(self._last), self._origin

    def restore(self, state):
        cpu, sent, self._last, self._origin = state
        for name, value in cpu.items():
            setattr(self.cpu, name, _put_back(getattr(self.cpu, name), value))
        del self.uart_out[sent:]


class Mcs51Live(_CycleCore):
    label = "built-in MCS-51"
    event_list = "port_events"

    def __init__(self, comp, base_dir):
        from ..mcu.mcs51_core import MCS51Core
        clock = parse_spice_value(comp.params["clock_hz"])
        super().__init__(comp, base_dir, MCS51Core(clock_hz=clock), clock / 12)
        firmware = self.firmware()
        if firmware:
            self.cpu.load_hex_file(firmware)
        else:
            self.cpu.load_binary(b"\x80\xFE")               # SJMP $: only the initial latch is visible
            self.cpu.write_direct(0x90, int(parse_spice_value(comp.params["p1_latch"])) & 0xFF)
        self.attach()

    def set_inputs(self, volts, vdd):
        for port in ("P1", "P3"):
            value = 0xFF
            for bit in range(8):
                if volts.get(f"{port}_{bit}", vdd) < vdd / 2:
                    value &= ~(1 << bit)
            self.cpu.set_port_input(port, value)

    def pins(self):
        levels = self.cpu.port_outputs()
        return {pin: QUASI_HIGH if levels[pin] else LOW for pin in self.io_pins}

    def memory(self):
        return bytes(self.cpu.iram)


class CortexLive(_CycleCore):
    supply = ("VDD", "VSS")
    label = "built-in Cortex-M4 (integer)"
    source_level = True

    def __init__(self, comp, base_dir):
        from ..silicon.arm_cortex_m import CortexMCore
        clock = parse_spice_value(comp.params["clock_hz"])
        super().__init__(comp, base_dir, CortexMCore(clock_hz=clock, strict_clock_gate=False), clock)
        firmware = self.firmware()
        if firmware:
            self.cpu.load_file(firmware)
        else:
            self.cpu.load_vector_and_code(b"\xFE\xE7")      # B .
            self.cpu.rcc[0x30] = 1
            port = self.cpu.gpio["GPIOA"]
            port.moder, port.odr = 0x555, int(parse_spice_value(comp.params["pa_odr"])) & 0x3F
        self._tx_unit = "USART1"
        self.attach()

    def set_inputs(self, volts, vdd):
        self.cpu.vref = vdd or 3.3
        for name, letter in (("GPIOA", "A"), ("GPIOB", "B")):
            value = 0
            for bit in range(6):
                v = volts.get(f"P{letter}{bit}", 0.0)
                value |= (v > vdd / 2) << bit
                self.cpu.adc_inputs[bit if letter == "A" else 8 + bit] = v
            self.cpu.gpio[name].ext_in = value

    def pins(self):
        out = {}
        for pin in self.io_pins:
            if pin == "TX":
                active = [n for n in ("USART1", "USART2") if self.cpu.usarts[n].cr1 & 0x2008 == 0x2008]
                self._tx_unit = active[0] if active else self._tx_unit
                out[pin] = drive_state(self.cpu.usarts[self._tx_unit].level if active else None, 1)
            elif pin == "RX":
                out[pin] = FLOATING
            else:
                out[pin] = drive_state(*self.cpu.pin_drive(f"GPIO{pin[1]}", int(pin[2:])))
        return out

    def send_uart(self, data):
        self.cpu.send_uart(data, self._tx_unit)

    def memory(self):
        return bytes(self.cpu.sram[:4096])

    def messages(self):
        return self.cpu.warnings


class Msp430Live(_CycleCore):
    label = "built-in MSP430"
    source_level = True

    def __init__(self, comp, base_dir):
        from ..silicon.msp430_core import MSP430Core
        clock = parse_spice_value(comp.params["clock_hz"])
        super().__init__(comp, base_dir, MSP430Core(clock_hz=clock), clock)
        firmware = self.firmware()
        if firmware:
            self.cpu.load_file(firmware)
        else:
            self.cpu.load_code(b"\xB2\x40\x80\x5A\x20\x01\xFF\x3F")     # stop the watchdog, JMP $
            self.cpu.mem[0x21], self.cpu.mem[0x22] = int(parse_spice_value(comp.params["p1_out"])) & 0xFF, 0x3F
        self.attach()

    def set_inputs(self, volts, vdd):
        self.cpu.vref = vdd or 3.3
        for port in (1, 2):
            value = 0
            for bit in range(6):
                v = volts.get(f"P{port}_{bit}", 0.0)
                value |= (v > vdd / 2) << bit
                if port == 1:
                    self.cpu.adc_inputs[bit] = v
            self.cpu.set_port_input(f"P{port}", value)

    def pins(self):
        return {pin: drive_state(self.cpu.txd) if pin == "TXD" else FLOATING if pin == "RXD"
                else drive_state(*self.cpu.pin_drive(int(pin[1]), int(pin[3]))) for pin in self.io_pins}

    def memory(self):
        return bytes(self.cpu.mem[0x200:0x400])

    def messages(self):
        count = self.cpu.watchdog_resets
        return [f"watchdog reset the CPU {count} times; firmware must stop or serve WDTCTL"] if count else []


class AvrLive(_CycleCore):
    label = "built-in ATmega328P"
    # Flash, decoded and translated code stay; the timers hold the CPU and are saved on their own.
    constant = _CycleCore.constant | {"_decoded", "_handlers", "_writers", "_heat", "blocks", "timers", "_timer_of_pin"}
    _STATES = {2: HIGH, 1: PULL_UP, 0: FLOATING, -2: LOW}

    def _state(self, code) -> PinState:
        """The number is the duty cycle of a PWM that is replaced by its mean conductances."""
        return self._STATES.get(code) or PinState(high=R_DRIVE / code, low=R_DRIVE / (1 - code))

    def __init__(self, comp, base_dir):
        from ..silicon.avr_core import PIN_NAMES, AvrCore
        clock = parse_spice_value(comp.params["clock_hz"])
        super().__init__(comp, base_dir, AvrCore(clock_hz=clock), clock)
        firmware = self.firmware()
        if firmware is None:
            raise MCUError(f"{self.ref}: no firmware file is set (double-click the part to choose one)")
        if comp.params.get("pwm") == "average":
            self.cpu.average_above = 2000.0
        self.cpu.load_file(firmware)
        self.names = PIN_NAMES
        self.cpu.take_events()

    def set_inputs(self, volts, vdd):
        """Schmitt trigger inputs: a level counts as changed beyond 40 % or 60 % of the supply."""
        cpu = self.cpu
        if vdd > 6:
            raise MCUError(f"{self.ref}: the supply must be within 1.8..5.5 V, measured {vdd:.3g} V")
        cpu.hold_reset(vdd < 1.8 or volts.get("PC6", vdd) < 0.2 * vdd)
        cpu.set_analog([volts.get(f"PC{i}", 0.0) for i in range(6)], vdd)
        low, high = 0.4 * vdd, 0.6 * vdd
        for port, base in (("B", 0x23), ("C", 0x26), ("D", 0x29)):
            value, before = 0, cpu.external[base]
            for bit in range(7 if port == "C" else 8):
                level = volts.get(f"P{port}{bit}", 0.0)
                value |= (level > (low if before >> bit & 1 else high)) << bit
            cpu.set_input(port, value)
        cpu.set_comparator(volts.get("PD6", 0.0) > volts.get("PD7", 0.0))

    def advance(self, start, end, volts, vdd):
        cpu, hz = self.cpu, self.cycle_hz
        if self._origin is None:
            self._origin = start - cpu.cycles / hz
        origin = self._origin
        cpu.synchronised()
        self.set_inputs(volts, vdd)
        target = round((end - origin) * hz)
        cpu.run_until(target)
        if cpu.uart_tx:
            self.uart_out += cpu.uart_tx
            cpu.uart_tx.clear()
        names, states = self.names, self._state
        changes = []
        for cycle, pin, code in cpu.take_events():
            at = origin + cycle / hz
            changes.append((start if at < start else end if at > end else at, {names[pin]: states(code)}))
        return (end if cpu.cycles >= target else max(start, min(end, origin + cpu.cycles / hz))), changes

    def snapshot(self):
        timers = [copy.deepcopy({name: value for name, value in vars(timer).items() if name != "core"}) for timer in self.cpu.timers]
        return super().snapshot(), timers

    def restore(self, state):
        state, timers = state
        super().restore(state)
        for timer, saved in zip(self.cpu.timers, timers, strict=True):
            for name, value in saved.items():
                setattr(timer, name, _put_back(getattr(timer, name), value))

    def pins(self):
        return {name: self._state(code) for name, code in zip(self.names, self.cpu.pin_codes)}

    def memory(self):
        return bytes(self.cpu.mem[0x100:])

    def messages(self):
        count = self.cpu.watchdog_resets
        notes = list(self.cpu.notes.values())
        return notes + ([f"the watchdog reset the CPU {count} times"] if count else [])


class PyBoardLive(LiveCore):
    """The Python script runs once per millisecond of simulated time."""
    label = "Python script"
    period = 1e-3

    def __init__(self, comp, base_dir):
        from ..mcu.pyboard_core import PyBoardCore
        super().__init__(comp, base_dir)
        self.cpu = PyBoardCore(script=str(comp.params["script"]), v_high=parse_spice_value(comp.params["v_high"]))
        self._next = 0.0

    def pins(self):
        return {pin: (HIGH if self.cpu.pins.get(pin) else LOW) if pin[0] == "D" else FLOATING for pin in self.io_pins}

    def advance(self, start, end, volts, vdd):
        if start + 1e-12 < self._next:
            return min(end, self._next), []
        self._next = start + self.period
        before = self.pins()
        digital = {f"D{i}": int(volts.get(f"D{i}", 0.0) > vdd / 2) for i in range(6)}
        self.cpu.step(start, adc={c: volts.get(c, 0.0) for c in ("ADC0", "ADC1")}, digital_in=digital)
        self.uart_out += self.cpu.uart_tx
        self.cpu.uart_tx.clear()
        delta = {pin: s for pin, s in self.pins().items() if before[pin] != s}
        return min(end, self._next), [(start, delta)] if delta else []

    def send_uart(self, data):
        self.cpu.uart_rx.extend(data)

    def registers(self):
        return {"STEP": self.cpu.step_count, **{k: int(v) for k, v in self.cpu.pins.items()}}

    def messages(self):
        return [f"script error: {self.cpu.last_error}"] if self.cpu.last_error else []


class ExternalLive(LiveCore):
    """ATmega328P through libsimavr (parameter `core` = simavr), PIC18F452 and PIC16F84A through gpsim.

    These simulators report levels at the end of an exchange and the share of time each pad was
    high. A pad that switched within the exchange is replayed as one pulse of that length.
    """
    external = True

    def __init__(self, comp, base_dir):
        self.supply = ("VCC", "GND") if comp.kind == K.ATMEGA328P else ("VDD", "VSS")
        super().__init__(comp, base_dir)
        self.path = self.firmware()
        if self.path is None:
            raise MCUError(f"{self.ref}: no firmware file is set (double-click the part to choose one)")
        self.clock = int(parse_spice_value(comp.params["clock_hz"]))
        self._tmp = tempfile.TemporaryDirectory(prefix="pyvsm_live_", ignore_cleanup_errors=True)
        self.adapter = None
        # One exchange takes about 1.3 ms with simavr and 5.6 ms with gpsim, however short it is.
        self.interval = 2e-3 if comp.kind == K.ATMEGA328P else 5e-3
        self.label = "libsimavr" if comp.kind == K.ATMEGA328P else "gpsim"
        self._cycles = 0
        self._pc = 0
        self._origin = 0.0
        self._levels: dict[str, PinState] = {pin: FLOATING for pin in self.io_pins}

    def _start(self, now: float, vdd: float) -> None:
        from ..link.simulation import _AvrAdapter, _PicAdapter
        if not 1.8 <= vdd <= 5.5:
            raise MCUError(f"{self.ref}: the supply must be within 1.8..5.5 V, measured {vdd:.3g} V")
        workdir = Path(self._tmp.name) / "session"
        self.adapter = (_AvrAdapter(self.path, self.clock, workdir, vdd) if self.comp.kind == K.ATMEGA328P
                        else _PicAdapter(self.comp.kind, self.path, self.clock, workdir, vdd))
        self._origin = now

    def pins(self):
        return dict(self._levels)

    def advance(self, start, end, volts, vdd):
        if self.adapter is None:
            self._start(start, vdd)
        cycles = round((end - self._origin) * self.adapter.cycle_hz) - self._cycles
        if cycles <= 0:
            return end, []
        # The 10-bit converters see 5 mV; smaller changes are not worth a round trip.
        snapshot = self.adapter.advance(cycles, {pin: round(v, 3) for pin, v in volts.items()})
        self._cycles += cycles
        self._pc = snapshot.pc or 0
        self.uart_out += snapshot.uart_tx
        changes: list[tuple[float, dict[str, PinState]]] = []
        span, first, inner = end - start, {}, []
        for pin, drive in snapshot.pins.items():
            if pin not in self._levels:
                continue
            drive: Drive
            state = drive_state(drive.level, int(drive.pullup))
            high = snapshot.high.get(pin)
            old = self._levels[pin]
            if drive.level is not None and high is not None and 0.02 < high < 0.98:
                # Low-high or high-low within the interval, whichever continues the previous level.
                begin, at = (HIGH, high) if old == HIGH else (LOW, 1 - high)
                first[pin] = begin
                inner.append((start + at * span, {pin: LOW if begin == HIGH else HIGH}))
                state = LOW if begin == HIGH else HIGH
            elif state != old:
                first[pin] = state
            self._levels[pin] = state
        if first:
            changes.append((start, first))
        return end, changes + sorted(inner, key=lambda item: item[0])

    def send_uart(self, data):
        if self.adapter is not None:
            self.adapter.send_uart(data)

    def registers(self):
        return {"PC": self._pc, "CYCLES": self._cycles}

    def close(self):
        if self.adapter is not None:
            self.adapter.close()
            self.adapter = None
        self._tmp.cleanup()


CORES = {K.AT89C51: Mcs51Live, K.STM32F407: CortexLive, K.MSP430G2553: Msp430Live, K.PYBOARD: PyBoardLive,
         K.ATMEGA328P: AvrLive, K.PIC18F452: ExternalLive, K.PIC16F84A: ExternalLive}


def make_core(comp, base_dir: Path) -> LiveCore:
    if comp.kind == K.ATMEGA328P and comp.params.get("core") == "simavr":
        return ExternalLive(comp, base_dir)
    return CORES[comp.kind](comp, base_dir)
