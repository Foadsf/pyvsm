"""The state of an `AvrCore` as `avr.c` sees it.

Registers, SRAM and flash are the bytearrays of the core itself. The program counter, the flags, the stack
pointer and the cycle counter are copied in before a run and back after it. What an address of the I/O space
means comes from the same tables that the Python core uses, and so does the meaning of every instruction."""

from __future__ import annotations

import ctypes
import struct

from . import address_of, function, library
from ..avr_timer import NEVER

LIMIT, BAIL, BREAK, LOAD, STORE, DECODE, QUEUE = range(7)      # why a run returned, as in pvcore.h and avr.c
TO_PYTHON, MEMORY, STACK_LOW, STACK_HIGH, STATUS, PIN, IGNORED, SAME, SPI_DATA = range(9)     # registers of the I/O space
IO_SPACE = 0x200
SPL, SREG = 0x5D, 0x5F
# cycles limit wdt_from now; address value ready busy forget; first jumped fresh pc sreg sp irq returns raised
_STATE = struct.Struct("<4q14I")
# word_mask flash_mask ram_start ram_end stack_mask big rampz eind; then pointers
_CHIP = struct.Struct("<8I8Q")
_ACCESS, _CYCLES, _LIMIT = struct.Struct("<q2I"), struct.Struct("<q"), struct.Struct("<q")
_REPLY = struct.Struct("<4I")                           # value ready busy forget
_ENTRY = struct.Struct("<4BI")
_STREAM = struct.Struct("<2q5I4x")                      # done length; armed incoming queued data status; then the queue
_QUEUED, _QUEUE_SIZE = 24, 4096
_ACCESS_AT, _REPLY_AT, _LIMIT_AT, _WATCHDOG_AT = 24, 36, 8, 16
_ALL = 0xFFFFFFFF
_ENDS = frozenset(("JMP", "RJMP", "IJMP", "EIJMP", "RET", "RETI", "ILLEGAL"))
_operations: dict[str, int] = {}


def operations() -> dict[str, int]:
    """Number of each operation, from the library."""
    if not _operations:
        names = function("pv_avr_operations", ctypes.c_char_p, ())().decode().split()
        _operations.update({name: number for number, name in enumerate(names)})
    return _operations


