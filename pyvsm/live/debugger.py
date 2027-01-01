"""Breakpoints of a live simulation: source lines and steps of a controller, and conditions on nets.

Both are evaluated where the simulation runs. A line breakpoint stops the CPU before the first
instruction of the line and the circuit at the clock cycle of that instruction. A net condition
stops ngspice at the first time step at which it is met.
"""

from __future__ import annotations

from ..debug.dwarf import Unavailable
from ..debug.program import Program
from ..model import format_si
from ..model.types import PROBE_CONDITIONS

STEPS = ("into", "over", "out")
NET_KINDS = PROBE_CONDITIONS


class DebugError(ValueError):
    """A breakpoint or step that is not possible; the simulation goes on."""


class AvrView:
    """An AVR core as the debug information describes it: registers by their DWARF numbers, one range of addresses for
    data (from 0x800000), EEPROM (from 0x810000) and, moved out of the way of short pointers, flash (from 0x1000000)."""

    def __init__(self, cpu) -> None:
        self.cpu, self.regs = cpu, self

    def __len__(self) -> int:
        return 37

    def __getitem__(self, n: int) -> int:
        cpu = self.cpu
        if n >= 37:
            raise IndexError(n)
        return cpu.mem[n] if n < 32 else cpu.sp if n == 32 else 2 * cpu.pc if n == 36 else 0

    def peek(self, address: int, size: int) -> bytes | None:
        cpu = self.cpu
        if address >= 0x1000000:
            memory, at = cpu.flash, address - 0x1000000
        elif address >= 0x810000:
            memory, at = cpu.eeprom, address - 0x810000
        else:
            memory, at = cpu.mem, address & 0xFFFF
        return bytes(memory[at:at + size]) if 0 <= at and at + size <= len(memory) else None

    def count_handlers(self, stack: list) -> None:
        """Translated code does not count the ends of interrupts; the call stack knows how many are active."""
        self.cpu.interrupt_depth = sum(frame.function.startswith("__vector_") for frame in stack)

    interrupt_depth = property(lambda self: self.cpu.interrupt_depth)
    watch = property(lambda self: self.cpu.watch, lambda self, value: setattr(self.cpu, "watch", value))
    skip = property(lambda self: self.cpu.skip, lambda self, value: setattr(self.cpu, "skip", value))
    breakpoints = property(lambda self: self.cpu.breakpoints, lambda self, value: self.cpu.set_breakpoints(value))


class Mcs51View:
    """An MCS-51 core as `Mcs51Program` describes it: the program counter and minus the stack pointer (the stack
    grows upwards, frame addresses are expected to grow towards the callers), and five address spaces."""

    def __init__(self, cpu) -> None:
        self.cpu, self.regs = cpu, self

    def __len__(self) -> int:
        return 2

    def __getitem__(self, n: int) -> int:
        return (self.cpu.pc, -self.cpu.sfr[1])[n]

    def peek(self, address: int, size: int) -> bytes | None:
        cpu, space, at = self.cpu, address >> 16, address & 0xFFFF
        if space == 0:
            memory = cpu.rom
        elif space == 1:
            memory = cpu.iram
        elif space == 2:
            memory = cpu.xram
        elif space == 3:                            # special function registers; the latches of the ports
            cpu._sync_timers()
            memory, at = cpu.sfr, at - 0x80
        elif space == 4 and at < 0x100 and size == 1:
            byte = cpu.iram[0x20 + (at >> 3)] if at < 0x80 else cpu.sfr[(at & 0xF8) - 0x80]
            return bytes([byte >> (at & 7) & 1])
        else:
            return None
        return bytes(memory[at:at + size]) if 0 <= at and at + size <= len(memory) else None

    interrupt_depth = property(lambda self: self.cpu.interrupt_depth)
    watch = property(lambda self: self.cpu.watch, lambda self, value: setattr(self.cpu, "watch", value))
    skip = property(lambda self: self.cpu.skip, lambda self, value: setattr(self.cpu, "skip", value))
    breakpoints = property(lambda self: self.cpu.breakpoints, lambda self, value: setattr(self.cpu, "breakpoints", value))


