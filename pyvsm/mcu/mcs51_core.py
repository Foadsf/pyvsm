"""Clean-room, stdlib-only Intel MCS-51 (8051 / AT89C51, 8052 / AT89S52) CPU core.

Implements the complete MCS-51 instruction set, the five-source two-level interrupt
system, timers 0 and 1 in modes 0-3 (including gate and counter inputs), the serial
port in modes 0-3 with real bit timing on TXD (P3.1), and the idle / power-down modes. The 8052
adds 128 bytes of RAM and timer 2 (reload, capture, up and down, baud rate, counter; not the
clock output on P1.0) with the sixth interrupt.

Port writes are recorded with the machine cycle at which they happen (`port_events`), so
a circuit simulator can replay every edge at its exact time. With `lockstep` set, reading
a port after changing one in the same run stops the CPU *before* the read: the caller
brings the circuit up to date and continues. A keypad scan therefore sees the columns of
the row it has just selected, whatever the coupling interval.

With the compiled library (`silicon/native/mcs51.c`) most instructions run there, with the same results.
"""

from __future__ import annotations

from collections import deque
from pathlib import Path

from ..silicon.native import mcs51 as accelerated

SFR_P0, SFR_SP, SFR_DPL, SFR_DPH, SFR_PCON = 0x80, 0x81, 0x82, 0x83, 0x87
SFR_TCON, SFR_TMOD, SFR_TL0, SFR_TL1, SFR_TH0, SFR_TH1 = 0x88, 0x89, 0x8A, 0x8B, 0x8C, 0x8D
SFR_P1, SFR_SCON, SFR_SBUF, SFR_P2, SFR_IE = 0x90, 0x98, 0x99, 0xA0, 0xA8
SFR_P3, SFR_IP, SFR_PSW, SFR_ACC, SFR_B = 0xB0, 0xB8, 0xD0, 0xE0, 0xF0

PORT_SFRS = {"P0": SFR_P0, "P1": SFR_P1, "P2": SFR_P2, "P3": SFR_P3}
_PORT_NAMES = {addr: name for name, addr in PORT_SFRS.items()}
SFR_T2CON, SFR_T2MOD, SFR_RCAP2L, SFR_RCAP2H, SFR_TL2, SFR_TH2 = 0xC8, 0xC9, 0xCA, 0xCB, 0xCC, 0xCD
TF2, EXF2, RCLK, TCLK, EXEN2, TR2, CT2, CPRL2 = 0x80, 0x40, 0x20, 0x10, 8, 4, 2, 1       # bits of T2CON
_TIMER2_SFRS = frozenset(range(SFR_T2CON, SFR_TH2 + 1))
_TIMER_SFRS = frozenset((SFR_TCON, SFR_TMOD, SFR_TL0, SFR_TL1, SFR_TH0, SFR_TH1))
_IRQ_SFRS = frozenset((SFR_TCON, SFR_SCON, SFR_IE, SFR_IP))
_CY, _AC, _OV = 0x80, 0x40, 0x04
_PARITY = bytes(bin(v).count("1") & 1 for v in range(256))
_NEVER = 1 << 62


class MCS51Error(ValueError):
    """The firmware image or an executed opcode is invalid."""


class _SyncNeeded(Exception):
    """Internal: a port read must wait for the circuit."""


def parse_intel_hex(text: str) -> bytes:
    """Parse Intel HEX into a flat code image; malformed records raise instead of being skipped."""
    rom = bytearray(65536)
    top, base, seen_eof = 0, 0, False
    for lineno, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        if not s.startswith(":"):
            raise MCS51Error(f"HEX line {lineno}: missing ':'")
        try:
            raw = bytes.fromhex(s[1:])
        except ValueError as exc:
            raise MCS51Error(f"HEX line {lineno}: {exc}") from exc
        if len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 0xFF:
            raise MCS51Error(f"HEX line {lineno}: bad length or checksum")
        count, addr, rtype = raw[0], base + (raw[1] << 8 | raw[2]), raw[3]
        if rtype == 0:
            if addr + count > 65536:
                raise MCS51Error(f"HEX line {lineno}: data beyond the 64 KiB code space")
            rom[addr:addr + count] = raw[4:4 + count]
            top = max(top, addr + count)
        elif rtype == 1:
            seen_eof = True
            break
        elif rtype in (2, 4):
            base = int.from_bytes(raw[4:6], "big") << (4 if rtype == 2 else 16)
        elif rtype not in (3, 5):
            raise MCS51Error(f"HEX line {lineno}: unsupported record type {rtype}")
    if not seen_eof:
        raise MCS51Error("HEX file has no end-of-file record")
    return bytes(rom[:max(top, 256)])


