"""AVR chips (`avr_chips`: ATmega and ATtiny): the instruction set with its cycle counts, and the peripherals.

CPU: every instruction, interrupts, sleep modes, self-programming.
Peripherals: ports with external and pin-change interrupts, all timers with all
waveform modes, input capture, USARTs with real bit timing on TXD, ADC with auto trigger, analog
comparator, EEPROM, watchdog, reset pin, SPI and TWI as controllers and targets (`avr_targets.py`), and the USI of the tiny
chips. Not modelled: asynchronous Timer2, synchronous USART modes, the clock prescaler CLKPR, differential ADC
channels, the interface for external memory, JTAG, USB and Timer4 of the ATmega32U4, dead time of the ATtiny85.
What a program uses of these is reported in `notes`.

Two engines execute the program. The interpreter in this file is the plain reference. Code that
runs often is translated to Python functions by `avr_translate`; both give the same state at the
same cycle. Loops that wait for something are skipped up to the next event, without a change of
the result: a state that repeats itself keeps repeating until an event happens. With the compiled
library of `native/` the instructions run in C instead, again with the same results.

The clock is the CPU clock. Pin changes are recorded with the cycle at which they happen.
"""

from __future__ import annotations

from array import array
from collections import deque
from pathlib import Path
import struct

from .avr_chips import ATMEGA328P, CHIPS, Chip
from . import avr_usi
from .avr_targets import AvrTargets
from .avr_decode import ILLEGAL, decode, is_two_words
from .avr_timer import NEVER, Timer, Timer1x5
from .native import avr as accelerated
from .serial_units import I2CController, shift_spi

C, H, ZNV, SP, T = range(5)                 # indexes of AvrCore.flags
SYNC, DIRTY = 0, 1                          # indexes of AvrCore.state
_SLOT_MASK = (0x01, 0x20, 0x1E)
# States of a pin: strong high, pull-up, floating, strong low
DRIVE_HIGH, PULL_UP, FLOATING, DRIVE_LOW = 2, 1, 0, -2

PINB, DDRB, PORTB = 0x23, 0x24, 0x25
TIFR0, TIFR1, TIFR2, PCIFR, EIFR, EIMSK, EECR, EEDR, EEARL, EEARH = 0x35, 0x36, 0x37, 0x3B, 0x3C, 0x3D, 0x3F, 0x40, 0x41, 0x42
GTCCR, SPCR, SPSR, SPDR, ACSR, SMCR, MCUSR, MCUCR, SPMCSR = 0x43, 0x4C, 0x4D, 0x4E, 0x50, 0x53, 0x54, 0x55, 0x57
RAMPZ, EIND, SPL, SPH, SREG, WDTCSR, CLKPR, PCICR, EICRA, PCMSK0 = 0x5B, 0x5C, 0x5D, 0x5E, 0x5F, 0x60, 0x61, 0x68, 0x69, 0x6B
ADCL, ADCH, ADCSRA, ADCSRB, ADMUX, ASSR = 0x78, 0x79, 0x7A, 0x7B, 0x7C, 0xB6
TWSR, TWDR, TWCR = 0xB9, 0xBB, 0xBC
UCSRA, UCSRB, UCSRC, UBRRL, UBRRH, UDR = 0, 1, 2, 4, 5, 6       # from the first register of a USART
PIN_NAMES = ATMEGA328P.pin_names
# The addresses above are those of the ATmega328P; `Chip.io` has them for each chip.


class AVRError(RuntimeError):
    """An illegal instruction or an unusable firmware image."""


class _SyncNeeded(Exception):
    """Internal: an input read must wait for the circuit."""


def load_image(path: str | Path, chip: Chip = ATMEGA328P) -> tuple[bytearray, dict[int, int]]:
    """Flash contents (unused bytes are 0xFF) and EEPROM bytes of an Intel HEX or ELF file."""
    data = Path(path).read_bytes()
    flash, eeprom, used = bytearray(b"\xFF" * chip.flash), {}, 0

    def place(address: int, block: bytes) -> None:
        nonlocal used
        if address + len(block) > chip.flash:
            raise AVRError(f"{Path(path).name}: the program exceeds the {chip.flash} bytes of flash of the {chip.name}")
        flash[address:address + len(block)] = block
        used += len(block)

    if data[:4] == b"\x7fELF":
        if len(data) < 52 or data[4:6] != b"\x01\x01" or struct.unpack_from("<H", data, 18)[0] != 83:
            raise AVRError(f"{Path(path).name}: not an AVR ELF file")
        architecture = struct.unpack_from("<I", data, 36)[0] & 0x7F
        if architecture not in chip.architectures:
            raise AVRError(f"{Path(path).name}: built for another AVR family (architecture {architecture}), "
                           f"use -mmcu={chip.name.lower()}")
        offset, = struct.unpack_from("<I", data, 28)
        size, count = struct.unpack_from("<HH", data, 42)
        for i in range(count):
            kind, start, virtual, physical, length = struct.unpack_from("<5I", data, offset + i * size)
            block = data[start:start + length]
            if kind != 1 or not length:
                continue
            if len(block) != length:
                raise AVRError(f"{Path(path).name}: truncated ELF file")
            if virtual >> 16 == 0x81:
                eeprom.update({(virtual & 0xFFFF) + k: value for k, value in enumerate(block)})
            elif physical < 0x800000:
                place(physical, block)
    else:
        try:
            lines = data.decode("ascii").split()
        except UnicodeDecodeError:
            raise AVRError(f"{Path(path).name}: neither an Intel HEX nor an ELF file") from None
        base, end = 0, False
        for number, line in enumerate(lines, 1):
            try:
                raw = bytes.fromhex(line[1:])
            except ValueError:
                raw = b""
            if end or line[0] != ":" or len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 0xFF:
                raise AVRError(f"{Path(path).name}: HEX line {number}: bad record, length or checksum")
            if raw[3] == 0:
                place(base + (raw[1] << 8 | raw[2]), raw[4:-1])
            elif raw[3] == 1:
                end = True
            elif raw[3] in (2, 4) and raw[0] == 2:
                base = (raw[4] << 8 | raw[5]) << (4 if raw[3] == 2 else 16)
            elif raw[3] not in (3, 5):
                raise AVRError(f"{Path(path).name}: HEX line {number}: unknown record type {raw[3]}")
        if not end:
            raise AVRError(f"{Path(path).name}: the HEX file has no end record")
    if not used:
        raise AVRError(f"{Path(path).name}: the file contains no program")
    return flash, eeprom