class PicView:
    """A PIC core as `PicProgram` describes it: the program counter and minus the depth of the hardware stack, and
    the data memory, that stack, the EEPROM and the registers of the CPU as address spaces."""

    def __init__(self, cpu) -> None:
        self.cpu, self.regs = cpu, self

    def __len__(self) -> int:
        return 2

    def __getitem__(self, n: int) -> int:
        return (self.cpu.pc, -len(self.cpu.stack))[n]

    def peek(self, address: int, size: int) -> bytes | None:
        cpu, space, at = self.cpu, address >> 16, address & 0xFFFF
        if space == 0:
            memory = cpu.mem[:cpu.size]
        elif space == 1:
            memory = b"".join(entry.to_bytes(2, "little") for entry in cpu.stack)
        elif space == 2:
            memory = cpu.eeprom
            size = min(size, len(memory)) if not at else size       # the whole of a small EEPROM
        elif space == 3:
            names = cpu.registers()
            memory = bytes((cpu.w, names["STATUS"], names.get("BSR", 0)))
        else:
            return None
        return bytes(memory[at:at + size]) if 0 < size and at + size <= len(memory) else None

    interrupt_depth = property(lambda self: self.cpu.interrupt_depth)
    watch = property(lambda self: self.cpu.watch, lambda self, value: setattr(self.cpu, "watch", value))
    skip = property(lambda self: self.cpu.skip, lambda self, value: setattr(self.cpu, "skip", value))
    breakpoints = property(lambda self: self.cpu.breakpoints, lambda self, value: setattr(self.cpu, "breakpoints", value))


class CoreDebugger:
    """Stops one CPU at addresses (`breakpoints`), or in a step by asking before every instruction (`watch`)."""

    def __init__(self, cpu, program: Program) -> None:
        self.cpu, self.program = cpu, program
        self.breakpoints: frozenset[int] = frozenset()
        self._step = None
        self._postponed = False

    def read(self, address: int, size: int) -> bytes:
        data = self.cpu.peek(address, size)
        if data is None:
            raise Unavailable(f"no memory at 0x{address:X}")
        return data

    def _arm(self) -> None:
        self.cpu.watch, self.cpu.breakpoints = self._step, self.breakpoints

    def set_breakpoints(self, lines: list[tuple[str, int]]) -> list[str]:
        """Replace all breakpoints; returns what could not be set."""
        addresses, problems = set(), []
        for file, line in lines:
            found = self.program.breakpoint(file, line)[1]
            addresses.update(found)
            if not found:
                problems.append(f"{file}:{line} has no machine code")
        self.breakpoints = frozenset(addresses)
        self._arm()
        return problems

    def leave(self) -> None:
        """The next run starts with the instruction at which the CPU is, even if a breakpoint is there."""
        if not self._postponed:
            self.cpu.skip = self.cpu.regs[self.program.target.pc]
        self._postponed = False

    def postpone(self) -> None:
        """The simulation pauses for another reason just before this stop: stop here again in the next run."""
        self.cpu.skip, self._postponed = -1, True

    def cancel_step(self) -> None:
        self._step = None
        self._arm()

    def take_stop(self) -> str:
        """Reason of the stop that has just happened."""
        pc = self.cpu.regs[self.program.target.pc]
        reason = "step" if self._step and pc not in self.breakpoints else "breakpoint"
        self.cancel_step()
        return reason

    def start_step(self, kind: str) -> None:
        """Run until a new source line begins: anywhere (into), or not in a called function (over); or until the return (out)."""
        if kind not in STEPS:
            raise DebugError(f"unknown step: {kind}")
        cpu, program, registers = self.cpu, self.program, self.cpu.regs
        if isinstance(cpu, AvrView):
            cpu.count_handlers(program.stack(registers, self.read))
        depth = cpu.interrupt_depth
        self._step = self._step_out(depth) if kind == "out" else self._step_line(kind, depth)
        cpu.skip = registers[program.target.pc]
        self._arm()

    def _step_line(self, kind: str, depth: int):
        cpu, program, registers, statements = self.cpu, self.program, self.cpu.regs, self.program.statements
        counter = program.target.pc
        start = program.dwarf.span_at(registers[counter])
        frame = program.frame_address(registers, self.read)
        over = kind == "over"
        here = program.function_at(registers[counter])
        everywhere = statements | self.breakpoints
        looking = everywhere                        # this runs before every instruction: most end at the first test

        def watch(pc: int) -> bool:
            nonlocal looking
            if pc not in looking:
                return False
            if pc in self.breakpoints:
                return True
            if looking is not everywhere:           # at the return address of the called function
                if program.frame_address(registers, self.read) < frame:
                    return False                    # of a deeper call of the same code
                looking = everywhere
            if pc not in statements or cpu.interrupt_depth > depth:
                return False
            now = program.frame_address(registers, self.read)
            if over and now < frame:
                caller = program.caller(registers, self.read)[1]
                if caller and program.frame_address(caller, self.read) == frame:
                    looking = self.breakpoints | {caller[counter]}
                return False
            if over and now == frame and here in program.functions_at(pc)[:-1]:
                return False                        # the compiler has inlined a called function
            span = program.dwarf.span_at(pc)
            if now == frame and start is not None and (span.file, span.line) == (start.file, start.line):
                return False
            function = program.function_at(pc, physical=True)
            return function is None or pc >= function.body      # the variables of a function exist after its prologue
        return watch

    def _step_out(self, depth: int):
        cpu, program, registers = self.cpu, self.program, self.cpu.regs
        here = program.function_at(registers[program.target.pc])
        if here is not None and here.inlined:
            return self._leave_inlined(here, depth)
        frame, caller = program.caller(registers, self.read)
        target = caller[program.target.pc] if caller else -1
        if program.function_at(target - 1) is None:
            target = -1
        if target < 0 and not depth:
            raise DebugError("this function has no caller to return to")
        looking = self.breakpoints | {target}

        def watch(pc: int) -> bool:
            if pc in looking and (pc in self.breakpoints or cpu.interrupt_depth == depth and registers[program.target.sp] >= frame):
                return True
            return depth > 0 and cpu.interrupt_depth < depth
        return watch
    def _leave_inlined(self, function, depth: int):
        cpu, program, registers = self.cpu, self.program, self.cpu.regs
        frame, looking = program.frame_address(registers, self.read), program.statements | self.breakpoints

        def watch(pc: int) -> bool:
            return pc in looking and (pc in self.breakpoints or cpu.interrupt_depth <= depth and not function.holds(pc)
                                      and program.frame_address(registers, self.read) >= frame)
        return watch

    def state(self) -> dict:
        """Where the program is, for display."""
        registers = list(self.cpu.regs)
        stack = self.program.stack(registers, self.read)
        here = stack[0].location if stack else None
        return {"file": here.file if here else "", "line": here.line if here else 0, "function": stack[0].function if stack else "",
                "pc": registers[self.program.target.pc],
                "stack": [(f.function, f.location.file if f.location else "", f.location.line if f.location else 0) for f in stack],
                "variables": [(v.scope, v.name, v.type, v.text) for v in self.program.variables(registers, self.read)]}


