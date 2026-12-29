"""Source view of a firmware image: lines, functions, call stack and variables.

`Program` joins the DWARF information of an ELF file with the registers and the memory of a
stopped CPU. It does not know which CPU that is; `Target` describes the few differences.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import struct

from . import dwarf as d
from .dwarf import Die, Dwarf, ElfFile, Machine, Span, Unavailable, evaluate

MAX_ELEMENTS, MAX_DEPTH, MAX_GLOBALS, MAX_FRAMES, MAX_BYTES = 64, 4, 200, 32, 1 << 16
_QUALIFIERS = {d.T_CONST: "const ", d.T_VOLATILE: "volatile ", d.T_RESTRICT: "", d.T_ATOMIC: "_Atomic "}
_KEYWORDS = {d.T_STRUCT: "struct", d.T_UNION: "union", d.T_ENUM: "enum"}


@dataclass(frozen=True)
class Location:
    file: str
    line: int
    function: str = ""


@dataclass
class Variable:
    name: str
    type: str
    value: object               # int, float, list, dict, or None when there is none
    text: str
    scope: str                  # "local" or "global"


@dataclass(frozen=True)
class Frame:
    pc: int
    cfa: int | None
    function: str
    location: Location | None


@dataclass(frozen=True)
class Target:
    """Register numbers and exception frames of a CPU."""
    pc: int
    sp: int
    address_size: int
    cortex: bool = False
    pointer_size: int = 0       # where they differ from an address
    register_size: int = 0
    flash: int = 0              # added to the address of a constant in the program memory


# The registers of the AVR are r0 to r31, the stack pointer and, as the column of the return address, the program counter in bytes.
TARGETS = {40: Target(pc=15, sp=13, address_size=4, cortex=True), 105: Target(pc=0, sp=1, address_size=2),
           d.EM_AVR: Target(pc=36, sp=32, address_size=4, pointer_size=2, register_size=1, flash=0x1000000)}


@dataclass
class Function:
    name: str
    ranges: list[tuple[int, int]]
    die: Die
    inlined: bool
    body: int = 0               # where the prologue has ended
    children: list["Function"] = field(default_factory=list)

    @property
    def low(self) -> int:
        return self.ranges[0][0]

    def holds(self, pc: int) -> bool:
        return any(low <= pc < high for low, high in self.ranges)


class Program:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        try:
            self._load()
        except d.DwarfError:
            raise
        except d.DAMAGED as exc:
            raise d.DwarfError(f"the debug information is damaged ({type(exc).__name__})") from exc

    def _load(self) -> None:
        elf = ElfFile(self.path.read_bytes())
        if elf.machine not in TARGETS:
            raise d.DwarfError("source-level debugging supports ARM, AVR and MSP430 firmware")
        self.target = TARGETS[elf.machine]
        self._return_size = 0 if elf.machine != d.EM_AVR else 3 if elf.flags & 0x7F == 6 else 2      # of an AVR, in bytes
        self.dwarf = Dwarf(elf)
        self._functions: dict[int, list[Function]] = {}
        self._at: dict[int, tuple[Function, ...]] = {}
        ranges = [(low, high, unit) for unit in self.dwarf.units for low, high in unit.root.ranges() if elf.in_image(low)]
        self._units = sorted(ranges, key=lambda item: item[0])
        self._lines: dict[str, dict[int, list[Span]]] = {}
        for span in self.dwarf.spans:
            if span.statement:
                self._lines.setdefault(span.file, {}).setdefault(span.line, []).append(span)
        # Addresses at which a new statement begins; a step can end only there.
        self.statements = frozenset(span.low for span in self.dwarf.spans if span.statement)

    # ------------------------------------------------------------------- lines
    @property
    def files(self) -> list[str]:
        return sorted(self._lines)

    def code_lines(self, file: str) -> set[int]:
        return set(self._lines.get(file, ()))

    def main_file(self) -> str:
        """The file to show first: the one with main(), or else the first."""
        for unit in self.dwarf.units:
            for function in self._unit_functions(unit):
                if function.name == "main" and (span := self.dwarf.span_at(function.low)):
                    return span.file
        return next(iter(self.files), "")

    def location(self, pc: int) -> Location | None:
        span = self.dwarf.span_at(pc)
        if span is None:
            return None
        function = self.function_at(pc)
        return Location(span.file, span.line, function.name if function else "")

    def breakpoint(self, file: str, line: int) -> tuple[int, list[int]]:
        """(line with code at or after `line`, addresses). One address per function that contains the line."""
        lines = self._lines.get(file, {})
        actual = min((n for n in lines if n >= line), default=0)
        if not actual:
            return 0, []
        best: dict[int, int] = {}
        for span in lines[actual]:
            function = self.function_at(span.low)
            key = function.low if function else -1
            address = max(span.low, function.body) if function and not function.inlined else span.low
            best[key] = min(best.get(key, address), address)
        return actual, sorted(set(best.values()))

    # --------------------------------------------------------------- functions
    def unit_at(self, pc: int):
        k = bisect_right(self._units, pc, key=lambda item: item[0]) - 1
        while k >= 0:
            low, high, unit = self._units[k]
            if low <= pc < high:
                return unit
            k -= 1
        return None

    def _unit_functions(self, unit) -> list[Function]:
        if unit.offset in self._functions:
            return self._functions[unit.offset]
        out: list[Function] = []

        def visit(die: Die, owner: Function | None) -> None:
            for child in die.children:
                holder = owner
                if child.tag in (d.T_SUBPROGRAM, d.T_INLINED):
                    ranges = sorted(r for r in child.ranges() if self.dwarf.elf.in_image(r[0]))
                    if not ranges and child.tag == d.T_SUBPROGRAM and child.ranges():
                        continue                            # removed by the linker, with everything inlined into it
                    if ranges:
                        holder = Function(child.name, ranges, child, child.tag == d.T_INLINED)
                        holder.body = holder.low if holder.inlined else self._body(ranges)
                        (owner.children if owner and holder.inlined else out).append(holder)
                visit(child, holder)

        if unit.dies:
            visit(unit.root, None)
        self._functions[unit.offset] = out
        return out

    def _body(self, ranges: list[tuple[int, int]]) -> int:
        """End of the prologue: where the compiler marked it, or else at the second line entry."""
        low, high = ranges[0]
        spans, k = self.dwarf.spans, bisect_right(self.dwarf._span_starts, low - 1)
        inside = []
        while k < len(spans) and spans[k].low < high:
            if spans[k].body:
                return spans[k].low
            inside.append(spans[k].low)
            k += 1
        return next((address for address in inside if address > low), low)

    def functions_at(self, pc: int) -> tuple[Function, ...]:
        """The function that contains `pc`, followed by the functions inlined into it at that place."""
        if pc not in self._at:
            unit, chain = self.unit_at(pc), []
            functions = self._unit_functions(unit) if unit is not None else []
            while hit := next((f for f in functions if f.holds(pc)), None):
                chain.append(hit)
                functions = hit.children
            self._at[pc] = tuple(chain)
        return self._at[pc]

    def function_at(self, pc: int, physical: bool = False) -> Function | None:
        """The innermost function, which may be an inlined one unless `physical`."""
        chain = self.functions_at(pc)
        return chain[0 if physical else -1] if chain else None
    # -------------------------------------------------------------- call stack
    def machine(self, registers: list[int], read) -> Machine:
        target = self.target
        return Machine(registers, read, None, None, target.address_size, target.pointer_size, target.register_size, target.flash)

    def caller(self, registers: list[int], read) -> tuple[int | None, list[int] | None]:
        """(canonical frame address, registers of the caller); None for what is not known."""
        target, pc = self.target, registers[self.target.pc]
        rules = self.dwarf.frame_rules(pc)
        if rules is None:
            return None, None
        machine = self.machine(registers, read)
        try:
            if rules.cfa[0] == "register":
                cfa = machine.address_in(rules.cfa[1]) + rules.cfa[2] & (1 << 8 * target.address_size) - 1
            elif rules.cfa[0] == "expression":
                cfa = evaluate(rules.cfa[1], None, machine)[0][1]
            else:
                return None, None
        except d.DAMAGED:
            return None, None
        first = self.function_at(self.dwarf.elf.entry_point, physical=True)
        if first is not None and first.holds(pc):
            return cfa, None                                # started by the hardware: its return address means nothing
        out = list(registers)
        pushed = self._pushed_by_handler(pc, read) if self._return_size else []
        if pushed:
            cfa += len(pushed) - sum(register < 32 and rule[0] == "offset" for register, rule in rules.registers.items())
        out[target.sp] = cfa
        load = lambda address: int.from_bytes(read(address, target.register_size or target.address_size), "little")
        try:
            for register, rule in rules.registers.items():
                if register >= len(out):
                    continue
                if rule[0] == "offset" and register == target.pc and self._return_size:     # in words, the high byte first
                    out[register] = 2 * int.from_bytes(read(cfa + rule[1], self._return_size), "big")
                elif rule[0] == "offset":
                    out[register] = load(cfa + rule[1])
                elif rule[0] == "value offset":
                    out[register] = cfa + rule[1]
                elif rule[0] == "register":
                    out[register] = registers[rule[1]]
                elif rule[0] in ("expression", "value expression"):
                    value = evaluate(rule[1], None, machine, [cfa])[0][1]
                    out[register] = load(value) if rule[0] == "expression" else value
                elif register == rules.return_register:
                    return cfa, None                        # the outermost function
            for k, register in enumerate(pushed):
                if register is not None:
                    out[register] = load(cfa - self._return_size - k)
            back = out[rules.return_register]
            if target.cortex:
                if back >= 0xFFFFFFE0:
                    return cfa, self._exception_caller(out, back, read)
                back &= ~1
            out[target.pc] = back
        except d.DAMAGED:
            return cfa, None
        return cfa, out

    def _pushed_by_handler(self, pc: int, read) -> list[int | None]:
        """The registers that an interrupt handler of an AVR has saved before `pc`, None for SREG and the like.

        GCC forgets those that are not registers of the CPU in its frame information, so the code itself has to tell."""
        function = self.function_at(pc, physical=True)
        if function is None or not function.name.startswith("__vector_"):
            return []
        out, special, at = [], set(), function.low
        while at < pc:
            code = int.from_bytes(read(self.target.flash + at, 2), "little")
            register = code >> 4 & 31
            if code & 0xFE0F == 0x920F:                     # PUSH
                out.append(None if register in special else register)
            elif code & 0xF800 == 0xB000:                   # IN: SREG, RAMPZ, or at last the stack pointer
                special.add(register)
            elif code & 0xFC00 == 0x2400 and register == (code & 15 | code >> 5 & 16):
                special.discard(register)                   # CLR
            else:
                break
            at += 2
        return out

    @staticmethod
    def _exception_caller(registers: list[int], code: int, read) -> list[int] | None:
        """Registers of the code that a Cortex-M exception interrupted. Its frame is on the stack."""
        if code & 0xF not in (1, 9):
            return None                                     # on the process stack, whose pointer is not in `registers`
        values = struct.unpack("<8I", read(registers[13], 32))
        out = list(registers)
        out[0:4], out[12], out[14], out[15] = values[:4], values[4], values[5], values[6] & ~1
        size = 32 if code & 0x10 else 104                   # with the registers of the FPU
        out[13] = registers[13] + size + 4 * (values[7] >> 9 & 1)
        return out

    def frame_address(self, registers: list[int], read) -> int:
        """Grows from callee to caller, and stays the same within one call of a function."""
        cfa, _ = self.caller(registers, read)
        return registers[self.target.sp] if cfa is None else cfa

    def stack(self, registers: list[int], read) -> list[Frame]:
        out, current, exact = [], list(registers), True
        while current is not None and len(out) < MAX_FRAMES:
            pc = current[self.target.pc]
            # A return address may already belong to the next line; the call is just before it.
            function = self.function_at(pc if exact else pc - 1, physical=bool(out))
            if function is None and out:
                break
            cfa, above = self.caller(current, read)
            out.append(Frame(pc, cfa, function.name if function else "", self.location(pc if exact else pc - 1)))
            if above is not None and above[self.target.sp] <= current[self.target.sp] and above[self.target.pc] == pc:
                break
            exact, current = False, above
        return out

    # --------------------------------------------------------------- variables
    def variables(self, registers: list[int], read) -> list[Variable]:
        """Parameters and locals in scope, then the global and static variables of the source file."""
        pc = registers[self.target.pc]
        out, seen = [], set()
        function = self.function_at(pc)
        if function is not None:
            machine = self.machine(registers, read)
            machine.cfa, _ = self.caller(registers, read)
            physical = self.function_at(pc, physical=True)
            base = physical.die.attrs.get(d.A_FRAME_BASE)
            if base is not None:
                try:
                    kind, value, _size = evaluate(physical.die.unit.expression(base, pc) or b"", physical.die.unit, machine)[0]
                    machine.frame_base = machine.address_in(value) if kind == "register" else value
                except d.DAMAGED:
                    pass
            for die in self._in_scope(function.die, pc):
                if die.name:
                    seen.add(die.name)
                    out.append(self._variable(die, pc, machine, "local"))
        unit = self.unit_at(pc)
        for source in [unit] if unit is not None else self.dwarf.units:
            out += self._globals(source, pc, self.machine(registers, read), seen)
        return out

    def _in_scope(self, die: Die, pc: int) -> list[Die]:
        """Innermost block first, because its variables hide others of the same name."""
        here, inner = [], []
        for child in die.children:
            if child.tag in (d.T_PARAMETER, d.T_VARIABLE):
                here.append(child)
            elif child.tag == d.T_LEXICAL_BLOCK:
                ranges = child.ranges()
                if not ranges or any(low <= pc < high for low, high in ranges):
                    inner = self._in_scope(child, pc) + inner
        names = {item.name for item in inner}
        return [item for item in here if item.tag == d.T_PARAMETER and item.name not in names] + inner \
            + [item for item in here if item.tag == d.T_VARIABLE and item.name not in names]

    def _globals(self, unit, pc: int, machine: Machine, hidden: set[str]) -> list[Variable]:
        out = []
        for die in unit.root.children if unit.dies else []:
            # Only what has a place: declarations and removed variables have none.
            if die.tag == d.T_VARIABLE and d.A_LOCATION in die.attrs and die.name and die.name not in hidden and len(out) < MAX_GLOBALS:
                out.append(self._variable(die, pc, machine, "global"))
        return out

    def _variable(self, die: Die, pc: int, machine: Machine, scope: str) -> Variable:
        name = "?"
        try:
            kind = die.type
            name = type_name(kind)
            data = self._fetch(die, kind, pc, machine)
            value = decode(kind, data)
            text = self._pointer_text(kind, value, machine.read) or show(kind, value)
        except Unavailable as exc:
            return Variable(die.name, name, None, str(exc) or "optimized out", scope)
        except d.DAMAGED:
            return Variable(die.name, name, None, "not readable", scope)
        return Variable(die.name, name, value, text, scope)

    @staticmethod
    def _fetch(die: Die, kind: Die | None, pc: int, machine: Machine) -> bytes:
        size = min(byte_size(kind), MAX_BYTES)
        if d.A_LOCATION not in die.attrs:
            constant = die.get(d.A_CONST_VALUE)
            if constant is None:
                raise Unavailable
            return constant if isinstance(constant, bytes) else (constant & (1 << 8 * size) - 1).to_bytes(size, "little")
        expression = die.unit.expression(die.attrs[d.A_LOCATION], pc)
        if not expression:
            raise Unavailable
        data = b""
        for place, value, count in evaluate(expression, die.unit, machine):
            count = size if count is None else min(count, size)
            if place == "memory":
                data += machine.read(value, count)
            elif place == "register":
                width = machine.register_size or machine.address_size
                words = machine.registers[value:value + max(1, -(-count // width))]
                data += b"".join(word.to_bytes(width, "little") for word in words)[:count]
            elif place == "value":
                data += (value & (1 << 8 * count) - 1).to_bytes(count, "little")
            elif place == "bytes":
                data += value[:count]
            else:
                raise Unavailable
        if len(data) < size:
            raise Unavailable
        return data

    @staticmethod
    def _pointer_text(kind: Die | None, value, read) -> str:
        """A pointer to characters shows the text it points at."""
        kind = strip(kind)
        inner = strip(kind.type) if kind is not None and kind.tag == d.T_POINTER else None
        if inner is None or inner.tag != d.T_BASE or inner.get(d.A_ENCODING) not in (6, 8) or byte_size(inner) != 1 or "char" not in inner.name:
            return ""
        text = b""
        try:
            while len(text) < 40 and (byte := read(value + len(text), 1)) != b"\0":
                text += byte
        except Unavailable:
            return ""
        return f'0x{value:X} "{text.decode("latin-1")}"' if text.isascii() else ""


# --------------------------------------------------------------------------- types
def strip(kind: Die | None) -> Die | None:
    """The type without typedefs and qualifiers."""
    for _ in range(32):
        if kind is None or kind.tag not in _QUALIFIERS and kind.tag != d.T_TYPEDEF:
            return kind
        kind = kind.type
    raise d.DwarfError("a type refers to itself")


def type_name(kind: Die | None, depth: int = 0) -> str:
    if kind is None:
        return "void"
    if depth > 8:
        return "..."
    if kind.tag in _QUALIFIERS:
        inner = kind.type
        if inner is not None and inner.tag == d.T_POINTER:
            return type_name(inner, depth + 1) + " " + _QUALIFIERS[kind.tag].strip()
        return _QUALIFIERS[kind.tag] + type_name(inner, depth + 1)
    if kind.tag == d.T_POINTER:
        inner = kind.type
        if inner is not None and inner.tag == d.T_SUBROUTINE_TYPE:
            return type_name(inner.type, depth + 1) + " (*)()"
        text = type_name(inner, depth + 1)
        return text + ("*" if text.endswith("*") else " *")
    if kind.tag == d.T_ARRAY:
        return type_name(kind.type, depth + 1) + "".join(f"[{n}]" for n in dimensions(kind))
    if kind.tag == d.T_SUBROUTINE_TYPE:
        return "function"
    keyword = _KEYWORDS.get(kind.tag)
    return f"{keyword} {kind.name}".strip() if keyword else kind.name or "?"


def dimensions(kind: Die) -> list[int]:
    out = []
    for child in kind.children:
        if child.tag == d.T_SUBRANGE:
            count, upper = child.get(d.A_COUNT), child.get(d.A_UPPER_BOUND)
            count = count if isinstance(count, int) else upper + 1 if isinstance(upper, int) and upper != 0xFFFFFFFF else 0
            out.append(count)
    return out or [0]


def byte_size(kind: Die | None) -> int:
    kind = strip(kind)
    if kind is None:
        raise Unavailable
    if kind.tag == d.T_ARRAY:
        total = byte_size(kind.type)
        for n in dimensions(kind):
            total *= n
        return total
    size = kind.get(d.A_BYTE_SIZE)
    if kind.tag == d.T_POINTER:                 # units for the MSP430 may claim 4-byte addresses
        target = TARGETS[kind.unit.dwarf.elf.machine]
        size = size or target.pointer_size or target.address_size
    if not isinstance(size, int):
        raise Unavailable
    return size


def decode(kind: Die | None, data: bytes, depth: int = 0) -> object:
    """Python value of the bytes of a variable."""
    kind = strip(kind)
    if kind is None:
        raise Unavailable
    if kind.tag == d.T_ARRAY:
        return _array(kind.type, dimensions(kind), data, depth)
    if kind.tag in (d.T_STRUCT, d.T_UNION):
        if depth >= MAX_DEPTH:
            return {}
        return {child.name or f"({k})": _member(child, data, depth) for k, child in enumerate(kind.children) if child.tag == d.T_MEMBER}
    raw = data[:byte_size(kind)]
    encoding = kind.get(d.A_ENCODING)
    if kind.tag == d.T_BASE and encoding == 4:
        return struct.unpack({4: "<f", 8: "<d"}[len(raw)], raw)[0] if len(raw) in (4, 8) else None
    signed = kind.tag == d.T_BASE and encoding in (5, 6, 0xD)
    if kind.tag == d.T_ENUM:
        signed = any(child.get(d.A_CONST_VALUE, 0) < 0 for child in kind.children if child.tag == d.T_ENUMERATOR)
    return int.from_bytes(raw, "little", signed=signed)


def _array(element: Die | None, counts: list[int], data: bytes, depth: int) -> list:
    size = byte_size(element)
    for n in counts[1:]:
        size *= n
    pieces = [data[i * size:(i + 1) * size] for i in range(min(counts[0], MAX_ELEMENTS))]
    return [_array(element, counts[1:], p, depth) if len(counts) > 1 else decode(element, p, depth + 1) for p in pieces]


def _member(member: Die, data: bytes, depth: int) -> object:
    offset = member.get(d.A_MEMBER_LOCATION, 0)
    if isinstance(offset, bytes):                           # DWARF 2: "plus_uconst offset"
        offset = d.Reader(offset, 1).uleb()
    bits = member.get(d.A_BIT_SIZE)
    if bits is None:
        return decode(member.type, data[offset:], depth + 1)
    size = byte_size(member.type)
    start = member.get(d.A_DATA_BIT_OFFSET)
    if start is None:                                       # DWARF 2 and 3 count from the most significant bit
        size = member.get(d.A_BYTE_SIZE, size)
        start = 8 * offset + 8 * size - member.get(d.A_BIT_OFFSET, 0) - bits
    value = int.from_bytes(data, "little") >> start & (1 << bits) - 1
    base = strip(member.type)
    if base.tag == d.T_BASE and base.get(d.A_ENCODING) in (5, 6, 0xD) and value >> bits - 1:
        value -= 1 << bits
    return value


@lru_cache(maxsize=256)
def _enumerators(kind: Die) -> dict[int, str]:
    return {child.get(d.A_CONST_VALUE): child.name for child in kind.children if child.tag == d.T_ENUMERATOR}


def show(kind: Die | None, value: object) -> str:
    """Text of a decoded value as C would write it."""
    kind = strip(kind)
    if value is None or kind is None:
        return "?"
    if kind.tag == d.T_ARRAY:
        counts = dimensions(kind)

        def row(items: list, rest: list[int]) -> str:
            texts = [row(item, rest[1:]) if len(rest) > 1 else show(kind.type, item) for item in items]
            return "{" + ", ".join(texts + (["..."] if rest[0] > len(items) else [])) + "}"
        return row(value, counts)
    if kind.tag in (d.T_STRUCT, d.T_UNION):
        types = {child.name or f"({k})": child.type for k, child in enumerate(kind.children) if child.tag == d.T_MEMBER}
        return "{" + ", ".join(f"{name} = {show(types.get(name), item)}" for name, item in value.items()) + "}"
    if kind.tag == d.T_ENUM:
        return _enumerators(kind).get(value, str(value))
    if kind.tag == d.T_POINTER:
        return f"0x{value:X}"
    if kind.tag == d.T_BASE:
        encoding = kind.get(d.A_ENCODING)
        if encoding == 2:
            return "true" if value else "false"
        if encoding == 4:
            return f"{value:.7g}"
        if encoding in (6, 8, 0x10) and kind.name in ("char", "signed char") and 32 <= value < 127:
            return f"{value} '{chr(value)}'"
    return str(value)


__all__ = ["Frame", "Function", "Location", "Program", "Target", "Variable"]
