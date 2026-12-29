"""ATmega328P: the complete AVR instruction set with its cycle counts, and the peripherals of the chip.

CPU: every instruction of the ATmega328P, interrupts, sleep modes, self-programming.
Peripherals: ports with external and pin-change interrupts, Timer/Counter 0, 1 and 2 with all
waveform modes, input capture, USART0 with real bit timing on TXD, ADC with auto trigger, analog
comparator, EEPROM, watchdog, reset pin, SPI and TWI as controllers (not as targets). Not modelled: asynchronous Timer2, synchronous USART modes, the clock prescaler CLKPR.

Two engines execute the program. The interpreter in this file is the plain reference. Code that
runs often is translated to Python functions by `avr_translate`; both give the same state at the
same cycle. Loops that wait for something are skipped up to the next event, without a change of
the result: a state that repeats itself keeps repeating until an event happens.

The clock is the CPU clock. Pin changes are recorded with the cycle at which they happen.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
import struct

from .avr_decode import FLASH_WORDS, decode, is_two_words
from .avr_timer import NEVER, Timer
from .serial_units import I2CController, shift_spi

RAM_END = 0x08FF
C, H, ZNV, SP, T = range(5)                 # indexes of AvrCore.flags
SYNC, DIRTY = 0, 1                          # indexes of AvrCore.state
_SLOT_MASK = (0x01, 0x20, 0x1E)
# States of a pin: strong high, pull-up, floating, strong low
DRIVE_HIGH, PULL_UP, FLOATING, DRIVE_LOW = 2, 1, 0, -2

PINB, DDRB, PORTB = 0x23, 0x24, 0x25
PINC, DDRC, PORTC, PIND, DDRD, PORTD = 0x26, 0x27, 0x28, 0x29, 0x2A, 0x2B
TIFR0, TIFR1, TIFR2, PCIFR, EIFR, EIMSK, EECR, EEDR, EEARL, EEARH = 0x35, 0x36, 0x37, 0x3B, 0x3C, 0x3D, 0x3F, 0x40, 0x41, 0x42
GTCCR, SPCR, SPSR, SPDR, ACSR, SMCR, MCUSR, MCUCR, SPMCSR = 0x43, 0x4C, 0x4D, 0x4E, 0x50, 0x53, 0x54, 0x55, 0x57
SPL, SPH, SREG, WDTCSR, CLKPR, PCICR, EICRA, PCMSK0 = 0x5D, 0x5E, 0x5F, 0x60, 0x61, 0x68, 0x69, 0x6B
ADCL, ADCH, ADCSRA, ADCSRB, ADMUX, ICR1L, ASSR = 0x78, 0x79, 0x7A, 0x7B, 0x7C, 0x86, 0xB6
TWSR, TWDR, TWCR, UCSR0A, UCSR0B, UCSR0C, UBRR0L, UBRR0H, UDR0 = 0xB9, 0xBB, 0xBC, 0xC0, 0xC1, 0xC2, 0xC4, 0xC5, 0xC6
_VECTORS = ("RESET", "INT0", "INT1", "PCINT0", "PCINT1", "PCINT2", "WDT", "TIMER2_COMPA", "TIMER2_COMPB", "TIMER2_OVF",
            "TIMER1_CAPT", "TIMER1_COMPA", "TIMER1_COMPB", "TIMER1_OVF", "TIMER0_COMPA", "TIMER0_COMPB", "TIMER0_OVF",
            "SPI", "USART_RX", "USART_UDRE", "USART_TX", "ADC", "EE_READY", "ANALOG_COMP", "TWI", "SPM_READY")
_PORT_MASK = {PINB: 1, PINC: 2, PIND: 4}
_PORT_BASE = {"B": PINB, "C": PINC, "D": PIND}
PIN_NAMES = tuple(f"P{port}{bit}" for port in "BCD" for bit in range(7 if port == "C" else 8))
_PIN_AT = {(base, bit): PIN_NAMES.index(f"P{port}{bit}") for port, base in _PORT_BASE.items() for bit in range(7 if port == "C" else 8)}
_PLACE = {index: place for place, index in _PIN_AT.items()}
PC6, PD0, PD1 = PIN_NAMES.index("PC6"), PIN_NAMES.index("PD0"), PIN_NAMES.index("PD1")
MOSI, MISO, SCK = PIN_NAMES.index("PB3"), PIN_NAMES.index("PB4"), PIN_NAMES.index("PB5")
SDA, SCL = PIN_NAMES.index("PC4"), PIN_NAMES.index("PC5")
# Registers whose reading depends on the cycle or changes something, or that a program may poll.
VOLATILE = frozenset((TIFR0, TIFR1, TIFR2, 0x46, 0x84, 0xB2, ADCL, ADCH, ICR1L, SPDR, UDR0))
PIN_REGISTERS = frozenset((PINB, PINC, PIND))
PORT_REGISTERS = frozenset(range(PINB, PORTD + 1))
# Registers that only store what is written.
PLAIN = frozenset((0x3E, 0x4A, 0x4B, EEDR, EEARL, EEARH, TWDR, 0xB8, 0xBA, 0xBD, 0x66, 0x7E, 0x7F))
# Bits that can be written; reserved registers of the I/O space are absent and read as zero.
_FLAG_REGISTERS = {TIFR0: 7, TIFR1: 0x27, TIFR2: 7, PCIFR: 7, EIFR: 3}


class AVRError(RuntimeError):
    """An illegal instruction or an unusable firmware image."""


class _SyncNeeded(Exception):
    """Internal: an input read must wait for the circuit."""


def load_image(path: str | Path) -> tuple[bytearray, dict[int, int]]:
    """Flash contents (unused bytes are 0xFF) and EEPROM bytes of an Intel HEX or ELF file."""
    data = Path(path).read_bytes()
    flash, eeprom, used = bytearray(b"\xFF" * 32768), {}, 0

    def place(address: int, block: bytes) -> None:
        nonlocal used
        if address + len(block) > 32768:
            raise AVRError(f"{Path(path).name}: the program exceeds the 32768 bytes of flash")
        flash[address:address + len(block)] = block
        used += len(block)

    if data[:4] == b"\x7fELF":
        if len(data) < 52 or data[4:6] != b"\x01\x01" or struct.unpack_from("<H", data, 18)[0] != 83:
            raise AVRError(f"{Path(path).name}: not an AVR ELF file")
        architecture = struct.unpack_from("<I", data, 36)[0] & 0x7F
        if architecture not in (5, 4, 25, 2):
            raise AVRError(f"{Path(path).name}: built for another AVR family (architecture {architecture}), "
                           "use -mmcu=atmega328p")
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


class AvrCore:
    translate = True        # False: interpreter only
    hot = 30                # visits of a jump target before it is translated

    def __init__(self, clock_hz: float = 16e6) -> None:
        self.clock_hz = clock_hz
        self.mem = bytearray(0x900)                         # registers, I/O, SRAM
        self.flash = bytearray(b"\xFF" * 32768)
        self.eeprom = bytearray(b"\xFF" * 1024)
        self.flags: list = [0, 0, 0, RAM_END, 0]            # C, H, Z N V S, stack pointer, T; see `flag_bits`
        # An output changed since the last look at the inputs; events; ports with pins that a timer drives; TIFR0..2 are watched.
        self.state = [0, 1, 0, 0, 0, 0]
        self.lockstep = False
        # The digital nets of a live session (`pyvsm.live.wiring.Port`): devices on them answer at once.
        self.link = None
        self.linked: frozenset[int] = frozenset()           # pins on a net with a device
        self.prompt: frozenset[int] = frozenset()           # those that need no look at the circuit
        self.cycles = self.now = 0
        self.pc = 0
        self.vcc = 5.0
        self.adc_volts = [0.0] * 8
        self.average_above: float | None = None             # Hz; faster PWM outputs report their duty cycle, no edges
        self.averaged: dict[int, float] = {}
        self.uart_tx = bytearray()
        self.uart_rx: deque[int] = deque()
        self.pin_events: list[tuple[int, int, int]] = []    # (cycle, pin, state)
        self.pin_codes = [FLOATING] * len(PIN_NAMES)
        self.external = {PINB: 0, PINC: 0, PIND: 0}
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
        self._decoded: list = [None] * FLASH_WORDS
        self._handlers = {name[3:]: getattr(self, name) for name in dir(self) if name.startswith("op_")}
        self.timers: list[Timer] = []
        self._writers = self._make_writers()
        self.timers = [Timer(self, 0, 0x44, 0x47, 0x6E, TIFR0, (PIN_NAMES.index("PD6"), PIN_NAMES.index("PD5"))),
                       Timer(self, 1, 0x80, 0x88, 0x6F, TIFR1, (PIN_NAMES.index("PB1"), PIN_NAMES.index("PB2"))),
                       Timer(self, 2, 0xB0, 0xB3, 0x70, TIFR2, (PIN_NAMES.index("PB3"), PIN_NAMES.index("PD3")))]
        self._timer_of_pin = {pin: (t, k) for t in self.timers for k, pin in enumerate(t.pins)}
        self._drop_translations()
        self.reset(1)

    # --------------------------------------------------------------- lifecycle
    def load_file(self, path: str | Path) -> None:
        flash, eeprom = load_image(path)
        self.load_flash(flash)
        for address, value in eeprom.items():
            self.eeprom[address & 0x3FF] = value

    def load_flash(self, image: bytes, origin: int = 0) -> None:
        self.flash[:] = b"\xFF" * 32768
        self.flash[origin:origin + len(image)] = image
        self._program_changed()
        self.reset(1)

    def _program_changed(self) -> None:
        self._decoded[:] = [None] * FLASH_WORDS
        self._drop_translations()

    def _drop_translations(self) -> None:
        self.blocks: dict = {}
        self._heat: dict[int, int] = {}

    def set_breakpoints(self, addresses) -> None:
        """Byte addresses. A run stops before the instruction there, except for its first instruction."""
        self.breakpoints = frozenset(addresses)
        self._drop_translations()

    def reset(self, cause: int = 1) -> None:
        """Reset the chip; the clock goes on. `cause` is a bit of MCUSR: 1 power-on, 2 pin, 8 watchdog."""
        m = self.mem
        previous = 0 if cause == 1 else m[MCUSR]
        self.now = self.cycles
        for timer in self.timers:
            timer.run(self.now)
        m[0x20:0x100] = bytes(0xE0)
        if cause == 1:                                      # any other reset keeps the registers and the SRAM
            m[:] = bytes(0x900)
        m[MCUSR] = previous | cause
        m[UCSR0A], m[UCSR0C], m[TWSR], m[TWDR], m[0xBA] = 0x20, 0x06, 0xF8, 0xFF, 0xFE
        self.flags[:] = [0, 0, 0, RAM_END, 0]
        self.iflag, self.defer, self.irq, self.stall = 0, False, 0, 0
        self.sleeping = 0                                   # 0 awake, 1 CPU stopped, 2 all clocks stopped
        self.pc = 0
        self.due = 0
        self._tx_done = self._adc_done = self._ee_done = self._spi_done = self._twi_done = self._spm_done = NEVER
        self._rx_at = NEVER
        self._rx_from = self.now
        self._tx_next: int | None = None
        self._tx_level = 1
        self._future: deque[tuple[int, int, int]] = deque()
        self._ee_open = self._wdt_open = self._spm_open = -1
        self._adc_first, self._adc_lock, self._adc_result, self._adc_flag = True, False, 0, 0
        self._adc_origin = self.now
        self._capture_temp = 0
        self._spi_out = {}
        self._spi_in = 0xFF
        self._twi_state, self._twi_free = 0xF8, 0              # status after the action; end of a stop condition
        self._twi_out: dict[int, int] = {}
        self._twi = I2CController(self._emit_twi, self._sample, "PC5", "PC4", self._bus)
        self._spm_buffer = bytearray(b"\xFF" * 128)
        self.wdt_from = self.now
        if cause == 8:
            m[WDTCSR] = 8                                   # stays on until the program turns it off
        for timer in self.timers:
            timer.reset()
        self.state[DIRTY] = 1
        for pin in range(len(PIN_NAMES)):
            self.drive_changed(pin, self.now)
        for base in (PINB, PINC, PIND):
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
        if pin == PC6:
            return PULL_UP                                  # the reset input has a pull-up resistor
        base, bit = _PLACE[pin]
        mask = 1 << bit
        if pin in self._twi_out and not self._twi_out[pin]:
            return DRIVE_LOW
        if pin in self._twi_out or pin == MISO and m[SPCR] & 0x50 == 0x50:      # released, or an input
            return PULL_UP if m[base + 2] & mask and not m[MCUCR] & 0x10 else FLOATING
        if pin == PD1 and self._tx_done != NEVER:
            return self.pin_codes[pin]                      # a frame is on its way
        if pin == PD1 and m[UCSR0B] & 8:
            return DRIVE_HIGH if self._tx_level else DRIVE_LOW
        if pin == PD0 and m[UCSR0B] & 0x10:
            return PULL_UP if m[PORTD] & 1 and not m[MCUCR] & 0x10 else FLOATING
        if m[base + 1] & mask:
            level = m[base + 2] & mask
            if pin in self._spi_out and m[SPCR] & 0x50 == 0x50:
                level = self._spi_out[pin]
            elif pin in self._timer_of_pin:
                timer, channel = self._timer_of_pin[pin]
                if timer.active[channel]:
                    if pin in self.averaged:
                        return self.averaged[pin]
                    level = timer.level[channel]
            return DRIVE_HIGH if level else DRIVE_LOW
        return PULL_UP if m[base + 2] & mask and not m[MCUCR] & 0x10 else FLOATING

    def drive_changed(self, pin: int, cycle: int) -> bool:
        code = self._drive(pin) if self.timers else FLOATING
        if code == self.pin_codes[pin]:
            return False
        self.pin_codes[pin] = code
        self.pin_events.append((cycle, pin, code))
        if pin in self.linked:
            self.link.drive(PIN_NAMES[pin], code, cycle)
        return True

    def waveform(self, pin: int, level: int, cycle: int) -> None:
        """A compare output of a timer switched."""
        base, bit = _PLACE[pin]
        if pin in self.averaged:
            self._levels(base)
        elif self.mem[base + 1] >> bit & 1 and not (pin == MOSI and MOSI in self._spi_out):
            code = DRIVE_HIGH if level else DRIVE_LOW
            if code != self.pin_codes[pin]:
                self.pin_codes[pin] = code
                self.pin_events.append((cycle, pin, code))
                if pin in self.linked:
                    self.link.drive(PIN_NAMES[pin], code, cycle)
                if self.mem[PCICR] | self.mem[EIMSK]:
                    self._levels(base)

    def waveforms(self, pin: int, changes: list[tuple[int, int]]) -> None:
        """Many of them at once, as (cycle, level) with alternating levels."""
        base, bit = _PLACE[pin]
        if pin in self.averaged:
            self._levels(base)
            return
        if not self.mem[base + 1] >> bit & 1 or pin == MOSI and MOSI in self._spi_out:
            return
        if self.mem[PCICR] | self.mem[EIMSK] or pin in self.linked:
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
            for channel in (0, 1):
                if timer.active[channel]:
                    mask |= _PORT_MASK[_PLACE[timer.pins[channel]][0]]
        self.state[2] = mask

    def set_input(self, port: str, value: int) -> None:
        """Levels the circuit puts on a port; interrupts and counters react to the edges."""
        base = _PORT_BASE[port]
        if self.external[base] != value:
            self.external[base] = value
            self.now = self.cycles
            self._levels(base)

    def set_analog(self, volts: list[float], vcc: float) -> None:
        """Voltages of ADC0..ADC5 (PC0..PC5); ADC6 and ADC7 do not exist in the 28-pin package."""
        self.adc_volts[:len(volts)] = volts
        self.vcc = vcc

    def set_comparator(self, high: bool) -> None:
        """Whether AIN0 (PD6) is above AIN1 (PD7)."""
        m = self.mem
        old = m[ACSR]
        if old & 0x80 or bool(old & 0x20) == high:
            return
        m[ACSR] = old & ~0x20 | high << 5
        mode = old & 3
        if mode == 0 or mode == (3 if high else 2):
            m[ACSR] |= 0x10
            self._trigger(1)
        if old & 4:
            self._capture(high)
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
                pin = _PIN_AT.get((base, bit))
                if pin in self.averaged:
                    timer, channel = self._timer_of_pin[pin]
                    value |= timer.level[channel] << bit
                else:
                    value |= (pin is not None and self.pin_codes[pin] > 0) << bit
        changed = value ^ m[base]
        if not changed:
            return
        m[base] = value & 0xFF
        self.effects += 1
        if first:
            return
        group = {PINB: 0, PINC: 1, PIND: 2}[base]
        if changed & m[PCMSK0 + group]:
            m[PCIFR] |= 1 << group
            self.state[DIRTY] = 1
        if base == PIND:
            for n in (0, 1):
                if changed >> (2 + n) & 1:
                    level, mode = value >> (2 + n) & 1, m[EICRA] >> 2 * n & 3
                    self.state[DIRTY] = 1
                    if mode == 1 or mode == (3 if level else 2):
                        m[EIFR] |= 1 << n
                        if n == 0:
                            self._trigger(2)
                if changed >> (4 + n) & 1:
                    self.timers[n].external_edge(bool(value >> (4 + n) & 1))
        elif base == PINB and changed & 1 and not m[ACSR] & 4:
            self._capture(bool(value & 1))

    def _capture(self, rising: bool) -> None:
        m, timer = self.mem, self.timers[1]
        if bool(m[0x81] & 0x40) == rising and not timer.icr_top:
            timer.run(self.now)
            m[ICR1L], m[ICR1L + 1] = timer.counter & 0xFF, timer.counter >> 8
            if not m[TIFR1] & 0x20:
                self._trigger(7)
            m[TIFR1] |= 0x20
            self.state[DIRTY] = 1

    # ---------------------------------------------------------- I/O registers
    def io_read(self, address: int) -> int:
        """Read a VOLATILE register or a PINx register at cycle `now`."""
        m = self.mem
        if address in PIN_REGISTERS:
            if self.state[SYNC]:
                raise _SyncNeeded
            if self.state[2] & _PORT_MASK[address]:
                for timer in self.timers:
                    if timer.switching:
                        timer.run(self.now)
                self._levels(address)
            return m[address]
        if address in (TIFR0, TIFR1, TIFR2):
            timer = self.timers[address - TIFR0]
            if timer.watch != 0x27:
                timer.run(self.now)
                timer.watch = 0x27                          # from now on the flags count as events
                self.state[3 + timer.number] = self.state[DIRTY] = 1
                timer.schedule()
            return m[address]
        if address in (0x46, 0x84, 0xB2):
            value = self.timers[{0x46: 0, 0x84: 1, 0xB2: 2}[address]].read(self.now)
            if address == 0x84:
                m[0x85] = value >> 8
            return value & 0xFF
        self.effects += 1
        if address == ICR1L:
            return m[ICR1L]
        if address == ADCL:
            self._adc_lock = True
        elif address == ADCH:
            self._adc_lock = False
        elif address == SPDR:
            m[SPSR] &= 0x3F
            self.state[DIRTY] = 1
        elif address == UDR0:
            if m[UCSR0A] & 0x80:
                m[UCSR0A] &= 0x63
                self.state[DIRTY] = 1
                self._schedule_rx()
        return m[address]

    def io_write(self, address: int, value: int) -> None:
        """Write any I/O register at cycle `now` (the end of the instruction)."""
        writer = self._writers.get(address)
        if writer is None:
            if address in PLAIN:
                if self.mem[address] != value:
                    self.effects += 1
                self.mem[address] = value
            return                                          # reserved or read-only
        writer(address, value)

    def _make_writers(self) -> dict:
        w = {a: self._write_port for a in PORT_REGISTERS}
        w.update({a: self._write_flags for a in _FLAG_REGISTERS})
        w.update({a: self._write_control for a in (EIMSK, PCICR, EICRA, PCMSK0, PCMSK0 + 1, PCMSK0 + 2, 0x6E, 0x6F, 0x70, SMCR,
                                                   MCUCR, 0x7E, 0x7F, UCSR0C, UBRR0L, UBRR0H, ADMUX, ADCSRB, CLKPR, ASSR, 0x64)})
        w.update({a: self._write_timer for a in (0x44, 0x45, 0x46, 0x47, 0x48, *range(0x80, 0x8C), 0xB0, 0xB1, 0xB2, 0xB3, 0xB4)})
        w.update({SPL: self._write_special, SPH: self._write_special, SREG: self._write_special, EECR: self._write_eecr,
                  GTCCR: self._write_gtccr, SPCR: self._write_spi, SPSR: self._write_spi, SPDR: self._write_spi,
                  TWSR: self._write_twsr, ACSR: self._write_acsr, MCUSR: self._write_mcusr, SPMCSR: self._write_spmcsr, WDTCSR: self._write_wdt,
                  ADCSRA: self._write_adcsra, TWCR: self._write_twi, UCSR0A: self._write_ucsra, UCSR0B: self._write_ucsrb,
                  UDR0: self._write_udr})
        return w

    def _changed(self) -> None:
        self.effects += 1
        self.state[DIRTY] = 1

    def _write_special(self, address: int, value: int) -> None:
        if address == SREG:
            self.sreg = value
        else:
            sp = self.flags[SP]
            self.flags[SP] = (sp & 0xFF00 | value) if address == SPL else (sp & 0xFF | (value & 0x0F) << 8)

    def _write_port(self, address: int, value: int) -> None:
        m = self.mem
        base = PINB + (address - PINB) // 3 * 3
        if address == base:                                 # a one written to PINx toggles PORTx
            value ^= m[base + 2]
            address = base + 2
        if base == PINC:
            value &= 0x7F
        old = m[address]
        if old == value:
            return
        for timer in self.timers:
            if timer.switching:
                timer.run(self.now)
        m[address] = value
        self.effects += 1
        moved = False
        for bit in range(8):
            if (old ^ value) >> bit & 1:
                pin = _PIN_AT[base, bit]
                moved |= self.drive_changed(pin, self.now) and pin not in self.prompt
        if moved and self.lockstep:
            self.state[SYNC] = 1
        self._levels(base)

    def _write_flags(self, address: int, value: int) -> None:
        """Interrupt flags are cleared by writing ones."""
        if TIFR0 <= address <= TIFR2:
            timer = self.timers[address - TIFR0]
            timer.run(self.now)
        if self.mem[address] & value:
            self.mem[address] &= ~value
            self._changed()
            if TIFR0 <= address <= TIFR2:
                timer.schedule()

    def _write_control(self, address: int, value: int) -> None:
        m = self.mem
        if m[address] == value:
            return
        if address == CLKPR and value & 15:
            self.notes["CLKPR"] = "the clock prescaler CLKPR is not simulated; set the clock of the part instead"
        if address == ASSR and value & 0x20:
            self.notes["ASSR"] = "Timer2 with its own crystal (AS2) is not simulated; it runs from the CPU clock"
        if address == UCSR0C and value & 0xC0:
            self.notes["UMSEL"] = "the synchronous modes of the USART are not simulated"
        timers = [t for t in self.timers if t.mask == address]
        for timer in timers:
            timer.run(self.now)
        m[address] = value
        for timer in timers:
            timer.schedule()
        if address == MCUCR:
            for pin in range(len(PIN_NAMES)):
                self.drive_changed(pin, self.now)
        if address == ADCSRB:
            self._watch_trigger()
        self._changed()

    def _write_timer(self, address: int, value: int) -> None:
        m = self.mem
        timer = self.timers[0 if address < 0x50 else 1 if address < 0x90 else 2]
        offset = address - timer.control
        if timer.wide and address >= 0x84:                  # 16-bit registers: the high byte waits in TEMP
            if address & 1:
                self._capture_temp = value
                return
            word = self._capture_temp << 8 | value
            if address != 0x84 and m[address] | m[address + 1] << 8 == word or address == ICR1L and not timer.icr_top:
                return
            timer.run(self.now)
            if address == 0x84:
                timer.set_counter(word)
            m[address], m[address + 1] = value, word >> 8
            if address != 0x84:
                timer.configure()
            self._changed()
            return
        if offset == 2 and not timer.wide:
            timer.run(self.now)
            timer.set_counter(value)
            self._changed()
            return
        force = value & 0xC0 if offset == (2 if timer.wide else 1) else 0
        if timer.wide and offset == 2:
            value = 0
        elif not timer.wide and offset == 1:
            value &= 0x0F
        if m[address] == value and not force:
            return
        timer.run(self.now)
        clock = offset == 1 and (m[address] ^ value) & 7
        m[address] = value
        timer.configure()
        if clock:
            timer.select_clock()
        for channel in (0, 1):
            if force & (0x80 >> channel):
                timer.force(channel)
        self._changed()

    def _write_gtccr(self, address: int, value: int) -> None:
        for timer in self.timers:
            if value & (2 if timer.number == 2 else 1):
                timer.thaw(self.now)
                timer.reset_prescaler(self.now)
                if value & 0x80:                            # TSM: stop until it is cleared
                    timer.freeze(self.now)
            elif timer.frozen_at is not None and not value & 0x80:
                timer.thaw(self.now)
        if not value & 0x80:
            for timer in self.timers:
                timer.thaw(self.now)
        self.mem[GTCCR] = value & 0x83 if value & 0x80 else 0
        self._changed()

    # ------------------------------------------------------------------- USART
    def _bit_cycles(self) -> int:
        m = self.mem
        return ((m[UBRR0H] & 15) << 8 | m[UBRR0L]) * (8 if m[UCSR0A] & 2 else 16) + (8 if m[UCSR0A] & 2 else 16)

    def _data_bits(self) -> int:
        size = self.mem[UCSR0C] >> 1 & 3
        return 9 if self.mem[UCSR0B] & 4 and size == 3 else 5 + size

    def _frame_bits(self) -> int:
        control = self.mem[UCSR0C]
        return 1 + self._data_bits() + (control >> 5 & 1) + 1 + (control >> 3 & 1)

    def _write_ucsra(self, address: int, value: int) -> None:
        m = self.mem
        new = m[UCSR0A] & (0xBC if value & 0x40 else 0xFC) | value & 3
        if new != m[UCSR0A]:
            m[UCSR0A] = new
            self._changed()

    def _write_ucsrb(self, address: int, value: int) -> None:
        m = self.mem
        value = value & ~2 | m[UCSR0B] & 2
        if m[UCSR0B] == value:
            return
        old, m[UCSR0B] = m[UCSR0B], value
        if old & 0x10 and not value & 0x10:
            m[UCSR0A] &= 0x63
            self._rx_at = NEVER
        self._schedule_rx()
        self.drive_changed(PD0, self.now)
        self.drive_changed(PD1, self.now)
        self._changed()

    def _write_udr(self, address: int, value: int) -> None:
        m = self.mem
        if not m[UCSR0B] & 8:
            return
        self._changed()
        value |= (m[UCSR0B] & 1) << 8
        if self._tx_done == NEVER:
            self._start_frame(value, self.now)
        else:
            self._tx_next = value
            m[UCSR0A] &= ~0x20

    def _start_frame(self, value: int, at: int) -> None:
        m, bit = self.mem, self._bit_cycles()
        data = [value >> k & 1 for k in range(self._data_bits())]
        levels = [0, *data]
        if m[UCSR0C] & 0x20:
            levels.append(sum(data) + (m[UCSR0C] >> 4 & 1) & 1)
        levels.append(1)
        for k, level in enumerate(levels):
            if level != self._tx_level:
                self._tx_level = level
                self._future.append((at + k * bit, PD1, DRIVE_HIGH if level else DRIVE_LOW))
                if PD1 in self.linked:
                    self.link.drive("PD1", DRIVE_HIGH if level else DRIVE_LOW, at + k * bit)
        self._tx_done = at + self._frame_bits() * bit
        self.uart_tx.append(value & 0xFF)

    def send_uart(self, data: bytes) -> int:
        if not self.uart_rx:
            self._rx_from = max(self._rx_from, self.cycles)
        self.uart_rx.extend(data)
        self.now = self.cycles
        self._schedule_rx()
        self.state[DIRTY] = 1
        return len(data)

    def _schedule_rx(self) -> None:
        """Bytes arrive back to back, but never faster than the program takes them."""
        m = self.mem
        if self.uart_rx and self._rx_at == NEVER and m[UCSR0B] & 0x10 and not m[UCSR0A] & 0x80:
            self._rx_at = max(self._rx_from + self._frame_bits() * self._bit_cycles(), self.now)

    # --------------------------------------------------------------------- ADC
    def _adc_clock(self) -> int:
        return (2, 2, 4, 8, 16, 32, 64, 128)[self.mem[ADCSRA] & 7]

    def _write_adcsra(self, address: int, value: int) -> None:
        m = self.mem
        old = m[ADCSRA]
        if value & 0x40 and not old & 0x40 and value & 0x80 and self.state[SYNC]:
            raise _SyncNeeded
        flag = old & 0x10 & ~value
        if old & 0x40:
            value |= 0x40                                   # a conversion cannot be stopped by a zero
        new = value & ~0x10 | flag
        if new == old:
            return
        self._changed()
        m[ADCSRA] = new
        if not new & 0x80:
            m[ADCSRA] &= ~0x40
            self._adc_done, self._adc_first = NEVER, True
        elif not old & 0x80:
            self._adc_origin = self.now
        if new & 0x80 and new & 0x40 and not (old & 0x40 and old & 0x80):
            self._start_conversion(self.now)
        self._watch_trigger()

    def _start_conversion(self, at: int, triggered: bool = False) -> None:
        m, clock = self.mem, self._adc_clock()
        m[ADCSRA] |= 0x40
        channel = m[ADMUX] & 15
        reference = 1.1 if m[ADMUX] >> 6 == 3 else self.vcc     # AREF is not a pin of the schematic part
        volts = self.adc_volts[channel] if channel < 8 else 0.314 if channel == 8 else 1.1 if channel == 14 else 0.0
        self._adc_result = max(0, min(1023, int(volts * 1024 / reference))) if reference > 0 else 0
        begin = at if triggered else self._adc_origin + -(-(at - self._adc_origin) // clock) * clock
        length = 25 if self._adc_first else 13
        self._adc_done = begin + length * clock + (clock // 2 if triggered else 0)
        self._adc_first = False

    def _finish_conversion(self) -> None:
        m, at = self.mem, self._adc_done
        self._adc_done = NEVER
        if not self._adc_lock:
            result = self._adc_result << 6 if m[ADMUX] & 0x20 else self._adc_result
            m[ADCL], m[ADCH] = result & 0xFF, result >> 8
        m[ADCSRA] = m[ADCSRA] & ~0x40 | 0x10
        self.effects += 1
        if m[ADCSRA] & 0xA0 == 0xA0 and not m[ADCSRB] & 7:      # free running
            self._start_conversion(at)

    def _watch_trigger(self) -> None:
        """Flags of a timer that start conversions are events, even without an interrupt."""
        m = self.mem
        source = m[ADCSRB] & 7 if m[ADCSRA] & 0xA0 == 0xA0 else 0
        for number, flag, code in ((0, 2, 3), (0, 1, 4), (1, 4, 5), (1, 1, 6)):
            if source == code:
                self.timers[number].watch |= flag
                self.timers[number].schedule()
        self._trigger_flag = {3: (TIFR0, 2), 4: (TIFR0, 1), 5: (TIFR1, 4), 6: (TIFR1, 1)}.get(source)
        self._adc_flag = bool(self._trigger_flag and m[self._trigger_flag[0]] & self._trigger_flag[1])

    _trigger_flag = None

    def _trigger(self, source: int) -> None:
        m = self.mem
        if m[ADCSRA] & 0xE0 == 0xA0 and m[ADCSRB] & 7 == source:
            self._start_conversion(self.now, True)
            self.state[DIRTY] = 1

    # ------------------------------------------------------ other peripherals
    def _write_eecr(self, address: int, value: int) -> None:
        m = self.mem
        at = (m[EEARH] & 3) << 8 | m[EEARL]
        old = m[EECR]
        m[EECR] = old & 2 | value & 0x38 | (old & 4)
        if value & 1 and not old & 2:
            m[EEDR] = self.eeprom[at]
            self.stall += 4
        if value & 2 and not old & 2 and self.now <= self._ee_open:
            mode = value >> 4 & 3
            self.eeprom[at] = m[EEDR] if mode == 0 else 0xFF if mode == 1 else self.eeprom[at] & m[EEDR]
            m[EECR] = m[EECR] & ~4 | 2
            self._ee_done = self.now + round((3.4e-3 if mode == 0 else 1.8e-3) * self.clock_hz)
            self.stall += 2
        elif value & 4 and not value & 2:
            m[EECR] |= 4
            self._ee_open = self.now + 6
        self._changed()

    def _write_acsr(self, address: int, value: int) -> None:
        old = self.mem[ACSR]
        new = value & 0xCF | old & 0x20 | old & 0x10 & ~value
        if new != old:
            self.mem[ACSR] = new
            self._changed()

    def _write_mcusr(self, address: int, value: int) -> None:
        if self.mem[MCUSR] != self.mem[MCUSR] & value:
            self.mem[MCUSR] &= value
            self.effects += 1

    def _write_wdt(self, address: int, value: int) -> None:
        m = self.mem
        old = m[WDTCSR]
        new = old & 0x80 & ~value | value & 0x40
        if self.now <= self._wdt_open:
            new |= value & 0x2F
        else:
            new |= old & 0x2F | value & 8
        if m[MCUSR] & 8:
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
            m[WDTCSR] = new
            self._changed()
        elif new != old:
            m[WDTCSR] = new
            self._changed()

    def _wdt_period(self) -> int:
        control = self.mem[WDTCSR]
        return round((2048 << min(9, control >> 2 & 8 | control & 7)) * self.clock_hz / 128e3)

    def _write_spi(self, address: int, value: int) -> None:
        m = self.mem
        if address == SPSR:
            value = m[SPSR] & 0xC0 | value & 1
        if address == SPDR:
            self._changed()
            if m[SPCR] & 0x50 != 0x50:
                m[SPDR] = value
                return
            if self._spi_done != NEVER:
                m[SPSR] |= 0x40
                return
            half = (2, 8, 32, 64)[m[SPCR] & 3] // (2 if m[SPSR] & 1 else 1)
            self._spi_in, _ = shift_spi(self._emit_spi, self._sample, ("PB5", "PB3", "PB4"), value, self.now, half,
                                        polarity=m[SPCR] >> 3 & 1, phase=m[SPCR] >> 2 & 1, lsb_first=bool(m[SPCR] & 0x20), direct=self._spi_direct)
            m[SPSR] &= 0x3F
            self._spi_done = self.now + 16 * half
            return
        if m[address] != value:
            m[address] = value
            self._changed()
            if address == SPCR:
                self._spi_out = {SCK: value >> 3 & 1, MOSI: 1} if value & 0x50 == 0x50 else {}
                for pin in (SCK, MOSI, MISO):
                    self.drive_changed(pin, self.now)

    def _emit_spi(self, name: str, level: int, cycle: int) -> None:
        pin = SCK if name == "PB5" else MOSI
        if self._spi_out.get(pin) != level:
            self._spi_out[pin] = level
            if self.mem[DDRB] >> _PLACE[pin][1] & 1:
                code = DRIVE_HIGH if level else DRIVE_LOW
                self._future.append((cycle, pin, code))
                if self.link is not None:
                    self.link.drive(name, code, cycle)

    def _emit_twi(self, name: str, level: int, cycle: int) -> None:
        pin = SCL if name == "PC5" else SDA
        if self._twi_out.get(pin) != level:
            self._twi_out[pin] = level
            code = self._drive(pin)
            self._future.append((cycle, pin, code))
            if self.link is not None:
                self.link.drive(name, code, cycle)

    def _bus(self):
        """Whole bytes instead of edges while nobody looks at the bus."""
        return self.link.i2c("PC5", "PC4") if self.link is not None else None

    def _spi_direct(self, value, bits, polarity, phase, cycle):
        return self.link.spi(("PB5", "PB3", "PB4"), value, bits, polarity, phase, cycle) if self.link is not None else None

    def _sample(self, name: str) -> bool:
        """Level of an input pin, with the answer of a device to the edge just sent."""
        level = self.link.level(name) if self.link is not None else None
        base, bit = _PORT_BASE[name[1]], int(name[2])
        return bool(self.external[base] >> bit & 1) if level is None else level

    def _write_twsr(self, address: int, value: int) -> None:
        self.mem[TWSR] = self.mem[TWSR] & 0xF8 | value & 3     # the prescaler
        self.effects += 1

    def _write_twi(self, address: int, value: int) -> None:
        """The two-wire interface as a controller. As a target it does not answer."""
        m, twi = self.mem, self._twi
        self._changed()
        old, m[TWCR] = m[TWCR], value & 0x75 | m[TWCR] & 0x80 & ~value
        if not value & 4:                                   # TWEN off: the pins belong to the port again
            twi.active, self._twi_done, m[TWSR] = False, NEVER, m[TWSR] & 3 | 0xF8
            if self._twi_out:
                self._twi_out = {}
                for pin in (SCL, SDA):
                    self.drive_changed(pin, self.now)
            return
        if not old & 4:
            self._twi_out = {SCL: 1, SDA: 1}
            for pin in (SCL, SDA):
                self.drive_changed(pin, self.now)
        if not value & 0x80 or self._twi_done != NEVER:
            return
        half = max(1, (16 + 2 * m[0xB8] * 4 ** (m[TWSR] & 3)) // 2)
        state, at = m[TWSR] & 0xF8, max(self.now, self._twi_free)
        if value & 0x10:                                    # stop condition; no interrupt follows
            m[TWCR] &= ~0x10
            m[TWSR] = m[TWSR] & 3 | 0xF8
            if twi.active:
                at = self._twi_free = twi.stop(at, half)
            if not value & 0x20:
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
            m[TWDR], at = twi.read(at, half)
            at = twi.acknowledge(bool(value & 0x40), at, half)
            state = 0x50 if value & 0x40 else 0x58
        elif state in (0x08, 0x10, 0x18, 0x20, 0x28, 0x30):
            reading = state in (0x08, 0x10) and m[TWDR] & 1
            result, at = twi.write(m[TWDR], at, half)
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
        self.mem[SPMCSR] = value & 0x9F | self.mem[SPMCSR] & 0x40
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
        for timer in self.timers:
            if timer.due <= now:
                timer.run(now)
                timer.schedule()
        if self._trigger_flag:
            flag = bool(m[self._trigger_flag[0]] & self._trigger_flag[1])
            if flag and not self._adc_flag and m[ADCSRA] & 0xE0 == 0xA0:
                self._start_conversion(now, True)
            self._adc_flag = flag
        if self._adc_done <= now:
            self._finish_conversion()
        if self._tx_done <= now:
            at, self._tx_done = self._tx_done, NEVER
            m[UCSR0A] |= 0x20
            self.effects += 1
            if self._tx_next is not None:
                value, self._tx_next = self._tx_next, None
                self._start_frame(value, at)
            else:
                m[UCSR0A] |= 0x40
        if self._rx_at <= now:
            m[UDR0], self._rx_from, self._rx_at = self.uart_rx.popleft(), self._rx_at, NEVER
            m[UCSR0A] |= 0x80
            self.effects += 1
        if self._ee_done <= now:
            self._ee_done = NEVER
            m[EECR] &= ~6
            self.effects += 1
        if self._spi_done <= now:
            self._spi_done = NEVER
            m[SPDR], self._spi_in = self._spi_in if self.link is not None else 0xFF if m[PINB] & 0x10 else 0, 0xFF
            m[SPSR] |= 0x80
            self.effects += 1
        if self._twi_done <= now:
            self._twi_done = NEVER
            m[TWSR] = m[TWSR] & 3 | self._twi_state
            m[TWCR] |= 0x80
            self.effects += 1
        if self._spm_done <= now:
            self._spm_done = NEVER
            m[SPMCSR] &= ~0x1F
            self.effects += 1
        due = min(self._adc_done, self._tx_done, self._rx_at, self._ee_done, self._spi_done, self._twi_done, self._spm_done,
                  self.timers[0].due, self.timers[1].due, self.timers[2].due)
        control = m[WDTCSR]
        if control & 0x48:
            end = self.wdt_from + self._wdt_period()
            if end <= now:
                self.wdt_from = now
                self.effects += 1
                if control & 0x40:
                    m[WDTCSR] |= 0x80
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
        if m[EIMSK] & 3:
            for n in (0, 1):
                if m[EIMSK] >> n & 1 and (m[EIFR] >> n & 1 or not m[EICRA] >> 2 * n & 3 and not m[PIND] >> (2 + n) & 1):
                    return 1 + n
        flags = m[PCIFR] & m[PCICR]
        if flags:
            return 3 if flags & 1 else 4 if flags & 2 else 5
        if m[WDTCSR] & 0xC0 == 0xC0:
            return 6
        flags = m[TIFR2] & m[0x70]
        if flags:
            return 7 if flags & 2 else 8 if flags & 4 else 9
        flags = m[TIFR1] & m[0x6F]
        if flags:
            return 10 if flags & 0x20 else 11 if flags & 2 else 12 if flags & 4 else 13
        flags = m[TIFR0] & m[0x6E]
        if flags:
            return 14 if flags & 2 else 15 if flags & 4 else 16
        if m[SPSR] & m[SPCR] & 0x80:
            return 17
        flags = m[UCSR0A] & m[UCSR0B] & 0xE0
        if flags:
            return 18 if flags & 0x80 else 19 if flags & 0x20 else 20
        if m[ADCSRA] & 0x18 == 0x18:
            return 21
        if m[EECR] & 0x0A == 0x08:
            return 22
        if m[ACSR] & 0x18 == 0x18:
            return 23
        if m[TWCR] & 0x81 == 0x81:
            return 24
        if m[SPMCSR] & 0x81 == 0x80:
            return 25
        return 0

    def _enter_interrupt(self) -> None:
        m, number = self.mem, self.irq
        if self.sleeping:
            self._wake()
        if number <= 2:
            m[EIFR] &= ~number
        elif number <= 5:
            m[PCIFR] &= ~(1 << number - 3)
        elif number == 6:
            m[WDTCSR] &= 0x3F if m[WDTCSR] & 8 else 0x7F        # with a reset enabled too, the next timeout resets
        elif number <= 9:
            m[TIFR2] &= ~{7: 2, 8: 4, 9: 1}[number]
            self.timers[2].schedule()
        elif number <= 13:
            m[TIFR1] &= ~{10: 0x20, 11: 2, 12: 4, 13: 1}[number]
            self.timers[1].schedule()
        elif number <= 16:
            m[TIFR0] &= ~{14: 2, 15: 4, 16: 1}[number]
            self.timers[0].schedule()
        elif number == 17:
            m[SPSR] &= 0x3F
        elif number == 20:
            m[UCSR0A] &= ~0x40
        elif number == 21:
            m[ADCSRA] &= ~0x10
        elif number == 23:
            m[ACSR] &= ~0x10
        self._push_word(self.pc)
        self.iflag = 0
        self.interrupt_depth += 1
        self.pc = 2 * number + (0x3800 if m[MCUCR] & 2 else 0)
        self.cycles += 4
        self.interrupt_count += 1
        self.effects += 1
        self.state[DIRTY] = 1

    def _sleep(self) -> None:
        m = self.mem
        if not m[SMCR] & 1:
            return
        mode = m[SMCR] >> 1 & 7
        self.effects += 1
        self.state[DIRTY] = 1
        self.sleeping = 1 if mode <= 1 else 2
        if mode == 1 and m[ADCSRA] & 0xC0 == 0x80 and not self.state[SYNC]:
            self._start_conversion(self.now)                # ADC noise reduction starts a conversion
        if self.sleeping == 2:
            self._sleep_mode, self._slept_at = mode, self.now
            for timer in self.timers:
                timer.freeze(self.now)

    def _wake(self) -> None:
        deep, self.sleeping = self.sleeping == 2, 0
        self.cycles += 4
        if deep:
            # Start-up time of a crystal oscillator; the standby modes keep it running.
            self.cycles += 6 if self._sleep_mode in (6, 7) else 16384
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
    def _decode(self, pc: int):
        flash = self.flash
        op = flash[2 * pc] | flash[2 * pc + 1] << 8
        after = 2 * pc + 2 & 0x7FFF
        name, a, b, c, words = decode(op, flash[after] | flash[after + 1] << 8, pc)
        if name == "ILLEGAL":
            entry = (self.op_ILLEGAL, (op, pc), -1)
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
        self.pc = self.pc + words & 0x3FFF

    def _skip(self, condition) -> None:
        if condition:
            at = 2 * (self.pc + 1 & 0x3FFF)
            words = 2 if is_two_words(self.flash[at] | self.flash[at + 1] << 8) else 1
            self._next(1 + words, 1 + words)
        else:
            self._next()

    def read_data(self, address: int, cycles: int = 1) -> int:
        """Data space read by an instruction of `cycles` cycles that begins now."""
        if address >= 0x100:
            if address > RAM_END:
                self.notes["SRAM"] = f"the program reads the data address 0x{address:04X} beyond the SRAM"
                return 0
            return self.mem[address]
        if address in VOLATILE or address in PIN_REGISTERS:
            self.now = self.cycles + cycles - 1
            return self.io_read(address)
        if SPL <= address <= SREG:
            return self.sreg if address == SREG else self.flags[SP] >> (8 if address == SPH else 0) & 0xFF
        return self.mem[address]

    def write_data(self, address: int, value: int, cycles: int = 1) -> None:
        if address >= 0x100:
            if address > RAM_END:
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
        if 0x100 <= sp <= RAM_END:
            self.mem[sp] = value
        elif sp < 0x100:
            raise AVRError(f"stack overflow: the stack pointer is 0x{sp:04X} (PC 0x{2 * self.pc:04X})")
        self.flags[SP] = sp - 1 & 0xFFFF

    def _pop(self) -> int:
        sp = self.flags[SP] = self.flags[SP] + 1 & 0xFFFF
        return self.mem[sp] if sp <= RAM_END else 0

    def _push_word(self, value: int) -> None:
        self._push(value & 0xFF)
        self._push(value >> 8)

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
        single = address in _FLAG_REGISTERS or address in PIN_REGISTERS
        self.write_data(address, 1 << bit if single else self.read_data(address, 2) | 1 << bit, 2)
        self._next(2)

    def op_CBI(self, address, bit):
        if address not in _FLAG_REGISTERS and address not in PIN_REGISTERS:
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
        value = self.flash[z & 0x7FFF]
        if step:
            m[30], m[31] = z + 1 & 0xFF, z + 1 >> 8 & 0xFF
        m[d] = value
        self._next(3)

    def op_LPM0(self, a, b): self.op_LPM(0, 0)

    def op_SPM(self, a, b):
        m, control = self.mem, self.mem[SPMCSR]
        z = m[30] | m[31] << 8
        self.now = self.cycles + 1
        if self.pc >= 0x3800 and control & 1 and self.now <= self._spm_open:        # boot section only
            page, command = z & 0x7F80, control & 0x1F
            if command == 1:
                self._spm_buffer[z & 0x7E:(z & 0x7E) + 2] = m[0:2]
                m[SPMCSR] &= ~0x1F
            elif command in (3, 5):
                if command == 3:
                    self.flash[page:page + 128] = b"\xFF" * 128
                else:
                    self.flash[page:page + 128] = bytes(x & y for x, y in zip(self.flash[page:page + 128], self._spm_buffer))
                    self._spm_buffer[:] = b"\xFF" * 128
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
        self.pc = target & 0x3FFF
        self.cycles += cycles

    def _call(self, target, cycles, words=1):
        self._push_word(self.pc + words & 0x3FFF)
        self._jump(target, cycles)

    def op_RJMP(self, target, _): self._jump(target, 2)
    def op_JMP(self, target, _): self._jump(target, 3)
    def op_IJMP(self, a, b): self._jump(self.mem[30] | self.mem[31] << 8, 2)
    def op_RCALL(self, target, _): self._call(target, 3)
    def op_CALL(self, target, _): self._call(target, 4, 2)
    def op_ICALL(self, a, b): self._call(self.mem[30] | self.mem[31] << 8, 3)

    def op_RET(self, a, b):
        high = self._pop()
        self._jump(high << 8 | self._pop(), 4)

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
        for port, base in _PORT_BASE.items():
            out.update({f"PIN{port}": m[base], f"DDR{port}": m[base + 1], f"PORT{port}": m[base + 2]})
        self.now = self.cycles
        for timer, name in zip(self.timers, ("TCNT0", "TCNT1", "TCNT2")):
            timer.run(self.cycles)
            out[name] = timer.counter
        out["CYCLES"] = self.cycles
        return out