class NetCondition:
    """Voltage above or below a value, or a logic edge.

    It is met when it becomes true. One that holds from the beginning has to end first. Edges use the
    CMOS input levels, 30 % and 70 % of the logic supply `value`, so noise at one level is no edge.
    """

    def __init__(self, net: str, kind: str, value: float, label: str = "", arm: float = 0.0) -> None:
        if kind not in NET_KINDS:
            raise DebugError(f"unknown net condition: {kind}")
        self.net, self.kind, self.value, self.label = net, kind, float(value), label or net
        self.arm = float(arm)               # seconds before which it does not pause the run
        logic = kind in ("rising", "falling", "edge")
        self.low, self.high = (0.3 * self.value, 0.7 * self.value) if logic else (self.value, self.value)
        self.node = ""                      # its name in the present netlist
        self.is_high: bool | None = None

    @property
    def key(self) -> tuple:
        return self.net, self.kind, self.value, self.arm

    @staticmethod
    def find(net: str, pin_to_node: dict[str, str]) -> str:
        names = {name.lower(): name for name in pin_to_node.values()}
        return pin_to_node.get(net) or names.get(net.lower(), "")

    def resolve(self, pin_to_node: dict[str, str]) -> str:
        """Find the node of a pin ("R1.B") or of a net name; returns the problem, if any."""
        self.node = self.find(self.net, pin_to_node)
        if self.node == "0":
            self.node = ""
            return f"{self.label} is ground"
        return "" if self.node else f"{self.label} is not a net of the circuit"

    def stop_command(self) -> str:
        """ngspice stops when the condition changes, also when it only ends: then it is armed again."""
        rising = not self.is_high
        return f"stop when v({self.node}) {'gt' if rising else 'lt'} {self.high if rising else self.low:.9g}"

    def update(self, volts: float) -> tuple[bool, bool]:
        """(the level has changed, the condition is met)."""
        if self.is_high is None:
            self.is_high = volts > (self.low + self.high) / 2
            return False, False
        if (volts <= self.high) if not self.is_high else (volts >= self.low):
            return False, False
        self.is_high = not self.is_high
        return True, self.kind == "edge" or self.is_high == (self.kind in ("above", "rising"))

    def text(self, volts: float) -> str:
        if self.kind in ("above", "below"):
            what = f"went {self.kind} {format_si(self.value, 'V')}"
        else:
            what = "has a rising edge" if self.is_high else "has a falling edge"
        return f"{self.label} {what} (now {format_si(volts, 'V')})"


__all__ = ["AvrView", "CoreDebugger", "DebugError", "Mcs51View", "NET_KINDS", "NetCondition", "PicView", "STEPS"]
