"""Source view of an 8051 image: a HEX file with the debug file of SDCC or a listing next to it.

A CDB file (SDCC with `--debug`) gives C lines, functions and variables; its records are described in
https://sourceforge.net/p/sdcc/wiki/CDB%20File%20Format/. A listing of SDCC (`.rst`, with the addresses after
linking) or of ASEM-51 (`.lst`, https://plit.de/asem-51/listfile.htm) gives one line for each instruction.
Neither describes the stack, so the callers of a function are found by their return addresses: two bytes
behind a call of that function.

`Mcs51Program` offers `CoreDebugger` and the source view what `Program` offers for DWARF.
"""

from __future__ import annotations

import re
import struct
from bisect import bisect_right
from pathlib import Path

from ..mcu.mcs51_core import MCS51Error, parse_intel_hex
from .dwarf import DwarfError, Span, Unavailable
from .program import (
    MAX_BYTES,
    MAX_ELEMENTS,
    MAX_FRAMES,
    MAX_GLOBALS,
    Frame,
    Function,
    Location,
    Target,
    Variable,
)

CODE, IRAM, XDATA, SFR, BIT = (n << 16 for n in range(5))       # address spaces of `Program.read`
_SPACES = {"C": CODE, "D": CODE, "E": IRAM, "G": IRAM, "F": XDATA, "A": XDATA, "P": XDATA, "H": BIT, "J": BIT, "I": SFR}
_MAX_FILE = 4_000_000
_KEY = r"(G|F[^$]*|L[^$]*)\$([^$]*)\$([^$]*)\$([^$(:]*)"
_SYMBOL = re.compile(rf"S:{_KEY}\(([^)]*)\),(\w),(-?\d+),(-?\d+)(?:,\[([^\]]*)\])?")
_FUNCTION = re.compile(rf"F:{_KEY}\(")
_MEMBER = re.compile(r"\(\{(\d+)\}S:\w*\$([^$]*)\$[^(]*\(([^)]*)\)")
_C_LINE = re.compile(r"L:C\$([^$]*)\$(\d+)\$[^$]*\$[^:]*:([0-9A-Fa-f]+)")
_ADDRESS = re.compile(rf"L:(X?){_KEY}:([0-9A-Fa-f]+)")
# " 000062 75 90 FE   [24]  260  mov P1,#0xfe" of SDCC, and "   17:    8022  75 30 00   START: MOV 30h,#0" of ASEM-51
_SDCC_LINE = re.compile(r"\s*([0-9A-F]{4,6}) ((?:[0-9A-Fr]{2}[ r])+)\s*(?:\[[ \d]+\]\s*)?\d+(?:\s|$)")
_ASEM_LINE = re.compile(r"\s*\d+[:+]\s+(?:\d+\s+)?([0-9A-F]{4})  ((?:[0-9A-F]{2})(?: [0-9A-F]{2}){0,3})(?:\s|$)")
_LABEL = re.compile(r"(?:^|\s)([A-Za-z_]\w*)::?(?=\s|$)")


def sidecar(path: Path) -> Path | None:
    """The file with the source information of an image, if there is one: the best of .cdb, .rst and .lst."""
    for suffix in (".cdb", ".rst", ".lst", ".CDB", ".RST", ".LST"):
        candidate = path.with_suffix(suffix)
        if candidate != path and candidate.is_file():
            return candidate
    return None


