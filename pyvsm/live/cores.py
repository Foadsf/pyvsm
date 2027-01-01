"""Microcontrollers of a live session behind one small interface.

A core runs ahead of the circuit by at most one coupling interval and returns its pin changes
with their exact times; the session replays them in the analog transient. Cores that support
lockstep stop earlier, namely before they read an input after changing an output. Devices on the
same digital net (`wiring.py`) answer at once, without a stop.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
import math
from pathlib import Path
import tempfile

from ..model import AVR_KINDS, PIC_KINDS, ComponentKind as K, chip_name, parse_spice_value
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


@dataclass(frozen=True)
class Volts:
    """Voltage of an analog output against the ground pin of its part."""
    value: float


@dataclass(frozen=True)
class Ohms:
    """An adjustable resistance inside a part."""
    value: float


def alterations(ref: str, name: str, old, new) -> list[str]:
    """ngspice commands for a change of a pin or an element that a part controls."""
    name = f"{ref}_{element_id(name)}".lower()
    if isinstance(new, Volts):
        return [f"alter v{name} dc = {new.value:.9g}"]
    if isinstance(new, Ohms):
        return [f"alter r{name} = {new.value:.9g}"]
    return [f"alter r{name}_{side} = {after:.9g}" for side, before, after in (("hi", old.high, new.high), ("lo", old.low, new.low))
            if before != after]


def element_id(pin: str) -> str:
    """A pin name as a part of an element name."""
    return pin.replace("+", "p").replace("-", "n")


class LiveCore:
    is_device = False       # as opposed to `devices.Device`
    supply = ("VCC", "GND")
    receivers: tuple[str, ...] = ()         # the inputs of hardware UARTs
    digital_pins: tuple[str, ...] = ()      # those that take part in the digital nets
    vdd = vss = 0.0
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
        self.port = Port(self)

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
    takes_turns = False     # can go a few microseconds at a time, without a new solution of the circuit

    def advance(self, start: float, end: float, volts: dict[str, float], vdd: float):
        """Run from `start` towards `end`; returns (time reached, [(time, {pin: PinState})]).

        One that takes turns has a fifth argument: False if the circuit has not been solved since the last call."""
        raise NotImplementedError

    def pins(self) -> dict[str, PinState]:
        raise NotImplementedError

    def send_uart(self, data: bytes) -> None:
        raise MCUError(f"{self.ref}: this controller has no simulated UART input")

    def debugged(self):
        """The CPU as `CoreDebugger` uses it, where `source_level` is set."""
        return self.cpu

    def load_program(self, path):
        """The debug information of the firmware, where `source_level` is set."""
        from ..debug.program import Program
        return Program(path)

    def registers(self) -> dict[str, int]:
        return {}

    def memory(self) -> bytes:
        return b""

    def eeprom(self) -> bytes:
        """The data EEPROM, where the controller shows it."""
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

    # Only the built-in CPUs take part in the digital nets.
    def link_up(self) -> None:
        pass

    def wake(self) -> None:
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
    """Event list of a CPU that also records the pin states at the moment of each event.

    A CPU in lockstep stops before it reads an input while the list is not empty. An event whose
    consequences are known already, because only devices listen, is therefore left out.
    """

    def __init__(self, core: "_CycleCore") -> None:
        super().__init__()
        self.core = core

    def append(self, item) -> None:
        if self.core.record(item[0]):
            super().append(item)


class _CycleCore(LiveCore):
    """A built-in CPU with `cycles`, `run_until`, `lockstep` and an event list."""
    takes_turns = True
    event_list = "pin_events"
    # Not part of a snapshot: constant, or a cache of constant contents. `advance` empties the event lists.
    constant = {"flash", "rom", "watch", "pin_events", "port_events", "_code", "_code_it", "_ops", "fp",
                "link", "linked", "prompt", "views", "words", "s", "f", "blocks", "_heat", "_share", "_runs", "_sample_at", "_breakpoints", "_context",
                "_watchers"}

    def __init__(self, comp, base_dir: Path, cpu, cycle_hz: float) -> None:
        super().__init__(comp, base_dir)
        self.cpu, self.cycle_hz = cpu, cycle_hz
        self.digital_pins = tuple(self.io_pins)
        cpu.lockstep = True
        self._origin: float | None = None
        self._last: dict[str, PinState] = {}
        self._changes: list[tuple[int, dict[str, PinState]]] = []

    def attach(self) -> None:
        """Call once the firmware is loaded: from here on pin changes are recorded."""
        setattr(self.cpu, self.event_list, _Recorder(self))
        self._last = self.pins()

    def record(self, cycle: int) -> bool:
        """Note the pins that changed. False if the circuit need not be asked before the next input is read."""
        state = self.pins()
        delta = {pin: s for pin, s in state.items() if self._last.get(pin) != s}
        if not delta:
            return not self.port.linked
        self._last = state
        self._changes.append((cycle, delta))
        for pin in self.port.linked & delta.keys():
            self.port.drive(pin, delta[pin], cycle)
        return not delta.keys() <= self.port.prompt

    # The digital nets ----------------------------------------------------------
    def link_up(self) -> None:
        self.cpu.link = self.port

    def pin_state(self, pin: str) -> PinState:
        return self.pins()[pin]

    def emitted(self, pin: str, cycle: int) -> None:
        """A serial unit of the CPU changed a pin, possibly in advance."""
        if pin in self._last:
            state = self.pin_state(pin)
            if state != self._last[pin]:
                self._last[pin] = state
                self._changes.append((cycle, {pin: state}))
                if pin in self.port.linked:
                    self.port.drive(pin, state, cycle)

    def time_of(self, cycle: float) -> float:
        return self._origin + cycle / self.cycle_hz

    def cycle_of(self, time: float) -> float:
        return (time - self._origin) * self.cycle_hz

    def input_moved(self, pin: str, volts: float) -> None:
        """A device or a pin changed the level of a net, now."""

    def wake(self) -> None:
        """Ask the digital nets anew when they need attention."""
        self.cpu._dirty = True

    def receive(self, pin: str, value: int, baud: float) -> None:
        """A frame begins at the receiver of the hardware UART."""
        mine = self.receiver_baud(pin)
        if not mine:
            return
        if abs(baud / mine - 1) > 0.04:
            self.baud_note = f"{pin} receives {baud:.0f} baud, but the UART is set to {mine:.0f}: the data is lost"
            return
        self.baud_note = ""
        self.deliver(pin, value)

    def deliver(self, pin: str, value: int) -> None:
        """A byte of a peripheral part has arrived at a receiver pin."""
        self.send_uart([value])

    def receiver_bits(self, pin: str) -> int:
        """Bits between start and stop that this receiver is set to, its parity bit included."""
        return 8

    def arrived(self, pin: str, value: int) -> None:
        """The receiver pin has just seen a whole frame with these bits: unlike a byte of `deliver`, it takes no more time."""
        self.deliver(pin, value)

    baud_note = ""

    def receiver_baud(self, pin: str) -> float:
        """Baud rate of the UART that receives from this pin, 0 if there is none or it is off."""
        return 0.0

    def set_inputs(self, volts: dict[str, float], vdd: float) -> None:
        raise NotImplementedError

    def advance(self, start, end, volts, vdd, solved=True):
        cpu = self.cpu
        if self._origin is None:
            self._origin = start - cpu.cycles / self.cycle_hz
        if solved:
            getattr(cpu, self.event_list).clear()       # the circuit has caught up
        self.set_inputs(volts, vdd)
        target = round((end - self._origin) * self.cycle_hz)
        cpu.run_until(target)
        self.stopped = getattr(cpu, "stopped", False)
        if cpu.uart_tx:
            self.uart_out += cpu.uart_tx
            cpu.uart_tx.clear()
        # A serial unit plans the edges of a whole byte; those beyond the end follow in a later interval.
        when = lambda cycle: max(start, self._origin + cycle / self.cycle_hz if cycle > cpu.cycles else
                                 min(end, self._origin + cycle / self.cycle_hz))
        reached = end if cpu.cycles >= target and not self.stopped else when(cpu.cycles)
        changes, self._changes[:] = [(when(cycle), delta) for cycle, delta in self._changes], []
        return reached, changes

    def drain(self) -> list:
        """Changes made since the last `advance`, by a target that answered while another controller ran."""
        changes, self._changes[:] = [(self.time_of(cycle), delta) for cycle, delta in self._changes], []
        return changes

    def targets(self) -> bool:
        """Whether a unit is set up as an I2C or SPI target on a net that another part drives."""
        return False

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
        if "_watchers" in vars(self.cpu):                   # refers to the units that have just been replaced
            self.cpu._watchers = None
        del self.uart_out[sent:]
        self._changes = []


class Mcs51Live(_CycleCore):
    label = "built-in MCS-51"
    receivers = ("P3_0",)
    event_list = "port_events"
    source_level = True

    def debugged(self):
        from .debugger import Mcs51View
        return Mcs51View(self.cpu)

    def load_program(self, path):
        from ..debug.mcs51_program import Mcs51Program
        return Mcs51Program(path)

    def __init__(self, comp, base_dir):
        from ..mcu.mcs51_core import MCS51Core
        clock, chip = parse_spice_value(comp.params["clock_hz"]), chip_name(comp)
        large = chip.endswith("52")
        super().__init__(comp, base_dir, MCS51Core(clock, 256 if large else 128, large), clock / 12)
        self.label = f"built-in {chip}"
        self.digital_pins = tuple(pin for pin in self.io_pins if pin != "RST")
        self.ports = tuple(dict.fromkeys(pin[:2] for pin in self.digital_pins))
        firmware = self.firmware()
        if firmware:
            self.cpu.load_hex_file(firmware)
        else:
            self.cpu.load_binary(b"\x80\xFE")               # SJMP $: only the initial latch is visible
            self.cpu.write_direct(0x90, int(parse_spice_value(comp.params.get("p1_latch", "255"))) & 0xFF)
        self.attach()

    def set_inputs(self, volts, vdd):
        self.cpu.hold_reset(volts.get("RST", 0.0) > 0.7 * vdd)
        for port in self.ports:
            value = 0xFF
            for bit in range(8):
                if volts.get(f"{port}_{bit}", vdd) < vdd / 2:
                    value &= ~(1 << bit)
            self.cpu.set_port_input(port, value)

    def input_moved(self, pin, volts):
        port, bit = pin[:2], int(pin[3])
        old = self.cpu.pin_inputs.get(port, 0xFF)
        value = old & ~(1 << bit) | (volts - self.vss > (self.vdd - self.vss) / 2) << bit
        if value != old:
            self.cpu.set_port_input(port, value)

    def wake(self):
        self.cpu._irq_check = True

    def receiver_baud(self, pin):
        control = self.cpu.sfr[0x98 - 0x80]                 # SCON; mode 0 is synchronous
        bit = self.cpu._bit_cycles(0x20) if pin == "P3_0" and control & 0x10 and control >> 6 else 0
        return self.cycle_hz / bit if bit else 0.0

    def receiver_bits(self, pin):
        return self.cpu._frame_bits() - 2

    def arrived(self, pin, value):
        cpu = self.cpu
        cpu.send_uart([value & 0xFF], value >> 8 & 1)
        cpu._rx_due = min(cpu._rx_due, cpu.cycles)

    def messages(self):
        return [*self.cpu.notes.values(), *([self.baud_note] if self.baud_note else [])]

    def pins(self):
        levels = self.cpu.port_outputs()
        # Port 0 is open drain; the reset input has a resistor to ground.
        return {pin: PULL_DOWN if pin == "RST" else LOW if not levels[pin] else FLOATING if pin[:2] == "P0" else QUASI_HIGH
                for pin in self.io_pins}

    def memory(self):
        return bytes(self.cpu.iram)


class CortexLive(_CycleCore):
    supply = ("VDD", "VSS")
    label = "built-in Cortex-M4F"
    receivers = ("RX",)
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
        from ..silicon.stm32_chips import ADC_CHANNELS
        self.cpu.vref = vdd or 3.3
        for letter in "AB":                                 # the ports of the symbol: PC0 to PC5, channels 10 to 15, are missing
            value = 0
            for bit in range(8):
                pin = f"P{letter}{bit}"
                v = volts.get(pin, 0.0)
                value |= (v > vdd / 2) << bit
                if pin in ADC_CHANNELS:
                    self.cpu.adc_inputs[ADC_CHANNELS[pin]] = v
            self.cpu.set_port_input(f"GPIO{letter}", value)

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
                out[pin] = self.pin_state(pin)
        return out

    def pin_state(self, pin):
        return drive_state(*self.cpu.pin_drive(f"GPIO{pin[1]}", int(pin[2:])))

    def input_moved(self, pin, volts):
        if pin not in ("TX", "RX"):
            name, bit = f"GPIO{pin[1]}", int(pin[2:])
            old = self.cpu.gpio[name].ext_in
            self.cpu.set_port_input(name, old & ~(1 << bit) | (volts - self.vss > (self.vdd - self.vss) / 2) << bit)

    def receiver_baud(self, pin):
        usart = self.cpu.usarts[self._tx_unit]
        if pin != "RX" or usart.cr1 & 0x2004 != 0x2004:
            return 0.0
        return self.cycle_hz / self.cpu._bit_cycles(usart)

    def receiver_bits(self, pin):
        return self.cpu.usarts[self._tx_unit].data_bits()

    def arrived(self, pin, value):
        usart = self.cpu.usarts[self._tx_unit]
        usart.late = True                       # the frame took its time on the line already: IDLE waits longer
        self.cpu.send_uart([value | usart.parity_error(value) << 9], self._tx_unit)
        usart.rx_due = min(usart.rx_due, self.cpu.cycles)

    def deliver(self, pin, value):
        self.cpu.usarts[self._tx_unit].late = False
        super().deliver(pin, value)

    def send_uart(self, data):
        self.cpu.send_uart(data, self._tx_unit)

    def memory(self):
        return bytes(self.cpu.sram[:4096])

    def messages(self):
        return self.cpu.warnings + ([self.baud_note] if self.baud_note else [])


class Stm32Live(CortexLive):
    """STM32F103, F401, F405 and F411 with the pins of their packages (`silicon/stm32_core.py`)."""
    receivers: tuple[str, ...] = ()

    def __init__(self, comp, base_dir):
        from ..silicon.stm32_core import make_core
        clock = parse_spice_value(comp.params["clock_hz"])
        _CycleCore.__init__(self, comp, base_dir, make_core(chip_name(comp), clock, False), clock)
        self.label = "built-in Cortex-M3" if self.cpu.m3 else "built-in Cortex-M4F"
        firmware = self.firmware()
        if firmware:
            self.cpu.load_file(firmware)
        else:
            self.cpu.load_vector_and_code(b"\xFE\xE7")      # B .
        self.letters = sorted({pin[1] for pin in self.io_pins})
        if self.cpu.chip.family == "F1":                    # wherever AFIO may put them
            self.receivers = tuple(pin for pin in ("PA3", "PA10", "PB7", "PB11", "PC11") if pin in self.io_pins)
        else:
            places = {f"P{port[-1]}{bit}" for pins in self.cpu.rx_pins.values() for port, bit, _ in pins}
            self.receivers = tuple(pin for pin in self.io_pins if pin in places)
        self.attach()

    def input_moved(self, pin, volts):
        self.cpu.edge_cycle = self.port.edge_cycle()
        try:
            super().input_moved(pin, volts)
        finally:
            self.cpu.edge_cycle = None

    def targets(self):
        return any(f"P{port[-1]}{bit}" in self.port.linked for port, bit in self.cpu.targets())

    def pin_state(self, pin):
        analog = self.cpu.analog_drive(f"GPIO{pin[1]}", int(pin[2:]))
        if analog is None:
            return super().pin_state(pin)
        # A divider between the supplies with the output resistance of the DAC: buffered, or about 15 kohm without.
        fraction, ohms = min(max(analog[0], 1e-4), 1 - 1e-4), 100.0 if analog[1] else 15e3
        return PinState(high=ohms / fraction, low=ohms / (1 - fraction))

    def set_inputs(self, volts, vdd):
        from ..silicon.stm32_chips import ADC_CHANNELS
        cpu = self.cpu
        cpu.vref = vdd or 3.3
        values = dict.fromkeys(self.letters, 0)
        for pin in self.io_pins:
            v = volts.get(pin, 0.0)
            if v > vdd / 2:
                values[pin[1]] |= 1 << int(pin[2:])
            if pin in ADC_CHANNELS:
                cpu.adc_inputs[ADC_CHANNELS[pin]] = v
        for letter, value in values.items():
            cpu.set_port_input(f"GPIO{letter}", value)

    def pins(self):
        return {pin: self.pin_state(pin) for pin in self.io_pins}

    def _usart(self, pin):
        """Name of the USART that listens to a pin, or None."""
        return self.cpu.receiving(f"GPIO{pin[1]}", int(pin[2:]))

    def receiver_baud(self, pin):
        name = self._usart(pin)
        return self.cycle_hz / self.cpu._bit_cycles(self.cpu.usarts[name]) if name else 0.0

    def receiver_bits(self, pin):
        name = self._usart(pin)
        return self.cpu.usarts[name].data_bits() if name else 8

    def deliver(self, pin, value):
        name = self._usart(pin)
        if name:
            self.cpu.usarts[name].late = False
            self.cpu.send_uart([value], name)

    def arrived(self, pin, value):
        name = self._usart(pin)
        if name:
            usart = self.cpu.usarts[name]
            usart.late = True                   # as in CortexLive
            self.cpu.send_uart([value | usart.parity_error(value) << 9], name)
            usart.rx_due = min(usart.rx_due, self.cpu.cycles)

    def send_uart(self, data):
        """Typed text goes to the first USART whose receiver is on."""
        listening = [name for name, usart in self.cpu.usarts.items() if usart.cr1 & 0x2004 == 0x2004]
        self.cpu.send_uart(data, listening[0] if listening else "USART1")

    def messages(self):
        notes = super().messages()
        clock = self.cpu.hclk()
        if clock and self.cpu.cycles > self.cycle_hz / 100 and abs(clock / self.cycle_hz - 1) > 0.01:
            crystal = " (with an 8 MHz crystal)" if self.cpu.chip.family == "F1" else ""
            notes = notes + [f"the firmware sets the CPU clock to {clock / 1e6:g} MHz{crystal}, the part is set to "
                             f"{self.cycle_hz / 1e6:g} MHz: delays, timers and baud rates differ by that factor; "
                             "set Clock of the part"]
        return notes


class Msp430Live(_CycleCore):
    label = "built-in MSP430"
    receivers = ("RXD",)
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
            for bit in range(8):
                v = volts.get(f"P{port}_{bit}", 0.0)
                value |= (v > vdd / 2) << bit
                if port == 1:
                    self.cpu.adc_inputs[bit] = v
            self.cpu.set_port_input(f"P{port}", value)
        self._follow(self.cpu.cycles)

    def pins(self):
        return {pin: drive_state(self.cpu.txd) if pin == "TXD" else FLOATING if pin == "RXD"
                else self.pin_state(pin) for pin in self.io_pins}

    def pin_state(self, pin):
        return drive_state(*self.cpu.pin_drive(int(pin[1]), int(pin[3])))

    def input_moved(self, pin, volts):
        if pin not in ("TXD", "RXD"):
            old, mask = self.cpu.p1_ext if pin[1] == "1" else self.cpu.p2_ext, 1 << int(pin[3])
            value = old | mask if volts - self.vss > (self.vdd - self.vss) / 2 else old & ~mask
            if value != old:
                self.cpu.set_port_input(pin[:2], value)
                self._follow(self.port.edge_cycle())

    def _follow(self, cycle):
        """Let the units that are a target see the edges."""
        for unit in self.cpu.usci.values():
            unit.follow(cycle)

    def targets(self):
        return any(pin in self.port.linked for unit in self.cpu.usci.values() for pin in unit.target_pins())

    def receiver_baud(self, pin):
        mem = self.cpu.mem                                  # UCA0CTL1 (reset), UCA0CTL0 (synchronous)
        return 0.0 if pin != "RXD" or mem[0x61] & 1 or mem[0x60] & 1 else self.cycle_hz / self.cpu._bit_cycles()

    def receiver_bits(self, pin):
        data, parity, _ = self.cpu.uart_format()
        return data + (parity is not None)

    def arrived(self, pin, value):
        data, parity, _ = self.cpu.uart_format()
        wrong = parity is not None and value.bit_count() & 1 != parity
        self.cpu.send_uart([value & (1 << data) - 1 | wrong << 9])
        self.cpu._rx_due = min(self.cpu._rx_due, self.cpu.cycles)

    def memory(self):
        return bytes(self.cpu.mem[0x200:0x400])

    def messages(self):
        count = self.cpu.watchdog_resets
        notes = [*self.cpu.notes.values(), *([self.baud_note] if self.baud_note else [])]
        return notes + ([f"watchdog reset the CPU {count} times; firmware must stop or serve WDTCTL"] if count else [])


class Msp430G2Live(Msp430Live):
    """The smaller MSP430G2x chips: the pins of the package, and the UART on P1.1 and P1.2 as on the chip."""
    receivers: tuple[str, ...] = ()

    def __init__(self, comp, base_dir):
        from ..silicon.msp430_variants import MSP430G2Core
        clock = parse_spice_value(comp.params["clock_hz"])
        _CycleCore.__init__(self, comp, base_dir, MSP430G2Core(chip_name(comp), clock), clock)
        self.label = "built-in MSP430"
        firmware = self.firmware()
        if firmware:
            self.cpu.load_file(firmware)
        else:                                       # stop the watchdog, JMP $
            self.cpu.load_code(b"\xB2\x40\x80\x5A\x20\x01\xFF\x3F", 0x10000 - self.cpu.chip.flash)
        if self.cpu.chip.usci:
            self.receivers = ("P1_1",)
        self.attach()

    def set_inputs(self, volts, vdd):
        self.cpu.vref = vdd or 3.3
        for port in (1, 2):
            value = 0
            for bit in range(8):
                v = volts.get(f"P{port}_{bit}", 0.0)
                value |= (v > vdd / 2) << bit
                if port == 1:
                    self.cpu.adc_inputs[bit] = v
            self.cpu.set_port_input(f"P{port}", value)
        self._follow(self.cpu.cycles)

    def pins(self):
        return {pin: self.pin_state(pin) for pin in self.io_pins}

    def input_moved(self, pin, volts):
        old, mask = self.cpu.p1_ext if pin[1] == "1" else self.cpu.p2_ext, 1 << int(pin[3])
        value = old | mask if volts - self.vss > (self.vdd - self.vss) / 2 else old & ~mask
        if value != old:
            self.cpu.set_port_input(pin[:2], value)
            self._follow(self.port.edge_cycle())

    def receiver_baud(self, pin):
        mem = self.cpu.mem                          # P1.1 is UCA0RXD with its bits in P1SEL and P1SEL2
        if pin not in self.receivers or not mem[0x26] & mem[0x41] & 2 or mem[0x61] & 1 or mem[0x60] & 1:
            return 0.0
        return self.cycle_hz / self.cpu._bit_cycles()

    def send_uart(self, data):
        if not self.cpu.chip.usci:
            raise MCUError(f"{self.ref}: the {self.cpu.chip.name} has no UART")
        self.cpu.send_uart(data)


class At89C2051Live(Mcs51Live):
    """AT89C2051 and AT89C4051: ports 1 and 3 and the comparator on P1.0 and P1.1."""

    def __init__(self, comp, base_dir):
        from ..mcu.at89c2051_core import AT89C2051Core
        clock, chip = parse_spice_value(comp.params["clock_hz"]), chip_name(comp)
        _CycleCore.__init__(self, comp, base_dir, AT89C2051Core(clock, chip), clock / 12)
        self.label = f"built-in {chip}"
        self.digital_pins = tuple(pin for pin in self.io_pins if pin != "RST")
        self.ports = ("P1", "P3")
        self.analog = {"P1_0": 0.0, "P1_1": 0.0}
        firmware = self.firmware()
        if firmware:
            self.cpu.load_hex_file(firmware)
        else:
            self.cpu.load_binary(b"\x80\xFE")
        self.attach()

    def _compare(self):
        self.cpu.set_comparator(self.analog["P1_0"] > self.analog["P1_1"])

    def set_inputs(self, volts, vdd):
        super().set_inputs(volts, vdd)
        self.analog = {pin: volts.get(pin, 0.0) for pin in self.analog}
        self._compare()

    def input_moved(self, pin, volts):
        super().input_moved(pin, volts)
        if pin in self.analog:
            self.analog[pin] = volts - self.vss
            self._compare()

    def pins(self):
        levels = self.cpu.port_outputs()
        return {pin: PULL_DOWN if pin == "RST" else LOW if not levels[pin] else FLOATING if pin in self.analog else QUASI_HIGH
                for pin in self.io_pins}


class AvrLive(_CycleCore):
    source_level = True
    # Flash, decoded and translated code stay; the timers hold the CPU and are saved on their own.
    constant = _CycleCore.constant | {"_decoded", "_handlers", "_writers", "_heat", "blocks", "timers", "_timer_of_pin", "_timer_at",
                                      "_listeners", "chip", "names", "_place", "_pin_at", "_port_bit", "pin_registers", "flag_registers",
                                      "volatile", "_requests", "_numbers", "_usarts", "_rx_pins", "_tx_pins", "plain", "_units",
                                      "_levelled", "_enables", "_watched_pins", "_usi", "counters", "_capturer", "_sources", "_timer_flags",
                                      "_acks"}
    _STATES = {2: HIGH, 1: PULL_UP, 0: FLOATING, -2: LOW}

    def state_of(self, code) -> PinState:
        """The number is the duty cycle of a PWM that is replaced by its mean conductances."""
        return self._STATES.get(code) or PinState(high=R_DRIVE / code, low=R_DRIVE / (1 - code))

    def __init__(self, comp, base_dir):
        from ..silicon.avr_core import AvrCore
        clock = parse_spice_value(comp.params["clock_hz"])
        super().__init__(comp, base_dir, AvrCore(clock, chip_name(comp)), clock)
        self.label = f"built-in {self.cpu.chip.name}"
        firmware = self.firmware()
        if firmware is None:
            raise MCUError(f"{self.ref}: no firmware file is set (double-click the part to choose one)")
        if comp.params.get("pwm") == "average":
            self.cpu.average_above = 2000.0
        self.cpu.load_file(firmware)
        self.names = self.digital_pins = self.cpu.names
        self.receivers = tuple(receiver for _, receiver, _ in self.cpu.chip.usarts)
        self._places = {name: self.cpu.chip.place[k] for k, name in enumerate(self.names)}
        self.cpu.take_events()

    def debugged(self):
        from .debugger import AvrView
        return AvrView(self.cpu)

    def link_up(self):
        cpu, names = self.cpu, self.names
        cpu.link = self.port if self.port.linked else None
        cpu.linked, cpu.prompt = (frozenset(names.index(pin) for pin in pins) for pins in (self.port.linked, self.port.prompt))

    def input_moved(self, pin, volts):
        cpu, (base, bit) = self.cpu, self._places[pin]
        old = cpu.external[base]
        level = volts - self.vss > (0.4 if old >> bit & 1 else 0.6) * (self.vdd - self.vss)
        if level != old >> bit & 1:
            cpu.edge_cycle = self.port.edge_cycle()
            try:
                cpu.set_input(pin[1], old ^ 1 << bit)
            finally:
                cpu.edge_cycle = None

    def targets(self):
        return any(pin in self.port.linked for pin in self.cpu.target_pins())

    def drain(self):
        """What the target has answered since the last `advance`, while its controller ran."""
        return [(self.time_of(cycle), {self.names[pin]: self.state_of(code)}) for cycle, pin, code in self.cpu.take_events()]

    def wake(self):
        self.cpu.state[1] = 1

    def receiver_baud(self, pin):
        for n, (_, receiver, _) in enumerate(self.cpu.chip.usarts):
            if receiver == pin and self.cpu.mem[self.cpu._units[n][1]] & 0x10:
                return self.cycle_hz / self.cpu._bit_cycles(n)
        return 0.0

    def deliver(self, pin, value):
        self.cpu.send_uart([value], [receiver for _, receiver, _ in self.cpu.chip.usarts].index(pin))

    def receiver_bits(self, pin):
        n = self.receivers.index(pin)
        return self.cpu._data_bits(n) + (self.cpu.formats[n] >> 5 & 1)

    def arrived(self, pin, value):
        cpu = self.cpu
        n = self.receivers.index(pin)
        base, data, control = cpu._units[n][0], cpu._data_bits(n), cpu.formats[n]
        wrong = control & 0x20 and value.bit_count() & 1 != control >> 4 & 1
        cpu.send_uart([value & (1 << data) - 1 | bool(wrong) << 9], n)
        if not cpu.mem[base] & 0x80:                        # else it waits until the program has read the last one
            cpu._rx_at[n] = cpu.cycles

    def set_inputs(self, volts, vdd):
        """Schmitt trigger inputs: a level counts as changed beyond 40 % or 60 % of the supply."""
        cpu, chip = self.cpu, self.cpu.chip
        if vdd > 6:
            raise MCUError(f"{self.ref}: the supply must be within 1.8..5.5 V, measured {vdd:.3g} V")
        cpu.hold_reset(vdd < 1.8 or volts.get(chip.reset or "RESET", vdd) < 0.2 * vdd)
        cpu.set_analog([volts.get(pin, 0.0) for pin in chip.adc], vdd)
        if chip.aref:
            cpu.aref = volts.get(chip.aref, 0.0)
        low, high = 0.4 * vdd, 0.6 * vdd
        before, values, places = cpu.external, dict.fromkeys(cpu.external, 0), self._places
        for name, level in volts.items():
            if name in places:
                base, bit = places[name]
                if level > (low if before[base] >> bit & 1 else high):
                    values[base] |= 1 << bit
        for port, (base, _) in chip.ports.items():
            cpu.set_input(port, values[base])
        cpu.set_comparator(volts.get(chip.comparator[0], 0.0) > volts.get(chip.comparator[1], 0.0))

    def advance(self, start, end, volts, vdd, solved=True):
        cpu, hz = self.cpu, self.cycle_hz
        if self._origin is None:
            self._origin = start - cpu.cycles / hz
        origin = self._origin
        if solved:
            cpu.synchronised()
        self.set_inputs(volts, vdd)
        target = round((end - origin) * hz)
        cpu.run_until(target)
        self.stopped = cpu.stopped
        if cpu.uart_tx:
            self.uart_out += cpu.uart_tx
        for sent in cpu.sent:
            sent.clear()
        names, states = self.names, self.state_of
        changes = []
        for cycle, pin, code in cpu.take_events():
            at = origin + cycle / hz
            if names[pin] in self.digital_pins:
                changes.append((start if at < start else end if at > end and cycle <= cpu.cycles else at, {names[pin]: states(code)}))
        return (end if cpu.cycles >= target and not self.stopped else max(start, min(end, origin + cpu.cycles / hz))), changes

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
        out = {name: self.state_of(code) for name, code in zip(self.names, self.cpu.pin_codes)}
        if not self.cpu.chip.reset:
            out["RESET"] = PULL_UP
        return out

    def memory(self):
        return bytes(self.cpu.mem[self.cpu.ram_start:])

    def messages(self):
        count = self.cpu.watchdog_resets
        notes = [*self.cpu.notes.values(), *([self.baud_note] if self.baud_note else [])]
        return notes + ([f"the watchdog reset the CPU {count} times"] if count else [])


class PicLive(AvrLive):
    """The PIC12, PIC16 and PIC18 parts on the built-in cores (`silicon/pic_core.py`); a cycle is Fosc / 4."""
    supply = ("VDD", "VSS")

    def __init__(self, comp, base_dir):
        from ..silicon.pic_core import make_core
        clock, name = parse_spice_value(comp.params["clock_hz"]), chip_name(comp)
        _CycleCore.__init__(self, comp, base_dir, make_core(name, clock), clock / 4)
        cpu, self.clock = self.cpu, clock
        self.constant = _CycleCore.constant | cpu.CONSTANT
        self.label = f"built-in {name}"
        # The 8-pin parts call the bits of port A GP0 to GP5.
        names = tuple(f"GP{pin[2]}" if f"GP{pin[2]}" in self.io_pins and pin[1] == "A" else pin for pin in cpu.names)
        cpu.names = self.names = names
        self.digital_pins = tuple(pin for pin in names if pin in self.io_pins)     # a package may lack pins of the chip
        reset = cpu.chip.pins.get("MCLR")
        self.mclr = "MCLR" if "MCLR" in self.io_pins else f"GP{reset[1]}" if reset and f"GP{reset[1]}" in names else \
            f"R{reset}" if reset and f"R{reset}" in names else None
        self.dedicated = self.mclr == "MCLR" and not reset or cpu.chip.config in ("f877", "f77", "f452")
        firmware = self.firmware()
        if firmware is None:
            raise MCUError(f"{self.ref}: no firmware file is set (double-click the part to choose one)")
        cpu.load_file(firmware)
        rx = cpu.chip.pins.get("RX")
        self.receivers = (names[cpu._pin("RX")],) if rx and cpu._pin("RX") >= 0 else ()
        self._places = dict(zip(names, cpu._where))
        cpu.take_events()

    def debugged(self):
        from .debugger import PicView
        return PicView(self.cpu)

    def load_program(self, path):
        from ..debug.pic_program import PicProgram
        return PicProgram(path)

    def registers(self):
        out, cpu = self.cpu.registers(), self.cpu
        scale = 2 if cpu.chip.family == "pic18" else 1      # return addresses as the listing prints them, newest first
        out.update({f"STACK{k}": entry * scale for k, entry in enumerate(reversed(cpu.stack))})
        return out

    def eeprom(self):
        return bytes(self.cpu.eeprom)

    def link_up(self):
        cpu, names = self.cpu, self.names
        cpu.link = self.port if self.port.linked else None
        cpu.linked, cpu.prompt = (frozenset(names.index(pin) for pin in pins if pin in names)
                                  for pins in (self.port.linked, self.port.prompt))

    def set_inputs(self, volts, vdd):
        cpu = self.cpu
        if vdd > 6:
            raise MCUError(f"{self.ref}: the supply must be within 1.8..5.5 V, measured {vdd:.3g} V")
        low = vdd < 1.8                                     # power-on and brown-out reset
        if low and not cpu.supply_low:
            cpu.reset("power")
        cpu.supply_low = low
        if self.mclr:
            level = volts.get(self.mclr, vdd)
            if self.dedicated:
                cpu.mclr_pin = True
            cpu.hold_reset(level < 0.2 * vdd)
        cpu.set_analog([volts.get(pin, 0.0) for pin in self.names], vdd)
        values = dict(cpu.external)
        for name, level in volts.items():
            if name in self._places:
                letter, bit = self._places[name]
                values[letter] = values[letter] | 1 << bit if level > 0.6 * vdd else \
                    values[letter] & ~(1 << bit) if level < 0.4 * vdd else values[letter]
        for letter, value in values.items():
            cpu.set_input(letter, value)

    def input_moved(self, pin, volts):
        if pin not in self._places:
            return
        letter, bit = self._places[pin]
        old = self.cpu.external[letter]
        level = volts - self.vss > (0.4 if old >> bit & 1 else 0.6) * (self.vdd - self.vss)
        if level != old >> bit & 1:
            self.cpu.set_input(letter, old ^ 1 << bit)

    def wake(self):
        self.cpu.state[0] = 1

    def receiver_baud(self, pin):
        return self.cpu.uart_baud() if pin in self.receivers else 0.0

    def receiver_bits(self, pin):
        return 9 if self.cpu._get("RCSTA") & 0x40 else 8

    def deliver(self, pin, value):
        self.cpu.send_uart([value])

    def arrived(self, pin, value):
        cpu = self.cpu
        cpu.send_uart([value])
        if cpu.uart_baud():                                 # the frame has taken its time already
            cpu.at(("rx",), cpu.cycles)

    def send_uart(self, data):
        if "RCSTA" not in self.cpu.R:
            raise MCUError(f"{self.ref}: the {self.cpu.chip.name} has no UART")
        self.cpu.send_uart(data)

    def snapshot(self):
        return _CycleCore.snapshot(self)

    def restore(self, state):
        _CycleCore.restore(self, state)

    def pins(self):
        chip = {name: self.state_of(code) for name, code in zip(self.names, self.cpu.pin_codes)}
        # The part's pins only: a reset input of its own, and pins that this chip of the package does not have.
        return {pin: chip.get(pin, PULL_UP if pin == "MCLR" else FLOATING) for pin in self.io_pins}

    def memory(self):
        return bytes(self.cpu.mem[self.cpu.chip.ram[0][0]:self.cpu.size])

    def messages(self):
        cpu = self.cpu
        notes = [*cpu.notes.values(), *([self.baud_note] if self.baud_note else [])]
        if cpu.supply_low:
            notes.append(f"{self.ref} is held in reset: its supply is below 1.8 V")
        if cpu.watchdog_resets:
            notes.append(f"the watchdog reset the CPU {cpu.watchdog_resets} times")
        clock, wanted = self.clock, 0.0
        if cpu.cycles > self.cycle_hz / 100:                # the program has set OSCCON by now
            wanted = cpu.firmware_hz()
        if wanted and abs(wanted / clock - 1) > 0.01:
            notes.append(f"the firmware selects the internal oscillator at {wanted / 1e6:g} MHz, the part is set to "
                         f"{clock / 1e6:g} MHz: delays, timers and baud rates differ by that factor; set Clock of the part")
        elif cpu.pll and cpu.cpu_divider and abs(96e6 / cpu.cpu_divider / clock - 1) > 0.01:
            notes.append(f"the configuration runs the CPU from the USB PLL at {96 / cpu.cpu_divider:g} MHz, the part is set to "
                         f"{clock / 1e6:g} MHz; set Clock of the part")
        elif cpu.pll and not cpu.cpu_divider and not cpu.internal_osc and clock < 16e6:
            notes.append("the configuration selects the 4x PLL: Clock of the part must be the frequency after the PLL")
        return notes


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
    """ATmega328P through libsimavr (parameter `core` = simavr), PIC18F452 and PIC16F84A through gpsim (`core` = gpsim).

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

    def link_up(self):
        """Answers of a device come at the end of an exchange, thousands of clock edges too late."""
        nodes = self.board.nodes
        mine = {nodes[f"{self.ref}.{pin}"] for pin in self.io_pins} - {"0"}
        self._buses = [ref for ref, unit in self.board.units.items()
                       if hasattr(unit, "bus_pins") and mine & {nodes[f"{ref}.{pin}"] for pin in unit.bus_pins()}]

    _buses: list[str] = []

    def messages(self):
        return [f"{', '.join(self._buses)} cannot answer in time: I2C and SPI parts need a built-in core, not {self.label}"] if self._buses else []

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


