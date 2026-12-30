"""The state of a `CortexMCore` as `cortex_m.c` sees it.

The memories and FPU registers are the bytearrays of the core itself. Core registers, flags and counters are
few and are copied in before a run and back after it, so that the core stays an ordinary Python object."""

from __future__ import annotations

import ctypes
import struct

from . import address_of, function, library

LIMIT, BAIL, BREAK, LOAD, STORE = range(5)      # why a run returned, as in pvcore.h
FLASH = 0x08000000
# r0 to r15; n z c v q ge it control fpscr fpccr fpu_on fresh; cycles limit monitor skip
_STATE = struct.Struct("<28I4q")
_POINTERS = struct.Struct("<11Q")
# after them: ready, then address, size, value and next instruction of an access
_ACCESS = struct.Struct("<4I")
_ACCESS_AT = _STATE.size + _POINTERS.size + 4
_REPLY, _WORD, _CYCLES = struct.Struct("<I"), struct.Struct("<I"), struct.Struct("<q")
_CYCLES_AT, _FRESH_AT = 28 * 4, 27 * 4


class CortexContext:
    def __init__(self, core) -> None:
        self.run_function = function("pv_arm_run")
        self.buffer = bytearray(function("pv_arm_size", ctypes.c_size_t, ())())
        entry = function("pv_arm_entry_size", ctypes.c_size_t, ())()
        used = len(core.flash.rstrip(b"\0"))                    # decoded entries for the program, not for empty flash
        self.cache = bytearray(entry * ((used + 1) // 2 + 8))
        self.marks = None
        if core.breakpoints:
            self.marks = bytearray((len(core.flash) + 15) // 16)
            for address in core.breakpoints:
                offset = address - FLASH if 0 <= address - FLASH < len(core.flash) else address
                if 0 <= offset < len(core.flash):
                    self.marks[offset >> 4] |= 1 << (offset >> 1 & 7)
        buffers = (core.flash, core.sram, core.ccm, core.singles, self.cache, self.marks)
        held = [address_of(b) if b is not None else (0, None) for b in buffers]
        self.holders = [holder for _, holder in held]
        self.memories = core.flash, core.sram, core.ccm, core.singles
        _POINTERS.pack_into(self.buffer, _STATE.size, *(address for address, _ in held),
                            len(core.flash), len(core.sram), len(core.ccm), len(self.cache) // entry, core.m3)
        self.address, holder = address_of(self.buffer)
        self.holders.append(holder)

    def fits(self, core) -> bool:
        flash, sram, ccm, singles = self.memories
        return flash is core.flash and sram is core.sram and ccm is core.ccm and singles is core.singles

    def store(self, core, limit: int, fresh: bool) -> None:
        """Copy the state of the core in, for a run up to `limit`."""
        monitor = core.monitor
        _STATE.pack_into(self.buffer, 0, *core.regs, core.n, core.z, core.c, core.v, core.q, core.ge, core.it, core.control,
                         core.fpscr, core.fpccr, core.scs.get(0xE000ED88, 0) >> 20 & 15 == 15, fresh,
                         core.cycles, limit, -1 if monitor is None else monitor, core.skip)

    def go(self) -> int:
        """Run; returns LIMIT, or why Python has to do something."""
        return self.run_function(self.address)

    def load(self, core) -> None:
        """Copy the state back into the core."""
        out = _STATE.unpack_from(self.buffer)
        core.regs[:] = out[:16]
        core.n, core.z, core.c, core.v, core.q, core.ge, core.it, core.control, core.fpscr = out[16:25]
        core.cycles, _, monitor, core.skip = out[28:]
        core.monitor = None if monitor < 0 else monitor

    def cycles(self) -> int:
        return _CYCLES.unpack_from(self.buffer, _CYCLES_AT)[0]

    def access(self) -> tuple[int, int, int, int]:
        """(address, size, value to store, address of the next instruction) of a load or store for Python."""
        return _ACCESS.unpack_from(self.buffer, _ACCESS_AT)

    def reply(self, value: int = 0, last: bool = False) -> None:
        """The access is done; `value` was read. With `last` the run ends after this instruction."""
        _REPLY.pack_into(self.buffer, _ACCESS_AT - 4, 1)
        _WORD.pack_into(self.buffer, _ACCESS_AT + 8, value)
        if last:
            _CYCLES.pack_into(self.buffer, _CYCLES_AT + 8, self.cycles() + 1)

    def keep(self, fresh: bool) -> None:
        """Whether the next run has to forget which states it saw."""
        _REPLY.pack_into(self.buffer, _FRESH_AT, fresh)

    def run(self, core, limit: int, fresh: bool) -> int:
        """One run from the state of the core and back into it."""
        self.store(core, limit, fresh)
        why = self.go()
        self.load(core)
        return why

def context(core) -> CortexContext | None:
    return CortexContext(core) if library() else None


__all__ = ["BAIL", "BREAK", "LIMIT", "LOAD", "STORE", "CortexContext", "context"]
