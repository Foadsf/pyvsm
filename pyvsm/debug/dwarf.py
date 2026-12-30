"""Reader for the DWARF debug information (versions 2 to 5) of a 32-bit little-endian ELF file.

Only what a source-level debugger of small firmware needs: line tables, the tree of debugging
entries, location expressions and lists, address ranges and call frame information. Units are
parsed when something asks for them, so a large firmware does not delay the start of a run.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
import posixpath
import struct
import zlib

# Tags
T_ARRAY, T_ENUM, T_PARAMETER, T_LEXICAL_BLOCK, T_MEMBER, T_POINTER, T_COMPILE_UNIT, T_STRUCT = 1, 4, 5, 0xB, 0xD, 0xF, 0x11, 0x13
T_SUBROUTINE_TYPE, T_TYPEDEF, T_UNION, T_INLINED, T_SUBRANGE, T_BASE, T_CONST = 0x15, 0x16, 0x17, 0x1D, 0x21, 0x24, 0x26
T_ENUMERATOR, T_SUBPROGRAM, T_VARIABLE, T_VOLATILE, T_RESTRICT, T_ATOMIC = 0x28, 0x2E, 0x34, 0x35, 0x37, 0x47
# Attributes
A_LOCATION, A_NAME, A_BYTE_SIZE, A_BIT_OFFSET, A_BIT_SIZE, A_STMT_LIST, A_LOW_PC, A_HIGH_PC = 2, 3, 0xB, 0xC, 0xD, 0x10, 0x11, 0x12
A_COMP_DIR, A_CONST_VALUE, A_UPPER_BOUND, A_ABSTRACT_ORIGIN, A_COUNT, A_MEMBER_LOCATION = 0x1B, 0x1C, 0x2F, 0x31, 0x37, 0x38
A_DECLARATION, A_ENCODING, A_FRAME_BASE, A_SPECIFICATION, A_TYPE, A_RANGES, A_DATA_BIT_OFFSET = 0x3C, 0x3E, 0x40, 0x47, 0x49, 0x55, 0x6B
A_STR_OFFSETS_BASE, A_ADDR_BASE, A_RNGLISTS_BASE, A_LOCLISTS_BASE = 0x72, 0x73, 0x74, 0x8C

_FIXED_FORMS = {0x0B: 1, 0x05: 2, 0x06: 4, 0x07: 8, 0x0C: 1, 0x11: 1, 0x12: 2, 0x13: 4, 0x14: 8, 0x20: 8,
                0x25: 1, 0x26: 2, 0x28: 4, 0x29: 1, 0x2A: 2, 0x2C: 4}
_STRX, _ADDRX = {0x1A, 0x25, 0x26, 0x27, 0x28}, {0x1B, 0x29, 0x2A, 0x2B, 0x2C}
_UNIT_REFERENCES = {0x11, 0x12, 0x13, 0x14, 0x15}


EM_AVR = 83


class DwarfError(ValueError):
    """The file is not an ELF file this reader understands."""


class Unavailable(Exception):
    """A value that does not exist at this address (optimized out) or cannot be read."""


# What damaged debug information can cause. Such a file loses its source view, never the simulation.
DAMAGED = (DwarfError, Unavailable, ArithmeticError, LookupError, MemoryError, RecursionError, TypeError, ValueError, struct.error, zlib.error)


class Reader:
    def __init__(self, data: bytes, pos: int = 0, end: int | None = None) -> None:
        self.data, self.pos, self.end = data, pos, len(data) if end is None else end

    def uint(self, size: int) -> int:
        at, self.pos = self.pos, self.pos + size
        if self.pos > len(self.data):
            raise DwarfError("the debug information ends unexpectedly")
        return int.from_bytes(self.data[at:self.pos], "little")

    def sint(self, size: int) -> int:
        value = self.uint(size)
        return value - (1 << 8 * size) if value >> 8 * size - 1 else value

    def uleb(self) -> int:
        value = shift = 0
        while True:
            byte = self.uint(1)
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value

    def sleb(self) -> int:
        value = shift = 0
        while True:
            byte = self.uint(1)
            value |= (byte & 0x7F) << shift
            shift += 7
            if byte < 0x80:
                return value - (1 << shift) if byte & 0x40 else value

    def bytes(self, size: int) -> bytes:
        at, self.pos = self.pos, self.pos + size
        return self.data[at:self.pos]

    def cstring(self) -> str:
        at = self.pos
        self.pos = self.data.index(0, at) + 1
        return self.data[at:self.pos - 1].decode("utf-8", "replace")


def _cstring_at(data: bytes, offset: int) -> str:
    return Reader(data, offset).cstring()


class ElfFile:
    """Sections of an ELF file, and which addresses hold code."""

    def __init__(self, data: bytes) -> None:
        if data[:6] != b"\x7fELF\x01\x01":
            raise DwarfError("the firmware is not an ELF file; only the ELF file of the compiler (-g) knows the source lines")
        self.machine, = struct.unpack_from("<H", data, 18)
        entry_point, table = struct.unpack_from("<I4xI", data, 24)
        self.flags, = struct.unpack_from("<I", data, 36)
        self.entry_point = entry_point & ~1                     # the lowest bit marks Thumb code
        entry, count, names = struct.unpack_from("<HHH", data, 46)
        headers = [struct.unpack_from("<10I", data, table + i * entry) for i in range(count)]
        self.sections: dict[str, bytes] = {}
        self.loaded: list[tuple[int, int]] = []
        for name, kind, flags, address, offset, size, *_rest in headers:
            if flags & 2 and size and kind == 1:                # part of the image
                self.loaded.append((address, address + size))
            if kind == 8 or not names:
                continue
            content = data[offset:offset + size]
            if flags & 0x800:                                   # SHF_COMPRESSED
                if struct.unpack_from("<I", content)[0] != 1:
                    continue
                content = zlib.decompress(content[12:])
            self.sections[_cstring_at(data, headers[names][4] + name)] = content

    def section(self, name: str) -> bytes:
        return self.sections.get(name, b"")

    def in_image(self, address: int) -> bool:
        """False for functions the linker removed; their debug information starts at 0 or -1."""
        if not address and self.machine == EM_AVR:              # the reset vector is there, never a function
            return False
        return any(low <= address < high for low, high in self.loaded)


class Die:
    """Debugging information entry."""
    __slots__ = ("unit", "offset", "tag", "attrs", "children", "parent")

    def __init__(self, unit: "Unit", offset: int, tag: int, attrs: dict, parent: "Die | None") -> None:
        self.unit, self.offset, self.tag, self.attrs, self.children, self.parent = unit, offset, tag, attrs, [], parent

    def get(self, attribute: int, default=None):
        """Attribute value; an inlined or defined-elsewhere entry inherits from its declaration."""
        die, depth = self, 0
        while die is not None and depth < 8:
            if attribute in die.attrs:
                return die.unit.value(die.attrs[attribute])
            die, depth = die.reference(A_ABSTRACT_ORIGIN) or die.reference(A_SPECIFICATION), depth + 1
        return default

    def own(self, attribute: int, default=None):
        return self.unit.value(self.attrs[attribute]) if attribute in self.attrs else default

    def reference(self, attribute: int) -> "Die | None":
        if attribute not in self.attrs:
            return None
        form, value = self.attrs[attribute]
        if form in _UNIT_REFERENCES:
            return self.unit.dies.get(self.unit.offset + value)
        return self.unit.dwarf.die_at(value) if form == 0x10 else None

    @property
    def name(self) -> str:
        try:
            name = self.get(A_NAME, "")
        except DAMAGED:
            name = ""
        return name if isinstance(name, str) else ""

    @property
    def type(self) -> "Die | None":
        die, depth = self, 0
        while die is not None and depth < 8:
            if A_TYPE in die.attrs:
                return die.reference(A_TYPE)
            die, depth = die.reference(A_ABSTRACT_ORIGIN) or die.reference(A_SPECIFICATION), depth + 1
        return None

    def ranges(self) -> list[tuple[int, int]]:
        try:
            return self._ranges()
        except DAMAGED:
            return []

    def _ranges(self) -> list[tuple[int, int]]:
        if A_RANGES in self.attrs:
            return self.unit.range_list(self.attrs[A_RANGES])
        low = self.own(A_LOW_PC)
        if low is None or A_HIGH_PC not in self.attrs:
            return []
        form, high = self.attrs[A_HIGH_PC]
        high = self.unit.value((form, high)) if form == 1 or form in _ADDRX else low + high
        return [(low, high)] if high > low else []


class Unit:
    """Compilation unit. The entries below the first one are parsed on demand."""

    def __init__(self, dwarf: "Dwarf", reader: Reader) -> None:
        self.dwarf, self.offset = dwarf, reader.pos
        length = reader.uint(4)
        if length >= 0xFFFFFFF0:
            raise DwarfError("64-bit DWARF is not supported")
        self.end = reader.pos + length
        self.version = reader.uint(2)
        kind = 1
        if self.version >= 5:
            kind, self.address_size, abbreviations = reader.uint(1), reader.uint(1), reader.uint(4)
            reader.pos += {4: 8, 5: 8, 2: 12, 6: 12}.get(kind, 0)
        else:
            abbreviations, self.address_size = reader.uint(4), reader.uint(1)
        self.usable = 2 <= self.version <= 5 and kind in (1, 3)
        self._first = reader.pos
        self._dies: dict[int, Die] | None = None
        if self.usable:
            self._abbreviations = dwarf.abbreviations(abbreviations)
            self.root, _ = self._entry(Reader(dwarf.info, self._first), None)
            self.usable = self.root is not None and self.root.tag == T_COMPILE_UNIT
        reader.pos = self.end

    def _entry(self, reader: Reader, parent: Die | None) -> tuple[Die | None, bool]:
        offset, code = reader.pos, reader.uleb()
        if not code:
            return None, False
        tag, children, layout = self._abbreviations[code]
        attrs = {name: (form, self._form(reader, form, constant)) for name, form, constant in layout}
        for name in [n for n, (form, _v) in attrs.items() if form == 0x16]:     # DW_FORM_indirect carries its form along
            attrs[name] = attrs[name][1]
        return Die(self, offset, tag, attrs, parent), children

    def _form(self, r: Reader, form: int, constant):
        size = _FIXED_FORMS.get(form)
        if size:
            return r.uint(size)
        if form == 0x01:
            return r.uint(self.address_size)
        if form in (0x0E, 0x17, 0x1F, 0x10):
            return r.uint(self.address_size if form == 0x10 and self.version == 2 else 4)
        if form in (0x0F, 0x15, 0x1A, 0x1B, 0x22, 0x23):
            return r.uleb()
        if form == 0x0D:
            return r.sleb()
        if form == 0x08:
            return r.cstring()
        if form == 0x19:
            return 1
        if form == 0x21:
            return constant
        if form in (0x18, 0x09):
            return r.bytes(r.uleb())
        if form in (0x0A, 0x03, 0x04):
            return r.bytes(r.uint({0x0A: 1, 0x03: 2, 0x04: 4}[form]))
        if form == 0x1E:
            return r.bytes(16)
        if form in (0x27, 0x2B):
            return r.uint(3)
        if form == 0x16:
            actual = r.uleb()
            return actual, self._form(r, actual, None)
        raise DwarfError(f"unknown DWARF form 0x{form:X}")

    def value(self, item):
        form, value = item
        if form == 0x0E:
            return _cstring_at(self.dwarf.section(".debug_str"), value)
        if form == 0x1F:
            return _cstring_at(self.dwarf.section(".debug_line_str"), value)
        if form in _STRX:
            base = self.root.attrs.get(A_STR_OFFSETS_BASE, (0, 8))[1]
            offset = Reader(self.dwarf.section(".debug_str_offsets"), base + 4 * value).uint(4)
            return _cstring_at(self.dwarf.section(".debug_str"), offset)
        if form in _ADDRX:
            return self.address(value)
        return value

    def address(self, index: int) -> int:
        base = self.root.attrs.get(A_ADDR_BASE, (0, 8))[1]
        return Reader(self.dwarf.section(".debug_addr"), base + index * self.address_size).uint(self.address_size)

    @property
    def dies(self) -> dict[int, Die]:
        if self._dies is None:
            self._dies = {}
            reader, stack = Reader(self.dwarf.info, self._first), []
            while reader.pos < self.end:
                try:
                    die, children = self._entry(reader, stack[-1] if stack else None)
                except DAMAGED:
                    break                                   # keep what was readable
                if die is None:
                    if stack:
                        stack.pop()
                    if not stack:
                        break
                    continue
                self._dies[die.offset] = die
                if stack:
                    stack[-1].children.append(die)
                else:
                    self.root = die
                if children:
                    stack.append(die)
                elif not stack:
                    break
        return self._dies

    @property
    def base(self) -> int:
        return self.root.own(A_LOW_PC, 0) or 0

    def _list_entries(self, section: str, base_attribute: int, index_form: int, item, locations: bool):
        """(low, high, expression) of a DWARF 5 range or location list."""
        form, value = item
        data, base = self.dwarf.section(section), self.base
        if form == index_form:
            start = self.root.attrs.get(base_attribute, (0, 12))[1]
            value = start + Reader(data, start + 4 * value).uint(4)
        r, size = Reader(data, value), self.address_size
        while True:
            kind = r.uint(1)
            if not kind:
                return
            if kind == 9 and locations:                     # two view numbers that GCC adds; the entry follows
                r.uleb(), r.uleb()
                continue
            low = high = None
            # Location lists have one more kind (5, the default location) before the forms with plain addresses.
            name = kind if not locations or kind < 5 else {5: "default", 6: 5, 7: 6, 8: 7}.get(kind)
            if name == 1:
                base = self.address(r.uleb())
                continue
            if name == 2:
                low, high = self.address(r.uleb()), self.address(r.uleb())
            elif name == 3:
                low = self.address(r.uleb())
                high = low + r.uleb()
            elif name == 4:
                low, high = base + r.uleb(), base + r.uleb()
            elif name == "default":
                low, high = 0, 1 << 32
            elif name == 5:
                base = r.uint(size)
                continue
            elif name == 6:
                low, high = r.uint(size), r.uint(size)
            elif name == 7:
                low = r.uint(size)
                high = low + r.uleb()
            else:
                raise DwarfError(f"unknown entry {kind} in {section}")
            yield low, high, r.bytes(r.uleb()) if locations else b""

    def _old_list_entries(self, section: str, offset: int, locations: bool):
        r, size, base = Reader(self.dwarf.section(section), offset), self.address_size, self.base
        while True:
            low, high = r.uint(size), r.uint(size)
            if not low and not high:
                return
            if low == (1 << 8 * size) - 1:
                base = high
                continue
            yield base + low, base + high, r.bytes(r.uint(2)) if locations else b""

    def range_list(self, item) -> list[tuple[int, int]]:
        entries = (self._list_entries(".debug_rnglists", A_RNGLISTS_BASE, 0x23, item, False) if self.version >= 5
                   else self._old_list_entries(".debug_ranges", item[1], False))
        return [(low, high) for low, high, _ in entries if high > low]

    def expression(self, item, pc: int) -> bytes | None:
        """Location expression that is valid at `pc`."""
        form, value = item
        if isinstance(value, bytes):
            return value
        entries = (self._list_entries(".debug_loclists", A_LOCLISTS_BASE, 0x22, item, True) if self.version >= 5
                   else self._old_list_entries(".debug_loc", value, True))
        return next((expression for low, high, expression in entries if low <= pc < high), None)


@dataclass(frozen=True)
class Span:
    """Machine code from `low` to `high` that belongs to one source line."""
    low: int
    high: int
    file: str
    line: int
    statement: bool         # a good place to stop
    body: bool              # the prologue of the function ends here


@dataclass
class _Cie:
    code: int
    data: int
    return_register: int
    initial: bytes
    address_size: int


@dataclass
class FrameRules:
    cfa: tuple = ("undefined",)
    registers: dict[int, tuple] = field(default_factory=dict)
    return_register: int = 0


class Dwarf:
    def __init__(self, elf: ElfFile) -> None:
        self.elf = elf
        self.info = self.section(".debug_info")
        if not self.info or not self.section(".debug_line"):
            raise DwarfError("the ELF file has no debug information; compile and link the firmware with -g")
        self._abbreviations: dict[int, dict] = {}
        self.units: list[Unit] = []
        reader = Reader(self.info)
        while reader.pos < len(self.info):
            unit = Unit(self, reader)
            if unit.usable:
                self.units.append(unit)
        self._unit_offsets = [unit.offset for unit in self.units]
        self.spans: list[Span] = []
        done = set()
        for unit in self.units:
            offset = unit.root.attrs.get(A_STMT_LIST, (0, None))[1]
            if offset is not None and offset not in done:
                done.add(offset)
                self._line_program(unit, offset)
        self.spans.sort(key=lambda span: span.low)
        self._span_starts = [span.low for span in self.spans]
        self._frames: list[tuple[int, int, _Cie, bytes]] | None = None
        self._rules: dict[int, FrameRules | None] = {}

    def section(self, name: str) -> bytes:
        return self.elf.section(name)

    def abbreviations(self, offset: int) -> dict[int, tuple]:
        if offset not in self._abbreviations:
            r, table = Reader(self.section(".debug_abbrev"), offset), {}
            while code := r.uleb():
                tag, children, layout = r.uleb(), bool(r.uint(1)), []
                while True:
                    name, form = r.uleb(), r.uleb()
                    constant = r.sleb() if form == 0x21 else None
                    if not name and not form:
                        break
                    layout.append((name, form, constant))
                table[code] = tag, children, layout
            self._abbreviations[offset] = table
        return self._abbreviations[offset]

    def die_at(self, offset: int) -> Die | None:
        k = bisect_right(self._unit_offsets, offset) - 1
        return self.units[k].dies.get(offset) if k >= 0 else None

    # ---------------------------------------------------------------- line table
    def _line_program(self, unit: Unit, offset: int) -> None:
        r = Reader(self.section(".debug_line"), offset)
        end = r.uint(4) + r.pos
        version = r.uint(2)
        if not 2 <= version <= 5:
            return
        address_size = unit.address_size
        if version >= 5:
            address_size = r.uint(1)
            r.uint(1)
        program = r.uint(4) + r.pos
        min_length = r.uint(1)
        if version >= 4:
            r.uint(1)
        default_statement, line_base, line_range, opcode_base = bool(r.uint(1)), r.sint(1), r.uint(1), r.uint(1)
        operands = [0, *(r.uint(1) for _ in range(opcode_base - 1))]
        compile_dir = unit.root.own(A_COMP_DIR, "") or ""
        files = self._file_table_5(r, unit, compile_dir) if version >= 5 else self._file_table(r, compile_dir)
        r.pos = program

        def reset():
            return [0, 1, 1, default_statement, False]     # address, file, line, is_stmt, prologue_end

        state, rows = reset(), []

        def emit():
            rows.append(tuple(state))
            state[4] = False

        while r.pos < end:
            op = r.uint(1)
            if op >= opcode_base:
                op -= opcode_base
                state[0] += op // line_range * min_length
                state[2] += line_base + op % line_range
                emit()
            elif op == 0:
                size = r.uleb()
                after, sub = r.pos + size, r.uint(1)
                if sub == 1:
                    self._sequence(rows, state[0], files)
                    state, rows = reset(), []
                elif sub == 2:
                    state[0] = r.uint(size - 1 if size > 1 else address_size)
                elif sub == 3:
                    files[max(files, default=0) + 1] = r.cstring()
                r.pos = after
            elif op == 1:
                emit()
            elif op == 2:
                state[0] += r.uleb() * min_length
            elif op == 3:
                state[2] += r.sleb()
            elif op == 4:
                state[1] = r.uleb()
            elif op == 6:
                state[3] = not state[3]
            elif op == 8:
                state[0] += (255 - opcode_base) // line_range * min_length
            elif op == 9:
                state[0] += r.uint(2)
            elif op == 10:
                state[4] = True
            else:                                           # column, block, epilogue, ISA and unknown ones
                for _ in range(operands[op]):
                    r.uleb()

    @staticmethod
    def _file_table(r: Reader, compile_dir: str) -> dict[int, str]:
        directories = [compile_dir]
        while text := r.cstring():
            directories.append(_join(compile_dir, text))
        files = {}
        while text := r.cstring():
            directory = r.uleb()
            r.uleb(), r.uleb()
            files[len(files) + 1] = _join(directories[directory] if directory < len(directories) else "", text)
        return files

    @staticmethod
    def _file_table_5(r: Reader, unit: Unit, compile_dir: str) -> dict[int, str]:
        def table():
            layout = [(r.uleb(), r.uleb()) for _ in range(r.uint(1))]
            for _ in range(r.uleb()):
                yield {kind: unit.value((form, unit._form(r, form, None))) for kind, form in layout}

        directories = [_join(compile_dir, entry[1]) for entry in table()]
        return {i: _join(directories[entry.get(2, 0)] if entry.get(2, 0) < len(directories) else "", entry[1])
                for i, entry in enumerate(table())}

    def _sequence(self, rows: list[tuple], end: int, files: dict[int, str]) -> None:
        if not rows or not self.elf.in_image(rows[0][0]):
            return
        rows.sort(key=lambda row: row[0])                   # stable, and normally sorted already
        k = 0
        while k < len(rows):
            low, group = rows[k][0], []
            while k < len(rows) and rows[k][0] == low:      # several rows for one address: the last statement counts
                group.append(rows[k])
                k += 1
            high = rows[k][0] if k < len(rows) else end
            row = next((g for g in reversed(group) if g[3]), group[-1])
            if high > low and row[2]:
                self.spans.append(Span(low, high, files.get(row[1], "?"), row[2], row[3], any(g[4] for g in group)))

    def span_at(self, pc: int) -> Span | None:
        k = bisect_right(self._span_starts, pc) - 1
        return self.spans[k] if k >= 0 and pc < self.spans[k].high else None

    # --------------------------------------------------------------- call frames
    def _parse_frames(self) -> list[tuple[int, int, _Cie, bytes]]:
        data, out, entries = self.section(".debug_frame"), [], {}
        r = Reader(data)
        while r.pos + 4 <= len(data):
            start, length = r.pos, r.uint(4)
            end = r.pos + length
            if not length:
                continue
            identifier = r.uint(4)
            if identifier == 0xFFFFFFFF:
                version, augmentation, size = r.uint(1), r.cstring(), 4
                if version >= 4:
                    size, _segment = r.uint(1), r.uint(1)
                code, factor = r.uleb(), r.sleb()
                register = r.uint(1) if version == 1 else r.uleb()
                if not augmentation or augmentation == "armcc+":
                    entries[start] = _Cie(code, factor, register, r.bytes(end - r.pos), size)
            elif identifier in entries:
                cie = entries[identifier]
                low = r.uint(cie.address_size)
                high = low + r.uint(cie.address_size)
                if self.elf.in_image(low):
                    out.append((low, high, cie, r.bytes(end - r.pos)))
            r.pos = end
        return sorted(out, key=lambda item: item[:2])

    def frame_rules(self, pc: int) -> FrameRules | None:
        """How to find the caller's registers from those at `pc`. A step asks for it at every statement it passes."""
        if pc not in self._rules:
            try:
                self._rules[pc] = self._find_rules(pc)
            except DAMAGED:
                self._rules[pc] = None
        return self._rules[pc]

    def _find_rules(self, pc: int) -> FrameRules | None:
        if self._frames is None:
            self._frames = []
            self._frames = self._parse_frames()
        k = bisect_right(self._frames, pc, key=lambda item: item[0]) - 1
        if k < 0 or pc >= self._frames[k][1]:
            return None
        low, _high, cie, program = self._frames[k]
        rules = FrameRules(return_register=cie.return_register)
        self._run_frame_program(cie.initial, cie, rules, {}, 0, 1 << 40)
        self._run_frame_program(program, cie, rules, dict(rules.registers), low, pc)
        return rules

    @staticmethod
    def _run_frame_program(program: bytes, cie: _Cie, rules: FrameRules, initial: dict, at: int, pc: int) -> None:
        r, saved = Reader(program), []

        def restore(register: int) -> None:
            if register in initial:
                rules.registers[register] = initial[register]
            else:
                rules.registers.pop(register, None)

        while r.pos < len(program):
            op = r.uint(1)
            high, low = op & 0xC0, op & 0x3F
            if high == 0x40 or op in (1, 2, 3, 4):
                at = r.uint(cie.address_size) if op == 1 else at + (low if high else r.uint(1 << op - 2)) * cie.code
                if at > pc:
                    return
            elif high == 0x80:
                rules.registers[low] = ("offset", r.uleb() * cie.data)
            elif high == 0xC0:
                restore(low)
            elif op == 0x05:
                rules.registers[r.uleb()] = ("offset", r.uleb() * cie.data)
            elif op == 0x06:
                restore(r.uleb())
            elif op == 0x07:
                rules.registers[r.uleb()] = ("undefined",)
            elif op == 0x08:
                rules.registers.pop(r.uleb(), None)
            elif op == 0x09:
                rules.registers[r.uleb()] = ("register", r.uleb())
            elif op == 0x0A:
                saved.append((rules.cfa, dict(rules.registers)))
            elif op == 0x0B and saved:
                rules.cfa, rules.registers = saved.pop()
            elif op == 0x0C:
                rules.cfa = ("register", r.uleb(), r.uleb())
            elif op == 0x0D:
                rules.cfa = ("register", r.uleb(), rules.cfa[2] if len(rules.cfa) > 2 else 0)
            elif op == 0x0E:
                rules.cfa = ("register", rules.cfa[1] if len(rules.cfa) > 2 else 0, r.uleb())
            elif op == 0x0F:
                rules.cfa = ("expression", r.bytes(r.uleb()))
            elif op in (0x10, 0x16):
                rules.registers[r.uleb()] = ("expression" if op == 0x10 else "value expression", r.bytes(r.uleb()))
            elif op == 0x11:
                rules.registers[r.uleb()] = ("offset", r.sleb() * cie.data)
            elif op == 0x12:
                rules.cfa = ("register", r.uleb(), r.sleb() * cie.data)
            elif op == 0x13:
                rules.cfa = ("register", rules.cfa[1] if len(rules.cfa) > 2 else 0, r.sleb() * cie.data)
            elif op in (0x14, 0x15):
                rules.registers[r.uleb()] = ("value offset", (r.uleb() if op == 0x14 else r.sleb()) * cie.data)
            elif op == 0x2E:
                r.uleb()
            elif op:
                raise DwarfError(f"unknown call frame instruction 0x{op:X}")


