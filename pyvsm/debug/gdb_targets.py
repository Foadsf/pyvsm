"""The built-in controller cores as GDB sees them: registers, memory, breakpoints, steps and reset.

A target takes the place of the source debugger of its controller in the live session, so it also
answers the few calls the session makes there (`take_stop`, `postpone`, ...).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..live.debugger import DebugError

CYCLE_MASK = 0xFFFFFFFF


class MemoryFault(Exception):
    """An address that the controller does not have."""


@dataclass(frozen=True)
class Register:
    name: str
    bits: int
    type: str = "int"
    generic: str = ""           # what LLDB calls it: pc, sp, fp, ra, flags
    dwarf: int | None = None    # its number in the debug information, which LLDB wants to be told


class CoreTarget:
    architecture = ""           # of the target description
    feature = ""
    triple = ""                 # for LLDB
    pointer_size = 4
    registers: tuple[Register, ...] = ()
    gdb_takes_description = True
    gdb_register_bits = 0       # if GDB wants another width than the description says

    def __init__(self, session, ref: str) -> None:
        self.session, self.ref = session, ref
        self.core = session.cores[ref]
        self.cpu = self.core.cpu
        self.points: set[int] = set()       # breakpoints of the client
        self._postponed = False

    # What a core differs in ------------------------------------------------------
    @property
    def pc(self) -> int:
        raise NotImplementedError

    def read_register(self, n: int) -> int:
        raise NotImplementedError

    def write_register(self, n: int, value: int) -> None:
        raise NotImplementedError

    def depth(self) -> int:
        return self.cpu.interrupt_depth

    def read_memory(self, address: int, size: int) -> bytes:
        raise NotImplementedError

    def write_memory(self, address: int, data: bytes) -> None:
        raise NotImplementedError

    def reset_cpu(self) -> None:
        raise NotImplementedError

    def arm_points(self) -> None:
        self.cpu.breakpoints = frozenset(self.points)

    # Run control ------------------------------------------------------------------
    def resume(self, step: bool) -> None:
        """Prepare the core; it runs when the session advances."""
        cpu = self.cpu
        if not self._postponed:
            cpu.skip = self.pc                  # leave a breakpoint at the present instruction
        self._postponed = False
        cpu.watch = None
        if step:
            depth, points = self.depth(), self.points
            # One instruction of the present level; a pending interrupt is served on the way.
            cpu.watch = lambda at: at in points or self.depth() <= depth

    def cancel_step(self) -> None:
        self.cpu.watch = None

    def take_stop(self) -> str:
        reason = "breakpoint" if self.pc in self.points else "step"
        self._postponed = False
        self.cancel_step()
        return reason

    def postpone(self) -> None:
        """The circuit pauses just before this stop: stop here again in the next run."""
        self.cpu.skip, self._postponed = -1, True

    def set_point(self, address: int, on: bool) -> None:
        self.points.add(address) if on else self.points.discard(address)
        self.arm_points()

    def reset(self) -> None:
        """Like the reset button: the CPU starts over, the circuit keeps its state."""
        self.cancel_step()
        self._postponed = False
        self.reset_cpu()
        self.session.sync_pins(self.ref, after_reset=True)

    def release(self) -> None:
        """The client has gone."""
        self.points.clear()
        self.arm_points()
        self.cancel_step()
        self.cpu.skip = self.idle_skip

    idle_skip = -1

    # The calls of the session -----------------------------------------------------
    def set_breakpoints(self, lines) -> list[str]:
        return ["a GDB client debugs this controller"] if lines else []

    def start_step(self, kind: str) -> None:
        raise DebugError("a GDB client debugs this controller")

    def state(self) -> dict:
        raise DebugError("a GDB client debugs this controller")

    # Description -------------------------------------------------------------------
    def description(self) -> str:
        items = []
        for feature, registers in self.features():
            body = "".join(f'<reg name="{r.name}" bitsize="{r.bits}" type="{r.type}"'
                           + (f' generic="{r.generic}"' if r.generic else "")
                           + (f' dwarf_regnum="{r.dwarf}"' if r.dwarf is not None else "") + "/>" for r in registers)
            items.append(f'<feature name="{feature}">{body}</feature>')
        architecture = f"<architecture>{self.architecture}</architecture>" if self.architecture else ""
        return ('<?xml version="1.0"?><!DOCTYPE target SYSTEM "gdb-target.dtd">'      # no operating system
                f'<target version="1.0">{architecture}<osabi>none</osabi>{"".join(items)}</target>')

    def features(self):
        return [(self.feature, self.registers)]


_CORE = tuple(Register(f"r{i}", 32, generic={0: "arg1", 1: "arg2", 2: "arg3", 3: "arg4", 7: "fp"}.get(i, "")) for i in range(13)) + (
    Register("sp", 32, "data_ptr", "sp"), Register("lr", 32, "int", "ra"), Register("pc", 32, "code_ptr", "pc"),
    Register("xpsr", 32, "int", "flags"))
_SYSTEM = tuple(Register(name, 32) for name in ("msp", "psp", "primask", "basepri", "faultmask", "control"))
_VFP = tuple(Register(f"d{i}", 64, "ieee_double") for i in range(16)) + (Register("fpscr", 32),)


class CortexTarget(CoreTarget):
    architecture, triple = "arm", "thumbv7em-none-unknown-eabi"
    registers = _CORE + _SYSTEM + _VFP

    def __init__(self, session, ref: str) -> None:
        super().__init__(session, ref)
        if self.cpu.m3:                                     # no FPU registers
            self.triple, self.registers = "thumbv7m-none-unknown-eabi", _CORE + _SYSTEM

    def features(self):
        found = [("org.gnu.gdb.arm.m-profile", _CORE), ("org.gnu.gdb.arm.m-system", _SYSTEM), ("org.gnu.gdb.arm.vfp", _VFP)]
        return found[:2] if self.cpu.m3 else found

    @property
    def pc(self) -> int:
        return self.cpu.regs[15]

    def read_register(self, n: int) -> int:
        cpu = self.cpu
        name = self.registers[n].name
        if n < 16:
            return cpu.regs[n]
        if name[0] == "d":
            at = 2 * int(name[1:])
            return cpu.s[at] | cpu.s[at + 1] << 32
        process = bool(cpu.control & 2)
        if name in ("msp", "psp"):
            return cpu.regs[13] if process == (name == "psp") else cpu.other_sp
        return getattr(cpu, name)

    def write_register(self, n: int, value: int) -> None:
        cpu = self.cpu
        name = self.registers[n].name
        if n < 16:
            cpu.regs[n] = value & ~1 if n == 15 else value & ~3 if n == 13 else value
        elif name[0] == "d":
            at = 2 * int(name[1:])
            cpu.s[at], cpu.s[at + 1] = value & CYCLE_MASK, value >> 32
        elif name in ("msp", "psp"):
            if bool(cpu.control & 2) == (name == "psp"):
                cpu.regs[13] = value & ~3
            else:
                cpu.other_sp = value & ~3
        elif name == "xpsr":
            cpu._set_apsr(value)
            cpu.it = (value >> 25 & 3) | (value >> 10 & 0x3F) << 2
        elif name == "control":                 # the stack selection does not change from here
            cpu.control = cpu.control & 2 | value & 5
        else:
            setattr(cpu, name, value)
        cpu._dirty = True

    def read_memory(self, address: int, size: int) -> bytes:
        data = self.cpu.peek(address, size)
        if data is not None:
            return data
        if not (0x40000000 <= address and address + size <= 0x60000000 or 0xE0000000 <= address and address + size <= 0xE0100000):
            raise MemoryFault(address)
        first = address & ~3
        words = b"".join(self._peripheral_word(at).to_bytes(4, "little") for at in range(first, address + size, 4))
        return words[address - first:address - first + size]

    def _peripheral_word(self, address: int) -> int:
        """Like a read of the program, but without the effects a read has there."""
        from ..silicon.arm_cortex_m import CortexMFault, _Usart
        cpu = self.cpu
        warnings = list(cpu.warnings)
        try:
            if address == 0xE000E010:
                return cpu.systick["CTRL"]
            unit = cpu._peripheral(address) if address < 0x60000000 and address >> 10 != 0x40023800 >> 10 else None
            if unit is not None and isinstance(unit[1], _Usart):
                u = unit[1]
                return {0x00: u.status(), 0x04: u.dr, 0x08: u.brr, 0x0C: u.cr1, 0x10: u.cr2, 0x14: u.cr3}.get(unit[2], 0)
            if unit is not None and unit[0] in cpu.serial:
                return unit[1].read(unit[2], True) if unit[3] else 0
            return cpu._bus_read(address, peek=True) & CYCLE_MASK
        except CortexMFault as exc:
            raise MemoryFault(address) from exc
        finally:
            cpu.warnings[:] = warnings

    def write_memory(self, address: int, data: bytes) -> None:
        from ..silicon.arm_cortex_m import CortexMFault
        cpu = self.cpu
        if cpu.peek(address, len(data)) is not None:
            memory, offset = cpu._region(address, len(data))
            memory[offset:offset + len(data)] = data
            if memory is cpu.flash:             # what `load` of GDB does
                cpu._code.clear()
                cpu._code_it.clear()
                cpu.forget()
            return
        try:
            at = 0
            while at < len(data):
                size = 4 if not (address + at) & 3 and len(data) - at >= 4 else 2 if not (address + at) & 1 and len(data) - at >= 2 else 1
                cpu.write(address + at, int.from_bytes(data[at:at + size], "little"), size)
                at += size
        except CortexMFault as exc:
            raise MemoryFault(address) from exc
        self.session.sync_pins(self.ref)

    def reset_cpu(self) -> None:
        cpu = self.cpu
        cycles = cpu.cycles
        cpu.reset()
        cpu.cycles = cpu._systick_sync = cycles
        for timer in cpu.timers.values():
            timer.sync = cycles


_MSP = (Register("pc", 16, "code_ptr", "pc", 0), Register("sp", 16, "data_ptr", "sp", 1), Register("sr", 16, "int", "flags", 2),
        Register("cg", 16, dwarf=3), Register("r4", 16, generic="fp", dwarf=4)) + tuple(Register(f"r{i}", 16, dwarf=i) for i in range(5, 16))


class Msp430Target(CoreTarget):
    feature, triple = "org.gnu.gdb.msp430.cpu", "msp430-none-unknown-elf"
    pointer_size = 2
    registers = _MSP
    gdb_takes_description = False
    gdb_register_bits = 32      # GDB keeps them as 32 bits (MSP430X)

    @property
    def pc(self) -> int:
        return self.cpu.regs[0]

    def read_register(self, n: int) -> int:
        return self.cpu.regs[n] & 0xFFFF

    def write_register(self, n: int, value: int) -> None:
        self.cpu.regs[n] = value & (0xFFFE if n < 2 else 0xFFFF)
        self.cpu._dirty = True

    def read_memory(self, address: int, size: int) -> bytes:
        cpu = self.cpu
        data = cpu.peek(address, size)
        if data is None:
            raise MemoryFault(address)
        data = bytearray(data)
        for n, base in enumerate((0x160, 0x180)):
            if address < base + 0x20 and address + size > base:
                cpu._run_timer(n)
                data = bytearray(cpu.peek(address, size))
        for port, ext in ((0x20, cpu.p1_ext), (0x28, cpu.p2_ext)):
            if address <= port < address + size:
                data[port - address] = cpu._port_in(port, ext)
        return bytes(data)

    def write_memory(self, address: int, data: bytes) -> None:
        cpu = self.cpu
        if cpu.peek(address, len(data)) is None:
            raise MemoryFault(address)
        at = 0
        while at < len(data):
            where = address + at
            if where >= 0x200:                  # RAM, and the flash, which `load` of GDB writes
                cpu.mem[where] = data[at]
                at += 1
            elif where >= 0x100 and not where & 1 and at + 1 < len(data):
                cpu.write16(where, data[at] | data[at + 1] << 8)
                at += 2
            else:
                cpu.write8(where, data[at])
                at += 1
        if address + len(data) > 0x1000:
            cpu.forget()
        if address < 0x200:
            self.session.sync_pins(self.ref)

    def reset_cpu(self) -> None:
        cpu = self.cpu
        cycles, count = cpu.cycles, cpu.watchdog_resets
        cpu.reset()
        cpu.cycles = cpu._wdt_from = cycles
        cpu._timer_sync, cpu.watchdog_resets = [cycles, cycles], count


_AVR = tuple(Register(f"r{i}", 8, dwarf=i) for i in range(32)) + (
    Register("sreg", 8, "int", "flags"), Register("sp", 16, "data_ptr", "sp", 32), Register("pc", 32, "code_ptr", "pc"))

# Address spaces of avr-gdb
AVR_DATA, AVR_EEPROM, AVR_END = 0x800000, 0x810000, 0x820000


class AvrTarget(CoreTarget):
    architecture, feature, triple = "avr", "org.gnu.gdb.avr.cpu", "avr-unknown-unknown"
    pointer_size = 2
    registers = _AVR
    gdb_takes_description = False
    idle_skip = None

    @property
    def pc(self) -> int:
        return 2 * self.cpu.pc

    def depth(self) -> int:
        return self.cpu.interrupt_depth

    def arm_points(self) -> None:
        self.cpu.set_breakpoints(self.points)

    def read_register(self, n: int) -> int:
        cpu = self.cpu
        return cpu.mem[n] if n < 32 else cpu.sreg if n == 32 else cpu.sp if n == 33 else self.pc

    def write_register(self, n: int, value: int) -> None:
        cpu = self.cpu
        if n < 32:
            cpu.mem[n] = value & 0xFF
        elif n == 32:
            cpu.sreg = value & 0xFF
        elif n == 33:
            cpu.flags[3] = value & 0xFFFF
        else:
            cpu.pc = value >> 1 & cpu.word_mask
        cpu.state[1] = 1

    def _space(self, address: int, size: int) -> tuple[int, int]:
        """(start of the address space, offset in it)."""
        for start, length in ((0, len(self.cpu.flash)), (AVR_DATA, len(self.cpu.mem)), (AVR_EEPROM, len(self.cpu.eeprom))):
            if start <= address and address + size <= start + length:
                return start, address - start
        raise MemoryFault(address)

    def read_memory(self, address: int, size: int) -> bytes:
        cpu = self.cpu
        space, offset = self._space(address, size)
        if space != AVR_DATA:
            return bytes((cpu.flash if space == 0 else cpu.eeprom)[offset:offset + size])
        data = bytearray(cpu.mem[offset:offset + size])
        computed = {0x5D: lambda: cpu.sp & 0xFF, 0x5E: lambda: cpu.sp >> 8 & 0xFF, 0x5F: lambda: cpu.sreg}
        for timer in cpu.timers:
            at = timer.cnt
            if offset <= at + 1 and offset + size > at:
                cpu.now = cpu.cycles
                value = timer.read(cpu.now)
                computed[at] = lambda value=value: value & 0xFF
                if timer.wide:
                    computed[at + 1] = lambda value=value: value >> 8
        for at, read in computed.items():
            if offset <= at < offset + size:
                data[at - offset] = read()
        return bytes(data)

    def write_memory(self, address: int, data: bytes) -> None:
        cpu = self.cpu
        space, offset = self._space(address, len(data))
        if space == 0:                          # what `load` of GDB does
            cpu.flash[offset:offset + len(data)] = data
            cpu._program_changed()
        elif space == AVR_EEPROM:
            cpu.eeprom[offset:offset + len(data)] = data
        else:
            for at, value in enumerate(data, offset):
                if at < 0x20 or at >= cpu.ram_start:
                    cpu.mem[at] = value
                else:                           # as the program writes it: ports, timers and so on react
                    cpu.now = cpu.cycles
                    cpu.io_write(at, value)
            cpu.state[1] = 1
            self.session.sync_pins(self.ref)

    def reset_cpu(self) -> None:
        self.cpu.reset(2)


def make_target(session, ref: str) -> CoreTarget:
    from ..live.cores import AvrLive, CortexLive, Msp430Live, PicLive
    core = session.cores.get(ref)
    if core is None:
        raise ValueError(f"{ref} is not a controller of this circuit (controllers: {', '.join(session.cores) or 'none'})")
    if isinstance(core, PicLive):                          # GDB and LLDB have no PIC architecture
        raise ValueError(f"{ref}: there is no GDB port for a PIC; use the source view")
    for kind, target in ((CortexLive, CortexTarget), (Msp430Live, Msp430Target), (AvrLive, AvrTarget)):
        if isinstance(core, kind):
            return target(session, ref)
    raise ValueError(f"{ref}: the GDB port works with the built-in Cortex-M, ATmega and MSP430 cores, not {core.label}")
