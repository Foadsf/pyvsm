"""Cortex-M4 machine code as Python functions; `block_translate.py` explains the method.

Size and cycles of an instruction, and whether it exists, come from `thumb_decode.decode`. Most of the
integer instructions are written out here; the rest of the floating point and DSP extensions calls the
closure of the decoder. Left to the interpreter: what changes the state of the CPU (CPS, MSR, SVC, WFI,
exception returns), unaligned accesses, the CCM RAM, bit banding, and writes to a peripheral through a
register whose value is not known when the code is translated.
"""

from __future__ import annotations

import math

from .block_translate import Generator, Path, Refused, fold
from .thumb_decode import _REVERSE, _signed, expand_imm, shift

M, HALF = 0xFFFFFFFF, 0x80000000
FLASH, SRAM, PERIPHERALS, RETURNS = 0x08000000, 0x20000000, 0x40000000, 0xFFFFFFE0
RESET_CONTROL = 0xE000ED0C
BIT_BAND = 0x42000000
LIMIT = float.fromhex("0x1.ffffffp+127")             # what reaches it becomes infinite in single precision
FLUSH = 1 << 24                                     # FPSCR.FZ
FLASH_VIEW = {"m": "a", "h": "b", "w": "d"}         # names of the views of the SRAM: those of the flash


def _divide(a: int, b: int) -> int:
    if not b:
        return 0
    a, b = _signed(a), _signed(b)
    quotient = abs(a) // abs(b)
    return (quotient if (a < 0) == (b < 0) else -quotient) & M


def _fused(z: float, x: float, y: float) -> float:
    """z + x * y, or not a number if the sum was not exact: then `FloatingPoint.fused` has to round it."""
    product = x * y
    total = product + z
    part = total - product
    return total if not (product - (total - part)) + (z - part) else math.nan


def _registers(mask: int) -> list[int]:
    return [i for i in range(16) if mask >> i & 1]