class AvrCore(AvrTargets):
    translate = True        # False: interpreter only
    hot = 30                # visits of a jump target before it is translated
    native = True           # use the compiled library where there is one

    def __init__(self, clock_hz: float = 16e6, chip: Chip | str = ATMEGA328P) -> None:
        self.clock_hz = clock_hz
        self.chip = chip = CHIPS[chip] if isinstance(chip, str) else chip
        self.ram_start, self.ram_end, self.word_mask = chip.ram_start, chip.ram_end, chip.words - 1
        self.names, self._place, self._pin_at, self._port_bit = chip.pin_names, chip.place, chip.pin_at, chip.port_bit
        self.pin_registers, self.flag_registers, self.volatile = chip.pin_registers, chip.flag_registers, chip.volatile
        self.plain = chip.plain
        self._requests, self._numbers = chip.requests, chip.numbers
        self._sck, self._mosi, self._miso = (self.names.index(pin) for pin in chip.spi) if chip.spi else (-1, -1, -1)
        self._scl, self._sda = (self.names.index(pin) for pin in chip.twi) if chip.twi else (-1, -1)
        self._reset_pin = self.names.index(chip.reset) if chip.reset else -1
        self._units = chip.usart_registers              # (UCSRA, UCSRB, UCSRC, UBRRL, UBRRH, UDR) of each
        self._usarts = tuple(unit[0] for unit in self._units)
        io = chip.io
        self._smcr, self._mcusr, self._eecr, self._eedr, self._eearl, self._eearh = (io.smcr, io.mcusr, io.eecr, io.eedr, io.eearl,
                                                                                   io.eearh)
        self._spcr, self._spsr, self._spdr, self._acsr, self._spmcsr, self._wdtcsr = (io.spcr, io.spsr, io.spdr, io.acsr, io.spmcsr,
                                                                                     io.wdtcsr)
        self._adcl, self._adch, self._adcsra, self._adcsrb, self._admux = io.adcl, io.adch, io.adcsra, io.adcsrb, io.admux
        self._gtccr, self._twbr, self._twsr, self._twdr, self._twcr = io.gtccr, io.twbr, io.twsr, io.twdr, io.twcr
        (self._pud, self._pud_bit), self._pin_toggle = chip.pud, chip.pin_toggle
        # External interrupts that a level can trigger: (vector, enable, flags, bit, sense, shift, PIN register, bit of the pin)
        self._levelled = tuple((chip.numbers[f"INT{n}"], enable, flags, bit, sense, shift, chip.ports[pin[1]][0], int(pin[2]))
                               for n, (pin, (enable, flags, bit, sense, shift, edge)) in enumerate(zip(chip.external, chip.interrupts))
                               if pin and not edge)
        self._enables = tuple(dict.fromkeys(entry[1] for entry in self._levelled))
        self._int_enable = self._enables[0] if self._enables else 0
        self._watched_pins = (chip.change_groups[0][1] if chip.changes else 0, self._int_enable)
        self._usi = None
        if chip.usi:
            self._usi = (*chip.usi[:4], *(self.names.index(pin) for pin in chip.usi[4:]))
        self._rx_pins, self._tx_pins = ([self.names.index(u[k]) for u in chip.usarts] for k in (1, 2))
        self.mem = bytearray(chip.ram_end + 1)              # registers, I/O, SRAM
        self.flash = bytearray(b"\xFF" * chip.flash)
        self.eeprom = bytearray(b"\xFF" * chip.eeprom)
        self.flags: list = [0, 0, 0, chip.ram_end, 0]       # C, H, Z N V S, stack pointer, T; see `flag_bits`
        # An output changed since the last look at the inputs; events; ports with pins that a timer drives; TIFR0..5 are watched.
        self.state = [0, 1, 0] + [0] * len(chip.timer_flags)
        self.lockstep = False
        # The digital nets of a live session (`pyvsm.live.wiring.Port`): devices on them answer at once.
        self.link = None
        self.linked: frozenset[int] = frozenset()           # pins on a net with a device
        self.prompt: frozenset[int] = frozenset()           # those that need no look at the circuit
        self.cycles = self.now = 0
        self.pc = 0
        self.vcc = 5.0
        self.adc_volts = [0.0] * len(chip.adc)
        self.aref = 0.0                                     # volts at the reference pin, where the chip has one
        self.average_above: float | None = None             # Hz; faster PWM outputs report their duty cycle, no edges
        self.averaged: dict[int, float] = {}
        self.sent = [bytearray() for _ in self._usarts]
        self.arriving: list[deque[int]] = [deque() for _ in self._usarts]
        self.pin_events: list[tuple[int, int, int]] = []    # (cycle, pin, state)
        self.pin_codes = [FLOATING] * len(self.names)
        self.external = dict.fromkeys(self.pin_registers, 0)
        self.notes: dict[str, str] = {}
        self.watchdog_resets = 0
        self.breakpoints: frozenset[int] = frozenset()
        self.stopped_at: int | None = None
        self.stopped = False                                # the last run ended at a breakpoint or a watch
        # For a debugger. `skip` None: a breakpoint does not stop the first instruction of a run. An address:
        # only the instruction there is passed, once. `watch(address)` True stops before an instruction.
        self.skip: int | None = None
        self.watch = None
        self.interrupt_depth = 0                            # relative: translated code does not count RETI
        self.reset_pin_low = False
        self.effects = 0                                    # counts everything that is not a repetition of itself
        self.interrupt_count = 0
        self._decoded: list = [None] * chip.words
        self._handlers = {name[3:]: getattr(self, name) for name in dir(self) if name.startswith("op_")}
        self.timers: list[Timer] = []
        self._timer_of_pin: dict[int, list] = {}            # an output of the ATmega2560 has two timers
        self._usi_pins = self._usi_open = frozenset()
        self.formats = [0x06] * len(self._units)            # UCSRnC
        self.timers = [(Timer1x5 if spec.kind == "x5" else Timer)(self, spec, tuple(self.names.index(p) for p in spec.pins))
                       for spec in chip.timer_specs]
        for timer in self.timers:
            for channel, pin in enumerate(timer.pins):
                self._timer_of_pin.setdefault(pin, []).append((timer, channel))
        self._timer_at = {address: timer for timer in self.timers for address in timer.registers if address != self._gtccr}
        self._timer_flags = {flags: [t for t in self.timers if t.flags == flags] for flags in chip.timer_flags}
        self.counters = {t.cnt: t.number for t in self.timers if t.number in (0, 2) and not t.wide}     # for translated code
        numbered = {timer.number: timer for timer in self.timers}
        self._capturer = numbered.get(1) if numbered.get(1) and numbered[1].icr >= 0 else None
        self._sources = {name: (numbered[number], numbered[number].tov if k < 0 else numbered[number].ocf[k]) for name, number, k in
                         (("T0A", 0, 0), ("T0V", 0, -1), ("T0B", 0, 1), ("T1B", 1, 1), ("T1V", 1, -1))
                         if number in numbered and len(numbered[number].ocf) > k}
        self._writers = self._make_writers()
        self._acks = self._make_acknowledgements()
        self._listeners = self._make_listeners(numbered)
        self._drop_translations()
        self.reset(1)

    def _make_listeners(self, numbered: dict) -> dict[int, tuple]:
        """What reacts to the levels of each port: pin change interrupts, external ones, timer clocks, captures."""
        chip, out = self.chip, {base: ([], [], [], []) for base in self.pin_registers}
        for pins, (register, _, flags, flag) in zip(chip.changes, chip.change_groups):
            shifts: dict = {}
            for bit, pin in enumerate(pins):
                if pin:
                    base, at = chip.ports[pin[1]][0], int(pin[2])
                    shifts[base, bit - at] = shifts.get((base, bit - at), 0) | 1 << at
            for (base, shift), mask in shifts.items():
                out[base][0].append((flags, flag, mask, shift, register))
        for n, (pin, (_, flags, flag, sense, shift, edge)) in enumerate(zip(chip.external, chip.interrupts)):
            if pin:                                         # edge only: one sense bit, falling or rising
                out[chip.ports[pin[1]][0]][1].append((int(pin[2]), flags, flag, sense, shift, 1 if edge else 3, 2 if edge else 0, n == 0))
        for kind, pins in ((2, chip.clocks), (3, chip.captures)):
            for pin, number in pins.items():
                out[chip.ports[pin[1]][0]][kind].append((int(pin[2]), numbered[number]))
        return out

    def _make_acknowledgements(self) -> dict[int, tuple]:
        """Vector: (flag register, the bits that the hardware clears when the interrupt begins, timers to schedule)."""
        chip, io, at, out = self.chip, self.chip.io, self._numbers, {}
        for n, (_, flags, flag, _, _, _) in enumerate(chip.interrupts):
            if f"INT{n}" in at:
                out[at[f"INT{n}"]] = flags, flag, ()
        for k, (_, _, flags, flag) in enumerate(chip.change_groups):
            if f"PCINT{k}" in at:
                out[at[f"PCINT{k}"]] = flags, flag, ()
        for timer in self.timers:
            for bit, name in ((timer.icf, "CAPT"), *zip(timer.ocf, ("COMPA", "COMPB", "COMPC")), (timer.tov, "OVF")):
                vector = at.get(f"TIMER{timer.number}_{name}")
                if vector is not None:
                    out[vector] = timer.flags, bit, tuple(self._timer_flags[timer.flags])
        for k, unit in enumerate(self._units):
            out[at[f"USART{k}_TX"]] = unit[0], 0x40, ()     # of a USART only "transmission complete"
        for name, flags, clear in (("SPI", io.spsr, 0xC0), ("ADC", io.adcsra, 0x10), ("ANALOG_COMP", io.acsr, 0x10)):
            if name in at:
                out[at[name]] = flags, clear, ()
        return out

    @property
    def uart_tx(self) -> bytearray:
        return self.sent[0] if self.sent else bytearray()      # an ATtiny may have no USART

    @property
    def uart_rx(self) -> deque:
        return self.arriving[0] if self.arriving else deque()

    # --------------------------------------------------------------- lifecycle
    def load_file(self, path: str | Path) -> None:
        flash, eeprom = load_image(path, self.chip)
        self.load_flash(flash)
        for address, value in eeprom.items():
            self.eeprom[address % len(self.eeprom)] = value

    def load_flash(self, image: bytes, origin: int = 0) -> None:
        self.flash[:] = b"\xFF" * len(self.flash)
        self.flash[origin:origin + len(image)] = image
        self._program_changed()
        self.reset(1)

    def _program_changed(self) -> None:
        self._decoded[:] = [None] * len(self._decoded)
        self._drop_translations()

    def _drop_translations(self) -> None:
        self.blocks: dict = {}
        self._context = None
        self._heat: dict[int, int] = {}

    def set_breakpoints(self, addresses) -> None:
        """Byte addresses. A run stops before the instruction there, except for its first instruction."""
        self.breakpoints = frozenset(addresses)
        self._drop_translations()

    def reset(self, cause: int = 1) -> None:
        """Reset the chip; the clock goes on. `cause` is a bit of MCUSR: 1 power-on, 2 pin, 8 watchdog."""
        m = self.mem
        previous = 0 if cause == 1 else m[self._mcusr]
        self.now = self.cycles
        for timer in self.timers:
            timer.run(self.now)
        m[0x20:self.ram_start] = bytes(self.ram_start - 0x20)
        if cause == 1:                                      # any other reset keeps the registers and the SRAM
            m[:] = bytes(len(m))
        m[self._mcusr] = previous | cause
        if self._twsr >= 0:
            m[self._twsr], m[self._twdr], m[self.chip.io.twar] = 0xF8, 0xFF, 0xFE
        for n, unit in enumerate(self._units):
            m[unit[0]] = 0x20
            self.formats[n] = 0x06
            if unit[2] != unit[4]:
                m[unit[2]] = 0x06
        self._shared_read = -2
        avr_usi.reset(self)
        self.flags[:] = [0, 0, 0, 0 if self.chip.sp_zero else self.ram_end, 0]
        self.iflag, self.defer, self.irq, self.stall = 0, False, 0, 0
        self.sleeping = 0                                   # 0 awake, 1 CPU stopped, 2 all clocks stopped
        self.pc = 0
        self.due = 0
        self._adc_done = self._ee_done = self._spi_done = self._twi_done = self._spm_done = NEVER
        count = len(self._usarts)
        self._tx_done, self._rx_at, self._rx_from = [NEVER] * count, [NEVER] * count, [self.now] * count
        self._tx_next: list[int | None] = [None] * count
        self._tx_level = [1] * count
        self._future: deque[tuple[int, int, int]] = deque()
        self._ee_open = self._wdt_open = self._spm_open = -1
        self._adc_first, self._adc_lock, self._adc_result, self._adc_flag = True, False, 0, 0
        self._adc_origin = self.now
        self._capture_temp = 0
        self._spi_out = {}
        self._spi_in = 0xFF
        self._streaming, self._deliver = False, None
        self._twi_state, self._twi_free = 0xF8, 0              # status after the action; end of a stop condition
        self._twi_out: dict[int, int] = {}
        self._twi = I2CController(self._emit_twi, self._sample, *self.chip.twi, self._bus) if self.chip.twi else None
        self.reset_targets()
        self._spm_buffer = bytearray(b"\xFF" * self.chip.page)
        self.wdt_from = self.now
        if cause == 8 and not self.chip.wdt_classic:
            m[self._wdtcsr] = 8                             # stays on until the program turns it off
        for timer in self.timers:
            timer.reset()
        self.state[DIRTY] = 1
        for pin in range(len(self.names)):
            self.drive_changed(pin, self.now)
        for base in self.pin_registers:
            self._levels(base, first=True)

    # ------------------------------------------------------------------- flags
    def flag_bits(self, slot: int) -> int:
        """C, H or Z/N/V/S of SREG. Translated code leaves a recipe instead of the value."""
        value = self.flags[slot]
        if type(value) is tuple:
            value = self.flags[slot] = value[0](*value[1:]) & _SLOT_MASK[slot]
        return value

    @property
    def sreg(self) -> int:
        return self.flag_bits(0) | self.flag_bits(1) | self.flag_bits(2) | self.flags[T] << 6 | self.iflag << 7

    @sreg.setter
    def sreg(self, value: int) -> None:
        self.flags[C], self.flags[H], self.flags[ZNV], self.flags[T] = value & 1, value & 0x20, value & 0x1E, value >> 6 & 1
        self.set_interrupt_flag(value >> 7)

    def set_interrupt_flag(self, value: int) -> None:
        if value and not self.iflag and self.irq:
            self.defer = True                               # one more instruction before the interrupt
            self.state[DIRTY] = 1
        self.iflag = value

    @property
    def sp(self) -> int:
        return self.flags[SP]

    # -------------------------------------------------------------------- pins
    def _drive(self, pin: int):
        """What the chip does to a pin at present: one of the states above, or the duty cycle of a fast PWM."""
        m = self.mem
        if pin == self._reset_pin:
            return PULL_UP                                  # the reset input has a pull-up resistor
        base, bit = self._place[pin]
        mask = 1 << bit
        if pin in self._twi_out and not self._twi_out[pin]:
            return DRIVE_LOW
        if self._spi_slave and pin in self._spi_pins:
            return self._drive_target(pin, base, mask)
        if pin in self._twi_out or pin == self._miso and m[self._spcr] & 0x50 == 0x50:      # released, or an input
            return PULL_UP if m[base + 2] & mask and not m[self._pud] & self._pud_bit else FLOATING
        if pin in self._usi_pins:
            code = avr_usi.drive(self, pin, base, mask)
            if code is not None:
                return code
        if pin in self._tx_pins:
            n = self._tx_pins.index(pin)
            if self._tx_done[n] != NEVER:
                return self.pin_codes[pin]                  # a frame is on its way
            if m[self._units[n][1]] & 8:
                return DRIVE_HIGH if self._tx_level[n] else DRIVE_LOW
        if pin in self._rx_pins and m[self._units[self._rx_pins.index(pin)][1]] & 0x10:
            return PULL_UP if m[base + 2] & mask and not m[self._pud] & self._pud_bit else FLOATING
        if m[base + 1] & mask:
            level = m[base + 2] & mask
            if pin in self._spi_out and m[self._spcr] & 0x50 == 0x50:
                level = self._spi_out[pin]
            elif pin in self._timer_of_pin:
                levels = [timer.level[channel] for timer, channel in self._timer_of_pin[pin] if timer.active[channel]]
                if levels:
                    if pin in self.averaged:
                        return self.averaged[pin]
                    # Two timers on one pin: the port bit chooses between AND and OR.
                    level = levels[0] if len(levels) == 1 else any(levels) if level else all(levels)
            return DRIVE_HIGH if level else DRIVE_LOW
        return PULL_UP if m[base + 2] & mask and not m[self._pud] & self._pud_bit else FLOATING

    def drive_changed(self, pin: int, cycle: int) -> bool:
        code = self._drive(pin) if self.timers else FLOATING
        if code == self.pin_codes[pin]:
            return False
        self.pin_codes[pin] = code
        self.pin_events.append((cycle, pin, code))
        if pin in self.linked:
            self.link.drive(self.names[pin], code, cycle)
        return True

    def waveform(self, pin: int, level: int, cycle: int) -> None:
        """A compare output of a timer switched."""
        base, bit = self._place[pin]
        if pin in self.averaged:
            self._levels(base)
        elif self.mem[base + 1] >> bit & 1 and not (pin == self._mosi and pin in self._spi_out):
            owners = self._timer_of_pin[pin]
            # Where only one of the timers of a pin is connected, its level counts as it is, also for changes planned in bulk.
            alone = len(owners) == 1 or sum(timer.active[channel] for timer, channel in owners) == 1
            code = (DRIVE_HIGH if level else DRIVE_LOW) if alone else self._drive(pin)
            if code != self.pin_codes[pin]:
                self.pin_codes[pin] = code
                self.pin_events.append((cycle, pin, code))
                if pin in self.linked:
                    self.link.drive(self.names[pin], code, cycle)
                changes, external = self._watched_pins
                if self.mem[changes] | self.mem[external] or self._usi_pins:
                    self._levels(base)

    def waveforms(self, pin: int, changes: list[tuple[int, int]]) -> None:
        """Many of them at once, as (cycle, level) with alternating levels."""
        base, bit = self._place[pin]
        if pin in self.averaged:
            self._levels(base)
            return
        if not self.mem[base + 1] >> bit & 1 or pin == self._mosi and pin in self._spi_out:
            return
        changed, external = self._watched_pins
        if self.mem[changed] | self.mem[external] or self._usi_pins or pin in self.linked or len(self._timer_of_pin[pin]) > 1:
            for cycle, level in changes:
                self.waveform(pin, level, cycle)
            return
        self.pin_events += [(cycle, pin, DRIVE_HIGH if level else DRIVE_LOW) for cycle, level in changes]
        self.pin_codes[pin] = self.pin_events[-1][2]
        self._levels(base)

    def average(self, pin: int, duty: float | None) -> None:
        if duty is not None:
            duty = DRIVE_LOW if duty <= 0 else DRIVE_HIGH if duty >= 1 else duty
        if self.averaged.get(pin) != duty:
            if duty is None:
                del self.averaged[pin]
            else:
                self.averaged[pin] = duty
            self.drive_changed(pin, self.now)

    def outputs_changed(self) -> None:
        """Called by a timer: note the ports whose levels change without the program."""
        mask = 0
        for timer in self.timers:
            for pin, active in zip(timer.pins, timer.active):
                if active:
                    mask |= self._port_bit[self._place[pin][0]]
        self.state[2] = mask

    def set_input(self, port: str, value: int) -> None:
        """Levels the circuit puts on a port; interrupts and counters react to the edges."""
        base = self.chip.ports[port][0]
        if self.external[base] != value:
            self.external[base] = value
            self.now = self.cycles
            self._levels(base)

    def set_analog(self, volts: list[float], vcc: float) -> None:
        """Voltages of ADC0, ADC1, ...; those that the package does not have stay at 0 V."""
        self.adc_volts[:len(volts)] = volts
        self.vcc = vcc

    def set_comparator(self, high: bool) -> None:
        """Whether AIN0 is above AIN1."""
        m, acsr = self.mem, self._acsr
        old = m[acsr]
        if old & 0x80 or bool(old & 0x20) == high:
            return
        m[acsr] = old & ~0x20 | high << 5
        mode = old & 3
        if mode == 0 or mode == (3 if high else 2):
            m[acsr] |= 0x10
            self._trigger("AC")
        if old & 4 and self._capturer:
            self._capture(self._capturer, high)
        self.effects += 1
        self.state[DIRTY] = 1

    def hold_reset(self, low: bool) -> None:
        """Level of the reset pin."""
        if low and not self.reset_pin_low:
            self.reset(2)
        self.reset_pin_low = low

    def _levels(self, base: int, first: bool = False) -> None:
        """Update PINx after a change of the outputs or inputs."""
        m = self.mem
        ddr = 0 if first else m[base + 1]
        value = self.external[base] & ~ddr
        for bit in range(8):
            if ddr >> bit & 1:
                pin = self._pin_at.get((base, bit))
                if pin in self.averaged:
                    timer, channel = self._timer_of_pin[pin][0]
                    value |= timer.level[channel] << bit
                elif pin is not None and (pin in self._usi_open and self.pin_codes[pin] == FLOATING
                                          or pin in self._twi_out and self.pin_codes[pin] != DRIVE_LOW):
                    value |= self.external[base] & 1 << bit             # released: the net decides
                else:
                    value |= (pin is not None and self.pin_codes[pin] > 0) << bit
        changed = value ^ m[base]
        if not changed:
            return
        m[base] = value & 0xFF
        self.effects += 1
        if first:
            return
        groups, external, clocks, captures = self._listeners[base]
        for flags, flag, mask, shift, register in groups:
            bits = changed & mask
            if bits and (bits << shift if shift >= 0 else bits >> -shift) & m[register]:
                if not m[flags] & flag:
                    self._trigger("PC")
                m[flags] |= flag
                self.state[DIRTY] = 1
        for bit, flags, flag, sense, shift, both, edge, first_one in external:
            if changed >> bit & 1:
                level, mode = value >> bit & 1, m[sense] >> shift & both | edge
                self.state[DIRTY] = 1
                if mode == 1 or mode == (3 if level else 2):
                    m[flags] |= flag
                    if first_one:
                        self._trigger("INT0")
        for bit, timer in clocks:
            if changed >> bit & 1:
                timer.external_edge(bool(value >> bit & 1))
        for bit, timer in captures:
            if changed >> bit & 1 and not (timer.number == 1 and m[self._acsr] & 4):
                self._capture(timer, bool(value >> bit & 1))
        if self._usi:
            avr_usi.edges(self, base, changed, value)
        if self._target_on:
            self.target_edges(base, changed, value)

    def _capture(self, timer: Timer, rising: bool) -> None:
        m, icr = self.mem, timer.icr
        if bool(m[timer.clock_register] & 0x40) == rising and not timer.icr_top:
            timer.run(self.now)
            m[icr], m[icr + 1] = timer.counter & 0xFF, timer.counter >> 8
            if not m[timer.flags] & timer.icf and timer.number == 1:
                self._trigger("T1C")
            m[timer.flags] |= timer.icf
            self.state[DIRTY] = 1

    # ---------------------------------------------------------- I/O registers
    def io_read(self, address: int) -> int:
        """Read a volatile register or a PINx register at cycle `now`."""
        m = self.mem
        if address in self.pin_registers:
            if self.state[SYNC]:
                raise _SyncNeeded
            if self.state[2] & self._port_bit[address]:
                for timer in self.timers:
                    if timer.switching:
                        timer.run(self.now)
                self._levels(address)
            return m[address]
        timers = self._timer_flags.get(address)
        if timers:
            for timer in timers:
                if timer.watch != timer.bits:
                    timer.run(self.now)
                    timer.watch = timer.bits                # from now on the flags count as events
                    self.state[timer.slot] = self.state[DIRTY] = 1
                    timer.schedule()
            return m[address]
        timer = self._timer_at.get(address)
        if timer:
            if address == timer.icr:
                self.effects += 1
                return m[address]
            value = timer.read(self.now)
            if timer.wide:
                m[address + 1] = value >> 8
            return value & 0xFF
        self.effects += 1
        if address == self._adcl:
            self._adc_lock = True
        elif address == self._adch:
            self._adc_lock = False
        elif address == self._spdr:
            m[self._spsr] &= 0x3F
            self.state[DIRTY] = 1
        else:
            for n, unit in enumerate(self._units):
                if address == unit[5]:
                    if m[unit[0]] & 0x80:
                        m[unit[0]] &= 0x63
                        self.state[DIRTY] = 1
                        self._schedule_rx(n)
                elif address == unit[2] == unit[4]:         # UBRRH; UCSRC if read again right after
                    again, self._shared_read = self.now - self._shared_read <= 1, self.now
                    if again:
                        self._shared_read = -2
                        return self.formats[n] | 0x80
        return m[address]

    def io_write(self, address: int, value: int) -> None:
        """Write any I/O register at cycle `now` (the end of the instruction)."""
        writer = self._writers.get(address)
        if writer is None:
            if address in self.plain:
                if self.mem[address] != value:
                    self.effects += 1
                self.mem[address] = value
            return                                          # reserved or read-only
        writer(address, value)

    def _make_writers(self) -> dict:
        chip, io = self.chip, self.chip.io
        w = {a: self._write_port for a in chip.port_registers}
        w.update({a: self._write_flags for a in chip.flag_registers})
        w.update({a: self._write_control for a in (*chip.control, *chip.extra)})
        w.update({SPL: self._write_special, SPH: self._write_special, SREG: self._write_special, io.eecr: self._write_eecr,
                  io.gtccr: self._write_gtccr, io.spcr: self._write_spi, io.spsr: self._write_spi, io.spdr: self._write_spi,
                  io.twsr: self._write_twsr, io.acsr: self._write_acsr, io.mcusr: self._write_mcusr, io.spmcsr: self._write_spmcsr,
                  io.wdtcsr: self._write_wdt, io.adcsra: self._write_adcsra, io.twcr: self._write_twi})
        for timer in self.timers:
            w[timer.mask] = self._write_control
            w.update({a: self._write_timer for a in timer.registers if a != io.gtccr})
        for unit in self._units:
            a, b, c, low, high, data = unit
            w.update({a: self._write_ucsra, b: self._write_ucsrb, data: self._write_udr, low: self._write_control})
            if c == high:
                w[c] = self._write_shared
            else:
                w[c], w[high] = self._write_format, self._write_control
        if self._usi:
            w.update({a: self._write_usi for a in self._usi[:3]})
        if chip.pll >= 0:
            w[chip.pll] = self._write_pll
        w.update({a: self._write_unsupported for a in chip.unsupported})
        w.pop(-1, None)
        return w

    def _write_unsupported(self, address: int, value: int) -> None:
        """A register of a unit that is missing: kept, and said so."""
        if value and self.mem[address] != value:
            key, text = self.chip.unsupported[address]
            self.notes[key] = text
            self.effects += 1
        self.mem[address] = value

    def _write_pll(self, address: int, value: int) -> None:
        """PLLCSR; the PLL is in lock at once."""
        for timer in self.timers:
            timer.run(self.now)
        old, new = self.mem[address], value & 0xFE | value >> 1 & 1
        if old == new:
            return
        self.mem[address] = new
        for timer in self.timers:
            if timer.kind == "x5":
                timer.select_clock()
        self._changed()

    def _write_usi(self, address: int, value: int) -> None:
        avr_usi.write(self, address, value)

    def _ask_circuit(self) -> None:
        raise _SyncNeeded

    @property
    def sync_writes(self) -> tuple[int, ...]:
        """Registers whose writing may sample a pin, so that translated code looks at the circuit first."""
        return (self._adcsra, self._usi[0]) if self._usi else (self._adcsra,)

    def _write_format(self, address: int, value: int) -> None:
        """UCSRnC."""
        n = next(k for k, unit in enumerate(self._units) if unit[2] == address)
        if value & 0xC0:
            self.notes["UMSEL"] = "the synchronous modes of the USART are not simulated"
        self.formats[n] = value
        if self.mem[address] != value:
            self.mem[address] = value
            self._changed()

    def _write_shared(self, address: int, value: int) -> None:
        """UCSRC and UBRRH of the ATmega8, 16 and 32: bit 7 says which of the two is written."""
        n = next(k for k, unit in enumerate(self._units) if unit[2] == address)
        if value & 0x80:
            if value & 0x40:
                self.notes["UMSEL"] = "the synchronous modes of the USART are not simulated"
            self.formats[n] = value & 0x7F
        else:
            self.mem[address] = value & 0x0F
        self._changed()

    def _changed(self) -> None:
        self.effects += 1
        self.state[DIRTY] = 1

    def _write_special(self, address: int, value: int) -> None:
        if address == SREG:
            self.sreg = value
        else:
            sp = self.flags[SP]
            self.flags[SP] = (sp & 0xFF00 | value) if address == SPL else (sp & 0xFF | (value & self.chip.stack_mask) << 8)

    def _write_port(self, address: int, value: int) -> None:
        m = self.mem
        base = self.chip.port_registers[address]
        if address == base:                                 # a one written to PINx toggles PORTx
            if not self._pin_toggle:
                return
            value ^= m[base + 2]
            address = base + 2
        value &= self.chip.port_masks[base]
        old = m[address]
        if old == value:
            return
        for timer in self.timers:
            if timer.switching:
                timer.run(self.now)
        m[address] = value
        self.effects += 1
        if address == base + 1 and self._reset_pin >= 0:
            where, bit = self._place[self._reset_pin]
            if where == base and value >> bit & 1:
                self.notes["RESET"] = f"{self.chip.reset} is the reset input; its use as a port pin (fuse RSTDISBL) is not simulated"
        moved = False
        for bit in range(8):
            if (old ^ value) >> bit & 1:
                pin = self._pin_at[base, bit]
                moved |= self.drive_changed(pin, self.now) and pin not in self.prompt
        if moved and self.lockstep:
            self.state[SYNC] = 1
        self._levels(base)

    def _write_flags(self, address: int, value: int) -> None:
        """Interrupt flags are cleared by writing ones."""
        timers = self._timer_flags.get(address, ())
        for timer in timers:
            timer.run(self.now)
        if self.mem[address] & value:
            self.mem[address] &= ~value
            self._changed()
            for timer in timers:
                timer.schedule()

    def _write_control(self, address: int, value: int) -> None:
        m = self.mem
        value &= self.chip.extra.get(address, 0xFF)
        if m[address] == value:
            return
        if address == self.chip.io.clkpr and value & 15:
            self.notes["CLKPR"] = "the clock prescaler CLKPR is not simulated; set the clock of the part instead"
        if address == self.chip.io.assr and value & (0x08 if self.chip.sp_zero else 0x20):
            self.notes["ASSR"] = "Timer2 with its own crystal (AS2) is not simulated; it runs from the CPU clock"
        timers = [t for t in self.timers if t.mask == address]
        for timer in timers:
            timer.run(self.now)
        m[address] = value
        for timer in timers:
            timer.schedule()
        if address == self._pud:
            for pin in range(len(self.names)):
                self.drive_changed(pin, self.now)
        if address == self.chip.adts[0]:
            self._watch_trigger()
        self._changed()

    def _write_timer(self, address: int, value: int) -> None:
        m = self.mem
        timer = self._timer_at[address]
        spec = timer.spec
        if timer.wide and (address == timer.cnt or address - 1 == timer.cnt or address - 1 == timer.icr or address == timer.icr
                           or address in timer.compare or address - 1 in timer.compare):
            if address & 1:                             # 16-bit registers: the high byte waits in TEMP
                self._capture_temp = value
                return
            word = self._capture_temp << 8 | value
            if address != timer.cnt and m[address] | m[address + 1] << 8 == word or address == timer.icr and not timer.icr_top:
                return
            timer.run(self.now)
            if address == timer.cnt:
                timer.set_counter(word)
            m[address], m[address + 1] = value, word >> 8
            if address != timer.cnt:
                timer.configure()
            self._changed()
            return
        if address == timer.cnt:
            timer.run(self.now)
            timer.set_counter(value)
            self._changed()
            return
        forced = []
        if address == spec.force:
            forced = [k for k, bit in enumerate(spec.force_bits) if value & bit]
            value &= spec.keep
        if m[address] == value and not forced:
            return
        timer.run(self.now)
        clock = address == timer.clock_register and (m[address] ^ value) & (15 if spec.kind == "x5" else 7)
        if spec.kind == "x5":
            clock = address == timer.control and (m[address] ^ value) & 15
        m[address] = value
        timer.configure()
        if clock:
            timer.select_clock()
        for channel in forced:
            timer.force(channel)
        self._changed()

    def _write_gtccr(self, address: int, value: int) -> None:
        """The prescaler control: GTCCR, or SFIOR of the ATmega8, 16 and 32 with further bits."""
        for timer in self.timers:
            if value & timer.psr:
                timer.thaw(self.now)
                timer.reset_prescaler(self.now)
                if value & 0x80 and not self.chip.sp_zero:      # TSM: stop until it is cleared
                    timer.freeze(self.now)
            elif timer.frozen_at is not None and not value & 0x80:
                timer.thaw(self.now)
        if not value & 0x80:
            for timer in self.timers:
                timer.thaw(self.now)
        m = self.mem
        if self.chip.sp_zero:                                   # SFIOR
            m[address] = value & 0xFC
            for pin in range(len(self.names)):
                self.drive_changed(pin, self.now)
            self._watch_trigger()
        elif self.chip.pll >= 0 and self.timers[-1].kind == "x5":   # the ATtiny85 has Timer1 channel B here too
            timer = self.timers[-1]
            timer.run(self.now)
            m[address] = value & 0x70 | (value & 0x83 if value & 0x80 else 0)
            timer.configure()
            for channel, bit in enumerate(timer.spec.force_bits):
                if value & bit:
                    timer.force(channel)
        else:
            m[address] = value & 0x83 if value & 0x80 else 0
        self._changed()

    # ------------------------------------------------------------------- USART
    def _bit_cycles(self, n: int = 0) -> int:
        m, unit = self.mem, self._units[n]
        step = 8 if m[unit[0]] & 2 else 16
        return ((m[unit[4]] & 15) << 8 | m[unit[3]]) * step + step

    def _data_bits(self, n: int = 0) -> int:
        size = self.formats[n] >> 1 & 3
        return 9 if self.mem[self._units[n][1]] & 4 and size == 3 else 5 + size

    def _frame_bits(self, n: int) -> int:
        control = self.formats[n]
        return 1 + self._data_bits(n) + (control >> 5 & 1) + 1 + (control >> 3 & 1)

    def _write_ucsra(self, address: int, value: int) -> None:
        m = self.mem
        new = m[address] & (0xBC if value & 0x40 else 0xFC) | value & 3
        if new != m[address]:
            m[address] = new
            self._changed()

    def _write_ucsrb(self, address: int, value: int) -> None:
        m, n = self.mem, next(k for k, unit in enumerate(self._units) if unit[1] == address)
        base = self._usarts[n]
        value = value & ~2 | m[address] & 2
        if m[address] == value:
            return
        old, m[address] = m[address], value
        if old & 0x10 and not value & 0x10:
            m[base] &= 0x63
            self._rx_at[n] = NEVER
        self._schedule_rx(n)
        self.drive_changed(self._rx_pins[n], self.now)
        self.drive_changed(self._tx_pins[n], self.now)
        self._changed()

    def _write_udr(self, address: int, value: int) -> None:
        m, n = self.mem, next(k for k, unit in enumerate(self._units) if unit[5] == address)
        base, control = self._units[n][:2]
        if not m[control] & 8:
            return
        self._changed()
        value |= (m[control] & 1) << 8
        if self._tx_done[n] == NEVER:
            self._start_frame(n, value, self.now)
        else:
            self._tx_next[n] = value
            m[base] &= ~0x20

    def _start_frame(self, n: int, value: int, at: int) -> None:
        bit, pin = self._bit_cycles(n), self._tx_pins[n]
        data = [value >> k & 1 for k in range(self._data_bits(n))]
        levels = [0, *data]
        if self.formats[n] & 0x20:
            levels.append(sum(data) + (self.formats[n] >> 4 & 1) & 1)
        levels.append(1)
        for k, level in enumerate(levels):
            if level != self._tx_level[n]:
                self._tx_level[n] = level
                self._future.append((at + k * bit, pin, DRIVE_HIGH if level else DRIVE_LOW))
                if pin in self.linked:
                    self.link.drive(self.names[pin], DRIVE_HIGH if level else DRIVE_LOW, at + k * bit)
        self._tx_done[n] = at + self._frame_bits(n) * bit
        self.sent[n].append(value & 0xFF)

    def send_uart(self, data: bytes, n: int = 0) -> int:
        """Bytes from outside for the receiver of a USART. Bit 8 is the ninth data bit, bit 9 a wrong parity."""
        if not self.arriving[n]:
            self._rx_from[n] = max(self._rx_from[n], self.cycles)
        self.arriving[n].extend(data)
        self.now = self.cycles
        self._schedule_rx(n)
        self.state[DIRTY] = 1
        return len(data)

    def _schedule_rx(self, n: int) -> None:
        """Bytes arrive back to back, but never faster than the program takes them."""
        m, base = self.mem, self._usarts[n]
        if self.arriving[n] and self._rx_at[n] == NEVER and m[self._units[n][1]] & 0x10 and not m[base] & 0x80:
            self._rx_at[n] = max(self._rx_from[n] + self._frame_bits(n) * self._bit_cycles(n), self.now)

    # --------------------------------------------------------------------- ADC
    def _adc_clock(self) -> int:
        return (2, 2, 4, 8, 16, 32, 64, 128)[self.mem[self._adcsra] & 7]

    def _write_adcsra(self, address: int, value: int) -> None:
        m = self.mem
        old = m[self._adcsra]
        if value & 0x40 and not old & 0x40 and value & 0x80 and self.state[SYNC]:
            raise _SyncNeeded
        flag = old & 0x10 & ~value
        if old & 0x40:
            value |= 0x40                                   # a conversion cannot be stopped by a zero
        new = value & ~0x10 | flag
        if new == old:
            return
        self._changed()
        m[address] = new
        if not new & 0x80:
            m[address] &= ~0x40
            self._adc_done, self._adc_first = NEVER, True
        elif not old & 0x80:
            self._adc_origin = self.now
        if new & 0x80 and new & 0x40 and not (old & 0x40 and old & 0x80):
            self._start_conversion(self.now)
        self._watch_trigger()

    def _start_conversion(self, at: int, triggered: bool = False) -> None:
        m, chip, clock = self.mem, self.chip, self._adc_clock()
        m[self._adcsra] |= 0x40
        select = m[self._admux]
        channel = select & chip.mux_mask
        key = select >> 6 | (4 if select & chip.reference_bit else 0)
        reference = chip.references.get(key, self.vcc)          # AREF of the megaAVR chips is not a pin of the schematic part
        if key == 1 and chip.aref:
            reference = self.aref
        if chip.mux5 and m[self._adcsrb] & chip.mux5:
            channel += 32
        if channel & ~32 < chip.single and (channel < 32 or chip.mux5):
            volts = self.adc_volts[channel & 7 | channel >> 2 & 8]
        else:
            volts = chip.channels.get(channel, 0.0)
            if channel not in chip.channels and chip.differential:
                self.notes["ADC"] = "the differential channels of the ADC are not simulated"
        self._adc_result = max(0, min(1023, int(volts * 1024 / reference))) if reference > 0 else 0
        begin = at if triggered else self._adc_origin + -(-(at - self._adc_origin) // clock) * clock
        length = 25 if self._adc_first else 13
        self._adc_done = begin + length * clock + (clock // 2 if triggered else 0)
        self._adc_first = False

    def _finish_conversion(self) -> None:
        m, at, control = self.mem, self._adc_done, self._adcsra
        self._adc_done = NEVER
        if not self._adc_lock:
            register, bit = self.chip.adlar
            result = self._adc_result << 6 if m[register] & bit else self._adc_result
            m[self._adcl], m[self._adch] = result & 0xFF, result >> 8
        m[control] = m[control] & ~0x40 | 0x10
        self.effects += 1
        if self._trigger_source() == "free":
            self._start_conversion(at)

    def _trigger_source(self) -> str | None:
        """What starts conversions on its own, or None."""
        m, at = self.mem, self._adcsra
        if at < 0 or m[at] & 0xA0 != 0xA0:
            return None
        register, shift = self.chip.adts
        return self.chip.triggers.get(m[register] >> shift & self.chip.trigger_mask if register >= 0 else 0)

    def _watch_trigger(self) -> None:
        """Flags of a timer that start conversions are events, even without an interrupt."""
        source = self._sources.get(self._trigger_source())
        self._trigger_flag = None
        if source:
            timer, bit = source
            timer.watch |= bit
            timer.schedule()
            self._trigger_flag = (timer.flags, bit)
        self._adc_flag = bool(self._trigger_flag and self.mem[self._trigger_flag[0]] & self._trigger_flag[1])

    _trigger_flag = None

    def _trigger(self, source: str) -> None:
        at = self._adcsra
        if at >= 0 and self.mem[at] & 0xE0 == 0xA0 and self._trigger_source() == source:
            self._start_conversion(self.now, True)
            self.state[DIRTY] = 1

    # ------------------------------------------------------ other peripherals
    def _write_eecr(self, address: int, value: int) -> None:
        m, chip = self.mem, self.chip
        at = (m[self._eearh] << 8 | m[self._eearl]) % len(self.eeprom)
        old = m[address]
        m[address] = old & 2 | value & chip.eeprom_control | (old & 4)
        if value & 1 and not old & 2:
            m[self._eedr] = self.eeprom[at]
            self.stall += 4
        if value & 2 and not old & 2 and self.now <= self._ee_open:
            mode = m[address] >> 4 & 3
            self.eeprom[at] = m[self._eedr] if mode == 0 else 0xFF if mode == 1 else self.eeprom[at] & m[self._eedr]
            m[address] = m[address] & ~4 | 2
            self._ee_done = self.now + round((chip.eeprom_time if mode == 0 else 1.8e-3) * self.clock_hz)
            self.stall += 2
        elif value & 4 and not value & 2:
            m[address] |= 4
            self._ee_open = self.now + 6
        self._changed()

    def _write_acsr(self, address: int, value: int) -> None:
        old = self.mem[address]
        new = value & 0xCF | old & 0x20 | old & 0x10 & ~value
        if new != old:
            self.mem[address] = new
            self._changed()

    def _write_mcusr(self, address: int, value: int) -> None:
        """Reset flags are only cleared. The ATmega8, 16 and 32 keep further bits here, among them ISC2."""
        old = self.mem[address]
        new = old & value
        if self.chip.sp_zero:
            new = new & 0x0F | value & 0xF0
        if old != new:
            self.mem[address] = new
            self.effects += 1

    def _write_wdt(self, address: int, value: int) -> None:
        m, classic = self.mem, self.chip.wdt_classic
        old = m[address]
        if classic:
            value &= 0x1F                                   # no interrupt, no fourth prescaler bit
        new = old & 0x80 & ~value | value & 0x40
        if self.now <= self._wdt_open:
            new |= value & 0x2F
        elif classic:
            new |= old & 0x08 | value & 0x0F
        else:
            new |= old & 0x2F | value & 8
        if m[self._mcusr] & 8 and not classic:
            new |= 8
        if value & 0x18 == 0x18:
            self._wdt_open = self.now + 4
        elif new != old:
            self._wdt_open = -1
        if value & 0x10:
            new = new & ~0x27 | old & 0x27                  # with WDCE set the prescaler is not written
        if (new ^ old) & 0x7F:
            if not old & 0x48:
                self.wdt_from = self.now
            m[address] = new
            self._changed()
        elif new != old:
            m[address] = new
            self._changed()

    def _wdt_period(self) -> int:
        control = self.mem[self._wdtcsr]
        return round((2048 << min(9, control >> 2 & 8 | control & 7)) * self.clock_hz / 128e3)

    def _write_spi(self, address: int, value: int) -> None:
        m = self.mem
        control, status = self._spcr, self._spsr
        if address == status:
            value = m[status] & 0xC0 | value & 1
        if address == self._spdr:
            self._changed()
            if self._spi_slave:
                self.spi_target_write(value)
                return
            if m[control] & 0x50 != 0x50:
                m[address] = value
                return
            if self._spi_done != NEVER:
                m[status] |= 0x40
                return
            half = (2, 8, 32, 64)[m[control] & 3] // (2 if m[status] & 1 else 1)
            self._spi_in, _ = shift_spi(self._emit_spi, self._sample, self.chip.spi, value, self.now, half,
                                        polarity=m[control] >> 3 & 1, phase=m[control] >> 2 & 1, lsb_first=bool(m[control] & 0x20),
                                        direct=self._spi_direct)
            m[status] &= 0x3F
            self._spi_done = self.now + 16 * half
            self._streaming = True                          # worth asking whether the next ones can go together
            return
        if m[address] != value:
            m[address] = value
            self._changed()
            if address == control:
                self._spi_out = {self._sck: value >> 3 & 1, self._mosi: 1} if value & 0x50 == 0x50 else {}
                for pin in (self._sck, self._mosi, self._miso):
                    self.drive_changed(pin, self.now)
                self.setup_targets()

    def _emit_spi(self, name: str, level: int, cycle: int) -> None:
        pin = self._sck if name == self.chip.spi[0] else self._mosi
        if self._spi_out.get(pin) != level:
            self._spi_out[pin] = level
            base, bit = self._place[pin]
            if self.mem[base + 1] >> bit & 1:
                code = DRIVE_HIGH if level else DRIVE_LOW
                self._future.append((cycle, pin, code))
                if self.link is not None:
                    self.link.drive(name, code, cycle)

    def _emit_twi(self, name: str, level: int, cycle: int) -> None:
        pin = self._scl if name == self.chip.twi[0] else self._sda
        if self._twi_out.get(pin) != level:
            self._twi_out[pin] = level
            code = self._drive(pin)
            self._future.append((cycle, pin, code))
            if self.link is not None:
                self.link.drive(name, code, cycle)

    def _bus(self):
        """Whole bytes instead of edges while nobody looks at the bus."""
        return self.link.i2c(*self.chip.twi) if self.link is not None else None

    def _spi_direct(self, value, bits, polarity, phase, cycle):
        return self.link.spi(self.chip.spi, value, bits, polarity, phase, cycle) if self.link is not None else None

    def _sample(self, name: str) -> bool:
        """Level of an input pin, with the answer of a device to the edge just sent."""
        level = self.link.level(name) if self.link is not None else None
        base, bit = self.chip.ports[name[1]][0], int(name[2])
        return bool(self.external[base] >> bit & 1) if level is None else level

    def _write_twsr(self, address: int, value: int) -> None:
        self.mem[address] = self.mem[address] & 0xF8 | value & 3     # the prescaler
        self.effects += 1

    def _write_twi(self, address: int, value: int) -> None:
        """The two-wire interface: the controller here, the target in `avr_targets.py`."""
        m, twi, control, status = self.mem, self._twi, self._twcr, self._twsr
        self._changed()
        old, m[control] = m[control], value & 0x75 | m[control] & 0x80 & ~value
        if not value & 4:                                   # TWEN off: the pins belong to the port again
            twi.active, self._twi_done, m[status] = False, NEVER, m[status] & 3 | 0xF8
            self._tw.reset()
            self._tw_role = self._twi_retry = None
            self.setup_targets()
            if self._twi_out:
                self._twi_out = {}
                for pin in (self._scl, self._sda):
                    self.drive_changed(pin, self.now)
            return
        if not old & 4:
            self._twi_out = {self._scl: 1, self._sda: 1}
            for pin in (self._scl, self._sda):
                self.drive_changed(pin, self.now)
        self.setup_targets()
        if self.twi_target_write(value):
            return
        if not value & 0x80 or self._twi_done != NEVER:
            return
        half = max(1, (16 + 2 * m[self._twbr] * 4 ** (m[status] & 3)) // 2)
        state, at = m[status] & 0xF8, max(self.now, self._twi_free)
        if value & 0x10:                                    # stop condition; no interrupt follows
            m[control] &= ~0x10
            m[status] = m[status] & 3 | 0xF8
            if twi.active:
                at = self._twi_free = twi.stop(at, half)
            if not value & 0x20:
                return
        if value & 0x20 or state in (0x08, 0x10, 0x18, 0x20, 0x28, 0x30, 0x40, 0x50):
            at = self.twi_wait(value, at, half)             # a target may stretch the clock
            if at is None:
                return
        if value & 0x20:
            again = twi.active
            end = twi.start(at, half)
            if end is None:
                self.notes["TWI"] = "I2C: SCL or SDA stays low. The bus needs a pull-up resistor on both lines"
                return                                      # like the chip: it waits for a free bus
            self.notes.pop("TWI", None)
            state, at = (0x10 if again else 0x08), end
        elif state in (0x40, 0x50):
            m[self._twdr], at = twi.read(at, half)
            at = twi.acknowledge(bool(value & 0x40), at, half)
            state = 0x50 if value & 0x40 else 0x58
        elif state in (0x08, 0x10, 0x18, 0x20, 0x28, 0x30):
            reading = state in (0x08, 0x10) and m[self._twdr] & 1
            result, at = twi.write(m[self._twdr], at, half)
            if result == "lost":
                state = 0x38
            elif reading:
                state = 0x40 if result == "ack" else 0x48
            else:
                state = (0x18 if state in (0x08, 0x10) else 0x28) + (0 if result == "ack" else 8)
        else:
            return
        self._twi_state, self._twi_done = state, at

    def _write_spmcsr(self, address: int, value: int) -> None:
        self.mem[address] = value & 0x9F | self.mem[address] & 0x40
        self._spm_open = self.now + 4 if value & 1 else -1
        self._changed()

    # ------------------------------------------------------------------ events
    def _refresh(self) -> None:
        """Handle everything that is due, find the next event and the pending interrupt."""
        m, state = self.mem, self.state
        state[DIRTY] = 0
        if self.stall:
            self.cycles += self.stall
            self.stall = 0
        now = self.now = self.cycles
        if self._later.queue:
            self.target_events(now)
        if self._twi_retry is not None and self._twi_retry[0] <= now:
            value, self._twi_retry = self._twi_retry[1], None
            self._write_twi(self._twcr, value)
        for timer in self.timers:
            if timer.due <= now:
                timer.run(now)
                timer.schedule()
        if self._trigger_flag:
            flag = bool(m[self._trigger_flag[0]] & self._trigger_flag[1])
            if flag and not self._adc_flag and m[self._adcsra] & 0xE0 == 0xA0:
                self._start_conversion(now, True)
            self._adc_flag = flag
        if self._adc_done <= now:
            self._finish_conversion()
        for n, unit in enumerate(self._units):
            if self._tx_done[n] <= now:
                base = unit[0]
                at, self._tx_done[n] = self._tx_done[n], NEVER
                m[base] |= 0x20
                self.effects += 1
                if self._tx_next[n] is not None:
                    value, self._tx_next[n] = self._tx_next[n], None
                    self._start_frame(n, value, at)
                else:
                    m[base] |= 0x40
            if self._rx_at[n] <= now:
                base, control, data = unit[0], unit[1], unit[5]
                value, self._rx_from[n], self._rx_at[n] = self.arriving[n].popleft(), self._rx_at[n], NEVER
                m[data] = value & 0xFF
                m[base] = m[base] & ~4 | 0x80 | (value >> 9 & 1) << 2
                m[control] = m[control] & ~2 | (value >> 8 & 1) << 1
                self.effects += 1
        if self._ee_done <= now:
            self._ee_done = NEVER
            m[self._eecr] &= ~6
            self.effects += 1
        if self._spi_done <= now:
            self._spi_done = NEVER
            m[self._spdr], self._spi_in = self._spi_in if self.link is not None else 0xFF if m[self._place[self._miso][0]] >> self._place[self._miso][1] & 1 else 0, 0xFF
            m[self._spsr] |= 0x80
            self.effects += 1
        if self._twi_done <= now:
            self._twi_done = NEVER
            m[self._twsr] = m[self._twsr] & 3 | self._twi_state
            m[self._twcr] |= 0x80
            self.effects += 1
        if self._spm_done <= now:
            self._spm_done = NEVER
            m[self._spmcsr] &= ~0x1F
            self.effects += 1
        due = min(self._adc_done, self._ee_done, self._spi_done, self._twi_done, self._spm_done, *self._tx_done, *self._rx_at,
                  *[timer.due for timer in self.timers])
        if self._later.queue or self._twi_retry is not None:
            due = min(due, self._later.end, self._twi_retry[0] if self._twi_retry else NEVER)
        control = m[self._wdtcsr]
        if control & 0x48:
            end = self.wdt_from + self._wdt_period()
            if end <= now:
                self.wdt_from = now
                self.effects += 1
                if control & 0x40:
                    m[self._wdtcsr] |= 0x80
                else:
                    self.watchdog_resets += 1
                    self.reset(8)
                    state[DIRTY] = 0
                    due = NEVER
                end = now + self._wdt_period()
            due = min(due, end)
        if self.link is not None:
            due = min(due, self.link.poll(now))
        self.due = due
        self.irq = self._pending()

    def _pending(self) -> int:
        """Number of the interrupt with the highest priority that is enabled and requested."""
        m = self.mem
        if m[self._int_enable]:
            for number, enable, flags, bit, sense, shift, place, at in self._levelled:
                if m[enable] & bit:
                    if m[flags] & bit or not m[sense] >> shift & 3 and not m[place] >> at & 1:
                        return number
        for number, flags, enable, mask, wanted, bits in self._requests:
            if enable:
                active = m[flags] & m[enable] & mask
                if active:
                    for bit, number in bits:
                        if active & bit:
                            return number
            elif m[flags] & mask == wanted:
                return number
        return 0

    def _acknowledge(self, number: int) -> None:
        """Clear the flag of an interrupt that begins, where the hardware does so."""
        m, found = self.mem, self._acks.get(number)
        if found:
            flags, clear, timers = found
            m[flags] &= ~clear
            for timer in timers:
                timer.schedule()
        elif number == self._numbers.get("WDT"):
            m[self._wdtcsr] &= 0x3F if m[self._wdtcsr] & 8 else 0x7F    # with a reset enabled too, the next timeout resets

    def _enter_interrupt(self) -> None:
        m, number = self.mem, self.irq
        if self.sleeping:
            self._wake()
        self._acknowledge(number)
        self._push_word(self.pc)
        self.iflag = 0
        self.interrupt_depth += 1
        register, mask = self.chip.ivsel
        self.pc = self.chip.vector_words * number + (self.chip.boot if m[register] & mask else 0)
        self.cycles += 5 if self.chip.big else 4
        self.interrupt_count += 1
        self.effects += 1
        self.state[DIRTY] = 1

    def _sleep(self) -> None:
        m = self.mem
        register, enable, bits, modes = self.chip.sleep
        value = m[register]
        if not value & enable:
            return
        mode = modes[sum((value >> bit & 1) << k for k, bit in enumerate(bits))]
        self.effects += 1
        self.state[DIRTY] = 1
        self.sleeping = 1 if mode in ("idle", "adc") else 2
        if mode == "adc" and self._adcsra >= 0 and m[self._adcsra] & 0xC0 == 0x80 and not self.state[SYNC]:
            self._start_conversion(self.now)                # ADC noise reduction starts a conversion
        if self.sleeping == 2:
            # Start-up time of the oscillator; the standby modes keep it running.
            self._startup, self._slept_at = 6 if mode == "standby" else self.chip.startup, self.now
            for timer in self.timers:
                timer.freeze(self.now)

    def _wake(self) -> None:
        deep, self.sleeping = self.sleeping == 2, 0
        self.cycles += 4
        if deep:
            self.cycles += self._startup
            for timer in self.timers:
                timer.thaw(self.cycles)

    # ---------------------------------------------------------------- run loop
    def run_until(self, target: int) -> int:
        """Run to cycle `target` (the instruction that reaches it is completed). Returns the cycle.

        It returns earlier when an input is read after an output changed (`lockstep`), and at a
        breakpoint, which is then in `stopped_at`.
        """
        self.stopped_at, self.stopped = None, False
        state, first = self.state, self.skip is None
        while True:
            if self.reset_pin_low:
                self.cycles = max(self.cycles, target)
                break
            if state[DIRTY] or self.cycles >= self.due:
                self._refresh()
            if self.irq and self.iflag and not self.defer:
                if self.cycles >= target:
                    break
                self._enter_interrupt()
                continue
            if self.cycles >= target:
                break
            limit = min(target, self.due)
            if self.sleeping:
                self.cycles = max(self.cycles, limit)
                continue
            passing = self.skip is not None and self.pc * 2 == self.skip
            if self.skip is not None:
                first = passing
            if self.watch is not None:
                if not passing and self.watch(self.pc * 2):
                    self.stopped_at = self.pc * 2
                    break
            elif self.breakpoints and not first and self.pc * 2 in self.breakpoints:
                self.stopped_at = self.pc * 2
                break
            before = self.cycles
            try:
                if self.defer:
                    self.defer = False
                    self._interpret()
                    state[DIRTY] = 1
                elif self.watch is not None:
                    self._interpret()
                else:
                    self._execute(limit, first)
            except _SyncNeeded:
                break
            finally:
                if passing and self.cycles != before:
                    self.skip = -1                          # the instruction has run
            first = False
            if self.stopped_at is not None:
                break
        if self.stopped_at is not None:
            self.stopped = True
            if self.skip is not None:
                self.skip = self.stopped_at
        self.now = self.cycles
        for timer in self.timers:
            if timer.switching:
                timer.run(self.cycles)
        return self.cycles

    def _execute(self, limit: int, first: bool = True) -> None:
        """Run until `limit` or until an event has to be handled."""
        context = self.accelerator()
        if context:
            return self.run_native(context, limit, first)
        state, blocks, heat, decoded = self.state, self.blocks, self._heat, self._decoded
        translating, breakpoints = self.translate, self.breakpoints
        cycle, pc = self.cycles, self.pc
        count, take = 0, 2
        seen_pc, seen = -1, None
        jumped = True
        while cycle < limit:
            if jumped:
                # A state that repeats itself without any side effect repeats until the next event.
                if pc == seen_pc:
                    if self.effects == seen[1] and self.flags == seen[2] and self.mem == seen[3] and self.iflag == seen[4]:
                        period = cycle - seen[0]
                        repeats = (limit - cycle) // period
                        if repeats > 0:
                            if self.wdt_from >= seen[0]:
                                self.wdt_from += repeats * period
                            cycle += repeats * period
                        seen_pc = -1
                        if cycle >= limit:
                            break
                count += 1
                if count == take:
                    take *= 2
                    seen_pc, seen = pc, (cycle, self.effects, self.flags[:], self.mem[:], self.iflag)
                    if count >= 64 and translating and blocks.get(pc):
                        # A sample of where the time goes.
                        visits = heat[pc] = heat.get(pc, 0) + 1
                        if visits == self.hot + 3:
                            from .avr_translate import translate
                            blocks[pc] = translate(self, pc, True)
                if breakpoints and not first and pc * 2 in breakpoints:
                    self.stopped_at = pc * 2
                    break
                block = blocks.get(pc)
                if block is None:
                    if translating:
                        visits = heat[pc] = heat.get(pc, 0) + 1
                        if visits == self.hot:
                            from .avr_translate import translate
                            block = blocks[pc] = translate(self, pc)
                if block:
                    target, after = block(cycle, limit)
                    if after != cycle:
                        pc, cycle, first = target, after, False
                        if state[DIRTY]:
                            break
                        continue
            elif breakpoints and not first and pc * 2 in breakpoints:
                self.stopped_at = pc * 2
                break
            first = False
            self.pc, self.cycles = pc, cycle
            entry = decoded[pc] or self._decode(pc)
            entry[0](*entry[1])
            jumped = self.pc != entry[2]
            pc, cycle = self.pc, self.cycles
            if state[DIRTY] or self.sleeping:
                break
        self.pc, self.cycles = pc, cycle

    # ------------------------------------------------------ the compiled library
    def accelerator(self):
        """The compiled core for this one, or None; `translate = False` asks for the interpreter alone."""
        if not (self.native and self.translate):
            return None
        context = self._context
        if context is None or context is not False and not context.fits(self):
            context = self._context = accelerated.context(self) or False
        return context or None

    def register_kinds(self) -> tuple[bytearray, bytearray, array]:
        """What the library may do itself with each address below the SRAM: for reads, for writes, and a mask."""
        chip, size = self.chip, accelerated.IO_SPACE
        readers, writers, masks = bytearray(size), bytearray(size), array("H", bytes(2 * size))
        for a in range(self.ram_start):
            writer = self._writers.get(a)
            if a in self.pin_registers:
                readers[a], masks[a] = accelerated.PIN, self._port_bit[a]
            elif a not in self.volatile:
                readers[a] = accelerated.MEMORY
            if a < 0x20 or writer is None:
                writers[a] = accelerated.MEMORY if a < 0x20 or a in self.plain else accelerated.IGNORED
            elif a in chip.port_registers and a not in self.pin_registers:      # what is there already changes nothing
                writers[a], masks[a] = accelerated.SAME, chip.port_masks[chip.port_registers[a]]
            elif writer == self._write_control:
                writers[a], masks[a] = accelerated.SAME, chip.extra.get(a, 0xFF)
        for a, kind in ((SPL, accelerated.STACK_LOW), (SPH, accelerated.STACK_HIGH), (SREG, accelerated.STATUS)):
            readers[a] = writers[a] = kind
        if self._spdr >= 0:
            readers[self._spdr] = writers[self._spdr] = accelerated.SPI_DATA
        return readers, writers, masks

    def run_native(self, context, limit: int, first: bool) -> None:
        """``_execute`` with the compiled library.

        It runs what it can and asks for each access to a peripheral; the CPU state stays over there meanwhile, only the
        cycle counter is brought up to date. The interpreter does the rest."""
        state, go = self.state, context.go
        if state[DIRTY]:                                    # events are waiting: one instruction, as the interpreter does
            limit = min(limit, self.cycles + 1)
        context.store(self, limit, first)
        self._stream(context)
        while True:
            why = go()
            if self._deliver is not None and why != accelerated.DECODE:
                limit = self._streamed(context, limit, why)
                if why == accelerated.QUEUE and not state[DIRTY]:
                    continue
            if why == accelerated.STORE or why == accelerated.LOAD:
                effects, value = self.effects, 0
                self.cycles = context.cycles()
                self.now, address, written = context.access()
                try:
                    if why == accelerated.LOAD:
                        value = self.io_read(address)
                    elif address == self._wdtcsr:
                        self.wdt_from = context.watchdog()
                        self.io_write(address, written)
                        context.watchdog(self.wdt_from)
                    else:
                        self.io_write(address, written)
                except BaseException:
                    context.load(self)                      # the state is that before the instruction
                    raise
                context.reply(self, value, state[DIRTY], self.effects != effects)
            elif why == accelerated.DECODE:
                context.decode(self)
            else:
                context.load(self)
                if why == accelerated.LIMIT or why == accelerated.QUEUE:
                    return
                if why == accelerated.BREAK:
                    self.stopped_at = self.pc * 2
                    return
                self._interpret()
                if state[DIRTY] or self.sleeping or self.cycles >= limit:
                    return
                context.store(self, limit, False)

    def _stream(self, context) -> None:
        """Let the library queue the bytes of the SPI, if the devices that get them only listen."""
        if not self._streaming or self._spi_done != NEVER:
            return
        m, offer = self.mem, getattr(self.link, "spi_stream", None)
        control = m[self._spcr]
        found = offer and control & 0xF0 == 0x50 and offer(self.chip.spi, control >> 3 & 1, control >> 2 & 1)
        self._streaming = bool(found)
        if found:
            self._spi_in, self._deliver = found
            context.stream(self, 16 * ((2, 8, 32, 64)[control & 3] // (2 if m[self._spsr] & 1 else 1)), self._spi_in)

    def _streamed(self, context, limit: int, why: int) -> int:
        """Hand over what was queued, before anything else happens. Returns the limit of the run."""
        data, begin = context.queued()
        if data:
            self.cycles = self.now = context.cycles()
            self._deliver(data, begin)
        if why != accelerated.QUEUE or self.state[DIRTY]:
            self._deliver = None
            self._spi_done = context.end_stream(limit)
            self.due = min(self.due, self._spi_done)
            limit = min(limit, self._spi_done)
        return limit

    def step(self) -> int:
        """Execute one instruction or enter one interrupt; returns the cycles it took."""
        before = self.cycles
        if self.state[DIRTY] or self.cycles >= self.due:
            self._refresh()
        if self.irq and self.iflag and not self.defer:
            self._enter_interrupt()
        elif self.sleeping:
            self.cycles = max(self.cycles + 1, min(self.due, self.cycles + 1000))
        else:
            self.defer = False
            self._interpret()
        if self.state[DIRTY] or self.cycles >= self.due:
            self._refresh()
        return self.cycles - before

    def run_cycles(self, count: int) -> int:
        before = self.cycles
        return self.run_until(before + count) - before

    def take_events(self) -> list[tuple[int, int, int]]:
        """Pin changes up to the present cycle in order of time: (cycle, pin index, state)."""
        if self._future:                                    # the units plan independently of each other
            self._future = deque(sorted(self._future, key=lambda event: event[0]))
        while self._future and self._future[0][0] <= self.cycles:
            event = self._future.popleft()
            if self.pin_codes[event[1]] != event[2]:
                self.pin_codes[event[1]] = event[2]
                self.pin_events.append(event)
        events = sorted(self.pin_events, key=lambda event: event[0])
        self.pin_events.clear()
        return events

    def synchronised(self) -> None:
        """The circuit knows every pin change; inputs may be read again."""
        self.state[SYNC] = 0

    # ------------------------------------------------------------- interpreter
    def instruction(self, pc: int) -> tuple:
        """(name, a, b, c, words) of the instruction at a word address, see `avr_decode`."""
        flash = self.flash
        op = flash[2 * pc] | flash[2 * pc + 1] << 8
        after = 2 * pc + 2 & 2 * self.word_mask + 1
        found = decode(op, flash[after] | flash[after + 1] << 8, pc, self.chip.words)
        if found[0] in self.chip.missing or found[0][:4] == "ELPM" and self.chip.flash <= 0x10000 or found[0] in ("EIJMP", "EICALL") and not self.chip.big:
            return ILLEGAL
        return found

    def _decode(self, pc: int):
        name, a, b, c, words = self.instruction(pc)
        if name == "ILLEGAL":
            entry = (self.op_ILLEGAL, (self.flash[2 * pc] | self.flash[2 * pc + 1] << 8, pc), -1)
        elif name in ("LD", "ST"):
            entry = (self._handlers[name], (a, *b, c), pc + 1)
        else:
            entry = (self._handlers[name], (a, b), pc + words)
        self._decoded[pc] = entry
        return entry

    def _interpret(self) -> None:
        entry = self._decoded[self.pc] or self._decode(self.pc)
        entry[0](*entry[1])

    def _next(self, cycles: int = 1, words: int = 1) -> None:
        self.cycles += cycles
        self.pc = self.pc + words & self.word_mask

    def _skip(self, condition) -> None:
        if condition:
            at = 2 * (self.pc + 1 & self.word_mask)
            words = 2 if is_two_words(self.flash[at] | self.flash[at + 1] << 8) else 1
            self._next(1 + words, 1 + words)
        else:
            self._next()

    def read_data(self, address: int, cycles: int = 1) -> int:
        """Data space read by an instruction of `cycles` cycles that begins now."""
        if address >= self.ram_start:
            if address > self.ram_end:
                self.notes["SRAM"] = f"the program reads the data address 0x{address:04X} beyond the SRAM"
                return 0
            return self.mem[address]
        if address in self.volatile or address in self.pin_registers:
            self.now = self.cycles + cycles - 1
            return self.io_read(address)
        if SPL <= address <= SREG:
            return self.sreg if address == SREG else self.flags[SP] >> (8 if address == SPH else 0) & 0xFF
        return self.mem[address]

    def write_data(self, address: int, value: int, cycles: int = 1) -> None:
        if address >= self.ram_start:
            if address > self.ram_end:
                self.notes["SRAM"] = f"the program writes the data address 0x{address:04X} beyond the SRAM"
                return
            self.mem[address] = value
        elif address < 0x20:
            self.mem[address] = value
        else:
            self.now = self.cycles + cycles
            self.io_write(address, value)

    def _push(self, value: int) -> None:
        sp = self.flags[SP]
        if self.ram_start <= sp <= self.ram_end:
            self.mem[sp] = value
        elif sp < self.ram_start:
            raise AVRError(f"stack overflow: the stack pointer is 0x{sp:04X} (PC 0x{2 * self.pc:04X})")
        self.flags[SP] = sp - 1 & 0xFFFF

    def _pop(self) -> int:
        sp = self.flags[SP] = self.flags[SP] + 1 & 0xFFFF
        return self.mem[sp] if sp <= self.ram_end else 0

    def _push_word(self, value: int) -> None:
        """A return address."""
        self._push(value & 0xFF)
        self._push(value >> 8 & 0xFF)
        if self.chip.big:
            self._push(value >> 16)

    def _result(self, r: int, carry: int, half: int, overflow: int) -> None:
        n = r >> 7
        f = self.flags
        f[C], f[H], f[ZNV] = carry, half, (0 if r else 2) | n << 2 | overflow << 3 | (n ^ overflow) << 4

    def _logic(self, d: int, r: int) -> None:
        self.mem[d] = r
        self.flags[ZNV] = (0 if r else 2) | (0x14 if r & 0x80 else 0)
        self._next()

    def _add(self, d: int, y: int, carry: int) -> None:
        x = self.mem[d]
        t = x + y + carry
        r = self.mem[d] = t & 0xFF
        self._result(r, t >> 8, (x ^ y ^ t) << 1 & 0x20, (x ^ t) & (y ^ t) & 0x80 and 1)
        self._next()

    def _subtract(self, x: int, y: int, carry: int, chained: bool) -> int:
        t = x - y - carry
        r = t & 0xFF
        zero = self.flag_bits(ZNV) & 2
        self._result(r, t >> 8 & 1, (x ^ y ^ t) << 1 & 0x20, (x ^ y) & (x ^ t) & 0x80 and 1)
        if chained and not zero:
            self.flags[ZNV] &= ~2
        self._next()
        return r

    def op_ILLEGAL(self, op, pc):
        raise AVRError(f"illegal instruction 0x{op:04X} at 0x{2 * pc:04X}")

    def op_NOP(self, a, b): self._next()
    def op_ADD(self, d, r): self._add(d, self.mem[r], 0)
    def op_ADC(self, d, r): self._add(d, self.mem[r], self.flag_bits(C))
    def op_SUB(self, d, r): self.mem[d] = self._subtract(self.mem[d], self.mem[r], 0, False)
    def op_SUBI(self, d, k): self.mem[d] = self._subtract(self.mem[d], k, 0, False)
    def op_SBC(self, d, r): self.mem[d] = self._subtract(self.mem[d], self.mem[r], self.flag_bits(C), True)
    def op_SBCI(self, d, k): self.mem[d] = self._subtract(self.mem[d], k, self.flag_bits(C), True)
    def op_CP(self, d, r): self._subtract(self.mem[d], self.mem[r], 0, False)
    def op_CPI(self, d, k): self._subtract(self.mem[d], k, 0, False)
    def op_CPC(self, d, r): self._subtract(self.mem[d], self.mem[r], self.flag_bits(C), True)
    def op_NEG(self, d, _): self.mem[d] = self._subtract(0, self.mem[d], 0, False)
    def op_AND(self, d, r): self._logic(d, self.mem[d] & self.mem[r])
    def op_ANDI(self, d, k): self._logic(d, self.mem[d] & k)
    def op_OR(self, d, r): self._logic(d, self.mem[d] | self.mem[r])
    def op_ORI(self, d, k): self._logic(d, self.mem[d] | k)
    def op_EOR(self, d, r): self._logic(d, self.mem[d] ^ self.mem[r])

    def op_COM(self, d, _):
        self.flags[C] = 1
        self._logic(d, 0xFF - self.mem[d])

    def _count(self, d, r, special):
        self.mem[d] = r
        n, v = r >> 7, r == special
        self.flags[ZNV] = (0 if r else 2) | n << 2 | v << 3 | (n ^ v) << 4
        self._next()

    def op_INC(self, d, _): self._count(d, self.mem[d] + 1 & 0xFF, 0x80)
    def op_DEC(self, d, _): self._count(d, self.mem[d] - 1 & 0xFF, 0x7F)

    def _shift(self, d, r):
        carry = self.mem[d] & 1
        self.mem[d] = r
        n = r >> 7
        self.flags[C], self.flags[ZNV] = carry, (0 if r else 2) | n << 2 | (n ^ carry) << 3 | carry << 4
        self._next()

    def op_LSR(self, d, _): self._shift(d, self.mem[d] >> 1)
    def op_ROR(self, d, _): self._shift(d, self.mem[d] >> 1 | self.flag_bits(C) << 7)
    def op_ASR(self, d, _): self._shift(d, self.mem[d] >> 1 | self.mem[d] & 0x80)

    def op_SWAP(self, d, _):
        self.mem[d] = self.mem[d] >> 4 | self.mem[d] << 4 & 0xF0
        self._next()

    def op_MOV(self, d, r):
        self.mem[d] = self.mem[r]
        self._next()

    def op_MOVW(self, d, r):
        self.mem[d:d + 2] = self.mem[r:r + 2]
        self._next()

    def op_LDI(self, d, k):
        self.mem[d] = k
        self._next()

    def _wide(self, d, t, overflow):
        r = t & 0xFFFF
        self.mem[d], self.mem[d + 1] = r & 0xFF, r >> 8
        n = r >> 15
        self.flags[C], self.flags[ZNV] = t >> 16 & 1, (0 if r else 2) | n << 2 | overflow << 3 | (n ^ overflow) << 4
        self._next(2)

    def op_ADIW(self, d, k):
        w = self.mem[d] | self.mem[d + 1] << 8
        self._wide(d, w + k, (~w & w + k) >> 15 & 1)

    def op_SBIW(self, d, k):
        w = self.mem[d] | self.mem[d + 1] << 8
        self._wide(d, w - k, (w & ~(w - k)) >> 15 & 1)

    def _product(self, p, fractional=False):
        p &= 0xFFFF
        carry = p >> 15
        if fractional:
            p = p << 1 & 0xFFFF
        self.mem[0], self.mem[1] = p & 0xFF, p >> 8
        self.flags[ZNV] = self.flag_bits(ZNV) & ~2 | (0 if p else 2)
        self.flags[C] = carry
        self._next(2)

    def _s(self, r):
        return (self.mem[r] ^ 0x80) - 0x80

    def op_MUL(self, d, r): self._product(self.mem[d] * self.mem[r])
    def op_MULS(self, d, r): self._product(self._s(d) * self._s(r))
    def op_MULSU(self, d, r): self._product(self._s(d) * self.mem[r])
    def op_FMUL(self, d, r): self._product(self.mem[d] * self.mem[r], True)
    def op_FMULS(self, d, r): self._product(self._s(d) * self._s(r), True)
    def op_FMULSU(self, d, r): self._product(self._s(d) * self.mem[r], True)

    def op_IN(self, d, address):
        self.mem[d] = self.read_data(address)
        self._next()

    def op_OUT(self, r, address):
        self.write_data(address, self.mem[r])
        self._next()

    def op_LDS(self, d, address):
        self.mem[d] = self.read_data(address, 2)
        self._next(2, 2)

    def op_STS(self, r, address):
        self.write_data(address, self.mem[r], 2)
        self._next(2, 2)

    def op_SBI(self, address, bit):
        # Only this bit is written: other flags and toggles are not touched.
        single = address in self.flag_registers or address in self.pin_registers
        self.write_data(address, 1 << bit if single else self.read_data(address, 2) | 1 << bit, 2)
        self._next(2)

    def op_CBI(self, address, bit):
        if address not in self.flag_registers and address not in self.pin_registers:
            self.write_data(address, self.read_data(address, 2) & ~(1 << bit), 2)
        self._next(2)

    def op_SBIC(self, address, bit): self._skip(not self.read_data(address) >> bit & 1)
    def op_SBIS(self, address, bit): self._skip(self.read_data(address) >> bit & 1)
    def op_SBRC(self, r, bit): self._skip(not self.mem[r] >> bit & 1)
    def op_SBRS(self, r, bit): self._skip(self.mem[r] >> bit & 1)
    def op_CPSE(self, d, r): self._skip(self.mem[d] == self.mem[r])

    def _pointer(self, register, step, q):
        m = self.mem
        address = m[register] | m[register + 1] << 8
        if step:
            after = address + step & 0xFFFF
            return after if step < 0 else address, after
        return address + q & 0xFFFF, None

    def op_LD(self, d, register, step, q):
        address, after = self._pointer(register, step, q)
        value = self.read_data(address, 2)
        if after is not None:
            self.mem[register], self.mem[register + 1] = after & 0xFF, after >> 8
        self.mem[d] = value
        self._next(2)

    def op_ST(self, r, register, step, q):
        address, after = self._pointer(register, step, q)
        self.write_data(address, self.mem[r], 2)
        if after is not None:
            self.mem[register], self.mem[register + 1] = after & 0xFF, after >> 8
        self._next(2)

    def op_LPM(self, d, step):
        m = self.mem
        z = m[30] | m[31] << 8
        value = self.flash[z & len(self.flash) - 1]
        if step:
            m[30], m[31] = z + 1 & 0xFF, z + 1 >> 8 & 0xFF
        m[d] = value
        self._next(3)

    def op_LPM0(self, a, b): self.op_LPM(0, 0)

    def op_ELPM(self, d, step):
        m = self.mem
        z = m[RAMPZ] << 16 | m[31] << 8 | m[30]
        value = self.flash[z & len(self.flash) - 1]
        if step:
            z += 1
            m[30], m[31] = z & 0xFF, z >> 8 & 0xFF
            self.write_data(RAMPZ, z >> 16, 3)
        m[d] = value
        self._next(3)

    def op_ELPM0(self, a, b): self.op_ELPM(0, 0)

    def op_SPM(self, a, b):
        m, control = self.mem, self.mem[SPMCSR]
        size = self.chip.page
        z = m[RAMPZ] << 16 | m[31] << 8 | m[30]
        self.now = self.cycles + 1
        if self.pc >= self.chip.boot and control & 1 and self.now <= self._spm_open:        # boot section only
            page, command = z & len(self.flash) - size, control & 0x1F
            if command == 1:
                self._spm_buffer[z & size - 2:(z & size - 2) + 2] = m[0:2]
                m[SPMCSR] &= ~0x1F
            elif command in (3, 5):
                if command == 3:
                    self.flash[page:page + size] = b"\xFF" * size
                else:
                    self.flash[page:page + size] = bytes(x & y for x, y in zip(self.flash[page:page + size], self._spm_buffer))
                    self._spm_buffer[:] = b"\xFF" * size
                self._spm_done = self.now + round(4e-3 * self.clock_hz)
                self._program_changed()
            else:
                m[SPMCSR] &= ~0x1F
            self._changed()
        self._next()

    def op_PUSH(self, r, _):
        self._push(self.mem[r])
        self._next(2)

    def op_POP(self, d, _):
        self.mem[d] = self._pop()
        self._next(2)

    def _jump(self, target, cycles):
        self.pc = target & self.word_mask
        self.cycles += cycles

    def _call(self, target, cycles, words=1):
        self._push_word(self.pc + words & self.word_mask)
        self._jump(target, cycles + self.chip.big)

    def op_RJMP(self, target, _): self._jump(target, 2)
    def op_JMP(self, target, _): self._jump(target, 3)
    def op_IJMP(self, a, b): self._jump(self.mem[30] | self.mem[31] << 8, 2)
    def op_RCALL(self, target, _): self._call(target, 3)
    def op_CALL(self, target, _): self._call(target, 4, 2)
    def op_ICALL(self, a, b): self._call(self.mem[30] | self.mem[31] << 8, 3)
    def op_EIJMP(self, a, b): self._jump(self.mem[EIND] << 16 | self.mem[31] << 8 | self.mem[30], 2)
    def op_EICALL(self, a, b): self._call(self.mem[EIND] << 16 | self.mem[31] << 8 | self.mem[30], 3)

    def op_RET(self, a, b):
        target = 0
        for _ in range(3 if self.chip.big else 2):
            target = target << 8 | self._pop()
        self._jump(target, 5 if self.chip.big else 4)

    def op_RETI(self, a, b):
        self.interrupt_depth -= 1
        self.op_RET(0, 0)
        self.set_interrupt_flag(1)

    def _branch(self, condition, target):
        self._jump(target, 2) if condition else self._next()

    def _bit(self, s):
        return self.sreg >> s & 1

    def op_BRBS(self, s, target): self._branch(self._bit(s), target)
    def op_BRBC(self, s, target): self._branch(not self._bit(s), target)

    def op_BSET(self, s, _):
        self.sreg = self.sreg | 1 << s
        self._next()

    def op_BCLR(self, s, _):
        self.sreg = self.sreg & ~(1 << s)
        self._next()

    def op_BST(self, r, bit):
        self.flags[T] = self.mem[r] >> bit & 1
        self._next()

    def op_BLD(self, d, bit):
        self.mem[d] = self.mem[d] & ~(1 << bit) | self.flags[T] << bit
        self._next()

    def op_SLEEP(self, a, b):
        self._next()
        self.now = self.cycles
        self._sleep()

    def op_WDR(self, a, b):
        self._next()
        self.wdt_from = self.cycles

    def op_BREAK(self, a, b): self._next()

    # -------------------------------------------------------------- inspection
    def registers(self) -> dict[str, int]:
        m = self.mem
        out = {"PC": 2 * self.pc, "SP": self.flags[SP], "SREG": self.sreg}
        out.update({f"R{i}": m[i] for i in range(32)})
        for port, (base, _) in self.chip.ports.items():
            out.update({f"PIN{port}": m[base], f"DDR{port}": m[base + 1], f"PORT{port}": m[base + 2]})
        self.now = self.cycles
        for timer in self.timers:
            timer.run(self.cycles)
            out[f"TCNT{timer.number}"] = timer.counter
        out["CYCLES"] = self.cycles
        return out
