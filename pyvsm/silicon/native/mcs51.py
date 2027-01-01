"""The state of an `MCS51Core` as `mcs51.c` sees it.

Code, internal and external RAM and the special function registers are the bytearrays of the core itself; the
program counter, the port inputs and the cycle counter are copied in before a run and back after it."""

from __future__ import annotations

import ctypes
import struct

from . import address_of, function, library

LIMIT, BAIL, BREAK, RETI = 0, 1, 2, 5                   # why a run returned, as in pvcore.h and mcs51.c
# cycles limit flags_until skip; pc blocked pins timer2 xram_there noted_ports iram_size unused; then pointers
_STATE = struct.Struct("<4q8I")
_POINTERS = struct.Struct("<5Q")


class Mcs51Context:
    def __init__(self, core) -> None:
        self.run_function = function("pv_mcs51_run")
        self.buffer = bytearray(function("pv_mcs51_size", ctypes.c_size_t, ())())
        marks = None
        if core.breakpoints:
            marks = bytearray(8192)
            for address in core.breakpoints:
                if 0 <= address < 0x10000:
                    marks[address >> 3] |= 1 << (address & 7)
        held = [address_of(b) if b is not None else (0, None) for b in (core.rom, core.iram, core.sfr, core.xram, marks)]
        self.holders = [holder for _, holder in held]
        _POINTERS.pack_into(self.buffer, _STATE.size, *(address for address, _ in held))
        self.address, holder = address_of(self.buffer)
        self.holders.append(holder)

    def store(self, core, limit: int) -> None:
        """Copy the state of the core in, for a run up to `limit`."""
        pins = core.pin_inputs
        _STATE.pack_into(self.buffer, 0, core.cycles, limit, core._flag_event(), core.skip, core.pc,
                         core.lockstep and bool(core.port_events), pins["P0"] | pins["P1"] << 8 | pins["P2"] << 16 | pins["P3"] << 24,
                         core.timer2, core.xram_there, core.noted_ports, len(core.iram), 0)

    def go(self) -> int:
        """Run; returns LIMIT, or why Python has to do something."""
        return self.run_function(self.address)

    def load(self, core) -> None:
        """Copy the state back into the core."""
        cycles, _, _, core.skip, core.pc, *_ = _STATE.unpack_from(self.buffer)
        core.cycles = cycles


def context(core) -> Mcs51Context | None:
    return Mcs51Context(core) if library() else None


__all__ = ["BAIL", "BREAK", "LIMIT", "RETI", "Mcs51Context", "context"]