class Mcs51Program:
    target = Target(pc=0, sp=1, address_size=2)     # "sp" is minus SP: the stack of the 8051 grows upwards

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        found = sidecar(self.path)
        if found is None:
            raise DwarfError("no source information: the 8051 needs the .cdb file of SDCC (--debug), or a .rst or .lst "
                             "listing, next to the HEX file and with its name")
        if found.stat().st_size > _MAX_FILE:
            raise DwarfError(f"{found.name} is too large")
        text = found.read_text(encoding="utf-8", errors="replace")
        self._lines: dict[str, dict[int, list[int]]] = {}       # file -> line -> addresses
        self._spans: dict[int, Span] = {}                       # address at which a line begins
        self._covered: dict[int, Span] = {}                     # every address of an instruction of a listing
        self._functions: list[Function] = []
        self._types: dict[str, list[tuple[int, str, str]]] = {}
        self._symbols: list[tuple] = []
        self._where: dict[tuple, int] = {}
        try:
            if found.suffix.lower() == ".cdb":
                self._read_cdb(text)
            else:
                self._read_listing(found, text)
        except (ValueError, IndexError) as exc:
            raise DwarfError(f"{found.name} is damaged: {exc}") from exc
        if not self._spans:
            raise DwarfError(f"{found.name} has no source lines with addresses")
        self.statements = frozenset(self._spans)
        self._starts = sorted(self._spans)
        self._functions.sort(key=lambda f: f.low)
        self._lows = [f.low for f in self._functions]
        self.dwarf = self                                       # `span_at`, where `CoreDebugger` looks for it

    # ------------------------------------------------------------------ reading
    def _line(self, file: str, line: int, address: int) -> None:
        self._lines.setdefault(file, {}).setdefault(line, []).append(address)
        self._spans.setdefault(address, Span(address, address + 1, file, line, True, False))

    def _read_cdb(self, text: str) -> None:
        names, ends = {}, {}
        for record in text.splitlines():
            if m := _C_LINE.match(record):
                self._line(m[1], int(m[2]), int(m[3], 16) & 0xFFFF)
            elif m := _ADDRESS.match(record):
                (ends if m[1] else self._where)[m.group(2, 3, 4, 5)] = int(m[6], 16)
            elif m := _SYMBOL.match(record):
                self._symbols.append((m.group(1, 2, 3, 4), m[5], m[6], int(m[7]), int(m[8]),
                                      [r.strip() for r in (m[9] or "").split(",") if r.strip()]))
            elif m := _FUNCTION.match(record):
                names[m.group(1, 2, 3, 4)] = m[2]
            elif record.startswith("T:F") and "[" in record:
                name = record[record.index("$") + 1:record.index("[")]
                self._types[name] = [(int(m[1]), m[2], m[3]) for m in _MEMBER.finditer(record)]
        for key, name in names.items():
            if key in self._where:
                low = self._where[key] & 0xFFFF
                high = (ends.get(key, low) & 0xFFFF) + 1            # the end record has the last instruction
                self._functions.append(Function(name, [(low, max(high, low + 1))], None, False, low))

    def _read_listing(self, path: Path, text: str) -> None:
        try:
            image = parse_intel_hex(self.path.read_text(encoding="ascii", errors="replace"))
        except (MCS51Error, OSError) as exc:
            raise DwarfError(f"{self.path.name}: {exc}") from exc
        labels, good, bad, calls, waiting = {}, 0, 0, set(), []
        for number, line in enumerate(text.splitlines(), 1):
            m = _ASEM_LINE.match(line) or _SDCC_LINE.match(line)
            if label := _LABEL.search(line.split(";")[0]):
                waiting.append(label[1])
            if not m:
                continue
            address = int(m[1], 16)
            for name in waiting:                        # a label names the next code, on this line or a later one
                labels.setdefault(address, name)
            waiting = []
            data = m[2].replace("r", " ").split()       # "r" marks a byte that the linker fills in
            code = bytes(int(byte, 16) for byte in data)
            if image[address:address + len(code)] != code:
                bad += 1
                continue
            good += 1
            self._line(path.name, number, address)
            span = self._spans[address]
            self._covered.update((address + k, span) for k in range(len(code)))
            if len(code) == 3 and code[0] == 0x12:
                calls.add(code[1] << 8 | code[2])
            elif len(code) == 2 and code[0] & 0x1F == 0x11:
                calls.add((address + 2 & 0xF800) | code[0] >> 5 << 8 | code[1])
        if bad > good // 10:
            raise DwarfError(f"{path.name} does not belong to {self.path.name}: {bad} of {good + bad} lines differ "
                             "(a .lst of SDCC has the addresses before linking; use the .rst)")
        end = max(self._covered, default=0) + 1
        starts = sorted(a for a in calls if a in self._covered)
        for low, high in zip(starts, [*starts[1:], end]):
            name = labels.get(low, f"sub_{low:04X}")
            self._functions.append(Function(name.removeprefix("_"), [(low, high)], None, False, low))

    # ------------------------------------------------------------------- lines
    @property
    def files(self) -> list[str]:
        return sorted(self._lines)

    def code_lines(self, file: str) -> set[int]:
        return set(self._lines.get(file, ()))

    def main_file(self) -> str:
        for function in self._functions:
            if function.name == "main" and (span := self.span_at(function.low)):
                return span.file
        return next(iter(self.files), "")

    def span_at(self, pc: int) -> Span | None:
        if self._covered:
            return self._covered.get(pc)
        k = bisect_right(self._starts, pc) - 1
        if k < 0:
            return None
        function = self.function_at(pc)
        if self._functions and (function is None or self._starts[k] < function.low):
            return None                                 # code of a library, which has no lines
        return self._spans[self._starts[k]]

    def location(self, pc: int) -> Location | None:
        span, function = self.span_at(pc), self.function_at(pc)
        return Location(span.file, span.line, function.name if function else "") if span else None

    def breakpoint(self, file: str, line: int) -> tuple[int, list[int]]:
        """(line with code at or after `line`, addresses). One address per function that contains the line."""
        lines = self._lines.get(file, {})
        actual = min((n for n in lines if n >= line), default=0)
        best: dict[int, int] = {}
        for address in lines.get(actual, ()):
            function = self.function_at(address)
            key = function.low if function else -1
            best[key] = min(best.get(key, address), address)
        return actual, sorted(best.values())

    # --------------------------------------------------------------- functions
    def function_at(self, pc: int, physical: bool = False) -> Function | None:
        k = bisect_right(self._lows, pc) - 1
        return self._functions[k] if k >= 0 and self._functions[k].holds(pc) else None

    def functions_at(self, pc: int) -> tuple[Function, ...]:
        function = self.function_at(pc)
        return (function,) if function else ()

    # -------------------------------------------------------------- call stack
    def caller(self, registers: list[int], read) -> tuple[int | None, list[int] | None]:
        """(frame address, registers of the caller): the nearest return address on the stack behind a call of this function."""
        function = self.function_at(registers[0])
        if function is None:
            return None, None
        low = function.low
        for sp in range(-registers[1] & 0xFF, 1, -1):
            back = int.from_bytes(read(IRAM + sp - 1, 2), "little") if sp < 256 else 0
            if back < 3:
                continue
            code = read(CODE + back - 3, 3)
            short = code[1] & 0x1F == 0x11 and (back & 0xF800 | code[1] >> 5 << 8 | code[2]) == low
            if short or code[0] == 0x12 and code[1] << 8 | code[2] == low:
                return -sp, [back, -(sp - 2)]
        return None, None

    def frame_address(self, registers: list[int], read) -> int:
        """Grows from callee to caller; 1 for a function that nobody called, such as a handler."""
        cfa, _ = self.caller(registers, read)
        return 1 if cfa is None else cfa

    def stack(self, registers: list[int], read) -> list[Frame]:
        out, current, exact = [], list(registers), True
        while current is not None and len(out) < MAX_FRAMES:
            pc = current[0]
            at = pc if exact else pc - 1                # a return address may already belong to the next line
            function = self.function_at(at)
            if function is None and out:
                break
            cfa, above = self.caller(current, read)
            out.append(Frame(pc, cfa, function.name if function else "", self.location(at)))
            exact, current = False, above
        return out

    # --------------------------------------------------------------- variables
    def variables(self, registers: list[int], read) -> list[Variable]:
        """Locals of the function at the program counter, then the global and static variables (CDB files only)."""
        function = self.function_at(registers[0])
        out, seen = [], set()
        ordered = sorted(self._symbols, key=lambda item: item[0][0][0] != "L")          # locals first
        for key, chain, space, _on_stack, _offset, places in ordered:
            scope, name = key[0], key[1]
            local = scope[0] == "L"
            if local and (function is None or scope[1:].rsplit(".", 1)[-1] != function.name) or (scope, name) in seen:
                continue
            types = chain[chain.find("}") + 1:].split(",")
            if not local and (types[0] == "DF" or space in ("I", "J") or len(out) >= MAX_GLOBALS):
                continue                                # functions, and the registers that headers declare
            seen.add((scope, name))
            kind = self._type_name(types)
            try:
                size = int(chain[1:chain.index("}")])
                data = self._bytes(key, space, min(size, MAX_BYTES), places, read)
                value, text = self._value(types, data, 0)
            except (Unavailable, ValueError, IndexError, struct.error) as exc:
                value, text = None, str(exc) if isinstance(exc, Unavailable) and str(exc) else "not readable"
            out.append(Variable(name, kind, value, text, "local" if local else "global"))
        return out

    def _bytes(self, key: tuple, space: str, size: int, places: list[str], read) -> bytes:
        if space == "R":
            bank = read(SFR + 0xD0, 1)[0] & 0x18
            numbers = [int(place[1:]) for place in places if re.fullmatch("r[0-7]", place)]
            if len(numbers) < size:
                raise Unavailable("in registers that are not known")
            return bytes(read(IRAM + bank + n, 1)[0] for n in numbers[:size])
        if space == "B":
            raise Unavailable("on the stack")
        if space not in _SPACES or key not in self._where:
            raise Unavailable("optimized out")
        return read(_SPACES[space] + (self._where[key] & 0xFFFF), size)

    def _type_name(self, types: list[str]) -> str:
        head, sign = types[0], types[-1].rpartition(":")[2]
        if head.startswith("DA"):
            return f"{self._type_name(types[1:])}[{head[2:]}]"
        if head == "DF":
            return "function"
        if head.startswith("D"):
            return self._type_name(types[1:]) + " *"
        spec = head.split(":")[0]
        if spec.startswith("ST"):
            return "struct " + spec[2:]
        if spec.startswith("SB"):
            return "bit field"
        name = {"SC": "char", "SS": "short", "SI": "int", "SL": "long", "SV": "void", "SF": "float", "SX": "sbit"}.get(spec, spec)
        return f"unsigned {name}" if sign == "U" and spec in ("SC", "SS", "SI", "SL") else name

    def _value(self, types: list[str], data: bytes, depth: int) -> tuple[object, str]:
        head = types[0]
        if depth > 4:
            return None, "..."
        if head.startswith("DA"):
            count = int(head[2:])
            size = len(data) // count if count else 0
            items = [self._value(types[1:], data[k * size:(k + 1) * size], depth + 1) for k in range(min(count, MAX_ELEMENTS))]
            texts = [text for _, text in items] + (["..."] if count > MAX_ELEMENTS else [])
            return [value for value, _ in items], "{" + ", ".join(texts) + "}"
        if not data:
            raise Unavailable
        if head.startswith("D"):                        # a pointer; the third byte of a generic one names the space
            value = int.from_bytes(data, "little")
            return value, f"0x{value:X}"
        spec, _, sign = head.partition(":")
        if spec.startswith("ST"):
            values, texts = {}, []
            for offset, name, chain in self._types.get(spec[2:], ()):
                length = int(chain[1:chain.index("}")])
                member = chain[chain.index("}") + 1:].split(",")
                values[name], text = self._value(member, data[offset:offset + length], depth + 1)
                texts.append(f"{name} = {text}")
            return values, "{" + ", ".join(texts) + "}"
        if spec == "SF":
            value = struct.unpack("<f", data)[0]
            return value, f"{value:.7g}"
        if spec.startswith("SB"):
            raise Unavailable("bit fields are not shown")
        value = int.from_bytes(data, "little", signed=sign == "S" and spec != "SX")
        return value, f"{value} '{chr(value)}'" if spec == "SC" and 32 <= value < 127 else str(value)


__all__ = ["BIT", "CODE", "IRAM", "SFR", "XDATA", "Mcs51Program", "sidecar"]