class Port:
    """What a controller core sees of the digital nets: its pins on them, in its own cycles."""

    def __init__(self, unit: LiveCore) -> None:
        self.unit = unit
        self.linked: frozenset[str] = frozenset()           # pins on a net with a device
        self.prompt: frozenset[str] = frozenset()           # those whose level is fully known without ngspice

    def drive(self, pin: str, state, cycle: float) -> None:
        unit = self.unit
        unit.board.drive(unit, pin, state if isinstance(state, PinState) else unit.state_of(state), unit.time_of(cycle))

    def moved(self, pin: str, cycle: int) -> None:
        """A serial unit changed this output, or will do so at `cycle`."""
        self.unit.emitted(pin, cycle)

    def line_free(self, pin: str, cycle: int) -> int | None:
        """The cycle from which nobody else holds the line low, `cycle` at the earliest; None while one does."""
        unit = self.unit
        if pin not in self.linked:
            return cycle
        held, freed = unit.board.held(unit, pin)
        return None if held else max(cycle, math.ceil(unit.cycle_of(freed) - 1e-6)) if freed else cycle

    def shared(self, pin: str) -> bool:
        """Whether another controller is on the net of this pin."""
        net = self.unit.board.net_of.get((self.unit.ref, pin))
        return net is not None and any(unit is not self.unit and not unit.is_device for unit, _, _ in net.pins)

    def edge_cycle(self) -> int:
        """The cycle of the change that the nets are handing on."""
        unit = self.unit
        return unit.cpu.cycles if unit._origin is None else round(unit.cycle_of(unit.board.now))

    def level(self, pin: str) -> bool | None:
        """Level of an input at present; None if the pin is on no net."""
        volts = unit_volts(self.unit, pin)
        return None if volts is None else volts > 0.5 * (self.unit.vdd - self.unit.vss)

    # Whole bytes, while nobody looks at the bus ---------------------------------
    def i2c(self, scl: str, sda: str) -> "Port | None":
        from .devices import I2CPart
        self._targets = self.unit.board.partners(self.unit, I2CPart, scl, sda)
        return self if self._targets is not None else None

    def written(self, value: int, cycle: float) -> bool:
        time = self.unit.time_of(cycle)
        return any([part.byte_written(value, time) for part in self._targets])

    def read(self) -> int:
        self._value = 0xFF
        for part in self._targets:
            self._value &= part.byte_read()
        return self._value

    def acknowledged(self, more: bool, cycle: float) -> None:
        time = self.unit.time_of(cycle)
        for part in self._targets:
            part.byte_acknowledged(more, time)

    def spi(self, pins: tuple[str, str, str], value: int, bits: int, polarity: int, phase: int, cycle: float) -> int | None:
        from .devices import SPIPart
        parts = self.unit.board.partners(self.unit, SPIPart, *pins)
        if parts is None or any(part.always or part.selected and (part.model.clock_mode == 0) != (polarity == phase) for part in parts):
            return None
        time, answers = self.unit.time_of(cycle), []
        idle = (1 << bits) - 1 if self.level(pins[2]) else 0
        for part in parts:
            answers.append(part.word_shifted(value, bits, time))
        answers = [answer for answer in answers if answer is not None]
        out = answers[0] if answers else idle
        for answer in answers[1:]:                          # two devices at once: a zero wins, more or less
            out &= answer
        return out

    def spi_stream(self, pins: tuple[str, str, str], polarity: int, phase: int):
        """(what every byte receives, function that takes many bytes and their cycles), or None if a device answers."""
        from .devices import SPIPart
        parts = self.unit.board.partners(self.unit, SPIPart, *pins)
        if parts is None or any(part.always for part in parts):
            return None
        listening = [part for part in parts if part.selected and part.powered]
        if any((part.model.clock_mode == 0) != (polarity == phase) or not part.only_listens() for part in listening):
            return None

        def deliver(data: bytes, begin) -> None:
            when = lambda k: self.unit.time_of(begin[k])
            for part in listening:
                part.bytes_shifted(data, when)
        return 0xFF if self.level(pins[2]) else 0, deliver

    def poll(self, cycle: int) -> float:
        """Do what devices have planned up to `cycle`; returns the cycle of their next plan."""
        unit = self.unit
        if not unit.board.plans:
            return math.inf
        due = unit.board.run(unit.time_of(cycle))
        return math.inf if due == math.inf else max(cycle + 1, math.ceil(unit.cycle_of(due) - 1e-6))


