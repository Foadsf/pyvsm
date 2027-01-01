"""Clean-room TI MSP430 16-bit RISC core with the MSP430G2553 peripherals firmware normally uses.

CPU: the complete MSP430 instruction set (27 core instructions, all addressing modes) with
the cycle counts of the MSP430x2xx family guide, interrupts and the low-power modes.
Peripherals: ports P1/P2 with interrupts, Timer0_A3 and Timer1_A3 (up, continuous, up/down;
compare outputs), ADC10, USCI_A0 as UART with real bit timing on TXD or as SPI, USCI_B0 as I2C or
SPI (`msp430_usci.py`; both as controllers only), and the watchdog, which runs after reset as on the chip. An illegal instruction raises `MSP430Error`.

MCLK = SMCLK = `clock_hz`; ACLK is 32768 Hz. The DCO registers do not change the clock.

With the compiled library (`native/msp430.c`) most instructions run there. Without it, code that runs often becomes
Python functions (`msp430_translate.py`). Both give the same results.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
import struct

from .block_translate import LOOK, Translator
from .msp430_translate import Msp430Generator
from .msp430_usci import UsciB0, UsciSpi
from .native import msp430 as accelerated

SR_C, SR_Z, SR_N, SR_GIE, SR_CPUOFF, SR_V = 0x0001, 0x0002, 0x0004, 0x0008, 0x0010, 0x0100
_NEVER = 1 << 62
IE1, IE2, IFG1, IFG2 = 0x00, 0x01, 0x02, 0x03
P1IN, P1OUT, P1DIR, P1IFG, P1IES, P1IE, P1SEL, P1REN = 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27
P2IN, P2OUT, P2DIR, P2IFG, P2IES, P2IE, P2SEL, P2REN = 0x28, 0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x2E, 0x2F
P1SEL2, P2SEL2 = 0x41, 0x42
UCA0CTL0, UCA0STAT, UCA0CTL1, UCA0BR0, UCA0BR1, UCA0RXBUF, UCA0TXBUF = 0x60, 0x65, 0x61, 0x62, 0x63, 0x66, 0x67
WDTCTL, ADC10CTL0, ADC10CTL1, ADC10MEM = 0x120, 0x1B0, 0x1B2, 0x1B4
_TIMER_BASE = (0x160, 0x180)
_VECTORS = {"ta1_0": 0xFFFA, "ta1_1": 0xFFF8, "wdt": 0xFFF4, "ta0_0": 0xFFF2, "ta0_1": 0xFFF0, "rx": 0xFFEE,
            "tx": 0xFFEC, "adc": 0xFFEA, "p2": 0xFFE6, "p1": 0xFFE4}       # highest priority first


class MSP430Error(RuntimeError):
    """An illegal instruction or an unusable firmware image."""


class _SyncNeeded(Exception):
    """Internal: an input read must wait for the circuit."""


class MSP430Core(Translator):
    generator = Msp430Generator
    ram_end = 0x1000            # writes at or above it leave the translated code; `msp430_variants.py` has smaller chips
    native = True               # use the compiled library, if there is one
    _context = None             # what that library needs to know about this core; False without one

    def __init__(self, variant: str = "MSP430G2553", clock_hz: float = 1e6) -> None:
        self.variant, self.clock_hz = variant, clock_hz
        self.mem = bytearray(65536)
        self.words = memoryview(self.mem).cast("H")
        self.regs = [0] * 16
        self.begin()
        self.adc10_volts, self.vref = 0.0, 3.3
        self.adc_inputs: dict[int, float] = {}
        self.p1_ext = self.p2_ext = 0
        self.uart_tx = bytearray()
        self.lockstep = False
        self.link = None                                    # digital nets of a live session (`pyvsm.live.wiring.Port`)
        self.notes: dict[str, str] = {}
        self.usci = {"A0": UsciSpi(self), "B0": UsciB0(self)}
        self.watch = None                                   # debugger, see CortexMCore
        self.pin_events: list[tuple[int, str, int]] = []
        self.reset()

    # --------------------------------------------------------------- lifecycle
    def reset(self) -> None:
        self.mem[:0x200] = bytes(0x200)
        self.mem[IFG2] = 0x02
        self.regs[:] = [0] * 16
        self.regs[0] = struct.unpack_from("<H", self.mem, 0xFFFE)[0] or 0xC000
        self.regs[1] = 0x0400
        self.cycles = 0
        self.halted = False
        self.uart_tx.clear()
        self.uart_rx: deque[int] = deque()
        self.pin_events.clear()
        self.txd = 1
        self._edges: deque[tuple[int, int]] = deque()
        self._tx_done = self._rx_due = self._adc_done = _NEVER
        self._tx_next: int | None = None
        for unit in self.usci.values():
            unit.reset()
        self._timer_sync, self._timer_rest, self._timer_down = [0, 0], [0.0, 0.0], [False, False]
        self.timer_out = [[0] * 3, [0] * 3]
        self._wdt_from = 0
        self.watchdog_resets = getattr(self, "watchdog_resets", 0)
        self._dirty = True
        self._due = 0
        self._started = False
        self.interrupt_depth = 0

    def load_code(self, code: bytes, origin: int = 0xC000) -> None:
        self.mem[:] = bytes(65536)
        self.mem[origin:origin + len(code)] = code
        struct.pack_into("<H", self.mem, 0xFFFE, origin)
        self.forget()
        self.watchdog_resets = 0
        self.reset()

    def load_file(self, path: str | Path) -> None:
        """Load an ELF, Intel HEX or TI-TXT image that contains the reset vector."""
        data = Path(path).read_bytes()
        image = bytearray(65536)
        if data[:4] == b"\x7fELF":
            if data[4:6] != b"\x01\x01" or struct.unpack_from("<H", data, 18)[0] != 105:
                raise MSP430Error("not an MSP430 ELF file")
            phoff, = struct.unpack_from("<I", data, 28)
            size, count = struct.unpack_from("<HH", data, 42)
            for i in range(count):
                kind, offset, _v, addr, length = struct.unpack_from("<5I", data, phoff + i * size)
                if kind == 1 and addr + length <= 65536:
                    skip = min(length, max(0, phoff + size * count - offset))     # lld may load the ELF headers too
                    image[addr + skip:addr + length] = data[offset + skip:offset + length]
        elif data.lstrip()[:1] == b"@":
            addr = 0
            for token in data.decode("ascii").split():
                if token[0] == "@":
                    addr = int(token[1:], 16)
                elif token.lower() == "q":
                    break
                else:
                    image[addr] = int(token, 16)
                    addr += 1
        else:
            for number, line in enumerate(data.decode("ascii").split(), 1):
                raw = bytes.fromhex(line[1:])
                if line[0] != ":" or len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 0xFF:
                    raise MSP430Error(f"HEX line {number}: bad length or checksum")
                if raw[3] == 0:
                    addr = raw[1] << 8 | raw[2]
                    image[addr:addr + raw[0]] = raw[4:-1]
        if not any(image[0xFFFE:]):
            raise MSP430Error("the image has no reset vector at 0xFFFE")
        self.mem[:] = image[:65536]
        self.forget()
        self.watchdog_resets = 0
        self.reset()

    # ------------------------------------------------------------------ memory
    def _port_in(self, base: int, ext: int) -> int:
        direction = self.mem[base + 2]
        return self.mem[base + 1] & direction | ext & ~direction & 0xFF

    def read8(self, addr: int) -> int:
        addr &= 0xFFFF
        if addr >= 0x200:
            return self.mem[addr]
        if addr in (P1IN, P2IN):
            if self.lockstep and self.pin_events:
                raise _SyncNeeded
            return self._port_in(addr, self.p1_ext if addr == P1IN else self.p2_ext)
        for unit in self.usci.values():
            if addr in unit.registers and unit.enabled:
                if addr == unit.RXBUF:
                    self._dirty = True                      # everything else changes at events only
                return unit.read(addr)
        if addr == UCA0RXBUF:
            if self.mem[IFG2] & 1:
                self._dirty = True                          # the next byte may be due
            self.mem[IFG2] &= ~1
            self._schedule_rx()
        elif addr == IFG2:
            self._run_uart()
            for unit in self.usci.values():
                unit.run(self.cycles)
        elif 0x100 <= addr:
            return self.read16(addr & ~1) >> 8 * (addr & 1) & 0xFF
        return self.mem[addr]

    def read16(self, addr: int) -> int:
        addr &= 0xFFFE
        if 0x100 <= addr < 0x200:
            if 0x160 <= addr < 0x1A0:
                n = int(addr >= 0x180)
                self._run_timer(n)
                if addr & 0x1F == 0x10 and self._timer_clock(n):
                    self.effects += 1                       # the count is another one next time
            elif addr == 0x12E or addr == 0x11E:            # TA0IV / TA1IV: highest pending source
                n = int(addr == 0x11E)
                base = _TIMER_BASE[n]
                self._run_timer(n)
                for value, reg in ((2, base + 4), (4, base + 6), (10, base)):
                    word = self._word(reg)
                    if word & 1 and word & (2 if value == 10 else 16):
                        self._set_word(reg, word & ~1)
                        self._dirty = True
                        return value
                return 0
            elif addr == WDTCTL:
                return 0x6900 | self.mem[WDTCTL]
            elif addr == ADC10MEM:
                if self._word(ADC10CTL0) & 0x12 != 0x12 and not self._word(ADC10MEM):
                    return self._convert()
            elif addr == ADC10CTL0:
                self._run_adc()
            return self._word(addr)
        return self.read8(addr) | self.read8(addr + 1) << 8

    def _word(self, addr: int) -> int:
        return self.mem[addr] | self.mem[addr + 1] << 8

    def _set_word(self, addr: int, value: int) -> None:
        self.mem[addr], self.mem[addr + 1] = value & 0xFF, value >> 8 & 0xFF

    def write8(self, addr: int, val: int) -> None:
        addr &= 0xFFFF
        val &= 0xFF
        if addr >= 0x200:
            if addr >= 0x1000:
                raise MSP430Error(f"write to flash at 0x{addr:04X} (PC 0x{self.regs[0]:04X})")
            self.mem[addr] = val
            return
        if 0x100 <= addr:
            shift = 8 * (addr & 1)
            self.write16(addr & ~1, self._word(addr & ~1) & ~(0xFF << shift) | val << shift)
            return
        if addr in (P1OUT, P2OUT):
            self.effects += 1                               # an output moves no event of the peripherals
        else:
            self._dirty = True
        if addr in (P1IN, P2IN):
            return
        old, self.mem[addr] = self.mem[addr], val
        for unit in self.usci.values():
            if addr in unit.registers and unit.write(addr, val, old):
                return
        if addr in (P1OUT, P1DIR, P1SEL, P1REN, P1SEL2, P2OUT, P2DIR, P2SEL, P2REN, P2SEL2) and old != val:
            self.pin_events.append((self.cycles, "P2" if P2IN <= addr <= P2REN or addr == P2SEL2 else "P1", 0))
        elif addr == UCA0TXBUF:
            self._send(val)
        elif addr == UCA0CTL1 and old & 1 and not val & 1:
            self.mem[IFG2] |= 2
            self._schedule_rx()

    def write16(self, addr: int, val: int) -> None:
        addr &= 0xFFFE
        val &= 0xFFFF
        if not 0x100 <= addr < 0x200:
            self.write8(addr, val & 0xFF)
            self.write8(addr + 1, val >> 8)
            return
        self._dirty = True
        if addr == WDTCTL:
            if val >> 8 != 0x5A:
                self._watchdog_reset("wrong WDTCTL password")
                return
            self.mem[WDTCTL] = val & 0xFF
            if val & 8 or not self._wdt_from:
                self._wdt_from = self.cycles
        elif 0x160 <= addr < 0x1A0:
            n = int(addr >= 0x180)
            self._run_timer(n)
            if addr == _TIMER_BASE[n] and val & 4:          # TACLR
                self._set_word(addr + 0x10, 0)
                self._timer_rest[n], self._timer_down[n] = 0.0, False
                val &= ~4
            self._set_word(addr, val)
            self._outputs(n)
        elif addr == ADC10CTL0:
            self._set_word(addr, val)
            if val & 3 == 3 and val & 0x10:
                self._set_word(addr, val & ~1)
                self._set_word(ADC10MEM, self._convert())
                self._adc_done = self.cycles + max(1, round((13 + (4, 8, 16, 64)[val >> 11 & 3]) * self.clock_hz / 5e6))
        else:
            self._set_word(addr, val)

    # ------------------------------------------------------------- peripherals
    def _convert(self) -> int:
        if self.lockstep and self.pin_events:
            raise _SyncNeeded
        volts = self.adc_inputs.get(self._word(ADC10CTL1) >> 12, self.adc10_volts)
        return max(0, min(1023, round(volts / self.vref * 1023)))

    def _run_adc(self) -> None:
        if self._adc_done <= self.cycles:
            self._adc_done = _NEVER
            self._set_word(ADC10CTL0, self._word(ADC10CTL0) | 4)
            self._dirty = True

    def _bit_cycles(self) -> float:
        divider = self.mem[UCA0BR0] | self.mem[UCA0BR1] << 8
        source = self.clock_hz / 32768 if self.mem[UCA0CTL1] >> 6 == 1 else 1.0
        return max(divider, 1) * source

    def _send(self, value: int) -> None:
        self.mem[IFG2] &= ~2
        if self.mem[UCA0CTL1] & 1 or self.mem[UCA0BR0] | self.mem[UCA0BR1] == 0:
            self.uart_tx.append(value)                      # module in reset: no waveform
        elif self._tx_done == _NEVER:
            self._start_frame(value, self.cycles)
        else:
            self._tx_next = value

    def uart_format(self) -> tuple[int, int | None, int]:
        """(data bits, sum of all bits modulo 2 or None without parity, stop bits) from UCA0CTL0."""
        control = self.mem[UCA0CTL0]
        return 7 if control & 0x10 else 8, (0 if control & 0x40 else 1) if control & 0x80 else None, 2 if control & 8 else 1

    def _frame_bits(self) -> int:
        data, parity, stop = self.uart_format()
        return 1 + data + (parity is not None) + stop

    def _start_frame(self, value: int, at: int) -> None:
        bit = self._bit_cycles()
        data, parity, _ = self.uart_format()
        value &= (1 << data) - 1
        ends = (1,) if parity is None else (value.bit_count() + parity & 1, 1)
        for i, level in enumerate((0, *(value >> k & 1 for k in range(data)), *ends)):
            self._edges.append((at + round(i * bit), level))
        self._tx_done = at + round(self._frame_bits() * bit)
        self.mem[IFG2] |= 2                                 # the shift register took the byte
        self.uart_tx.append(value)

    def send_uart(self, data: bytes) -> int:
        self.uart_rx.extend(data)
        self._schedule_rx()
        self._dirty = True
        return len(data)

    def _schedule_rx(self) -> None:
        if self.uart_rx and self._rx_due == _NEVER and not self.mem[UCA0CTL1] & 1 and self.mem[UCA0BR0] | self.mem[UCA0BR1]:
            self._rx_due = self.cycles + round(self._frame_bits() * self._bit_cycles())

    def _run_uart(self) -> None:
        while self._edges and self._edges[0][0] <= self.cycles:
            at, level = self._edges.popleft()
            if level != self.txd:
                self.txd = level
                self.pin_events.append((at, "TXD", level))
        if self._tx_done <= self.cycles:
            at, self._tx_done = self._tx_done, _NEVER
            if self._tx_next is not None:
                value, self._tx_next = self._tx_next, None
                self._start_frame(value, at)
            self._dirty = True
        if self._rx_due <= self.cycles and not self.mem[IFG2] & 1:
            self._rx_due = _NEVER
            if self.uart_rx:
                value = self.uart_rx.popleft()
                wrong = value >> 9                          # bit 9: with a wrong parity
                self.mem[UCA0STAT] = self.mem[UCA0STAT] & ~0x14 | (0x14 if wrong else 0)
                if not wrong or self.mem[UCA0CTL1] & 0x20:  # UCRXEIE: also receive faulty characters
                    self.mem[UCA0RXBUF] = value & 0xFF
                    self.mem[IFG2] |= 1
                self._dirty = True

    def _timer_clock(self, n: int) -> float:
        """Timer counts per CPU cycle; 0 while stopped."""
        at = _TIMER_BASE[n] >> 1
        ctl = self.words[at]
        source, mode = ctl >> 8 & 3, ctl >> 4 & 3
        if not mode or source in (0, 3) or mode != 2 and not self.words[at + 9]:
            return 0.0
        return (32768 / self.clock_hz if source == 1 else 1.0) / (1 << (ctl >> 6 & 3))

    def _next_count(self, n: int) -> int:
        """Counts to the next compare match or end of the current ramp."""
        w, at = self.words, _TIMER_BASE[n] >> 1
        value, mode = w[at + 8], w[at] >> 4 & 3
        ccr = w[at + 9], w[at + 10], w[at + 11]
        top = 0xFFFF if mode == 2 else ccr[0]
        if self._timer_down[n]:
            return min([value, *(value - c for c in ccr if c < value)]) or 1
        if value > top:
            return 1
        end = top + 1 if mode != 3 else max(top, value + 1)
        for c in ccr:
            if value < c < end:
                end = c
        return end - value

    def _run_timer(self, n: int) -> None:
        n = int(n)
        elapsed, self._timer_sync[n] = self.cycles - self._timer_sync[n], self.cycles
        rate = self._timer_clock(n)
        if not rate or elapsed <= 0:
            return
        total = self._timer_rest[n] + elapsed * rate
        counts = int(total + 1e-9)
        self._timer_rest[n] = total - counts
        w, at = self.words, _TIMER_BASE[n] >> 1
        mode = w[at] >> 4 & 3
        top = 0xFFFF if mode == 2 else w[at + 9]
        while counts > 0:
            step = min(counts, self._next_count(n))
            counts -= step
            value = w[at + 8] + (-step if self._timer_down[n] else step)
            if self._timer_down[n]:
                if value <= 0:
                    value, self._timer_down[n], self._dirty = 0, False, True
                    w[at] |= 1
            elif mode == 3 and value >= top:
                value, self._timer_down[n], self._dirty = top, True, True
            elif value > top:
                value, self._dirty = 0, True
                w[at] |= 1
            w[at + 8] = value
            for i in (0, 1, 2):
                if value == w[at + 9 + i]:
                    w[at + 1 + i] |= 1
                    self._dirty = True
                    self._output_event(n, i, "equ")
                    if i == 0:
                        for k in (1, 2):
                            self._output_event(n, k, "equ0")

    def _output_event(self, n: int, i: int, event: str) -> None:
        mode = self.words[(_TIMER_BASE[n] >> 1) + 1 + i] >> 5 & 7
        if not mode:
            return
        out = self.timer_out[n]
        if event == "equ":
            if mode in (2, 4, 6):
                out[i] ^= 1
            else:
                out[i] = int(mode in (1, 3))
        elif mode in (2, 3, 6, 7):
            out[i] = mode >> 2

    def _outputs(self, n: int) -> None:
        for i in range(3):
            control = self._word(_TIMER_BASE[n] + 2 + 2 * i)
            if not control >> 5 & 7:
                self.timer_out[n][i] = control >> 2 & 1

    def _watchdog_reset(self, _why: str) -> None:
        cycles, count = self.cycles, self.watchdog_resets + 1
        self.reset()
        self.cycles = self._wdt_from = cycles
        self._timer_sync = [cycles, cycles]
        self.watchdog_resets = count

    def _refresh(self) -> None:
        self._dirty = False
        now, w = self.cycles, self.words
        running = [n for n in (0, 1) if w[_TIMER_BASE[n] >> 1] & 0x30]
        if running:
            before = [list(o) for o in self.timer_out] if self.mem[P1SEL] | self.mem[P2SEL] else None
            for n in running:
                self._run_timer(n)
            if before and before != self.timer_out:
                self.pin_events.append((now, "P1", 0))
        if self._edges or self._tx_done <= now or self._rx_due <= now:
            self._run_uart()
        if self._adc_done <= now:
            self._run_adc()
        for unit in self.usci.values():
            if unit.end <= now:
                unit.run(now)
        due = min(self._tx_done, self._adc_done, self._edges[0][0] if self._edges else _NEVER,
                  _NEVER if self.mem[IFG2] & 1 else self._rx_due, *[unit.end for unit in self.usci.values()])
        if self.link is not None:
            due = min(due, self.link.poll(self.cycles))
        for n in running:
            rate = self._timer_clock(n)
            if rate:
                due = min(due, self.cycles + max(1, -int(-(self._next_count(n) - self._timer_rest[n]) // rate)))
        control = self.mem[WDTCTL]
        if not control & 0x80:
            interval = (32768, 8192, 512, 64)[control & 3] * (self.clock_hz / 32768 if control & 4 else 1)
            end = self._wdt_from + int(interval)
            if end <= self.cycles:
                self._wdt_from = self.cycles
                if control & 0x10:
                    self.mem[IFG1] |= 1
                else:
                    self._watchdog_reset("expired")
                    return
                end = self.cycles + int(interval)
            due = min(due, end)
        self._dirty = False
        self._due = max(due, self.cycles + 1)

    def set_port_input(self, port: str, value: int) -> None:
        """Levels the circuit puts on P1 or P2; edges selected by PxIES set PxIFG."""
        value &= 0xFF
        base = P1IN if port == "P1" else P2IN
        old = self.p1_ext if port == "P1" else self.p2_ext
        falling = self.mem[base + 4]
        inputs = ~self.mem[base + 2] & 0xFF
        self.mem[base + 3] |= (old & ~value & falling | ~old & value & ~falling) & inputs if self._started else 0
        if port == "P1":
            self.p1_ext = value
        else:
            self.p2_ext = value
        self._dirty = True

    def _requests(self) -> str | None:
        m, w = self.mem, self.words                         # in the order of _VECTORS
        for name, at in (("ta1", 0xC0), ("wdt", 0), ("ta0", 0xB0)):
            if not at:
                if m[IE1] & m[IFG1] & 1:
                    return name
            elif w[at + 1] & 0x11 == 0x11:
                return name + "_0"
            elif w[at + 2] & 0x11 == 0x11 or w[at + 3] & 0x11 == 0x11 or w[at] & 3 == 3:
                return name + "_1"
        serial, unit = m[IE2] & m[IFG2], self.usci["B0"]
        if serial or m[unit.I2CIE] & 0x0F:
            if serial & 1 or unit.status_request() or serial & 4 and not unit.i2c:
                return "rx"
            if serial & (0xE if unit.i2c else 0xA):
                return "tx"
        if w[ADC10CTL0 >> 1] & 0xC == 0xC:
            return "adc"
        return "p2" if m[P2IE] & m[P2IFG] else "p1" if m[P1IE] & m[P1IFG] else None

    def _interrupt(self) -> bool:
        source = self._requests()
        if source is None:
            return False
        self._push(self.regs[0])
        self._push(self.regs[2])
        self.regs[2] = 0
        self.regs[0] = self._word(_VECTORS[source])
        for name, addr in (("ta0_0", 0x162), ("ta1_0", 0x182), ("adc", ADC10CTL0)):     # single-source flags clear themselves
            if name == source:
                self._set_word(addr, self._word(addr) & ~(4 if name == "adc" else 1))
        if source == "wdt":
            self.mem[IFG1] &= ~1
        self.cycles += 6
        self.interrupt_depth += 1
        return True

    # ------------------------------------------------------ the compiled library
    def forget(self) -> None:
        super().forget()
        self._context = None

    def accelerator(self):
        """The compiled core for this one, or None; `translate = False` asks for the interpreter alone."""
        if not (self.native and self.translate):
            return None
        context = self._context
        if context is None or context is not False and not context.fits(self):
            context = self._context = accelerated.context(self) or False
        return context or None

    def run_native(self, context, limit: int) -> None:
        """``run_blocks`` with the compiled library. It runs what it can, asks for the peripheral registers,
        and leaves the rest to the interpreter."""
        stops = self._breakpoints
        while self.cycles < limit and not self._dirty:
            context.store(self, limit)
            why = context.go()
            while why in (accelerated.LOAD, accelerated.STORE):
                address, size, value = context.access()
                self.cycles = context.cycles()          # for the peripheral
                self._started = True
                try:
                    if why == accelerated.STORE:
                        self.write8(address, value) if size == 1 else self.write16(address, value)
                    else:
                        value = self.read8(address) if size == 1 else self.read16(address)
                except _SyncNeeded:
                    context.load(self)                  # the state is that before the instruction
                    raise
                except Exception:
                    context.load(self)
                    self.step()                         # the fault again, with the state the interpreter leaves
                    raise
                context.reply(self, why == accelerated.STORE, value)
                why = context.go()
            context.load(self)
            if why == accelerated.LIMIT:
                return
            if why == accelerated.LOOK:                 # RETI, or a write to SR: interrupts and sleep modes
                self._dirty = self._dirty or LOOK
                return
            pc = self.regs[0]
            if stops and pc in stops and pc != self.skip:
                self.skip, self.stopped = pc, True
                return
            self.step()
            if pc == self.skip:
                self.skip = -1

    # --------------------------------------------------------------- execution
    def _push(self, value: int) -> None:
        self.regs[1] = self.regs[1] - 2 & 0xFFFF
        self.write16(self.regs[1], value)

    def _fetch(self) -> int:
        pc = self.regs[0]
        self.regs[0] = pc + 2 & 0xFFFF
        return self._word(pc)

    def _operand(self, reg: int, mode: int, byte: int) -> tuple[int, int | None, int]:
        """(value, address or None, cycles) of a source / single operand."""
        r = self.regs
        if reg == 3:
            return (0, 1, 2, 0xFF if byte else 0xFFFF)[mode], None, 0
        if reg == 2 and mode > 1:
            return 4 << mode - 2, None, 0
        if mode == 0:
            return r[reg] & (0xFF if byte else 0xFFFF), None, 0
        if mode == 1:
            base = 0 if reg == 2 else r[reg]                # &ABS uses SR as zero; PC-relative uses the address of X
            addr = base + self._fetch() & 0xFFFF
            return (self.read8(addr) if byte else self.read16(addr)), addr, 2
        addr = r[reg]
        value = self.read8(addr) if byte else self.read16(addr)
        if mode == 3:
            r[reg] = addr + (1 if byte and reg > 1 else 2) & 0xFFFF
        return value, addr, 1

    def _store(self, addr: int, value: int, byte: int) -> None:
        if byte:
            self.write8(addr, value)
        else:
            self.write16(addr, value)

    def _flags(self, value: int, byte: int, carry, overflow) -> int:
        value &= 0xFF if byte else 0xFFFF
        self.regs[2] = self.regs[2] & ~0x107 | (SR_C if carry else 0) | (0 if value else SR_Z) | \
            (SR_N if value & (0x80 if byte else 0x8000) else 0) | (SR_V if overflow else 0)
        return value

    def step(self) -> int:
        """Execute one instruction; returns its cycles."""
        r, start = self.regs, self.cycles
        pc = r[0]
        saved = r[:]
        self._started = True
        ins = self._fetch()
        try:
            self.cycles += self._instruction(ins, pc)
        except _SyncNeeded:
            r[:] = saved
            raise
        r[0] &= 0xFFFE
        return self.cycles - start

    def _instruction(self, ins: int, pc: int) -> int:
        r, op = self.regs, ins >> 12
        if op in (2, 3):
            sr, cond = r[2], ins >> 10 & 7
            n, z, c, v = sr >> 2 & 1, sr >> 1 & 1, sr & 1, sr >> 8 & 1
            if (not z, z, not c, c, n, n == v, n != v, True)[cond]:
                offset = ins & 0x3FF
                r[0] = r[0] + 2 * (offset - 1024 if offset & 512 else offset) & 0xFFFF
                if r[0] == pc and not self._dirty:          # JMP $: only an interrupt ends it
                    return 2 * max(1, (self._limit - self.cycles + 1) // 2)
            return 2
        if op == 1:
            return self._single(ins, pc)
        if op < 4:
            raise MSP430Error(f"illegal instruction 0x{ins:04X} at 0x{pc:04X}")
        byte, dreg = ins >> 6 & 1, ins & 15
        src, _, cost = self._operand(ins >> 8 & 15, ins >> 4 & 3, byte)
        addr = None
        if ins >> 7 & 1:
            addr = (0 if dreg == 2 else r[dreg]) + self._fetch() & 0xFFFF
            dst = 0 if op == 4 else self.read8(addr) if byte else self.read16(addr)
            cost += 4
        else:
            dst = r[dreg] & (0xFF if byte else 0xFFFF)
            cost += 2 if dreg == 0 else 1
        mask, sign = (0xFF, 0x80) if byte else (0xFFFF, 0x8000)
        if op == 4:
            value = src
        elif op in (5, 6):
            total = dst + src + (r[2] & 1 if op == 6 else 0)
            value = self._flags(total, byte, total > mask, ~(dst ^ src) & (dst ^ total) & sign)
        elif op in (7, 8, 9):
            total = dst + (~src & mask) + (r[2] & 1 if op == 7 else 1)
            value = self._flags(total, byte, total > mask, (dst ^ src) & (dst ^ total) & sign)
        elif op == 10:                                      # DADD
            value, carry = 0, r[2] & 1
            for shift in range(0, 8 if byte else 16, 4):
                digit = (dst >> shift & 15) + (src >> shift & 15) + carry
                carry = int(digit > 9)
                value |= (digit - 10 * carry & 15) << shift
            value = self._flags(value, byte, carry, r[2] & SR_V)
        elif op == 11 or op == 15:
            value = dst & src
            self._flags(value, byte, value, 0)
        elif op == 12:
            value = dst & ~src
        elif op == 13:
            value = dst | src
        else:
            value = dst ^ src
            self._flags(value, byte, value, dst & src & sign)
        if op not in (9, 11):
            if addr is None:
                if dreg == 2 and (r[2] ^ value & mask) & ~0x107:
                    self._dirty = self._dirty or LOOK       # more than flags: interrupts or a sleep mode
                if dreg != 3:
                    r[dreg] = value & mask
            else:
                self._store(addr, value & mask, byte)
        return cost

    def _single(self, ins: int, pc: int) -> int:
        r, op, byte, mode, reg = self.regs, ins >> 7 & 7, ins >> 6 & 1, ins >> 4 & 3, ins & 15
        if ins >> 10 & 3 or op == 7 or byte and op in (1, 3, 5, 6):
            raise MSP430Error(f"illegal instruction 0x{ins:04X} at 0x{pc:04X}")
        if op == 6:                                         # RETI
            r[2] = self.read16(r[1])
            r[0] = self.read16(r[1] + 2)
            r[1] = r[1] + 4 & 0xFFFF
            self.interrupt_depth = max(0, self.interrupt_depth - 1)
            self._dirty = self._dirty or LOOK
            return 5
        value, addr, cost = self._operand(reg, mode, byte)
        if op == 4:
            self._push(value)
            return 3 + cost
        if op == 5:
            self._push(r[0])
            r[0] = value
            return 4 + (cost if mode != 2 else 0)
        sign = 0x80 if byte else 0x8000
        if op == 0:                                         # RRC
            result = self._flags(value >> 1 | (sign if r[2] & 1 else 0), byte, value & 1, 0)
        elif op == 1:                                       # SWPB
            result = value >> 8 | value << 8 & 0xFF00
        elif op == 2:                                       # RRA
            result = self._flags(value >> 1 | value & sign, byte, value & 1, 0)
        else:                                               # SXT
            result = value & 0xFF | (0xFF00 if value & 0x80 else 0)
            self._flags(result, 0, result, 0)
        if addr is None:
            r[reg] = result
            return 1
        self._store(addr, result, byte)
        return 2 + cost

    _limit = 0

    def one(self):
        self.step()

    def look(self):
        return self.effects, *self.regs

    def memory_image(self):
        return self.mem[0x200:0x1000]

    def run_until(self, target: int) -> int:
        """Run to MCLK cycle `target`; earlier only for lockstep. Returns the cycle reached."""
        r, watch = self.regs, self.watch
        self.stopped, self._dirty = False, True
        while self.cycles < target and not self.stopped:
            if self._dirty is True or self.cycles >= self._due:
                self._refresh()
            self._dirty = False
            if r[2] & SR_GIE and self._interrupt():
                continue
            limit = self._limit = min(target, self._due)
            if r[2] & SR_CPUOFF:
                self.cycles = limit
                continue
            try:
                if watch is None:
                    context = self.accelerator()
                    if context is None:
                        self.run_blocks(limit)
                    else:
                        self.run_native(context, limit)
                    continue
                while self.cycles < limit and not self._dirty:
                    pc = r[0]
                    if pc != self.skip and watch(pc):
                        self.skip, self.stopped = pc, True
                        break
                    self.step()
                    if pc == self.skip:
                        self.skip = -1
            except _SyncNeeded:
                break
        self._refresh()
        return self.cycles

    def run_cycles(self, n: int) -> int:
        start = self.cycles
        self.run_until(start + n)
        return self.cycles - start

    # --------------------------------------------------------------- inspection
    def peek(self, addr: int, size: int) -> bytes | None:
        """Memory contents without side effects."""
        return bytes(self.mem[addr:addr + size]) if 0 <= addr and 0 < size and addr + size <= 65536 else None

    def pin_drive(self, port: int, bit: int) -> tuple[int | None, int]:
        """(level or None, pull: 1 up, -1 down, 0 none) of P1.bit or P2.bit."""
        base, mask, m = P1IN if port == 1 else P2IN, 1 << bit, self.mem
        select, select2 = m[base + 6] & mask, m[P1SEL2 if port == 1 else P2SEL2] & mask
        if port == 1 and bit == 2 and select and select2:
            return self.txd, 0
        if select and select2:
            for unit in self.usci.values():
                state = unit.pin_drive(port, bit)
                if state is not None:
                    pull = (1 if m[base + 1] & mask else -1) if m[base + 7] & mask else 0
                    return (state, 0) if state >= 0 else (None, pull)
        if m[base + 2] & mask:
            if select and not select2:
                channel = {(1, 1): (0, 0), (1, 2): (0, 1), (1, 5): (0, 0), (1, 6): (0, 1), (2, 0): (1, 0), (2, 3): (1, 0),
                           (2, 1): (1, 1), (2, 2): (1, 1), (2, 4): (1, 2), (2, 5): (1, 2)}.get((port, bit))
                if channel:
                    return self.timer_out[channel[0]][channel[1]], 0
            return m[base + 1] >> bit & 1, 0
        return None, (1 if m[base + 1] & mask else -1) if m[base + 7] & mask else 0

    def registers(self) -> dict[str, int]:
        out = {"PC": self.regs[0], "SP": self.regs[1], "SR": self.regs[2]}
        out.update({f"R{i}": self.regs[i] for i in range(4, 16)})
        out.update({"P1OUT": self.mem[P1OUT], "P1DIR": self.mem[P1DIR], "P2OUT": self.mem[P2OUT], "P2DIR": self.mem[P2DIR]})
        return out