class AvrContext:
    def __init__(self, core) -> None:
        self.run_function = function("pv_avr_run")
        self.buffer = bytearray(function("pv_avr_size", ctypes.c_size_t, ())())
        if function("pv_avr_entry_size", ctypes.c_size_t, ())() != _ENTRY.size:
            raise RuntimeError("the library has another layout")
        self.numbers = operations()
        self.words = core.word_mask + 1
        self.entries = bytearray(_ENTRY.size * self.words)
        self.marks = None
        if core.breakpoints:
            self.marks = bytearray((self.words + 7) // 8)
            for address in core.breakpoints:
                if 0 <= address < 2 * self.words and not address & 1:
                    self.marks[address >> 4] |= 1 << (address >> 1 & 7)
        self.readers, self.writers, self.masks = core.register_kinds()
        self.memories = core.mem, core.flash
        buffers = (core.mem, core.flash, self.entries, self.marks, bytearray(len(core.mem)), self.readers, self.writers, self.masks)
        held = [address_of(b) if b is not None else (0, None) for b in buffers]
        self.holders = [holder for _, holder in held]
        _CHIP.pack_into(self.buffer, _STATE.size, core.word_mask, len(core.flash) - 1, core.ram_start, core.ram_end, core.chip.stack_mask,
                        bool(core.chip.big), 0x5B, 0x5C, *(address for address, _ in held))
        self.spi = function("pv_avr_stream_offset", ctypes.c_size_t, ())()
        self.address, holder = address_of(self.buffer)
        self.holders.append(holder)

    def fits(self, core) -> bool:
        return self.memories[0] is core.mem and self.memories[1] is core.flash

    def store(self, core, limit: int, first: bool) -> None:
        """Copy the state of the core in, for a run up to `limit`. With `first` a breakpoint at the start is passed."""
        flags = core.flags
        _STATE.pack_into(self.buffer, 0, core.cycles, limit, core.wdt_from, 0, 0, 0, 0, self.busy(core), 0, first, 1, 1,
                         core.pc, core.sreg, flags[3], core.irq, 0, 0)

    @staticmethod
    def busy(core) -> int:
        """The ports whose inputs only Python can read: those that a timer drives, or all before the circuit was asked."""
        return _ALL if core.state[0] else core.state[2]

    def go(self) -> int:
        """Run; returns LIMIT, or why Python has to do something."""
        return self.run_function(self.address)

    def load(self, core) -> None:
        """Copy the state back into the core."""
        cycles, _, core.wdt_from, _, _, _, _, _, _, _, _, _, core.pc, sreg, sp, _, returns, raised = _STATE.unpack_from(self.buffer)
        core.cycles = cycles
        core.flags[:] = sreg & 1, sreg & 0x20, sreg & 0x1E, sp, sreg >> 6 & 1
        core.iflag = sreg >> 7
        core.interrupt_depth -= returns
        if raised:                                      # one more instruction before the interrupt
            core.defer, core.state[1] = True, 1

    def cycles(self) -> int:
        """When the instruction of an access began."""
        return _CYCLES.unpack_from(self.buffer)[0]

    def access(self) -> tuple[int, int, int]:
        """(cycle of the access, address, value to store) of a load or store for Python."""
        return _ACCESS.unpack_from(self.buffer, _ACCESS_AT)

    def reply(self, core, value: int, last: bool, forget: bool) -> None:
        """The access is done; `value` was read. With `last` the run ends after this instruction."""
        _REPLY.pack_into(self.buffer, _REPLY_AT, value, 1, self.busy(core), forget)
        if last:
            _LIMIT.pack_into(self.buffer, _LIMIT_AT, self.cycles() + 1)

    def stream(self, core, length: int, incoming: int) -> None:
        """From now on the library queues what the program writes to the SPI, `length` cycles for each byte."""
        _STREAM.pack_into(self.buffer, self.spi, NEVER, length, 1, incoming, 0, core._spdr, core._spsr)

    def queued(self) -> tuple[bytes, memoryview]:
        """The bytes sent since the last call, and when each of them began."""
        at = self.spi + _STREAM.size
        count, = struct.unpack_from("<I", self.buffer, self.spi + _QUEUED)
        struct.pack_into("<I", self.buffer, self.spi + _QUEUED, 0)
        first = at + 8 * _QUEUE_SIZE
        return bytes(self.buffer[first:first + count]), memoryview(bytes(self.buffer[at:at + 8 * count])).cast("q")

    def end_stream(self, limit: int) -> int:
        """The SPI belongs to Python again. Returns the end of the byte on its way; the run stops there at the latest."""
        done, = _CYCLES.unpack_from(self.buffer, self.spi)
        struct.pack_into("<I", self.buffer, self.spi + 16, 0)
        _LIMIT.pack_into(self.buffer, _LIMIT_AT, min(limit, done))
        return done

    def watchdog(self, start: int | None = None) -> int:
        """Get or set the cycle at which the watchdog began to count."""
        if start is not None:
            _CYCLES.pack_into(self.buffer, _WATCHDOG_AT, start)
        return _CYCLES.unpack_from(self.buffer, _WATCHDOG_AT)[0]

    def decode(self, core) -> None:
        """Fill in the instructions from the program counter to the next jump."""
        pc, = struct.unpack_from("<I", self.buffer, 32 + 8 * 4)
        numbers = self.numbers
        for _ in range(64):
            if self.entries[_ENTRY.size * pc + 3]:
                return
            name, a, b, c, words = core.instruction(pc)
            first = second = k = 0
            if name in ("LD", "ST"):
                first, (second, step), k = a, b, c
                name += {0: "", 1: "INC", -1: "DEC"}[step]
            elif name in ("LPM", "ELPM"):
                first, k = a, b
            elif name in ("LPM0", "ELPM0"):
                name = name[:-1]
            elif name in ("SBI", "CBI"):
                k, second = a, b
                if a in core.flag_registers or a in core.pin_registers:
                    name = "ONE" if name == "SBI" else "PAUSE"
                elif self.readers[a] != MEMORY:
                    name = "PYTHON"
            elif name in ("SBIC", "SBIS", "BRBS", "BRBC", "BSET", "BCLR"):
                k, second = (b, a) if name[1] == "R" else (a, b if name[0] == "S" else a)
            elif name in ("RJMP", "RCALL", "JMP", "CALL"):
                k = a
            elif name in ("LDI", "CPI", "SUBI", "SBCI", "ANDI", "ORI", "ADIW", "SBIW", "IN", "OUT", "LDS", "STS"):
                first, k = a, b
            else:
                first, second = a & 31, b & 31
            _ENTRY.pack_into(self.entries, _ENTRY.size * pc, numbers.get(name, 0), first, second, words, k)
            if name in _ENDS:
                return
            pc = pc + words & self.words - 1


def context(core) -> AvrContext | None:
    return AvrContext(core) if library() else None


__all__ = ["BAIL", "BREAK", "DECODE", "IGNORED", "IO_SPACE", "LIMIT", "LOAD", "MEMORY", "PIN", "QUEUE", "SAME", "SPI_DATA",
           "STACK_HIGH", "STACK_LOW", "STATUS", "STORE", "TO_PYTHON", "AvrContext", "context", "operations"]
