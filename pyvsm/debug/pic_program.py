"""Source view of a PIC image: a HEX file with the .cod file that gpasm and gplink write next to it.

A COD file is the symbol file of Byte Craft that gputils produces: blocks of 512 bytes, a directory in the first
one, then the program words, the source file names, one record for each instruction with its file and line, and
the symbols. The layout was read off files of gpasm 1.5.2 and checked against the listing of `gpvc`. The .lst
file is not used: it does not name the file of a line, and the one of gplink has no line numbers.

The hardware stack holds the return addresses, so the callers of a function are known exactly. A function is
what a CALL or RCALL goes to, the reset and interrupt code besides; its name is the label there. gplink keeps
only the global labels, so the name of a local one is read from the source.

`PicProgram` offers `CoreDebugger` and the source view what `Program` offers for DWARF. Addresses are the word
addresses of the core, also for the PIC18.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from pathlib import Path

from ..silicon.pic_periph import PicError, read_hex
from .dwarf import DwarfError, Span, Unavailable
from .program import MAX_FRAMES, Frame, Function, Location, Target, Variable
from .sources import find_source

DATA, STACK, EEPROM, CPU = 0, 0x10000, 0x20000, 0x30000            # address spaces of `Program.read`
_BLOCK, _MAX_FILE = 512, 4_000_000
_ADDRESS, _VARIABLE = 46, 2                                        # types of symbols
_LABEL = re.compile(r"([A-Za-z_]\w*)(?::|(?=\s|$))")
_NOT_LABELS = {"list", "include", "org", "code", "udata", "global", "extern", "end", "radix", "errorlevel", "processor"}
_SIZE = re.compile(r"\b([A-Za-z_]\w*)\s*(?:\bres\s+|:\s*)(\d+)\b", re.IGNORECASE)


def sidecar(path: Path) -> Path | None:
    """The .cod file of an image, if there is one."""
    for suffix in (".cod", ".COD"):
        candidate = path.with_suffix(suffix)
        if candidate != path and candidate.is_file():
            return candidate
    return None


class PicProgram:
    target = Target(pc=0, sp=1, address_size=2)     # "sp" is minus the depth of the hardware stack

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        found = sidecar(self.path)
        if found is None:
            raise DwarfError("no source information: a PIC needs the .cod file of gpasm or gplink next to the HEX file "
                             "and with its name")
        if found.stat().st_size > _MAX_FILE:
            raise DwarfError(f"{found.name} is too large")
        self._lines: dict[str, dict[int, list[int]]] = {}       # file -> line -> addresses at which it begins
        self._covered: dict[int, Span] = {}                     # every address of an instruction
        self._labels: dict[int, str] = {}
        self._variables: list[tuple[str, int]] = []
        self._texts: dict[str, list[str]] = {}
        try:
            words = self._read(found, found.read_bytes())
        except (ValueError, IndexError, UnicodeError) as exc:
            raise DwarfError(f"{found.name} is damaged: {exc}") from exc
        if not self._covered:
            raise DwarfError(f"{found.name} has no source lines with addresses")
        for address in sorted(self._covered):
            span, before = self._covered[address], self._covered.get(address - 1)
            if before is None or (before.file, before.line) != (span.file, span.line):
                self._lines.setdefault(span.file, {}).setdefault(span.line, []).append(address)
        self.statements = frozenset(a for lines in self._lines.values() for found_at in lines.values() for a in found_at)
        self._find_functions(words)
        self._sizes: dict[str, int] | None = None
        self.dwarf = self                                       # `span_at`, where `CoreDebugger` looks for it

    # ------------------------------------------------------------------ reading
    def _read(self, path: Path, data: bytes) -> dict[int, int]:
        """Lines and symbols; returns the program words of the HEX file at the addresses that have a line."""
        if len(data) < _BLOCK or len(data) % _BLOCK:
            raise ValueError("not a COD file")
        head = data[:_BLOCK]

        def number(at: int) -> int:
            return head[at] | head[at + 1] << 8

        def blocks(at: int):
            first, last = number(at), number(at + 2)
            for k in range(first, last + 1) if first else ():
                block = data[_BLOCK * k:_BLOCK * (k + 1)]
                if len(block) != _BLOCK:
                    raise ValueError("a table ends outside the file")
                yield block

        self.processor = head[0x1C6:0x1C6 + head[0x1C5]].decode("ascii").lower()
        self.pic18 = self.processor.startswith("18")
        unit = 2 if self.pic18 else 1                   # line records of the PIC18 give byte addresses
        names = [block[k + 1:k + 1 + block[k]].decode("utf-8", "replace").replace("\\", "/")
                 for block in blocks(0x1AE) for k in range(0, _BLOCK, 256)]
        try:
            image = read_hex(self.path)
        except PicError as exc:
            raise DwarfError(str(exc)) from exc
        words, wrong = {}, 0
        for block in blocks(0x1B2):
            for k in range(0, _BLOCK - 5, 6):
                file, flags = block[k], block[k + 1]
                line, at = block[k + 2] | block[k + 3] << 8, block[k + 4] | block[k + 5] << 8
                if not line or flags & 0x10:            # padding, or a line without code
                    continue
                address = at // unit
                code = 2 * address
                page = number(2 * (code // _BLOCK))
                built = data[_BLOCK * page + code % _BLOCK:][:2] if page else b""
                if built != bytes((image.get(code, -1) & 0xFF, image.get(code + 1, -1) & 0xFF)):
                    wrong += 1
                    continue
                words[address] = built[0] | built[1] << 8
                self._covered[address] = Span(address, address + 1, names[file], line, True, False)
        if wrong:
            raise DwarfError(f"{path.name} does not belong to {self.path.name}: {wrong} instructions differ; build both again")
        for block in blocks(0x1CE):
            k = 0
            while k < _BLOCK and block[k]:
                end = k + 1 + block[k]
                name, kind = block[k + 1:end].decode("utf-8", "replace"), block[end] | block[end + 1] << 8
                value = int.from_bytes(block[end + 2:end + 6], "big")
                k = end + 6
                if kind == _ADDRESS:
                    self._labels.setdefault(value // unit, name)
                elif kind == _VARIABLE:
                    self._variables.append((name, value))
        return words

    def _find_functions(self, words: dict[int, int]) -> None:
        def goes_to(address: int) -> tuple[str, int] | None:
            """("call" or "goto", target) of the instruction at an address."""
            op = words[address]
            if self.pic18:
                if op & 0xFE00 == 0xEC00 or op & 0xFF00 == 0xEF00:
                    return "call" if op < 0xEF00 else "goto", op & 0xFF | (words.get(address + 1, 0) & 0xFFF) << 8
                if op & 0xF000 == 0xD000:
                    return "call" if op & 0x800 else "goto", address + 1 + ((op & 0x7FF ^ 0x400) - 0x400)
            elif op & 0x3000 == 0x2000:
                low = op & 0x7FF                        # the page comes from PCLATH: take the label that fits
                fits = sorted((a for a in self._labels if a & 0x7FF == low), key=lambda a: a >> 11 != address >> 11)
                return "goto" if op & 0x800 else "call", fits[0] if fits else address & ~0x7FF | low
            return None

        def ends(address: int) -> bool:
            """The program does not go on from this instruction to the next one."""
            if address not in words:
                return True
            op, jump = words[address], goes_to(address)
            if self.pic18:
                return op in (0x10, 0x11, 0x12, 0x13) or op >> 8 == 0x0C or bool(jump and jump[0] == "goto") or op >> 12 == 0xF
            return op in (8, 9) or op >> 10 == 0x0D or bool(jump and jump[0] == "goto") or op >> 9 == 0x19

        starts = {0: "reset"}
        self._main = None
        for address in range(6):                        # where the reset code jumps to
            if address in words and (jump := goes_to(address)) and jump[0] == "goto":
                starts[jump[1]], self._main = "main", jump[1]
                break
        for address in (4, 12) if self.pic18 else (4,):
            if address in words and ends(address - 1):
                starts[address] = "interrupt"
        for address in words:
            if (jump := goes_to(address)) and jump[0] == "call":
                starts.setdefault(jump[1], f"sub_{jump[1]:04X}")
        lows = sorted(a for a in starts if a in words)
        end = max(words) + 1
        self._functions = [Function(self._labels.get(low) or self._label_in_source(low) or starts[low], [(low, high)], None,
                                    False, low) for low, high in zip(lows, [*lows[1:], end])]
        self._lows = lows

    def _source(self, file: str) -> list[str]:
        if file not in self._texts:
            path = find_source(file, self.path)
            self._texts[file] = path.read_text(encoding="utf-8", errors="replace").splitlines() if path else []
        return self._texts[file]

    def _label_in_source(self, address: int) -> str:
        """The label in the first column of the line of an address, or of the lines without code above it."""
        span = self._covered[address]
        text = self._source(span.file)
        for number in range(min(span.line, len(text)), 0, -1):
            code = text[number - 1].split(";")[0].rstrip()
            if (label := _LABEL.match(code)) and label[1].lower() not in _NOT_LABELS:
                return label[1]
            if code and number != span.line:
                break
        return ""

    # ------------------------------------------------------------------- lines
    @property
    def files(self) -> list[str]:
        return sorted(self._lines)

    def code_lines(self, file: str) -> set[int]:
        return set(self._lines.get(file, ()))

    def main_file(self) -> str:
        span = self._covered.get(self._main)
        return span.file if span else next(iter(self.files), "")

    def span_at(self, pc: int) -> Span | None:
        return self._covered.get(pc)

    def location(self, pc: int) -> Location | None:
        span, function = self.span_at(pc), self.function_at(pc)
        return Location(span.file, span.line, function.name if function else "") if span else None

    def breakpoint(self, file: str, line: int) -> tuple[int, list[int]]:
        """(line with code at or after `line`, addresses): a line of a macro is there once for each use."""
        lines = self._lines.get(file, {})
        actual = min((n for n in lines if n >= line), default=0)
        return actual, sorted(lines.get(actual, ()))

    # --------------------------------------------------------------- functions
    def function_at(self, pc: int, physical: bool = False) -> Function | None:
        k = bisect_right(self._lows, pc) - 1
        return self._functions[k] if k >= 0 and self._functions[k].holds(pc) else None

    def functions_at(self, pc: int) -> tuple[Function, ...]:
        function = self.function_at(pc)
        return (function,) if function else ()

    # -------------------------------------------------------------- call stack
    def caller(self, registers: list[int], read) -> tuple[int | None, list[int] | None]:
        depth = -registers[1]
        if depth <= 0:
            return None, None
        return -depth, [int.from_bytes(read(STACK + 2 * (depth - 1), 2), "little"), 1 - depth]

    def frame_address(self, registers: list[int], read) -> int:
        """Grows from callee to caller; 1 where the stack is empty."""
        cfa, _ = self.caller(registers, read)
        return 1 if cfa is None else cfa

    def stack(self, registers: list[int], read) -> list[Frame]:
        out, current, exact = [], list(registers), True
        while current is not None and len(out) < MAX_FRAMES:
            at = current[0] if exact else current[0] - 1        # a return address may already belong to the next line
            function = self.function_at(at)
            cfa, above = self.caller(current, read)
            out.append(Frame(current[0], cfa, function.name if function else "", self.location(at)))
            exact, current = False, above
        return out

    # --------------------------------------------------------------- variables
    def _size_of(self, name: str) -> int:
        """Bytes of a variable, from its declaration ("res n" or "name:n" in a cblock); 1 where none is found."""
        if self._sizes is None:
            self._sizes = {}
            for file in self.files:
                for line in self._source(file):
                    for label, size in _SIZE.findall(line.split(";")[0]):
                        self._sizes[label] = int(size)
        return max(1, min(self._sizes.get(name, 1), 64))

    def variables(self, registers: list[int], read) -> list[Variable]:
        """The registers of the CPU, the hardware stack, the variables of the program and the EEPROM."""
        out = []

        def add(scope: str, name: str, kind: str, value: object, text: str) -> None:
            out.append(Variable(name, kind, value, text, scope))

        w, status, bsr = read(CPU, 3)
        add("register", "W", "register", w, f"0x{w:02X}")
        flags = " ".join(name for bit, name in enumerate(("C", "DC", "Z", *(("OV", "N") if self.pic18 else ()))) if status >> bit & 1)
        add("register", "STATUS", "register", status, f"0x{status:02X} {flags}".rstrip())
        add("register", "BSR", "register", bsr, str(bsr))
        calls = [int.from_bytes(read(STACK + 2 * k, 2), "little") for k in range(-registers[1])]
        scale = 2 if self.pic18 else 1                  # as the listing prints program addresses
        add("register", "stack", f"{len(calls)} levels", calls, " ".join(f"0x{a * scale:04X}" for a in reversed(calls)) or "empty")
        for name, address in sorted(self._variables):
            size = self._size_of(name)
            try:
                data = read(DATA + address, size)
            except Unavailable:
                add("global", name, "?", None, "not readable")
                continue
            value = int.from_bytes(data, "little")
            add("global", name, "byte" if size == 1 else f"{size} bytes", value,
                str(value) if size == 1 else data.hex(" "))
        try:
            stored = read(EEPROM, 64)
        except Unavailable:
            return out
        add("global", "EEPROM", "first 64 bytes", list(stored), stored.hex(" "))
        return out


__all__ = ["CPU", "DATA", "EEPROM", "STACK", "PicProgram", "sidecar"]
