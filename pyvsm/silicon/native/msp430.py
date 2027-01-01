"""The state of an `MSP430Core` as `msp430.c` sees it.

The 64 KiB of memory are the bytearray of the core itself; the registers and the cycle counter are copied in
before a run and back after it. Which peripheral registers a read does not change is told by a table."""

from __future__ import annotations

import ctypes
import struct

from . import address_of, function, library

LIMIT, BAIL, BREAK, LOAD, STORE, LOOK = range(6)        # why a run returned, as in pvcore.h and msp430.c
_LOADED, _STORED = 1, 2
# cycles limit skip; r0..r15; ready value blocked p1_ext p2_ext returns; address size data ram_end; then pointers
_STATE = struct.Struct("<3q16I10I")
_POINTERS = struct.Struct("<3Q")
_REPLY = struct.Struct("<5I")                           # ready value blocked p1_ext p2_ext
_ACCESS = struct.Struct("<3I")
_WORD = struct.Struct("<q")
_LIMIT_AT, _REPLY_AT, _ACCESS_AT = 8, 88, 112
# A timer on SMCLK counts a binary fraction of the cycles, so it may be brought up to date at any time. With ACLK
# the rounding would depend on when that happens: its registers are read as the interpreter reads them.
_TIMERS = (0x160, 0x180)
_ALWAYS_ASK = (0x11E, 0x120, 0x12E, 0x1B4)              # TA1IV, WDTCTL, TA0IV, ADC10MEM
_RXBUF = 0x66                                           # of USCI_A0 as UART


class Msp430Context:
    def __init__(self, core) -> None:
        self.run_function = function("pv_msp430_run")
        self.buffer = bytearray(function("pv_msp430_size", ctypes.c_size_t, ())())
        self.absent = getattr(core, "absent", {})
        self.plain = bytearray(512)
        for at in (*range(0x100), *range(0x100, 0x200, 2)):
            self.plain[at] = at not in self.absent and at not in _ALWAYS_ASK and at != _RXBUF
        self.kinds = None                               # of the units and timers, for which the table is right
        self.marks = None
        if core.breakpoints:
            self.marks = bytearray(4096)
            for address in core.breakpoints:
                if 0 <= address < 0x10000 and not address & 1:
                    self.marks[address >> 4] |= 1 << (address >> 1 & 7)
        self.memory = core.mem
        held = [address_of(b) if b is not None else (0, None) for b in (core.mem, self.plain, self.marks)]
        self.holders = [holder for _, holder in held]
        _POINTERS.pack_into(self.buffer, _STATE.size, *(address for address, _ in held))
        self.address, holder = address_of(self.buffer)
        self.holders.append(holder)

    def fits(self, core) -> bool:
        return self.memory is core.mem

    def _table(self, core) -> None:
        """The registers of a serial unit in use and of the timers, whose reading depends on their state."""
        mem = core.mem
        # UCA0CTL0 and UCB0CTL0: UCSYNC; TA0CTL and TA1CTL: clocked by ACLK, whose rate is no binary fraction.
        kinds = mem[0x60] & 1, mem[0x68] & 1, mem[0x161] & 3 == 1, mem[0x181] & 3 == 1
        if kinds == self.kinds:
            return
        self.kinds = kinds
        plain, absent = self.plain, self.absent
        for unit in core.usci.values():
            for at in unit.registers:
                plain[at] = not unit.enabled and at not in absent and at != _RXBUF
        for base, inexact in zip(_TIMERS, kinds[2:]):
            for at in range(base, base + 0x20, 2):
                plain[at] = not inexact and at != base + 0x10 and at not in absent    # the count moves all the time

    def store(self, core, limit: int) -> None:
        """Copy the state of the core in, for a run up to `limit`."""
        self._table(core)
        _STATE.pack_into(self.buffer, 0, core.cycles, limit, core.skip, *core.regs,
                         0, 0, core.lockstep and bool(core.pin_events), core.p1_ext, core.p2_ext, 0, 0, 0, 0, core.ram_end)

    def go(self) -> int:
        """Run; returns LIMIT, or why Python has to do something."""
        return self.run_function(self.address)

    def load(self, core) -> None:
        """Copy the state back into the core."""
        out = _STATE.unpack_from(self.buffer)
        if out[0] != core.cycles:
            core._started = True
        core.cycles, core.skip = out[0], out[2]
        core.regs[:] = out[3:19]
        core.interrupt_depth = max(0, core.interrupt_depth - out[24])

    def cycles(self) -> int:
        """When the instruction of an access began."""
        return _WORD.unpack_from(self.buffer)[0]

    def access(self) -> tuple[int, int, int]:
        """(address, size in bytes, value to store) of a load or store for Python."""
        return _ACCESS.unpack_from(self.buffer, _ACCESS_AT)

    def reply(self, core, stored: bool, value: int = 0) -> None:
        """The access is done; `value` was read. If a peripheral has changed, the run ends after this instruction."""
        _REPLY.pack_into(self.buffer, _REPLY_AT, _STORED if stored else _LOADED, value,
                         core.lockstep and bool(core.pin_events), core.p1_ext, core.p2_ext)
        self._table(core)
        if core._dirty:
            _WORD.pack_into(self.buffer, _LIMIT_AT, self.cycles() + 1)


def context(core) -> Msp430Context | None:
    return Msp430Context(core) if library() else None


__all__ = ["BAIL", "BREAK", "LIMIT", "LOAD", "LOOK", "STORE", "Msp430Context", "context"]