def _join(directory: str, name: str) -> str:
    directory, name = directory.replace("\\", "/"), name.replace("\\", "/")
    absolute = name.startswith("/") or name[1:2] == ":"
    return posixpath.normpath(name if absolute or not directory else f"{directory}/{name}")


# ------------------------------------------------------------------- expressions
@dataclass
class Machine:
    """What an expression may look at: registers by DWARF number, and memory."""
    registers: list[int]
    read: object                            # (address, size) -> bytes, raises Unavailable
    cfa: int | None = None
    frame_base: int | None = None
    address_size: int = 4
    pointer_size: int = 0                   # if a stored pointer is shorter than an address
    register_size: int = 0                  # bytes, if a register is shorter than an address
    flash: int = 0                          # to add to an address below 0x800000: the AVR has a memory of its own for code

    def address_in(self, n: int) -> int:
        """An address held by register `n`; the AVR needs two registers for it, but its stack pointer is one."""
        if self.register_size == 1 and n < 31:
            return self.registers[n] | self.registers[n + 1] << 8
        return self.registers[n]


def evaluate(expression: bytes, unit: Unit | None, machine: Machine, stack: list[int] | None = None) -> list[tuple]:
    """Pieces of the result: ("memory", address, size) / ("register", n, size) / ("value", v, size) / ("bytes", b, size)."""
    r, size = Reader(expression), machine.address_size
    mask = (1 << 8 * size) - 1
    stack = list(stack or ())
    pieces: list[tuple] = []
    result: tuple | None = None

    def signed(value: int) -> int:
        return value - mask - 1 if value > mask >> 1 else value

    def register(n: int) -> int:
        if n >= len(machine.registers):
            raise Unavailable(f"register {n}")
        return machine.address_in(n)

    while r.pos < len(expression):
        op = r.uint(1)
        if op == 0x03:
            address = r.uint(unit.address_size if unit else size)
            stack.append(address + machine.flash if address < 0x800000 else address)
        elif op == 0x06:
            stack.append(int.from_bytes(machine.read(stack.pop(), machine.pointer_size or size), "little"))
        elif 0x08 <= op <= 0x0F:
            width = 1 << (op - 8 >> 1)
            stack.append((r.sint if op & 1 else r.uint)(width) & mask)
        elif op in (0x10, 0x11):
            stack.append((r.sleb() if op & 1 else r.uleb()) & mask)
        elif op == 0x12:
            stack.append(stack[-1])
        elif op == 0x13:
            stack.pop()
        elif op == 0x14:
            stack.append(stack[-2])
        elif op == 0x15:
            stack.append(stack[-1 - r.uint(1)])
        elif op == 0x16:
            stack[-2:] = [stack[-1], stack[-2]]
        elif op == 0x17:
            stack[-3:] = [stack[-1], stack[-3], stack[-2]]
        elif op == 0x19:
            stack.append(abs(signed(stack.pop())))
        elif op == 0x1F:
            stack.append(-stack.pop() & mask)
        elif op == 0x20:
            stack.append(~stack.pop() & mask)
        elif op == 0x23:
            stack.append(stack.pop() + r.uleb() & mask)
        elif 0x1A <= op <= 0x27 or 0x29 <= op <= 0x2E:
            b, a = stack.pop(), stack.pop()
            sa, sb = signed(a), signed(b)
            if op in (0x1B, 0x1D) and not b:
                raise Unavailable("division by zero")
            stack.append({0x1A: lambda: a & b, 0x1B: lambda: int(sa / sb), 0x1C: lambda: a - b, 0x1D: lambda: a % b, 0x1E: lambda: a * b,
                          0x21: lambda: a | b, 0x22: lambda: a + b, 0x24: lambda: a << min(b, 64), 0x25: lambda: a >> min(b, 64),
                          0x26: lambda: sa >> min(b, 64), 0x27: lambda: a ^ b, 0x29: lambda: sa == sb, 0x2A: lambda: sa >= sb,
                          0x2B: lambda: sa > sb, 0x2C: lambda: sa <= sb, 0x2D: lambda: sa < sb, 0x2E: lambda: sa != sb}[op]() & mask)
        elif op in (0x28, 0x2F):
            offset = r.sint(2)
            if op == 0x2F or stack.pop():
                if offset < 0:
                    raise Unavailable("loop in a location expression")
                r.pos += offset
        elif 0x30 <= op <= 0x4F:
            stack.append(op - 0x30)
        elif 0x50 <= op <= 0x6F or op == 0x90:
            result = ("register", r.uleb() if op == 0x90 else op - 0x50)
        elif 0x70 <= op <= 0x8F or op == 0x92:
            n = r.uleb() if op == 0x92 else op - 0x70
            stack.append(register(n) + r.sleb() & mask)
        elif op == 0x91:
            if machine.frame_base is None:
                raise Unavailable("no frame base")
            stack.append(machine.frame_base + r.sleb() & mask)
        elif op in (0x93, 0x9D):
            bits = r.uleb() if op == 0x9D else None
            if op == 0x9D and (bits % 8 or r.uleb()):
                raise Unavailable("value in parts of bytes")
            count = r.uleb() if op == 0x93 else bits // 8
            pieces.append((*(result or (("memory", stack.pop()) if stack else ("missing", 0))), count))
            result = None
        elif op == 0x94:
            stack.append(int.from_bytes(machine.read(stack.pop(), r.uint(1)), "little"))
        elif op == 0x96:
            pass
        elif op == 0x9C:
            if machine.cfa is None:
                raise Unavailable("no call frame information")
            stack.append(machine.cfa)
        elif op == 0x9E:
            result = ("bytes", r.bytes(r.uleb()))
        elif op == 0x9F:
            result = ("value", stack.pop())
        elif op in (0xA1, 0xFB):
            stack.append(unit.address(r.uleb()))
        elif op in (0xA2, 0xFC):
            stack.append(unit.address(r.uleb()))
        elif op in (0xA8, 0xA9):                # conversion to a base type; only the generic one keeps its value
            if r.uleb():
                raise Unavailable("typed expression")
        else:                                   # entry values and the like: the compiler gave the variable up here
            raise Unavailable(f"location operation 0x{op:X}")
    if pieces:
        return pieces
    if result is None and not stack:
        raise Unavailable("empty location")
    return [(*(result or ("memory", stack[-1])), None)]


__all__ = ["DAMAGED", "Die", "Dwarf", "DwarfError", "ElfFile", "FrameRules", "Machine", "Span", "Unavailable", "Unit", "evaluate"]