class ThumbGenerator(Generator):
    STACK = "r13"
    PARAMETERS = ",m=m,h=h,w=w,a=a,b=b,d=d,s=s,f=f"

    def space(self):
        return {**self.core.views, "s": self.core.s, "f": self.core.f, "u": memoryview(bytearray(4)).cast("f"),
                "shift": shift, "divide": _divide, "fused": _fused, "sqrt": math.sqrt}

    def load_flag(self, name):
        return f"core.{name}"

    def store_flags(self, values):
        return [f"core.{f}={value}" for f, value in values.items()]

    def translatable(self, pc):
        return FLASH <= pc < FLASH + len(self.core.flash) - 4 and not pc & 1

    # ------------------------------------------------------------------- memory
    def direct(self, path: Path, base, delta: int, size: int) -> str | None:
        """Index into the view of the SRAM for an address that is known, or on the stack."""
        if isinstance(base, int):
            address = base + delta & M
            if SRAM <= address <= SRAM + len(self.core.sram) - size and not address % min(size, 4):
                return str(address - SRAM >> (size >> 1 if size < 4 else 2))
            return None
        if base != self.STACK or delta % min(size, 4):
            return None
        low, high = self.info.frame or (delta, delta + size)
        self.info.frame = min(low, delta), max(high, delta + size)
        low, high = self.old.frame or (delta, delta + size)
        if "frame" not in path.safe:
            self.leave_if(path, f"not {SRAM - low}<={base}<={SRAM + len(self.core.sram) - high} or {base}&3")
            path.safe["frame"] = self.new(path, f"{base}-{SRAM}>>2")
        if size >= 4:
            return f"{path.safe['frame']}+{delta >> 2}"
        return f"{base}-{SRAM - delta}" + (">>1" if size == 2 else "")

    def leave_if(self, path: Path, test: str) -> None:
        """Leave the present instruction to the interpreter."""
        self.plain = False
        self.emit(path, f"if {test}:")
        side = self.start.copy()
        side.depth = path.depth + 1
        self.leave(side, self.pc)

    def split(self, value, delta: int) -> tuple:
        """Root and distance of an address."""
        base, before = self.root(value)
        return base, _signed(delta + before & M)

    def load(self, path: Path, value, delta: int, size: int, signed: bool, apply) -> None:
        """Read memory at `value` + `delta`; `apply(path, result)` does the rest of the instruction."""
        bits, view = 8 * size, "mhw"[size >> 1]
        extended = (lambda v: self.new(path, f"({v}^{1 << bits - 1})-{1 << bits - 1}&{M}")) if signed else (lambda v: v)
        index = self.direct(path, *self.split(value, delta), size)
        if index is not None:
            apply(path, extended(self.new(path, f"{view}[{index}]")))
            return
        address = self.offset(path, value, delta)
        if isinstance(address, int):
            offset = address - FLASH
            if 0 <= offset <= len(self.core.flash) - size:
                apply(path, extended(int.from_bytes(self.core.flash[offset:offset + size], "little")))
                return
            if address < PERIPHERALS or self.start.it:
                raise Refused
            single = BIT_BAND <= address < BIT_BAND + 0x2000000                     # one bit of another address
            target = PERIPHERALS + (address - BIT_BAND >> 5 & ~3) if single else address
            if self.core.waits(target):
                self.flush(path)
            self.emit(path, f"core.at={self.pc};core.cycles=c+{path.k}")
            path.ask = path.polls = True
            plain = size == 4 and not address & 3 and not single
            apply(path, extended(self.new(path, f"core._bus_read({address})" if plain else f"core.read({address},{size})")))
            return
        self.plain = False
        result, scale = self.name(str(address)), size >> 1
        moved = f">>{scale}" if scale else ""
        self.emit(path, f"if {self.inside(address, SRAM, len(self.core.sram), size)}:{result}={view}[{address}-{SRAM}{moved}]")
        self.emit(path, f"elif {self.inside(address, FLASH, len(self.core.flash), size)}:{result}={FLASH_VIEW[view]}[{address}-{FLASH}{moved}]")
        self.emit(path, "else:")
        side = self.start.copy()
        side.depth = path.depth + 1
        if side.it:
            self.leave(side, self.pc)
        else:
            path.polls = True
            self.emit(side, ";".join([*self.state(side), f"core.at={self.pc};core.cycles=c+{path.k}", f"{result}=core.read({address},{size})"]))
            self.emit(side, "if core._dirty:")
            side = path.copy()
            side.depth += 2
            path.depth += 2                                 # `extended` writes to `path`
            apply(side, extended(result))
            path.depth -= 2
            side.k += self.cost
            self.leave(side, self.after)
        apply(path, extended(result))

    def store(self, path: Path, value, delta: int, size: int, data) -> None:
        self.plain = False
        if size < 4:
            data = fold(f"{data}&{(1 << 8 * size) - 1}")
        view = "mhw"[size >> 1]
        index = self.direct(path, *self.split(value, delta), size)
        if index is None:
            address = self.offset(path, value, delta)
            if isinstance(address, int):
                if address < PERIPHERALS or address & ~3 == RESET_CONTROL or self.start.it:
                    raise Refused
                self.flush(path)
                self.emit(path, f"core.at={self.pc};core.cycles=c+{path.k};core.write({address},{data},{size})")
                if address & ~3 in self.core.outputs:
                    path.pure, path.ask = False, True       # an output: often nothing else follows from it
                else:
                    self.written = True
                return
            self.checked(path, address, size)
            index = f"{address}-{SRAM}" + (f">>{size >> 1}" if size > 1 else "")
        path.pure = False
        self.emit(path, f"{view}[{index}]={data}")

    def checked(self, path: Path, address: str, size: int) -> None:
        """Go on only with an aligned address in the SRAM."""
        if path.safe.get("?" + address, "0") < str(size):
            path.safe["?" + address] = str(size)
            self.leave_if(path, f"not ({self.inside(address, SRAM, len(self.core.sram), size)})")

    @staticmethod
    def inside(address: str, start: int, length: int, size: int) -> str:
        """Test for an aligned address in a memory."""
        if not length & length - 1:
            return f"{address}&{M & -length | size - 1}=={start}"
        return f"{start}<={address}<={start + length - size}" + (f" and not {address}&{size - 1}" if size > 1 else "")

    def cells(self, path: Path, value, delta: int, count: int) -> list[str]:
        """Indices of several words."""
        base, delta = self.split(value, delta)
        if self.direct(path, base, delta, 4 * count) is not None:
            return [self.direct(path, base, delta + 4 * i, 4) for i in range(count)]
        address = self.offset(path, value, delta - self.split(value, 0)[1])
        if isinstance(address, int):
            raise Refused
        self.leave_if(path, f"not {SRAM}<={address}<={SRAM + len(self.core.sram) - 4 * count} or {address}&3")
        first = self.new(path, f"{address}-{SRAM}>>2")
        return [f"{first}+{i}" for i in range(count)]

    # -------------------------------------------------------------------- flags
    def nz(self, path: Path, value, **more) -> None:
        self.set_flags(path, n=f"({value}>>31)", z=f"({value}==0)", **more)
        path.result = value

    def add(self, path: Path, a, b, flags: bool):
        if isinstance(a, int):
            a, b = b, a
        value = self.offset(path, a, b) if isinstance(b, int) else self.new(path, f"{a}+{b}&{M}")
        if flags:
            self.nz(path, value, c=f"({a}+{b}>{M})", v=f"((~({a}^{b})&({a}^{value}))>>31&1)")
        return value

    def subtract(self, path: Path, a, b, flags: bool, wanted: bool = True):
        value = a if b == 0 else None
        if b == 0 and flags:                                # CMP Rn, #0
            self.nz(path, a, c=1, v=0)
            path.compared = a, b
            return a
        if wanted:
            value = self.offset(path, a, -b) if isinstance(b, int) else self.new(path, f"{a}-{b}&{M}")
        if flags:
            shown = value if wanted else f"({a}-{b}&{M})"
            self.set_flags(path, n=f"({shown}>>31)", z=f"({a}=={b})", c=f"({a}>={b})", v=f"((({a}^{b})&({a}^{shown}))>>31)")
            path.result, path.compared = value, (a, b)
        return value

    def carry(self, path: Path, a, b, flags: bool, inverted: bool):
        """ADC, or SBC with `inverted`."""
        total = self.new(path, f"{a}+{M}-{b}+{self.flag(path, 'c')}" if inverted else f"{a}+{b}+{self.flag(path, 'c')}")
        value = self.new(path, f"{total}&{M}")
        if flags:
            self.nz(path, value, c=f"({total}>{M})", v=f"((({a}^{b})&({a}^{value}))>>31)" if inverted else f"((~({a}^{b})&({a}^{value}))>>31&1)")
        return value

    def shifted(self, path: Path, x, kind: int, n) -> tuple:
        """Value and carry of LSL, LSR, ASR and ROR; the carry is None if it does not change."""
        if isinstance(n, int):
            if n == 0:
                return x, None
            if kind == 3:
                n &= 31
                if not n:
                    return x, f"({x}>>31)"
                value = self.new(path, f"({x}>>{n}|{x}<<{32 - n})&{M}")
                return value, f"({value}>>31)"
            if kind == 2:
                n = min(n, 32)
                return self.new(path, f"({x}^{HALF})-{HALF}>>{n}&{M}"), f"({x}>>{n - 1}&1)"
            if n > 32:
                return 0, 0
            return (self.new(path, f"{x}<<{n}&{M}"), f"({x}>>{32 - n}&1)") if kind == 0 else (self.new(path, f"{x}>>{n}"), f"({x}>>{n - 1}&1)")
        text = (f"{x}<<{n}&{M} if {n}<32 else 0", f"{x}>>{n}", f"({x}^{HALF})-{HALF}>>{n}&{M}", f"shift({x},3,{n},0)[0]")[kind]
        return self.new(path, text), f"shift({x},{kind},{n},{self.flag(path, 'c')})[1]"

    def test(self, path: Path, cond: int) -> tuple:
        """What `branch` needs to know about a condition."""
        base, holds = cond >> 1, not cond & 1
        if cond in path.known:
            return str(int(path.known[cond])), "?", 0, 0, True
        x, y = path.compared or (None, None)
        if base == 0 and (path.result is not None or x is not None):
            if path.result is not None:
                x, y = path.result, 0
            text = f"{x}{'==' if holds else '!='}{y}" if y != 0 or isinstance(x, int) else f"not {x}" if holds else f"{x}"
            return text, "=", x, y, holds
        if base == 2 and path.result is not None:
            return f"{path.result}{'>=' if holds else '<'}{HALF}", "<", path.result, HALF, not holds
        if x is not None and base in (1, 4, 5, 6):
            if base == 1:
                return f"{x}{'>=' if holds else '<'}{y}", "<", x, y, not holds
            if base == 4:
                return f"{x}{'>' if holds else '<='}{y}", "<", y, x, holds
            if base == 5 and y == 0:
                return f"{x}{'<' if holds else '>='}{HALF}", "<", x, HALF, holds
            a, b = (fold(f"({value}^{HALF})") for value in (x, y))
            if base == 5:
                return f"{a}{'>=' if holds else '<'}{b}", "s<", x, y, not holds
            return f"{a}{'>' if holds else '<='}{b}", "s<", y, x, holds
        if base < 4:
            text = f"{self.flag(path, 'zcnv'[base])}"
        elif base == 4:
            text = f"({self.flag(path, 'c')} and not {self.flag(path, 'z')})"
        else:
            text = f"({self.flag(path, 'n')}=={self.flag(path, 'v')})"
            if base == 6:
                text = f"({text} and not {self.flag(path, 'z')})"
        text = text if holds else f"not {text}"
        return text, "?", text, 0, True

    # -------------------------------------------------------------- instructions
    def instruction(self, path, pc):
        core, it = self.core, path.it
        view = core.views["b"]
        hw = view[pc - FLASH >> 1]
        wide = hw >> 11 in (29, 30, 31)
        hw2 = view[pc - FLASH + 2 >> 1] if wide else 0
        remaining = self.remaining
        self.pc, self.start = pc, path.copy()
        try:
            try:
                entry = (core._code_it if it else core._code).get(pc) or core._decode(pc, bool(it))
            except RuntimeError:                            # the interpreter reports it when it gets there
                raise Refused from None
            size, cost = entry[1:]
            if it:
                path.it = 0 if not it & 7 else it & 0xE0 | it << 1 & 0x1F
                cond = it >> 4
                test = self.test(path, cond) if cond < 14 else ("1", "?", 0, 0, True)
                chosen = fold(test[0])
                if not isinstance(chosen, int):
                    after = self.either(path, test, cond, hw, hw2, entry, remaining)
                    if after:
                        return after
                    chosen = 0
                if not chosen:
                    path.k += 1
                    return pc + size
            return self.run(path, hw, hw2, entry)
        except Refused:
            self.start.depth = path.depth
            self.refuse(self.start, pc)
            return None

    def either(self, path: Path, test: tuple, cond: int, hw: int, hw2: int, entry: tuple, remaining: int) -> int | None:
        """An instruction in an IT block whose condition is open. Returns the next address if both ways go on together."""
        pc, start, (_, size, cost) = self.pc, self.start, entry
        mark, side = len(self.lines), path.copy()
        try:
            after = self.run(side, hw, hw2, entry)
        except Refused:
            after = None
        if after == pc + size and self.plain and cost == 1 and side.flags == path.flags and not side.ask:
            for n, value in side.values.items():
                old = self.register(path, n)
                if value != old:
                    self.put(path, n, f"{value} if {test[0]} else {old}")
            path.safe = side.safe
            path.k += 1
            return after
        del self.lines[mark:]
        text, kind, x, y, holds = test
        self.emit(path, f"if {text}:")
        side = path.copy()
        side.depth += 1
        side.conditions.append((kind, x, y, holds))
        side.known.update({cond: True, cond ^ 1: False})
        path.conditions.append((kind, x, y, not holds))
        path.known.update({cond: False, cond ^ 1: True})
        self.start = start.copy()
        self.start.depth = side.depth
        try:
            after = self.run(side, hw, hw2, entry)
        except Refused:
            self.start.depth = side.depth
            self.leave(self.start, pc)
            after = None
        if after is not None:
            self.follow(side, after, remaining // 2)
        return None

    def run(self, path: Path, hw: int, hw2: int, entry: tuple) -> int | None:
        """Generate an instruction that is executed. Returns the next address, or None if the path has ended."""
        self.plain, self.written = True, False              # only registers change; a peripheral was written
        self.size, self.cost = entry[1:]
        self.after = self.pc + self.size
        target = (self.wide if self.size == 4 else self.narrow)(path, hw, hw2, entry)
        if target is False:                                 # the path has ended
            return None
        if target is not None:
            return target
        path.k += self.cost
        if self.written:
            self.leave(path, self.after)
            return None
        if path.ask:
            path.ask = False
            self.emit(path, "if core._dirty:")
            path.depth += 1
            self.leave(path, self.after)
            path.depth -= 1
        return self.after

    def reg(self, path: Path, n: int):
        return self.pc + 4 if n == 15 else self.register(path, n)

    def set_reg(self, path: Path, n: int, value) -> int | bool | None:
        """Returns where the program goes on if this is the PC."""
        if n == 15:
            path.k += self.cost
            if isinstance(value, int):
                return self.jump(path, self.pc, value & ~1) or False
            self.leave(path, f"{value}&{M - 1}")
            return False
        base, delta = self.root(value)
        self.put(path, n, value if n != 13 or base == self.STACK and not delta & 3 else f"{value}&{M - 3}")
        return None

    def exchange(self, path: Path, target) -> int | bool:
        """BX, or a load of the PC. The cycles are not counted yet."""
        if isinstance(target, int):
            if target >= RETURNS or not target & 1:
                raise Refused
            path.k += self.cost
            if path.calls and path.calls[-1] == target & ~1:
                path.calls = path.calls[:-1]
                return target & ~1
            return self.jump(path, self.pc, target & ~1) or False
        if path.calls:
            path.calls, expected = path.calls[:-1], path.calls[-1]
            self.leave_if(path, f"{target}!={expected | 1}")
            path.k += self.cost
            return expected
        self.leave_if(path, f"{target}>={RETURNS} or not {target}&1")
        path.k += self.cost
        self.leave(path, f"{target}&{M - 1}")
        return False

    def call(self, path: Path, entry: tuple, writes=(), memory: bool = False) -> None:
        """Let the closure of the decoder do it."""
        if memory and self.start.it:
            raise Refused
        self.plain = False
        self.flush(path)
        name = f"F{len(self.used)}"
        self.used[name] = entry[0]
        self.emit(path, (f"core.at={self.pc};core.cycles=c+{path.k};" if memory else "") + f"{name}()")
        for n in writes:
            path.values[n] = name = self.name()
            path.stale.discard(n)
            self.emit(path, f"{name}=r[{n}]")
        path.pure = False
        path.ask |= memory

    def conditional(self, path: Path, cond: int, target: int):
        """B<cond>."""
        return self.branch(path, self.test(path, cond), self.pc, target, self.after, self.cost, self.cost + 1) or False

    def multiple(self, path: Path, rn: int, mask: int, down: bool, writeback: bool, load: bool):
        """LDM, STM, PUSH, POP."""
        registers = _registers(mask)
        base = self.register(path, rn)
        change = 4 * len(registers) * (-1 if down else 1)
        cells = self.cells(path, base, change if down else 0, len(registers))
        new = self.offset(path, base, change)
        self.plain = False
        if not load:
            for i, cell in zip(registers, cells):
                self.emit(path, f"w[{cell}]={self.register(path, i)}")
            path.pure = False
            if writeback:
                self.put(path, rn, new)
            return None
        values = [self.new(path, f"w[{cell}]") for cell in cells]
        if writeback and not mask >> rn & 1:
            self.put(path, rn, new)
        for i, value in zip(registers, values):
            if i != 15:
                self.put(path, i, value)
        return self.exchange(path, values[-1]) if mask >> 15 else None

    # ------------------------------------------------------------------- 16 bit
    def narrow(self, path: Path, hw: int, _hw2: int, entry: tuple):
        pc, top, flags = self.pc, hw >> 11, not self.start.it
        rd, rn, rm = hw & 7, hw >> 3 & 7, hw >> 6 & 7
        reg, put = self.register, self.put
        if top <= 2:
            n = hw >> 6 & 31
            value, carry = self.shifted(path, reg(path, rn), top, n or (32 if top else 0))
            if flags:
                self.nz(path, value, **({} if carry is None else {"c": carry}))
            put(path, rd, value)
        elif top == 3:
            b = rm if hw >> 10 & 1 else reg(path, rm)
            put(path, rd, (self.subtract if hw >> 9 & 1 else self.add)(path, reg(path, rn), b, flags))
        elif top <= 7:
            rd, value = hw >> 8 & 7, hw & 0xFF
            if top == 4:
                if flags:
                    self.nz(path, value)
                put(path, rd, value)
            elif top == 5:
                self.subtract(path, reg(path, rd), value, True, False)
            else:
                put(path, rd, (self.add if top == 6 else self.subtract)(path, reg(path, rd), value, flags))
        elif hw >> 10 == 0x10:
            self.alu(path, hw >> 6 & 15, rd, rn, flags)
        elif hw >> 10 == 0x11:
            op, rm, rd = hw >> 8 & 3, hw >> 3 & 15, hw & 7 | hw >> 4 & 8
            source = self.reg(path, rm)
            if op == 0:
                return self.set_reg(path, rd, self.add(path, self.reg(path, rd), source, False))
            if op == 1:
                self.subtract(path, self.reg(path, rd), source, True, False)
            elif op == 2:
                return self.set_reg(path, rd, source)
            elif hw & 0x80:
                if isinstance(source, int):
                    raise Refused
                self.leave_if(path, f"{source}>={RETURNS} or not {source}&1")
                put(path, 14, pc + 2 | 1)
                path.k += self.cost
                self.leave(path, f"{source}&{M - 1}")
                return False
            else:
                return self.exchange(path, source)
        elif top == 9:
            self.load(path, (pc + 4 & ~3) + 4 * (hw & 0xFF), 0, 4, False, lambda p, v: put(p, hw >> 8 & 7, v))
        elif hw >> 12 == 5:
            op = hw >> 9 & 7
            size, signed = ((4, 0), (2, 0), (1, 0), (1, 1), (4, 0), (2, 0), (1, 0), (2, 1))[op]
            address = self.add(path, reg(path, rn), reg(path, rm), False)
            self.move(path, op > 2, rd, address, 0, size, bool(signed))
        elif 12 <= top <= 17:
            size = {12: 4, 13: 4, 14: 1, 15: 1, 16: 2, 17: 2}[top]
            self.move(path, top & 1, rd, reg(path, rn), (hw >> 6 & 31) * size, size)
        elif top in (18, 19):
            self.move(path, top & 1, hw >> 8 & 7, reg(path, 13), 4 * (hw & 0xFF), 4)
        elif top in (20, 21):
            put(path, hw >> 8 & 7, self.offset(path, (pc + 4 & ~3) if top == 20 else reg(path, 13), 4 * (hw & 0xFF)))
        elif top in (24, 25):
            return self.multiple(path, hw >> 8 & 7, hw & 0xFF, False, True, top == 25)
        elif top in (26, 27) and hw >> 8 & 15 < 14:
            return self.conditional(path, hw >> 8 & 15, pc + 4 + 2 * _signed(hw & 0xFF, 8) & M)
        elif top == 28:
            path.k += self.cost
            target = pc + 4 + 2 * _signed(hw & 0x7FF, 11) & M
            return self.jump(path, pc, target) or False
        elif hw >> 8 == 0xB0:
            put(path, 13, self.offset(path, reg(path, 13), 4 * (hw & 0x7F) * (-1 if hw & 0x80 else 1)))
        elif hw & 0xF500 == 0xB100:
            target, nonzero, x = pc + 4 + 2 * ((hw >> 3 & 31) | (hw >> 4 & 32)), hw >> 11 & 1, reg(path, rd)
            text = f"{x}{'!=' if nonzero else '=='}0" if isinstance(x, int) else f"{x}" if nonzero else f"not {x}"
            return self.branch(path, (text, "=", x, 0, not nonzero), pc, target, self.after, self.cost, self.cost + 1) or False
        elif hw & 0xFE00 == 0xB400:
            return self.multiple(path, 13, hw & 0xFF | (hw >> 8 & 1) << 14, True, True, False)
        elif hw & 0xFE00 == 0xBC00:
            return self.multiple(path, 13, hw & 0xFF | (hw >> 8 & 1) << 15, False, True, True)
        elif hw >> 8 == 0xB2:
            op = hw >> 6 & 3
            put(path, rd, self.extended(reg(path, rn), 8 if op & 1 else 16, op < 2))
        elif hw >> 8 == 0xBA:
            put(path, rd, self.reversed(reg(path, rn), hw >> 6 & 3))
        elif hw >> 8 == 0xBF and hw & 15:
            path.it, self.plain = hw & 0xFF, False
        elif hw != 0xBF00:
            raise Refused
        return None

    def alu(self, path: Path, op: int, rd: int, rm: int, flags: bool) -> None:
        a, b = self.register(path, rd), self.register(path, rm)
        if op in (2, 3, 4, 7):
            value, carry = self.shifted(path, a, {2: 0, 3: 1, 4: 2, 7: 3}[op], self.new(path, f"{b}&255"))
            if flags:
                self.nz(path, value, **({} if carry is None else {"c": carry}))
        elif op in (5, 6):
            value = self.carry(path, a, b, flags, op == 6)
        elif op == 9:
            value = self.subtract(path, 0, b, flags)
        elif op == 10:
            self.subtract(path, a, b, True, False)
            return
        elif op == 11:
            self.add(path, a, b, True)
            return
        else:
            value = self.new(path, {0: f"{a}&{b}", 1: f"{a}^{b}", 8: f"{a}&{b}", 12: f"{a}|{b}", 13: f"{a}*{b}&{M}", 14: f"{a}&~{b}",
                                    15: f"{b}^{M}"}[op])
            if flags or op == 8:
                self.nz(path, value)
            if op == 8:
                return
        self.put(path, rd, value)

    def extended(self, x, bits: int, signed: bool) -> str:
        mask, sign = (1 << bits) - 1, 1 << bits - 1
        return f"(({x}&{mask})^{sign})-{sign}&{M}" if signed else f"{x}&{mask}"

    def reversed(self, x, kind: int) -> str:
        if isinstance(x, int):
            return _REVERSE[kind](x)
        if kind == 0:
            return f"({x}<<24|{x}<<8&16711680|{x}>>8&65280|{x}>>24)&{M}"
        if kind == 1:
            return f"({x}&16711935)<<8|{x}>>8&16711935"
        return f"((({x}&255)<<8|{x}>>8&255)^32768)-32768&{M}"

    def move(self, path: Path, load, rt: int, base, delta: int, size: int, signed: bool = False, rn: int = 0, writeback=None) -> None:
        """A single load or store."""
        if load:
            def apply(p, value):
                if writeback is not None:
                    self.put(p, rn, writeback)
                self.put(p, rt, value)
            self.load(path, base, delta, size, signed, apply)
        else:
            self.store(path, base, delta, size, self.register(path, rt))
            if writeback is not None:
                self.put(path, rn, writeback)

    # ------------------------------------------------------------------- 32 bit
    def wide(self, path: Path, hw: int, hw2: int, entry: tuple):
        if hw >> 10 == 0b111011 and hw2 >> 9 & 7 == 0b101 and hw >> 8 != 0xEF:
            self.floating(path, hw, hw2, entry)
            return None
        pc, group, reg, put = self.pc, hw >> 11, self.register, self.put
        rn, rd, rm, rt, flags = hw & 15, hw2 >> 8 & 15, hw2 & 15, hw2 >> 12, bool(hw >> 4 & 1)
        if group == 29:
            if hw >> 9 & 1:
                kind, n, x = hw2 >> 4 & 3, (hw2 >> 10 & 0x1C) | (hw2 >> 6 & 3), reg(path, rm)
                if kind == 3 and n == 0:
                    value, carry = self.new(path, f"{self.flag(path, 'c')}<<31|{x}>>1"), f"({x}&1)"
                else:
                    value, carry = self.shifted(path, x, kind, n or (32 if kind in (1, 2) else 0))
                if hw >> 5 & 15 == 6:                       # PKH
                    other = reg(path, rn)
                    put(path, rd, f"{other}&4294901760|{value}&65535" if hw2 & 0x20 else f"{value}&4294901760|{other}&65535")
                    return None
                return self.data(path, hw >> 5 & 15, rd, rn, value, carry, flags)
            if not hw >> 6 & 1:
                return self.multiple(path, rn, hw2, hw >> 7 & 3 == 2, bool(hw >> 5 & 1), flags)
            return self.pair(path, hw, hw2, entry)
        if group == 30:
            if hw2 >> 15:
                return self.control(path, hw, hw2)
            imm12 = (hw >> 10 & 1) << 11 | (hw2 >> 12 & 7) << 8 | hw2 & 0xFF
            if not hw >> 9 & 1:
                return self.data(path, hw >> 5 & 15, rd, rn, *expand_imm(imm12), flags)
            op, lsb, last = hw >> 4 & 31, (hw2 >> 10 & 0x1C) | (hw2 >> 6 & 3), hw2 & 31
            if op in (0, 10):
                base = pc + 4 & ~3 if rn == 15 else reg(path, rn)
                return self.set_reg(path, rd, self.offset(path, base, imm12 if op == 0 else -imm12))
            if op == 4:
                put(path, rd, rn << 12 | imm12)
            elif op == 12:
                put(path, rd, f"{reg(path, rd)}&65535|{(rn << 12 | imm12) << 16}")
            elif op in (20, 28):
                put(path, rd, self.extended(f"({reg(path, rn)}>>{lsb})", last + 1, op == 20))
            elif op == 22:
                mask = (1 << last + 1) - (1 << lsb)
                source = "" if rn == 15 else f"|{reg(path, rn)}<<{lsb}&{mask}"
                put(path, rd, f"{reg(path, rd)}&{M & ~mask}{source}")
            else:
                self.call(path, entry, (rd,))               # saturation
            return None
        if hw >> 9 & 3 == 0:
            return self.single(path, hw, hw2)
        op, op2 = hw >> 4 & 15, hw2 >> 4 & 15
        if hw >> 8 == 0xFA:
            if op2 == 0 and op < 8:
                value, carry = self.shifted(path, reg(path, rn), op >> 1, self.new(path, f"{reg(path, rm)}&255"))
                if flags:
                    self.nz(path, value, **({} if carry is None else {"c": carry}))
                put(path, rd, value)
                return None
            if op2 & 8 and op in (0, 1, 4, 5):
                value = self.shifted(path, reg(path, rm), 3, 8 * (op2 & 3))[0]
                value = self.new(path, self.extended(value, 8 if op & 4 else 16, not op & 1))
                put(path, rd, value if rn == 15 else f"{reg(path, rn)}+{value}&{M}")
                return None
            if op == 9 and op2 in (8, 9, 11):
                put(path, rd, self.reversed(reg(path, rm), op2 & 3))
                return None
            if op == 11 and op2 == 8:
                put(path, rd, f"32-({reg(path, rm)}).bit_length()")
                return None
        op &= 7
        if hw >> 7 == 0x1F6 and op == 0 and op2 < 2:
            product = f"{reg(path, rn)}*{reg(path, rm)}"
            put(path, rd, f"{reg(path, rt)}-{product}&{M}" if op2 else f"{product}&{M}" if rt == 15 else f"{product}+{reg(path, rt)}&{M}")
        elif hw >> 7 == 0x1F6 and op == 5 and op2 < 2:      # the high word of a product
            a, b = (f"(({reg(path, n)}^{HALF})-{HALF})" for n in (rn, rm))
            more = "" if rt == 15 else f"+({reg(path, rt)}<<32)"
            put(path, rd, f"{a}*{b}{more}{f'+{HALF}' if op2 else ''}>>32&{M}")
        elif hw >> 7 == 0x1F7 and op in (1, 3) and op2 == 15:
            a, b = reg(path, rn), reg(path, rm)
            put(path, rd, f"divide({a},{b})" if op == 1 else f"{a}//{b} if {b} else 0")
        elif hw >> 7 == 0x1F7 and op in (0, 2, 4, 6) and op2 in (0, 6):
            a, b = reg(path, rn), reg(path, rm)
            if op in (0, 4):
                a, b = (f"(({x}^{HALF})-{HALF})" for x in (a, b))
            more = f"+{reg(path, rt)}+{reg(path, rd)}" if op2 else f"+({reg(path, rd)}<<32|{reg(path, rt)})" if op >= 4 else ""
            total = self.new(path, f"{a}*{b}{more}")
            put(path, rt, f"{total}&{M}")
            put(path, rd, f"{total}>>32&{M}")
        else:                                               # DSP
            self.call(path, entry, (rd, rt) if hw >> 7 == 0x1F7 else (rd,))
        return None

    def data(self, path: Path, op: int, rd: int, rn: int, b, carry, flags: bool):
        """Data processing with an operand that was shifted or is a constant."""
        discard = rd == 15 and flags
        if rn == 15 and op not in (2, 3):
            raise Refused
        a = 0 if rn == 15 else self.register(path, rn)
        if op < 5:
            if rn == 15:
                value = b if op == 2 else self.new(path, f"{b}^{M}")
            else:
                inverse = b ^ M if isinstance(b, int) else f"~{b}" if op == 1 else f"({b}^{M})"
                value = self.new(path, (f"{a}&{b}", f"{a}&{inverse}", f"{a}|{b}", f"{a}|{inverse}", f"{a}^{b}")[op])
            if flags:
                self.nz(path, value, **({} if carry is None else {"c": carry}))
        elif op == 8:
            value = self.add(path, a, b, flags)
        elif op in (10, 11):
            value = self.carry(path, a, b, flags, op == 11)
        elif op == 13:
            value = self.subtract(path, a, b, flags, not discard)
        else:
            value = self.subtract(path, b, a, flags, not discard)
        return None if discard else self.set_reg(path, rd, value)

    def pair(self, path: Path, hw: int, hw2: int, entry: tuple):
        """LDRD and STRD, table branches, exclusive accesses."""
        rn, rt, rd = hw & 15, hw2 >> 12, hw2 >> 8 & 15
        p, u, w = hw >> 8 & 1, hw >> 7 & 1, hw >> 5 & 1
        if not p and not w:
            if hw & 0xFFF0 == 0xE8D0 and hw2 >> 5 == 0x780:
                half, targets = hw2 >> 4 & 1, []
                index = self.register(path, hw2 & 15)
                address = self.add(path, self.reg(path, rn), f"({index}<<1)" if half and not isinstance(index, int) else
                                   index << half if isinstance(index, int) else index, False)
                self.load(path, address, 0, 1 + half, False, lambda _p, value: targets.append(value))
                target = targets[-1]
                path.k += self.cost
                if isinstance(target, int):
                    return self.jump(path, self.pc, self.pc + 4 + 2 * target) or False
                self.leave(path, f"{self.pc + 4}+2*{target}")
                return False
            writes = (rt,) if hw >> 4 & 1 else (rd if not u else hw2 & 15,)
            self.call(path, entry, writes, True)
            return None
        offset = 4 * (hw2 & 0xFF) * (1 if u else -1)
        base = self.pc + 4 & ~3 if rn == 15 else self.register(path, rn)
        new = self.offset(path, base, offset)
        if isinstance(new if p else base, int):
            raise Refused
        cells = self.cells(path, base, offset if p else 0, 2)
        self.plain = False
        if hw >> 4 & 1:
            values = [self.new(path, f"w[{cell}]") for cell in cells]
            self.put(path, rt, values[0])
            self.put(path, rd, values[1])
        else:
            for cell, n in zip(cells, (rt, rd)):
                self.emit(path, f"w[{cell}]={self.register(path, n)}")
            path.pure = False
        if w:
            self.put(path, rn, new)
        return None

    def control(self, path: Path, hw: int, hw2: int):
        """Branches and barriers."""
        pc, sign, j1, j2 = self.pc, hw >> 10 & 1, hw2 >> 13 & 1, hw2 >> 11 & 1
        if hw2 >> 12 & 1:
            i1, i2 = 1 - (j1 ^ sign), 1 - (j2 ^ sign)
            target = pc + 4 + _signed(sign << 24 | i1 << 23 | i2 << 22 | (hw & 0x3FF) << 12 | (hw2 & 0x7FF) << 1, 25) & M
            path.k += self.cost
            if not hw2 >> 14 & 1:
                return self.jump(path, pc, target) or False
            self.put(path, 14, pc + 5)
            path.calls = [*path.calls, pc + 4]
            return target
        if hw >> 6 & 15 < 14:
            target = pc + 4 + _signed(sign << 20 | j2 << 19 | j1 << 18 | (hw & 0x3F) << 12 | (hw2 & 0x7FF) << 1, 21) & M
            return self.conditional(path, hw >> 6 & 15, target)
        if hw >> 4 & 0x7F == 0x3B and hw2 >> 4 & 15 != 2:   # DSB, DMB, ISB
            return None
        raise Refused

    def single(self, path: Path, hw: int, hw2: int):
        """Loads and stores of one register with the wide encodings."""
        rn, rt, load, signed, size = hw & 15, hw2 >> 12, hw >> 4 & 1, bool(hw >> 8 & 1), 1 << (hw >> 5 & 3)
        if load and rt == 15:
            if size < 4:
                return None                                 # PLD
            raise Refused
        if rn == 15:
            self.move(path, load, rt, (self.pc + 4 & ~3) + (hw2 & 0xFFF) * (1 if hw >> 7 & 1 else -1), 0, size, signed)
            return None
        base = self.register(path, rn)
        if hw >> 7 & 1:
            self.move(path, load, rt, base, hw2 & 0xFFF, size, signed)
        elif not hw2 >> 11 & 1:
            index = self.register(path, hw2 & 15)
            index = fold(f"({index}<<{hw2 >> 4 & 3})") if hw2 >> 4 & 3 else index
            self.move(path, load, rt, self.add(path, base, index, False), 0, size, signed)
        else:
            p, offset = hw2 >> 10 & 1, (hw2 & 0xFF) * (1 if hw2 >> 9 & 1 else -1)
            new = self.offset(path, base, offset) if hw2 >> 8 & 1 or not p else None
            self.move(path, load, rt, base, offset if p else 0, size, signed, rn, new)
        return None

    def floating(self, path: Path, hw: int, hw2: int, entry: tuple) -> None:
        self.plain = False
        d, n, m = (hw2 >> 12) << 1 | hw >> 6 & 1, (hw & 15) << 1 | hw2 >> 7 & 1, (hw2 & 15) << 1 | hw2 >> 5 & 1
        rt, rn, double = hw2 >> 12, hw & 15, hw2 >> 8 & 1
        if hw >> 8 == 0xEE and hw2 >> 4 & 1:                # one register to or from the CPU
            system, load = hw >> 5 & 7 == 7, hw >> 4 & 1
            index = ((hw2 >> 7 & 1) << 4 | rn) * 2 + (hw >> 5 & 7) if double else n
            if load:
                value = self.new(path, "core.fpscr" if system else f"s[{index}]")
                if system and rt == 15:
                    self.set_flags(path, **{f: f"({value}>>{bit}&1)" for f, bit in zip("nzcv", (31, 30, 29, 28))})
                else:
                    self.put(path, rt, value)
            else:
                value = self.register(path, rt)
                self.emit(path, f"core.fpscr={value}&{0xF7C0009F}" if system else f"s[{index}]={value}")
                path.safe.pop("round", None)
                path.pure = False
        elif hw >> 8 == 0xEE:
            self.calculate(path, hw, hw2, entry, d, n, m)
        elif hw >> 8 & 1 and not hw >> 5 & 1 and hw & 0xFFE0 != 0xEC40:         # VLDR, VSTR
            offset = 4 * (hw2 & 0xFF) * (1 if hw >> 7 & 1 else -1)
            first = 2 * ((hw >> 6 & 1) << 4 | rt) if double else d
            base = self.pc + 4 & ~3 if rn == 15 else self.register(path, rn)
            path.pure = False
            if hw >> 4 & 1:
                if isinstance(self.offset(path, base, offset), int):
                    for i in range(1 + double):
                        self.load(path, base, offset + 4 * i, 4, False, lambda p, v, i=i: self.emit(p, f"s[{first + i}]={v}"))
                else:
                    for i, cell in enumerate(self.words(path, base, offset, 1 + double)):
                        self.emit(path, f"s[{first + i}]={cell}")
            else:
                for i, cell in enumerate(self.cells(path, base, offset, 1 + double)):
                    self.emit(path, f"w[{cell}]=s[{first + i}]")
        else:
            two = hw & 0xFFE0 == 0xEC40
            writes = ((rt, rn) if hw >> 4 & 1 else ()) if two else (rn,) if hw >> 5 & 1 else ()
            self.call(path, entry, writes, not two)
        if "fpu" not in path.safe:                          # the first use marks the context
            path.safe["fpu"] = ""
            self.emit(path, "if core.fpccr>>31:core.control|=4")

    def calculate(self, path: Path, hw: int, hw2: int, entry: tuple, d: int, n: int, m: int) -> None:
        """Arithmetic of the FPU: numbers directly, and the closure for infinity, NaN and what else needs care."""
        op, low, kind, top = hw >> 4 & 0b1011, hw2 >> 6 & 1, hw & 15, hw2 >> 7 & 1
        unary = (kind, top) if op == 11 and low else None
        path.pure = False
        if unary in ((0, 0), (0, 1), (1, 0)):
            self.emit(path, f"s[{d}]=s[{m}]" + {(0, 0): "", (0, 1): "&2147483647", (1, 0): f"^{HALF}"}[unary])
            return
        if kind == 8 and unary:
            self.emit(path, f"f[{d}]=" + (f"(s[{m}]^{HALF})-{HALF}" if top else f"s[{m}]"))
            return
        x, steps, test, result = f"f[{n}]", [], f"-{LIMIT!r}<x<{LIMIT!r}", f"f[{d}]=x"
        if op == 2 and not low:
            steps = [f"x={x}*f[{m}]"]
        elif op == 3:
            steps = [f"x={x}{'-' if low else '+'}f[{m}]"]
        elif op == 8:
            steps = [f"x=f[{m}]", f"x={x}/x if x else {LIMIT!r}"]
        elif op in (0, 1):                                  # the product is rounded, too
            steps = [f"x={x}*f[{m}]", f"if {test}:u[0]=x;x={'-' if op else ''}f[{d}]{'-' if low else '+'}u[0]"]
        elif op in (9, 10):
            steps = [f"x=fused({'-' if op == 9 else ''}f[{d}],{'-' if low else ''}{x},f[{m}])"]
        elif unary == (1, 1):
            steps, test = [f"x=f[{m}]"], f"0<x<{LIMIT!r}"
            result = f"f[{d}]=sqrt(x)"
        elif unary and kind in (4, 5):
            steps, test = [f"x=f[{d}];y={'0.0' if kind == 5 else f'f[{m}]'}"], "x==x and y==y"
            result = "core.fpscr=core.fpscr&268435455|(1610612736 if x==y else 2147483648 if x<y else 536870912)"
        elif unary in ((12, 1), (13, 1)):
            steps, test = [f"x=f[{m}]"], "-2147483649<x<2147483648" if kind == 13 else "-1<x<4294967296"
            result = f"s[{d}]=int(x)&{M}"
        if not steps or self.core.fpscr & FLUSH:
            self.call(path, entry)
            return
        if "round" not in path.safe:                        # small numbers count
            path.safe["round"] = ""
            self.leave_if(path, f"core.fpscr&{FLUSH}")
        name = f"F{len(self.used)}"
        self.used[name] = entry[0]
        for line in (*steps, f"if {test}:{result}", f"else:{name}()"):
            self.emit(path, line)

    def words(self, path: Path, base, offset: int, count: int) -> list[str]:
        """Words to read from the SRAM or, for tables of constants, from the flash."""
        root, delta = self.split(base, offset)
        if self.direct(path, root, delta, 4 * count) is not None or count > 1:
            return [f"w[{cell}]" for cell in self.cells(path, base, offset, count)]
        address, out = self.offset(path, base, offset), self.name(str(base))
        self.emit(path, f"if {address}&{M & -len(self.core.sram) | 3}=={SRAM}:{out}=w[{address}-{SRAM}>>2]")
        self.emit(path, f"elif {address}&{M & -len(self.core.flash) | 3}=={FLASH}:{out}=d[{address}-{FLASH}>>2]")
        self.emit(path, "else:")
        side = self.start.copy()
        side.depth = path.depth + 1
        self.leave(side, self.pc)
        return [out]


__all__ = ["ThumbGenerator"]