def unit_volts(unit, pin: str) -> float | None:
    """Voltage of a pin on a digital net against the ground of its part, None if it is on no net."""
    net = unit.board.net_of.get((unit.ref, pin))
    return None if net is None else net.volts - unit.vss


CORES = {K.AT89C51: Mcs51Live, K.AT89S52: Mcs51Live, K.STM32F407: CortexLive, K.MSP430G2553: Msp430Live, K.PYBOARD: PyBoardLive,
         K.STM32F103: Stm32Live, K.STM32F4: Stm32Live, K.MSP430G2: Msp430G2Live, K.AT89C2051: At89C2051Live,
         **dict.fromkeys(AVR_KINDS, AvrLive), **dict.fromkeys(PIC_KINDS, PicLive)}


def make_core(comp, base_dir: Path) -> LiveCore:
    if comp.kind == K.ATMEGA328P and comp.params.get("core") == "simavr":
        if chip_name(comp) != "ATmega328P":
            raise MCUError(f"{comp.ref}: simavr is used for the ATmega328P only; choose the built-in core for the {chip_name(comp)}")
        return ExternalLive(comp, base_dir)
    if comp.kind in (K.PIC18F452, K.PIC16F84A) and comp.params.get("core") == "gpsim":
        if chip_name(comp) not in ("PIC18F452", "PIC16F84A"):
            raise MCUError(f"{comp.ref}: gpsim is used for the PIC18F452 and PIC16F84A only; choose the built-in core for the {chip_name(comp)}")
        return ExternalLive(comp, base_dir)
    return CORES[comp.kind](comp, base_dir)