class MCS51Core:
    """Cycle-counted MCS-51 interpreter; one machine cycle is 12 oscillator periods."""

    native = True               # use the compiled library, if there is one
    _context = None             # what that library needs to know about this core; False without one
    xram_there, noted_ports = True, 0       # what it may not do itself: MOVX, and writes to ports that are noted
    # For a debugger, see CortexMCore
    watch = None
    skip, stopped = -1, False
    _breakpoints: frozenset[int] = frozenset()

    def __init__(self, clock_hz: float = 12e6, iram_size: int = 128, timer2: bool = False) -> None:
        if iram_size not in (128, 256):
            raise ValueError("internal RAM must be 128 or 256 bytes")
        self.clock_hz, self.timer2 = clock_hz, timer2
        self._timed = _TIMER_SFRS | _TIMER2_SFRS if timer2 else _TIMER_SFRS
        self.rom = bytearray(65536)
        self.iram = bytearray(iram_size)
        self.xram = bytearray(65536)
        self.sfr = bytearray(128)
        self.pin_inputs = {"P0": 0xFF, "P1": 0xFF, "P2": 0xFF, "P3": 0xFF}
        self.uart_tx = bytearray()
        self.lockstep = False
        self.link = None        # the digital nets of a live session (`pyvsm.live.wiring.Port`)
        self.port_events: list[tuple[int, str, int]] = []
        self._ops = self._build_table()
        self.reset()

    def reset(self) -> None:
        self.iram[:] = bytes(len(self.iram))
        self.cycles = 0
        self.uart_tx.clear()
        self.uart_rx: deque[int] = deque()
        self.port_events.clear()
        self.in_reset = False
        self.notes: dict[str, str] = {}
        self._reset_cpu()

    def hold_reset(self, active: bool) -> None:
        """Level of the RST pin. The clock goes on, and the RAM keeps its contents."""
        if active and not self.in_reset:
            before = {port: self._pin_latch(port) for port in PORT_SFRS}
            self._reset_cpu()
            self.port_events += [(self.cycles, port, 0xFF) for port, old in before.items() if old != 0xFF]
        self.in_reset = active

    def _reset_cpu(self) -> None:
        self.sfr[:] = bytes(128)
        for addr in PORT_SFRS.values():
            self.sfr[addr - 0x80] = 0xFF
        self.sfr[SFR_SP - 0x80] = 7
        self.pc = 0
        self.halted = False
        self._timer_sync = self.cycles
        self._irq_check = False
        self._in_service: list[int] = []       # priority levels being serviced
        self._irq_hold = False                 # one instruction runs after RETI / IE / IP writes
        self._tx_edges: deque[tuple[int, int]] = deque()
        self._tx_done = self._rx_due = _NEVER
        self._rx_sbuf = 0
        self._txd = 1
        self._t1_overflow_carry = 0
        self._ext_levels = self.pin_inputs["P3"]
        self._t2_levels = self.pin_inputs["P1"]

    # ------------------------------------------------------------------ images
    def load_hex_file(self, path: str | Path) -> None:
        self.load_hex_text(Path(path).read_text(encoding="ascii"))

    def load_hex_text(self, text: str) -> None:
        self.load_binary(parse_intel_hex(text))

    def load_binary(self, code: bytes, origin: int = 0) -> None:
        self._context = None
        self.rom[:] = bytes(65536)
        self.rom[origin:origin + len(code)] = code
        self.reset()

    # ---------------------------------------------------------------- debugger
    @property
    def breakpoints(self) -> frozenset[int]:
        """Addresses at which `run_until` stops before the instruction."""
        return self._breakpoints

    @breakpoints.setter
    def breakpoints(self, addresses) -> None:
        if addresses != self._breakpoints:
            self._breakpoints, self._context = frozenset(addresses), None

    @property
    def interrupt_depth(self) -> int:
        return len(self._in_service)

    # ------------------------------------------------------------------ timers
    def _t1_period(self) -> int:
        """Machine cycles between timer 1 overflows, the baud clock of modes 1 and 3."""
        tmod, sfr = self.sfr[SFR_TMOD - 0x80], self.sfr
        if not sfr[SFR_TCON - 0x80] & 0x40 or tmod & 0x40:
            return 0
        mode = tmod >> 4 & 3
        if mode == 2:
            return 256 - sfr[SFR_TH1 - 0x80]
        return {0: 8192, 1: 65536}.get(mode, 0)

    def _bit_cycles(self, clock: int = TCLK) -> float:
        """Length of one serial bit in machine cycles; 0 while no baud clock runs. `clock`: TCLK or RCLK."""
        mode, smod = self.sfr[SFR_SCON - 0x80] >> 6, self.sfr[SFR_PCON - 0x80] >> 7
        if mode == 0:
            return 1.0
        if mode == 2:
            return (32 if smod else 64) / 12.0
        if self.timer2 and self.sfr[SFR_T2CON - 0x80] & clock:      # timer 2 counts every second clock period
            running = self.sfr[SFR_T2CON - 0x80] & (TR2 | CT2) == TR2
            return 32 * (65536 - self._reload2()) / 12.0 if running else 0
        return self._t1_period() * (16 if smod else 32)

    def _count(self, tl: int, th: int, mode: int, n: int) -> int:
        """Advance one timer by n counts, return the number of overflows."""
        sfr = self.sfr
        lo, hi = sfr[tl], sfr[th]
        if mode == 0:
            value = (hi << 5 | lo & 0x1F) + n
            sfr[th], sfr[tl] = value >> 5 & 0xFF, value & 0x1F
            return value >> 13
        if mode == 1:
            value = (hi << 8 | lo) + n
            sfr[th], sfr[tl] = value >> 8 & 0xFF, value & 0xFF
            return value >> 16
        if mode == 2:
            left = 256 - lo
            if n < left:
                sfr[tl] = lo + n
                return 0
            over, rest = divmod(n - left, 256 - hi)
            sfr[tl] = hi + rest
            return over + 1
        return 0

    def _reload2(self) -> int:
        return self.sfr[SFR_RCAP2H - 0x80] << 8 | self.sfr[SFR_RCAP2L - 0x80]

    def _down2(self) -> bool:
        """Timer 2 counts down: DCEN is set and T2EX (P1.1) is low."""
        return bool(self.sfr[SFR_T2MOD - 0x80] & 1) and not self._t2_levels & 2 and not self.sfr[SFR_T2CON - 0x80] & (RCLK | TCLK | CPRL2)

    def _count2(self, n: int) -> None:
        sfr = self.sfr
        control, value = sfr[SFR_T2CON - 0x80], sfr[SFR_TH2 - 0x80] << 8 | sfr[SFR_TL2 - 0x80]
        baud, reload, overflow = control & (RCLK | TCLK), self._reload2(), False
        if self._down2():                                   # it reloads 0xFFFF after it has met RCAP2
            left = (value - reload & 0xFFFF) + 1
            overflow = n >= left
            value = 0xFFFF - (n - left) % (65536 - reload) if overflow else value - n & 0xFFFF
        else:
            begin = 0 if control & CPRL2 and not baud else reload
            overflow = value + n > 0xFFFF
            value = begin + (value + n - 65536) % (65536 - begin) if overflow else value + n
        sfr[SFR_TH2 - 0x80], sfr[SFR_TL2 - 0x80] = value >> 8, value & 0xFF
        if overflow and not baud:
            sfr[SFR_T2CON - 0x80] |= TF2
            if sfr[SFR_T2MOD - 0x80] & 1:
                sfr[SFR_T2CON - 0x80] ^= EXF2               # a 17th bit, without an interrupt
            self._irq_check = True

    def _timer2_inputs(self, value: int) -> None:
        """P1.0 is the counter input T2, P1.1 the capture or reload input T2EX."""
        if value & 3 == self._t2_levels & 3:
            return
        self._sync_timers()
        falling, self._t2_levels = self._t2_levels & ~value, value
        sfr = self.sfr
        control = sfr[SFR_T2CON - 0x80]
        if falling & 1 and control & (TR2 | CT2) == TR2 | CT2:
            self._count2(1)
        if falling & 2 and control & EXEN2 and not sfr[SFR_T2MOD - 0x80] & 1:
            if not control & (RCLK | TCLK):
                counter, capture = (SFR_TL2 - 0x80, SFR_TH2 - 0x80), (SFR_RCAP2L - 0x80, SFR_RCAP2H - 0x80)
                source, target = (counter, capture) if control & CPRL2 else (capture, counter)
                sfr[target[0]], sfr[target[1]] = sfr[source[0]], sfr[source[1]]
            sfr[SFR_T2CON - 0x80] |= EXF2
        self._irq_check = True

    def _gated(self, n: int) -> bool:
        gate = self.sfr[SFR_TMOD - 0x80] & (8 << 4 * n)
        return bool(gate) and not self._ext_levels & (4 << n)

    def _sync_timers(self) -> None:
        elapsed, self._timer_sync = self.cycles - self._timer_sync, self.cycles
        if elapsed <= 0:
            return
        sfr, tcon, tmod = self.sfr, self.sfr[SFR_TCON - 0x80], self.sfr[SFR_TMOD - 0x80]
        mode0 = tmod & 3
        if tcon & 0x10 and not tmod & 4 and not self._gated(0):
            if mode0 == 3:
                value = sfr[SFR_TL0 - 0x80] + elapsed
                sfr[SFR_TL0 - 0x80] = value & 0xFF
                overflow = value >> 8
            else:
                overflow = self._count(SFR_TL0 - 0x80, SFR_TH0 - 0x80, mode0, elapsed)
            if overflow:
                sfr[SFR_TCON - 0x80] |= 0x20
                self._irq_check = True
        if mode0 == 3:              # TH0 is a second 8-bit timer controlled by TR1 and TF1
            if tcon & 0x40:
                value = sfr[SFR_TH0 - 0x80] + elapsed
                sfr[SFR_TH0 - 0x80] = value & 0xFF
                if value >> 8:
                    sfr[SFR_TCON - 0x80] |= 0x80
                    self._irq_check = True
        if (tcon & 0x40 or mode0 == 3) and not tmod & 0x40 and not self._gated(1) and tmod >> 4 & 3 != 3:
            if self._count(SFR_TL1 - 0x80, SFR_TH1 - 0x80, tmod >> 4 & 3, elapsed) and mode0 != 3:
                sfr[SFR_TCON - 0x80] |= 0x80
                self._irq_check = True
        if self.timer2:
            control = sfr[SFR_T2CON - 0x80]
            if control & (TR2 | CT2) == TR2:
                self._count2(6 * elapsed if control & (RCLK | TCLK) else elapsed)

    def _next_timer_event(self) -> int:
        """Cycle of the next overflow that can interrupt; polled flags are brought up to date on access."""
        ie = self.sfr[SFR_IE - 0x80]
        if not ie & 0x80 or not ie & (0x2A if self.timer2 else 0x0A):
            return _NEVER
        self._sync_timers()
        sfr, tcon, tmod, due = self.sfr, self.sfr[SFR_TCON - 0x80], self.sfr[SFR_TMOD - 0x80], _NEVER

        def left(tl: int, th: int, mode: int) -> int:
            if mode == 0:
                return 8192 - (sfr[th] << 5 | sfr[tl] & 0x1F)
            return 65536 - (sfr[th] << 8 | sfr[tl]) if mode == 1 else 256 - sfr[tl]

        if ie & 2 and tcon & 0x10 and not tmod & 4 and not self._gated(0):
            due = self.cycles + left(SFR_TL0 - 0x80, SFR_TH0 - 0x80, tmod & 3)
        if ie & 8 and tcon & 0x40:
            if tmod & 3 == 3:
                due = min(due, self.cycles + 256 - sfr[SFR_TH0 - 0x80])
            elif tmod >> 4 & 3 != 3 and not tmod & 0x40 and not self._gated(1):
                due = min(due, self.cycles + left(SFR_TL1 - 0x80, SFR_TH1 - 0x80, tmod >> 4 & 3))
        if self.timer2 and ie & 0x20 and sfr[SFR_T2CON - 0x80] & (TR2 | CT2 | RCLK | TCLK) == TR2:
            value = sfr[SFR_TH2 - 0x80] << 8 | sfr[SFR_TL2 - 0x80]
            due = min(due, self.cycles + ((value - self._reload2() & 0xFFFF) + 1 if self._down2() else 65536 - value))
        return due

    def _flag_event(self) -> int:
        """Cycle until which the counts as they were last computed set no flag, whether it interrupts or not."""
        sfr, tcon, tmod = self.sfr, self.sfr[SFR_TCON - 0x80], self.sfr[SFR_TMOD - 0x80]
        since, due = self._timer_sync, _NEVER

        def left(tl: int, th: int, mode: int) -> int:
            if mode == 0:
                return 8192 - (sfr[th] << 5 | sfr[tl] & 0x1F)
            return 65536 - (sfr[th] << 8 | sfr[tl]) if mode == 1 else 256 - sfr[tl]

        if tcon & 0x10 and not tmod & 4 and not self._gated(0):
            due = since + left(SFR_TL0 - 0x80, SFR_TH0 - 0x80, tmod & 3)
        if tcon & 0x40:
            if tmod & 3 == 3:
                due = min(due, since + 256 - sfr[SFR_TH0 - 0x80])
            elif tmod >> 4 & 3 != 3 and not tmod & 0x40 and not self._gated(1):
                due = min(due, since + left(SFR_TL1 - 0x80, SFR_TH1 - 0x80, tmod >> 4 & 3))
        if self.timer2 and sfr[SFR_T2CON - 0x80] & (TR2 | CT2 | RCLK | TCLK) == TR2:
            value = sfr[SFR_TH2 - 0x80] << 8 | sfr[SFR_TL2 - 0x80]
            due = min(due, since + ((value - self._reload2() & 0xFFFF) + 1 if self._down2() else 65536 - value))
        return due

    # ------------------------------------------------------------- pins and UART
    def set_port_input(self, port: str, value: int) -> None:
        """Levels the circuit puts on a port. P3 also feeds INT0/INT1 and the counter inputs."""
        value &= 0xFF
        self.pin_inputs[port] = value
        if port == "P1" and self.timer2:
            self._timer2_inputs(value)
        if port != "P3" or value == self._ext_levels:
            return
        self._sync_timers()
        falling, self._ext_levels = self._ext_levels & ~value, value
        tcon, tmod = self.sfr[SFR_TCON - 0x80], self.sfr[SFR_TMOD - 0x80]
        for n in (0, 1):
            if tcon & (1 << 2 * n):                       # ITn: edge triggered
                if falling & (4 << n):
                    self.sfr[SFR_TCON - 0x80] |= 2 << 2 * n
            if falling & (0x10 << n) and tmod & (4 << 4 * n) and tcon & (0x10 << 2 * n) and not self._gated(n):
                base = (SFR_TL0 - 0x80, SFR_TH0 - 0x80) if n == 0 else (SFR_TL1 - 0x80, SFR_TH1 - 0x80)
                if self._count(*base, tmod >> 4 * n & 3, 1):
                    self.sfr[SFR_TCON - 0x80] |= 0x20 << 2 * n
        self._irq_check = True

    def send_uart(self, data: bytes, ninth: int = 1) -> int:
        """Deliver bytes to the receiver, spaced by the configured frame time.

        Modes 2 and 3 take `ninth` as bit RB8; a sender of eight bits has its stop bit there."""
        self.uart_rx.extend(value | ninth << 8 for value in data)
        if self._rx_due == _NEVER:
            self._schedule_rx()
        return len(data)

    def _frame_bits(self) -> int:
        return (8, 10, 11, 11)[self.sfr[SFR_SCON - 0x80] >> 6]

    def _schedule_rx(self) -> None:
        bit = self._bit_cycles(RCLK)
        ready = self.uart_rx and bit and self.sfr[SFR_SCON - 0x80] & 0x10
        self._rx_due = self.cycles + max(1, round(bit * self._frame_bits())) if ready else _NEVER

    def _start_tx(self, value: int) -> None:
        self.uart_tx.append(value)
        bit = self._bit_cycles()
        if not bit:                 # no baud clock: the frame never completes, as on the chip
            return
        scon = self.sfr[SFR_SCON - 0x80]
        mode = scon >> 6
        start = max(self.cycles, self._tx_done if self._tx_done != _NEVER else 0)
        if mode:
            levels = [0, *(value >> i & 1 for i in range(8))]
            if mode >= 2:
                levels.append(scon >> 3 & 1)
            levels.append(1)
            for i, level in enumerate(levels):
                self._tx_edges.append((start + round(i * bit), level))
        self._tx_done = start + max(1, round(self._frame_bits() * bit))

    def _pin_latch(self, port: str) -> int:
        value = self.sfr[PORT_SFRS[port] - 0x80]
        return value & ~2 if port == "P3" and not self._txd else value

    def _service_uart(self) -> None:
        while self._tx_edges and self._tx_edges[0][0] <= self.cycles:
            at, level = self._tx_edges.popleft()
            if level != self._txd:
                self._txd = level
                self.port_events.append((at, "P3", self._pin_latch("P3")))
        if self._tx_done <= self.cycles:
            self._tx_done = _NEVER
            self.sfr[SFR_SCON - 0x80] |= 2
            self._irq_check = True
        if self._rx_due <= self.cycles:
            scon = self.sfr[SFR_SCON - 0x80]
            if scon & 0x10 and not scon & 1 and self.uart_rx:
                value = self.uart_rx.popleft()
                ninth = scon >> 6 == 1 or value >> 8 and scon >> 6
                if ninth or not scon >> 7 or not scon & 0x20:      # SM2: only frames with the ninth bit count
                    self._rx_sbuf = value & 0xFF
                    self.sfr[SFR_SCON - 0x80] = scon & ~4 | 1 | (4 if ninth else 0)
                    self._irq_check = True
                self._schedule_rx()
            else:                   # receiver busy: the sender waits for RI, nothing is lost
                self._rx_due = self.cycles + 16 if self.uart_rx else _NEVER

    # -------------------------------------------------------------- memory / SFR
    def _read_sfr(self, addr: int) -> int:
        port = _PORT_NAMES.get(addr)
        if port is not None:
            if self.lockstep and self.port_events:
                raise _SyncNeeded
            return self.sfr[addr - 0x80] & self.pin_inputs[port]
        if addr in self._timed:
            self._sync_timers()
        elif addr == SFR_SBUF:
            return self._rx_sbuf
        return self.sfr[addr - 0x80]

    def _write_sfr(self, addr: int, val: int) -> None:
        val &= 0xFF
        i = addr - 0x80
        if addr == SFR_ACC:
            self.sfr[i] = val
            self.sfr[SFR_PSW - 0x80] = self.sfr[SFR_PSW - 0x80] & 0xFE | _PARITY[val]
            return
        if addr == SFR_PSW:
            self.sfr[i] = val & 0xFE | _PARITY[self.sfr[SFR_ACC - 0x80]]
            return
        port = _PORT_NAMES.get(addr)
        if port is not None:
            if self.sfr[i] != val:
                self.sfr[i] = val
                self.port_events.append((self.cycles, port, self._pin_latch(port)))
            return
        if addr == SFR_SBUF:
            self._start_tx(val)
            self._irq_check = True
            return
        if addr in self._timed:
            self._sync_timers()
            if addr == SFR_T2MOD:
                val &= 3
                if val & 2 and self.timer2:
                    self.notes["T2"] = "the clock output of timer 2 on P1.0 is not simulated"
        self.sfr[i] = val
        if addr in self._timed or addr in _IRQ_SFRS:
            self._irq_check = True
            if addr in (SFR_IE, SFR_IP):
                self._irq_hold = True
            if self.uart_rx and self._rx_due == _NEVER:
                self._schedule_rx()
        elif addr == SFR_PCON and val & 3:
            self._irq_check = True
            if val & 2:
                self.halted = True

    def read_direct(self, addr: int) -> int:
        addr &= 0xFF
        return self.iram[addr] if addr < 0x80 else self._read_sfr(addr)

    def _read_latch(self, addr: int) -> int:
        """Read-modify-write instructions use the port latch, never the pins."""
        return self.sfr[addr - 0x80] if addr in _PORT_NAMES else self.read_direct(addr)

    def write_direct(self, addr: int, val: int) -> None:
        addr &= 0xFF
        if addr < 0x80:
            self.iram[addr] = val & 0xFF
        else:
            self._write_sfr(addr, val)

    def _read_bit(self, bit: int, latch: bool = False) -> int:
        addr = 0x20 + (bit >> 3) if bit < 0x80 else bit & 0xF8
        return (self._read_latch(addr) if latch else self.read_direct(addr)) >> (bit & 7) & 1

    def _write_bit(self, bit: int, value: int) -> None:
        addr, mask = 0x20 + (bit >> 3) if bit < 0x80 else bit & 0xF8, 1 << (bit & 7)
        old = self._read_latch(addr)
        self.write_direct(addr, old | mask if value else old & ~mask)

    def _indirect(self, addr: int) -> int:
        return self.iram[addr] if addr < len(self.iram) else 0xFF

    def _write_indirect(self, addr: int, val: int) -> None:
        if addr < len(self.iram):
            self.iram[addr] = val

    def _push(self, val: int) -> None:
        sp = self.sfr[1] = self.sfr[1] + 1 & 0xFF
        self._write_indirect(sp, val)

    def _pop(self) -> int:
        sp = self.sfr[1]
        self.sfr[1] = sp - 1 & 0xFF
        return self._indirect(sp)

    # --------------------------------------------------------------- opcode table
    def _build_table(self) -> list:
        """One closure per opcode. Each returns its machine cycles; self.pc is past the opcode."""
        iram, sfr, rom, xram = self.iram, self.sfr, self.rom, self.xram
        ACC, PSW, DPL, DPH, B, P2 = (a - 0x80 for a in (SFR_ACC, SFR_PSW, SFR_DPL, SFR_DPH, SFR_B, SFR_P2))
        ops: list = [None] * 256

        def fetch() -> int:
            value = rom[self.pc]
            self.pc = self.pc + 1 & 0xFFFF
            return value

        def branch(rel: int, taken) -> None:
            if taken:
                self.pc = self.pc + (rel - 256 if rel > 127 else rel) & 0xFFFF

        def set_a(value: int) -> None:
            sfr[ACC] = value
            sfr[PSW] = sfr[PSW] & 0xFE | _PARITY[value]

        def bank() -> int:
            return sfr[PSW] & 0x18

        # Operand accessors: (read, write, extra bytes). Column 4 differs per row, 5 direct, 6-7 @Ri, 8-F Rn.
        def source(col: int):
            if col == 4:
                return fetch
            if col == 5:
                return lambda: self.read_direct(fetch())
            if col < 8:
                return lambda: self._indirect(iram[bank() + col - 6])
            return lambda: iram[bank() + col - 8]

        def add(value: int, carry: int) -> None:
            a = sfr[ACC]
            total = a + value + carry
            r = total & 0xFF
            flags = (_CY if total > 255 else 0) | (_AC if (a & 15) + (value & 15) + carry > 15 else 0) | \
                    (_OV if ~(a ^ value) & (a ^ r) & 0x80 else 0)
            sfr[PSW] = sfr[PSW] & 0x3B | flags
            set_a(r)

        def subb(value: int) -> None:
            a, carry = sfr[ACC], sfr[PSW] >> 7
            total = a - value - carry
            r = total & 0xFF
            flags = (_CY if total < 0 else 0) | (_AC if (a & 15) - (value & 15) - carry < 0 else 0) | \
                    (_OV if (a ^ value) & (a ^ r) & 0x80 else 0)
            sfr[PSW] = sfr[PSW] & 0x3B | flags
            set_a(r)

        def carry_to(value) -> None:
            sfr[PSW] = sfr[PSW] | _CY if value else sfr[PSW] & 0x7F

        def make(fn, cycles: int):
            def op() -> int:
                fn()
                return cycles
            return op

        for col in range(4, 16):
            get = source(col)
            ops[0x20 | col] = make(lambda get=get: add(get(), 0), 1)
            ops[0x30 | col] = make(lambda get=get: add(get(), sfr[PSW] >> 7), 1)
            ops[0x40 | col] = make(lambda get=get: set_a(sfr[ACC] | get()), 1)
            ops[0x50 | col] = make(lambda get=get: set_a(sfr[ACC] & get()), 1)
            ops[0x60 | col] = make(lambda get=get: set_a(sfr[ACC] ^ get()), 1)
            ops[0x90 | col] = make(lambda get=get: subb(get()), 1)
            if col >= 5:
                ops[0xE0 | col] = make(lambda get=get: set_a(get()), 1)
        ops[0x74] = make(lambda: set_a(fetch()), 1)

        def incdec(col: int, delta: int):
            if col == 4:
                return lambda: set_a(sfr[ACC] + delta & 0xFF)
            if col == 5:
                def direct():
                    addr = fetch()
                    self.write_direct(addr, self._read_latch(addr) + delta & 0xFF)
                return direct
            if col < 8:
                def indirect():
                    addr = iram[bank() + col - 6]
                    self._write_indirect(addr, self._indirect(addr) + delta & 0xFF)
                return indirect

            def register():
                r = bank() + col - 8
                iram[r] = iram[r] + delta & 0xFF
            return register

        for col in range(4, 16):
            ops[col] = make(incdec(col, 1), 1)
            ops[0x10 | col] = make(incdec(col, -1), 1)

        def store(col: int, read, order_direct_first: bool = True):
            """MOV <col>, <read()>; the destination byte precedes an immediate or direct source."""
            if col == 5:
                def direct():
                    addr = fetch()
                    self.write_direct(addr, read())
                return direct
            if col < 8:
                def indirect():
                    addr = iram[bank() + col - 6]
                    self._write_indirect(addr, read())
                return indirect

            def register():
                r = bank() + col - 8
                iram[r] = read()
            return register

        for col in range(5, 16):
            ops[0x70 | col] = make(store(col, fetch), 2 if col == 5 else 1)
            ops[0xF0 | col] = make(store(col, lambda: sfr[ACC]), 1)
            if col >= 6:
                get = source(col)

                def to_direct(get=get):
                    self.write_direct(fetch(), get())
                ops[0x80 | col] = make(to_direct, 2)
                ops[0xA0 | col] = make(store(col, lambda: self.read_direct(fetch())), 2)

        def mov_direct_direct():
            value = self.read_direct(fetch())
            self.write_direct(fetch(), value)
        ops[0x85] = make(mov_direct_direct, 2)

        def cjne(left):
            def op():
                a, b = left()
                rel = fetch()
                carry_to(a < b)
                branch(rel, a != b)
            return op
        ops[0xB4] = make(cjne(lambda: (sfr[ACC], fetch())), 2)
        ops[0xB5] = make(cjne(lambda: (sfr[ACC], self.read_direct(fetch()))), 2)
        for col in range(6, 16):
            get = source(col)
            ops[0xB0 | col] = make(cjne(lambda get=get: (get(), fetch())), 2)

        def xch(col: int):
            if col == 5:
                def direct():
                    addr = fetch()
                    value = self.read_direct(addr)
                    self.write_direct(addr, sfr[ACC])
                    set_a(value)
                return direct

            def memory():
                addr = iram[bank() + col - 6] if col < 8 else bank() + col - 8
                value = self._indirect(addr)
                self._write_indirect(addr, sfr[ACC])
                set_a(value)
            return memory

        def xchd(ri: int):
            def op():
                addr = iram[bank() + ri]
                value, a = self._indirect(addr), sfr[ACC]
                self._write_indirect(addr, value & 0xF0 | a & 15)
                set_a(a & 0xF0 | value & 15)
            return op

        def djnz_reg(n: int):
            def op() -> int:
                r = bank() + n
                rel = fetch()
                value = iram[r] = iram[r] - 1 & 0xFF
                if value and rel == 0xFE:
                    # Delay loop `DJNZ Rn,$`: run it in one go, up to the next event.
                    skip = min(value - 1, max(0, (self._limit - self.cycles) // 2 - 1))
                    if skip > 0:
                        iram[r] = value - skip
                        branch(rel, True)
                        return 2 + 2 * skip
                branch(rel, value)
                return 2
            return op

        for col in range(5, 16):
            ops[0xC0 | col] = make(xch(col), 1)
        for ri in (0, 1):
            ops[0xD6 | ri] = make(xchd(ri), 1)
        for n in range(8):
            ops[0xD8 | n] = djnz_reg(n)

        def djnz_direct():
            addr, rel = fetch(), fetch()
            value = self._read_latch(addr) - 1 & 0xFF
            self.write_direct(addr, value)
            branch(rel, value)
        ops[0xD5] = make(djnz_direct, 2)

        # Jumps and calls
        def ajmp(page: int, call: bool):
            def op():
                low = fetch()
                if call:
                    self._push(self.pc & 0xFF)
                    self._push(self.pc >> 8)
                self.pc = self.pc & 0xF800 | page << 8 | low
            return op

        def ljmp():
            high = fetch()
            self.pc = high << 8 | fetch()

        def lcall():
            high, low = fetch(), fetch()
            self._push(self.pc & 0xFF)
            self._push(self.pc >> 8)
            self.pc = high << 8 | low

        def ret():
            high = self._pop()
            self.pc = high << 8 | self._pop()

        def reti():
            ret()
            if self._in_service:
                self._in_service.pop()
            self._irq_check = self._irq_hold = True

        def sjmp() -> int:
            rel = fetch()
            branch(rel, True)
            if rel == 0xFE:         # `SJMP $`: nothing but an interrupt ends it
                return 2 * max(1, (self._limit - self.cycles + 1) // 2)
            return 2

        def jmp_dptr():
            self.pc = (sfr[DPH] << 8 | sfr[DPL]) + sfr[ACC] & 0xFFFF

        for page in range(8):
            ops[page << 5 | 0x01] = make(ajmp(page, False), 2)
            ops[page << 5 | 0x11] = make(ajmp(page, True), 2)

        def bit_branch(taken_when: int, clear: bool = False):
            def op():
                start, bit = self.pc, fetch()
                rel = fetch()
                try:
                    value = self._read_bit(bit, latch=clear)
                except _SyncNeeded:
                    self.pc = start
                    raise
                if value == taken_when:
                    if clear:
                        self._write_bit(bit, 0)
                    branch(rel, True)
            return op

        def rel_if(test):
            def op():
                rel = fetch()
                branch(rel, test())
            return op

        def logic_direct(fn, immediate: bool):
            def op():
                addr = fetch()
                self.write_direct(addr, fn(self._read_latch(addr), fetch() if immediate else sfr[ACC]))
            return op

        def rotate(left: bool, through: bool):
            def op():
                a, c = sfr[ACC], sfr[PSW] >> 7
                if left:
                    value = a << 1 & 0xFF | (c if through else a >> 7)
                    out = a >> 7
                else:
                    value = a >> 1 | (c if through else a & 1) << 7
                    out = a & 1
                if through:
                    carry_to(out)
                set_a(value)
            return op

        def mul():
            product = sfr[ACC] * sfr[B]
            sfr[PSW] = sfr[PSW] & 0x7B | (_OV if product > 255 else 0)
            sfr[B] = product >> 8
            set_a(product & 0xFF)

        def div():
            a, b = sfr[ACC], sfr[B]
            sfr[PSW] = sfr[PSW] & 0x7B | (0 if b else _OV)
            if b:
                quotient, sfr[B] = divmod(a, b)
                set_a(quotient)

        def da():
            a, psw = sfr[ACC], sfr[PSW]
            carry = psw & _CY
            if a & 15 > 9 or psw & _AC:
                a += 6
                carry |= a >> 8
                a &= 0xFF
            if a > 0x9F or carry:
                a += 0x60
                carry |= a >> 8
            if carry:                       # DA A can set the carry, it never clears it
                sfr[PSW] |= _CY
            set_a(a & 0xFF)

        def inc_dptr():
            value = (sfr[DPH] << 8 | sfr[DPL]) + 1
            sfr[DPH], sfr[DPL] = value >> 8 & 0xFF, value & 0xFF

        def mov_dptr():
            sfr[DPH] = fetch()
            sfr[DPL] = fetch()

        def movc_pc():
            set_a(rom[self.pc + sfr[ACC] & 0xFFFF])

        def movc_dptr():
            set_a(rom[(sfr[DPH] << 8 | sfr[DPL]) + sfr[ACC] & 0xFFFF])

        def push():
            self._push(self.read_direct(fetch()))

        def pop():
            value = self._pop()
            self.write_direct(fetch(), value)

        def xaddr(ri: int):
            return lambda: sfr[P2] << 8 | iram[bank() + ri]

        def dptr() -> int:
            return sfr[DPH] << 8 | sfr[DPL]

        def store_x(address):
            def op():
                xram[address()] = sfr[ACC]
            return op

        def bit_to_carry(fn):
            def op():
                value = self._read_bit(fetch())
                carry_to(fn(sfr[PSW] >> 7, value))
            return op

        def set_bit(value):
            return lambda: self._write_bit(fetch(), value)

        def cpl_bit():
            bit = fetch()
            self._write_bit(bit, not self._read_bit(bit, latch=True))

        ops[0x00] = make(lambda: None, 1)
        ops[0x02], ops[0x12] = make(ljmp, 2), make(lcall, 2)
        ops[0x22], ops[0x32] = make(ret, 2), make(reti, 2)
        ops[0x03], ops[0x13] = make(rotate(False, False), 1), make(rotate(False, True), 1)
        ops[0x23], ops[0x33] = make(rotate(True, False), 1), make(rotate(True, True), 1)
        ops[0x10] = make(bit_branch(1, clear=True), 2)
        ops[0x20], ops[0x30] = make(bit_branch(1), 2), make(bit_branch(0), 2)
        ops[0x40] = make(rel_if(lambda: sfr[PSW] & _CY), 2)
        ops[0x50] = make(rel_if(lambda: not sfr[PSW] & _CY), 2)
        ops[0x60] = make(rel_if(lambda: not sfr[ACC]), 2)
        ops[0x70] = make(rel_if(lambda: sfr[ACC]), 2)
        ops[0x80] = sjmp
        for row, fn in ((0x40, lambda x, y: x | y), (0x50, lambda x, y: x & y), (0x60, lambda x, y: x ^ y)):
            ops[row | 2], ops[row | 3] = make(logic_direct(fn, False), 1), make(logic_direct(fn, True), 2)
        ops[0x72] = make(bit_to_carry(lambda c, b: c | b), 2)
        ops[0xA0] = make(bit_to_carry(lambda c, b: c | (not b)), 2)
        ops[0x82] = make(bit_to_carry(lambda c, b: c & b), 2)
        ops[0xB0] = make(bit_to_carry(lambda c, b: c & (not b)), 2)
        ops[0xA2] = make(bit_to_carry(lambda c, b: b), 1)
        ops[0x92] = make(lambda: self._write_bit(fetch(), sfr[PSW] & _CY), 2)
        ops[0x73], ops[0x83], ops[0x93] = make(jmp_dptr, 2), make(movc_pc, 2), make(movc_dptr, 2)
        ops[0x84], ops[0xA4], ops[0xD4] = make(div, 4), make(mul, 4), make(da, 1)
        ops[0x90], ops[0xA3] = make(mov_dptr, 2), make(inc_dptr, 2)
        ops[0xB2], ops[0xC2], ops[0xD2] = make(cpl_bit, 1), make(set_bit(0), 1), make(set_bit(1), 1)
        ops[0xB3] = make(lambda: carry_to(not sfr[PSW] & _CY), 1)
        ops[0xC3], ops[0xD3] = make(lambda: carry_to(0), 1), make(lambda: carry_to(1), 1)
        ops[0xC0], ops[0xD0] = make(push, 2), make(pop, 2)
        ops[0xC4] = make(lambda: set_a(sfr[ACC] >> 4 | sfr[ACC] << 4 & 0xF0), 1)
        ops[0xE4], ops[0xF4] = make(lambda: set_a(0), 1), make(lambda: set_a(sfr[ACC] ^ 0xFF), 1)
        ops[0xE0], ops[0xF0] = make(lambda: set_a(xram[dptr()]), 2), make(store_x(dptr), 2)
        for ri in (0, 1):
            ops[0xE2 | ri] = make(lambda a=xaddr(ri): set_a(xram[a()]), 2)
            ops[0xF2 | ri] = make(store_x(xaddr(ri)), 2)
        return ops

    # --------------------------------------------------------------- interrupts
    def _service_interrupts(self) -> None:
        """Accept the highest pending request that may preempt the current one."""
        self._irq_check = False
        self._sync_timers()
        sfr = self.sfr
        ie, tcon = sfr[SFR_IE - 0x80], sfr[SFR_TCON - 0x80]
        for n in (0, 1):                                   # level triggered: IEn follows the pin
            if not tcon & (1 << 2 * n):
                active = not self._ext_levels & (4 << n) or not sfr[SFR_P3 - 0x80] & (4 << n)
                tcon = tcon | 2 << 2 * n if active else tcon & ~(2 << 2 * n)
        sfr[SFR_TCON - 0x80] = tcon
        if not ie & 0x80:
            return
        pending = (tcon >> 1 & 1) | (tcon >> 5 & 1) << 1 | (tcon >> 3 & 1) << 2 | (tcon >> 7) << 3 | \
                  (1 if sfr[SFR_SCON - 0x80] & 3 else 0) << 4
        if self.timer2 and sfr[SFR_T2CON - 0x80] & (TF2 | EXF2) and not (
                sfr[SFR_T2MOD - 0x80] & 1 and not sfr[SFR_T2CON - 0x80] & TF2):
            pending |= 0x20
        pending &= ie
        if not pending:
            return
        current, ip = self._in_service[-1] if self._in_service else -1, sfr[SFR_IP - 0x80]
        for level, mask in ((1, pending & ip), (0, pending & ~ip)):
            if mask and level > current:
                source = (mask & -mask).bit_length() - 1
                break
        else:
            return
        if source in (1, 3):
            sfr[SFR_TCON - 0x80] &= ~(0x20 if source == 1 else 0x80)
        elif source in (0, 2) and tcon & (1 << source):
            sfr[SFR_TCON - 0x80] &= ~(2 << source)
        sfr[SFR_PCON - 0x80] &= ~1
        self._in_service.append(level)
        self._push(self.pc & 0xFF)
        self._push(self.pc >> 8)
        self.pc = 3 + 8 * source
        self.cycles += 2
        self._irq_check = True

    # ---------------------------------------------------------------- execution
    _limit = 0

    def _step_raw(self) -> None:
        pc = self.pc
        op = self._ops[self.rom[pc]]
        self.pc = pc + 1 & 0xFFFF
        if op is None:
            self.pc = pc
            raise MCS51Error(f"reserved MCS-51 opcode 0x{self.rom[pc]:02X} at 0x{pc:04X}")
        try:
            self.cycles += op()
        except _SyncNeeded:
            self.pc = pc
            raise

    def step(self) -> int:
        """Execute one instruction (and accept one interrupt); returns machine cycles used."""
        start = self.cycles
        self._limit = start + 1
        self._service_uart()
        if self._irq_check and not self._irq_hold:
            self._service_interrupts()
        self._irq_hold = False
        if not self.halted:
            try:
                self._step_raw()
            except _SyncNeeded:
                pass
        self._sync_timers()
        return self.cycles - start

    # ------------------------------------------------------ the compiled library
    def accelerator(self):
        """The compiled core for this one, or None; `native = False` asks for the interpreter alone."""
        if not self.native:
            return None
        context = self._context                     # code and memories are only ever changed in place
        if context is None:
            context = self._context = accelerated.context(self) or False
        return context or None

    def _run_native(self, context, limit: int) -> None:
        """The inner loop of `run_until` with the compiled library, which hands back what it does not do."""
        while self.cycles < limit:
            context.store(self, limit)
            why = context.go()
            context.load(self)
            if why == accelerated.LIMIT:
                return
            if why == accelerated.RETI:
                if self._in_service:
                    self._in_service.pop()
                self._irq_check = self._irq_hold = True
                return
            pc = self.pc
            if why == accelerated.BREAK:
                self.skip, self.stopped = pc, True
                return
            self._step_raw()
            if pc == self.skip:
                self.skip = -1
            if self._irq_check:
                return

    def _run_watched(self, limit: int) -> None:
        """The inner loop with breakpoints or a step: both are looked at before every instruction."""
        watch, stops, first = self.watch, self._breakpoints, True
        while self.cycles < limit and (first or not self._irq_check):
            pc = self.pc
            if pc != self.skip and (pc in stops or watch is not None and watch(pc)):
                self.skip, self.stopped = pc, True
                return
            first = False
            self._step_raw()
            if pc == self.skip:
                self.skip = -1

    def run_until(self, target: int) -> int:
        """Run to machine cycle `target`. Stops earlier only for lockstep and a debugger; returns the cycle reached."""
        sfr = self.sfr
        self.stopped = False
        while self.cycles < target and not self.stopped:
            if self.halted or self.in_reset:                # power down: the oscillator stands still
                self.cycles = self._timer_sync = target
                break
            self._service_uart()
            if self._irq_check and not self._irq_hold:
                self._service_interrupts()
            held, before = self._irq_hold, self.cycles
            if held:
                limit = self.cycles + 1
                self._irq_hold = False
            else:
                limit = min(target, self._tx_done, self._rx_due, self._next_timer_event(),
                            self._tx_edges[0][0] if self._tx_edges else _NEVER)
                if self.link is not None:
                    limit = min(limit, self.link.poll(self.cycles))
            if self._irq_check:
                limit = self.cycles + 1
            self._limit = limit
            if sfr[SFR_PCON - 0x80] & 1:                    # idle: only the peripherals run
                self.cycles = max(limit, self.cycles + 1)
                self._sync_timers()
                continue
            context = self.accelerator() if self.watch is None else None
            try:
                if context is not None:
                    self._run_native(context, limit)
                elif self.watch is not None or self._breakpoints:
                    self._run_watched(limit)
                else:
                    ops, rom = self._ops, self.rom
                    first = True
                    while self.cycles < limit and (first or not self._irq_check):
                        first = False
                        pc = self.pc
                        op = ops[rom[pc]]
                        self.pc = pc + 1 & 0xFFFF
                        if op is None:
                            self.pc = pc
                            raise MCS51Error(f"reserved MCS-51 opcode 0x{rom[pc]:02X} at 0x{pc:04X}")
                        try:
                            self.cycles += op()
                        except _SyncNeeded:
                            self.pc = pc
                            raise
            except _SyncNeeded:
                break
            if self.stopped and self.cycles == before:
                self._irq_hold = held                       # the one instruction before an interrupt is still due
            if self.halted or sfr[SFR_IE - 0x80] & 0xAA > 0x80:
                self._sync_timers()
        self._service_uart()
        return self.cycles

    def run_cycles(self, n_cycles: int) -> int:
        start = self.cycles
        self.run_until(start + n_cycles)
        return self.cycles - start

    def run_for_seconds(self, dt_s: float) -> int:
        return self.run_cycles(max(1, round(dt_s * self.clock_hz / 12.0)))

    # --------------------------------------------------------------- inspection
    def port_outputs(self) -> dict[str, int]:
        """Latch level of every port pin, `P0_0` .. `P3_7` (TXD included)."""
        return {f"{port}_{bit}": self._pin_latch(port) >> bit & 1 for port in PORT_SFRS for bit in range(8)}

    def registers(self) -> dict[str, int]:
        self._sync_timers()
        names = {"ACC": SFR_ACC, "B": SFR_B, "PSW": SFR_PSW, "SP": SFR_SP, "P0": SFR_P0, "P1": SFR_P1,
                 "P2": SFR_P2, "P3": SFR_P3, "TCON": SFR_TCON, "TMOD": SFR_TMOD, "SCON": SFR_SCON, "IE": SFR_IE,
                 **({"T2CON": SFR_T2CON, "TL2": SFR_TL2, "TH2": SFR_TH2} if self.timer2 else {})}
        regs = {"PC": self.pc, **{name: self.sfr[addr - 0x80] for name, addr in names.items()}}
        regs["DPTR"] = self.sfr[SFR_DPH - 0x80] << 8 | self.sfr[SFR_DPL - 0x80]
        base = self.sfr[SFR_PSW - 0x80] & 0x18
        regs.update({f"R{i}": self.iram[base + i] for i in range(8)})
        return regs
