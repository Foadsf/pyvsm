"""Code of the MSP430 and Cortex-M4 cores that was translated to Python against the interpreter."""
from __future__ import annotations

import random
import struct
from types import SimpleNamespace

import pytest

from pyvsm.live.cores import _CycleCore
from pyvsm.silicon.arm_cortex_m import CortexMCore, CortexMFault
from pyvsm.silicon.msp430_core import MSP430Core
from pyvsm.silicon.thumb_decode import decode

ORIGIN = 0xC000
TWO = {"mov": 4, "add": 5, "addc": 6, "subc": 7, "sub": 8, "cmp": 9, "dadd": 10, "bit": 11, "bic": 12, "bis": 13, "xor": 14, "and": 15}
ONE = {"rrc": 0, "swpb": 1, "rra": 2, "sxt": 3, "push": 4, "call": 5}
EDGES = {bits: (0, 1, (1 << bits - 1) - 1, 1 << bits - 1, (1 << bits - 1) + 1, (1 << bits) - 1) for bits in (16, 32)}
JUMPS = {"jnz": 0, "jz": 1, "jnc": 2, "jc": 3, "jn": 4, "jge": 5, "jl": 6, "jmp": 7}


class Msp430Program:
    """A small assembler. Operands: 5 (register), "#7", "$8" (from the constant generator), "&0x200", "@5", "@5+", "4(5)".
    Jumps and calls go to labels."""

    def __init__(self) -> None:
        self.words: list[int] = []
        self.labels: dict[str, int] = {}
        self.gaps: list[tuple[int, str, str]] = []

    def label(self, name: str) -> None:
        self.labels[name] = ORIGIN + 2 * len(self.words)

    @staticmethod
    def operand(text) -> tuple[int, int, list[int]]:
        if isinstance(text, int):
            return text, 0, []
        if text[0] == "$":
            return (2, {"4": 2, "8": 3}[text[1:]], []) if text[1:] in "48" else (3, {"0": 0, "1": 1, "2": 2, "-1": 3}[text[1:]], [])
        if text[0] == "#":
            return 0, 3, [int(text[1:], 0) & 0xFFFF]
        if text[0] == "&":
            return 2, 1, [int(text[1:], 0)]
        if text[0] == "@":
            return int(text[1:].rstrip("+")), 3 if text[-1] == "+" else 2, []
        offset, reg = text[:-1].split("(")
        return int(reg), 1, [int(offset, 0) & 0xFFFF]

    def __call__(self, name: str, *operands, byte: int = 0) -> None:
        if name in JUMPS:
            self.gaps.append((len(self.words), "jump", operands[0]))
            self.words.append(0x2000 | JUMPS[name] << 10)
        elif name == "call" and operands[0] in self.labels or name == "call" and str(operands[0])[0].isalpha():
            self.words.append(0x12B0)
            self.gaps.append((len(self.words), "word", operands[0]))
            self.words.append(0)
        elif name == "reti":
            self.words.append(0x1300)
        elif name in ONE:
            reg, mode, extra = self.operand(operands[0])
            self.words += [0x1000 | ONE[name] << 7 | byte << 6 | mode << 4 | reg, *extra]
        else:
            source, mode, extra = self.operand(f"#{self.labels['main']}" if operands[0] == "#main" else operands[0])
            target, indexed, more = self.operand(operands[1])
            self.words += [TWO[name] << 12 | source << 8 | (indexed > 0) << 7 | byte << 6 | mode << 4 | target, *extra, *more]

    def core(self, translate: bool, **vectors: int) -> MSP430Core:
        for at, kind, name in self.gaps:
            goal = self.labels[name]
            self.words[at] = goal if kind == "word" else self.words[at] & 0xFC00 | (goal - ORIGIN - 2 * at - 2) // 2 & 0x3FF
        core = MSP430Core()
        code = struct.pack(f"<{len(self.words)}H", *self.words)
        core.load_code(code, ORIGIN)
        for vector, name in vectors.items():
            struct.pack_into("<H", core.mem, int(vector[1:], 16), self.labels[name])
        core.translate, core.hot, core.lockstep = translate, 2, True
        core.native = False         # the translator is under test; `test_native_msp430.py` has the compiled library
        return core


def random_msp430(seed: int) -> tuple[Msp430Program, dict]:
    """Loops of random instructions with calls, waits, delays, port accesses and a timer interrupt."""
    rng, p, names = random.Random(seed), Msp430Program(), iter(range(10_000))
    data = [6, 7, 8, 9, 10, 11]                         # R4 and R5 are pointers, R12 to R14 count, R15 belongs to the interrupt

    def source():
        return rng.choice([rng.choice(data), rng.choice(data), f"${rng.choice((0, 1, 2, 4, 8, -1))}", f"#{rng.choice((0, 1, 2, 4, 8, -1, rng.randrange(65536)))}",
                           "@4+", "@5", "@5+", f"{rng.randrange(0, 64, 2)}(4)", f"{rng.randrange(-16, 16)}(5)", "0(1)",
                           f"&{0x240 + 2 * rng.randrange(8)}", 1, 2, 0, f"{rng.randrange(-64, 0, 2)}(0)"])

    def target():
        return rng.choice([*data, *data, f"{rng.randrange(0, 64, 2)}(4)", f"{rng.randrange(-16, 16)}(5)", f"&{0x240 + 2 * rng.randrange(8)}"])

    def some(depth: int) -> None:
        for _ in range(rng.randrange(1, 7)):
            kind, byte = rng.random(), int(rng.random() < 0.3)
            if kind < 0.55:
                p(rng.choice(list(TWO)[:6] + list(TWO)[7:]) if rng.random() < 0.97 else "dadd", source(), target(), byte=byte)
            elif kind < 0.65:
                name = rng.choice(["rrc", "swpb", "rra", "sxt"])
                p(name, target(), byte=byte if name in ("rrc", "rra") else 0)
            elif kind < 0.72:
                p("push", source(), byte=byte)
                p(rng.choice(["mov", "add"]), "@1+", rng.choice(data))
            elif kind < 0.74:                           # CLRC, SETZ and so on
                p(rng.choice(["bic", "bis"]), rng.choice(["$1", "$2", "$4", "#0x103", "#7"]), 2)
            elif kind < 0.84:
                skip = f"skip{next(names)}"
                if rng.random() < 0.5:
                    p("cmp", source(), target(), byte=byte)
                p(rng.choice(list(JUMPS)[:7]), skip)
                if depth:
                    some(depth - 1)
                p.label(skip)
            elif kind < 0.9:
                p("call", rng.choice(["f0", "f1"]))
            elif kind < 0.92:                           # peripherals and memory through a pointer
                p("mov", f"#{rng.choice((0x170, 0x162, 0x20, 0x21, 0x28, 0x1B4, 0x200, 0x230))}", 15)
                p("mov", rng.choice(("@15", "0(15)", "@15+")), rng.choice(data), byte=byte)
                if rng.random() < 0.3:
                    p("mov", "#0x21", 15)
                    p("xor", "$2", "0(15)", byte=1)
            elif kind < 0.93:                           # a function that changes its return address
                p("call", "f2")
                p("mov", 6, 7)
            elif kind < 0.94:                           # through a register, and a computed jump
                p("mov", f"#{p.labels['f1']}", 15)
                p("call", 15)
                p("mov", f"#{ORIGIN + 2 * len(p.words) + 6}", 15)
                p("mov", 15, 0)
            elif kind < 0.97:
                p(rng.choice(["mov", "xor", "bis"]), f"#{1 << rng.randrange(8)}", "&0x21", byte=1)
            else:
                p("mov", rng.choice(["&0x170", "&0x20", "&0x162", "&0x03", "&0x12E", "&0x1B0"]), rng.choice(data))

    p("jmp", "start")
    for name in ("f0", "f1"):
        p.label(name)
        p("push", 6)
        for _ in range(3):
            p(rng.choice(["add", "xor", "sub", "cmp"]), source() if name == "f1" else 7, rng.choice(data))
        p("mov", "@1+", 6)
        p("mov", "@1+", 0)
    p.label("f2")
    p("and", "$2", 6)
    p("add", 6, "0(1)")
    p("mov", "@1+", 0)
    p.label("start")
    p("mov", "#0x5A80", "&0x120")
    p("mov", f"#{rng.randrange(90, 700)}", "&0x172")
    p("mov", "#0x10", "&0x162")
    p("mov", f"#{rng.choice((0x210, 0x250, 0x110, 0x230))}", "&0x160")
    p("mov", "#0xF6", "&0x22", byte=1)
    for reg in data:
        p("mov", f"#{rng.choice((rng.randrange(65536), *EDGES[16]))}", reg)
    p("bis", "#8", 2)
    p.label("main")
    for part in range(rng.randrange(2, 5)):
        p("mov", "#0x210", 4)
        p("mov", f"#{0x230 + rng.randrange(2)}", 5)
        kind, label = rng.random(), f"loop{part}"
        if kind < 0.45:                                 # passes with a body
            p("mov", f"#{rng.randrange(1, 40)}", 12)
            p.label(label)
            p("mov", "#0x210", 4)
            p("mov", "#0x230", 5)
            some(2)
            p(*rng.choice([("add", "#-1", 12), ("sub", "#1", 12)]))
            p("jnz", label)
        elif kind < 0.7:                                # a delay
            rising = rng.random() < 0.4
            p("mov", f"#{rng.choice((rng.randrange(1, 3000), rng.randrange(1, 90), *EDGES[16]))}", 13)
            p("mov", f"#{rng.randrange(65536)}", 14)
            p.label(label)
            name, step, jump = rng.choice([("sub", 1, "jnz"), ("sub", 3, "jc"), ("add", 0xFFFF, "jc"), ("sub", 2, "jge"), ("add", 5, "jnc")])
            if rising:
                name, step, jump = rng.choice([("add", 1, "jnz"), ("add", 1, "jnc"), ("add", 3, "jnc"), ("add", 7, "jl")])
            if rng.random() < 0.5:
                p("add", f"#{rng.choice((1, 7, -3))}", 14)
            p(name, f"#{step}", 13)
            if rising or rng.random() < 0.3:
                p("cmp", f"#{rng.choice((rng.randrange(6000), rng.randrange(200), rng.randrange(200), *EDGES[16]))}", 13)
            if rng.random() < 0.8:
                p(jump, label)
            else:
                p({"jnz": "jz", "jc": "jnc", "jnc": "jc", "jge": "jl", "jl": "jge"}[jump], label + "x")
                p("jmp", label)
                p.label(label + "x")
        elif kind < 0.85:                               # wait for the interrupt
            p("mov", "&0x200", 13)
            p.label(label)
            p("cmp", 13, "&0x200")
            p("jz", label)
        else:                                           # wait for the timer
            p.label(label)
            p("bit", "#0x40", "&0x170")
            p(rng.choice(["jz", "jnz"]), label)
        some(1)
    p("mov", "#main", 0)
    p.label("isr")
    p("push", 15)
    p("add", "#1", "&0x200")
    p("mov", "&0x200", 15)
    p("mov", "@1+", 15)
    p("reti")
    return p, {"xFFF2": "isr"}


def msp430_state(core: MSP430Core) -> dict:
    return {"regs": core.regs[:], "cycles": core.cycles, "mem": bytes(core.mem[:0x1000]), "pins": list(core.pin_events),
            "timer": (core.timer_out, core._timer_down)}


@pytest.mark.parametrize("seed", range(40))
def test_msp430_programs(seed):
    cores = [random_msp430(seed)[0].core(translate, **random_msp430(seed)[1]) for translate in (False, True)]
    rng = random.Random(seed)
    for _ in range(60):
        target = cores[0].cycles + rng.choice((1, 2, 5, 30, 200, 1000, 5000))
        ports = rng.randrange(256)
        for core in cores:
            core.pin_events.clear()
            core.set_port_input("P1", ports)
            core.run_until(target)
        assert msp430_state(cores[0]) == msp430_state(cores[1])
    assert any(cores[1].blocks.values())


# ---------------------------------------------------------------------------------- Cortex-M4
LOW, DATA = (0, 1, 2, 3, 6), (0, 1, 2, 3, 6, 12)
# R4 points to the SRAM, R5 is a small index, R7 and R8 count, R9 points to the flash, R10 to GPIOA, R11 to SysTick.
VARIABLES, TICKS = 0x20000100, 0x20000080


class ThumbProgram:
    def __init__(self, rng: random.Random) -> None:
        self.rng, self.code, self.labels, self.gaps = rng, [], {}, []
        self.names = iter(range(100_000))
        self.model = CortexMCore()
        self.model.scs[0xE000ED88] = 0xF << 20

    def here(self) -> int:
        return 0x08000100 + 2 * len(self.code)

    def valid(self, *words: int) -> bool:
        try:
            decode(self.model, self.here(), words[0], words[-1], False)
        except RuntimeError:
            return False
        return True

    def __call__(self, *words: int) -> None:
        assert self.valid(*words), [hex(word) for word in words]
        self.code += words

    def constant(self, rd: int, value: int) -> None:
        for op, half in ((0x240, value & 0xFFFF), (0x2C0, value >> 16)):
            self(0xF000 | op | (half >> 11 & 1) << 10 | half >> 12, (half >> 8 & 7) << 12 | rd << 8 | half & 0xFF)

    def label(self, name: str) -> None:
        self.labels[name] = len(self.code)

    def jump(self, name: str, cond: int = 14) -> None:
        """B<cond>.W, or BL for cond 15."""
        self.gaps.append((len(self.code), name, cond))
        self.code += [0, 0]

    def hop(self) -> None:
        """A short branch or a table branch over a few instructions."""
        r, body = self.rng, []
        while len(body) < r.randrange(1, 8):
            words = self.simple()
            if self.valid(*words):
                body += words
        n, low = len(body), r.choice(LOW)
        kind = r.randrange(5)
        if kind < 2:
            self(0xD000 | r.randrange(14) << 8 | n - 1)
        elif kind == 2:
            self(r.choice((0xB100, 0xB900)) | n - 1 << 3 | low)
        elif kind == 3:                                     # TBB, TBH with two entries
            self(0xF000 | low, r.choice(DATA) << 8 | 1)     # AND.W Rd, Rn, #1
            index, half = self.code[-1] >> 8, r.randrange(2)
            self.code += [0xE8D0 | 15, 0xF000 | half << 4 | index, *((1 + half, n + 1 + half) if half else (1 | n + 1 << 8,))]
        else:
            self(0xE000 | n - 1)
        self.code += body

    def link(self) -> bytes:
        for at, name, cond in self.gaps:
            offset = 2 * (self.labels[name] - at - 2)
            sign = int(offset < 0)
            low = offset >> 1 & 0x7FF
            if cond < 14:
                self.code[at:at + 2] = 0xF000 | sign << 10 | cond << 6 | offset >> 12 & 0x3F, 0x8000 | (offset >> 18 & 1) << 13 | (offset >> 19 & 1) << 11 | low
            else:
                j1, j2 = (1 - (offset >> 23 & 1)) ^ sign, (1 - (offset >> 22 & 1)) ^ sign
                self.code[at:at + 2] = 0xF000 | sign << 10 | offset >> 12 & 0x3FF, (0xD000 if cond == 15 else 0x9000) | j1 << 13 | j2 << 11 | low
        return struct.pack(f"<{len(self.code)}H", *self.code)

    # Random instructions ---------------------------------------------------------
    def simple(self) -> tuple[int, ...]:
        """One that changes registers and flags only."""
        r, low, data = self.rng, self.rng.choice(LOW), self.rng.choice
        rd, rn, rm, ra = (data(DATA) for _ in range(4))
        bits, imm = r.randrange(65536), r.randrange(256)
        kind = r.randrange(26)
        if kind < 3:
            return r.randrange(3) << 11 | r.randrange(32) << 6 | data(LOW) << 3 | low,
        if kind < 5:
            return 0x1800 | bits & 0x600 | (data(LOW) if not bits & 0x400 else r.randrange(8)) << 6 | data(LOW) << 3 | low,
        if kind < 8:
            return 0x2000 | bits & 0x1800 | low << 8 | data((imm, 0, 1)),
        if kind < 11:
            return 0x4000 | bits & 0x3C0 | data((*LOW, 5)) << 3 | low,
        if kind == 11:
            rm = data((*DATA, 13, 14, 15, 7, 9))
            return 0x4400 | data((0, 1, 2)) << 8 | rm << 3 | rd & 7 | (rd & 8) << 4,
        if kind == 12:
            return data((0xA000, 0xA800, 0x4800)) | low << 8 | imm & 15,
        if kind == 13:
            return data((0xB200, 0xB240, 0xB280, 0xB2C0, 0xBA00, 0xBA40, 0xBAC0)) | data(LOW) << 3 | low,
        if kind < 17:                                   # shifted register
            op, s = data((0, 1, 2, 3, 4, 6, 8, 10, 11, 13, 14)), bits & 1
            if op == 6:
                return 0xEAC0 | rn, bits & 0x70E0 | rd << 8 | rm
            rn = 15 if op in (2, 3) and bits & 0x100 else rn
            rd = 15 if s and op in (0, 4, 8, 13) and bits & 0x200 else rd
            return 0xEA00 | op << 5 | s << 4 | rn, bits & 0x70F0 | rd << 8 | rm
        if kind < 19:                                   # modified immediate
            op, s = data((0, 1, 2, 3, 4, 8, 10, 11, 13, 14)), bits & 1
            rn = 15 if op in (2, 3) and bits & 0x100 else rn
            rd = 15 if s and op in (0, 4, 8, 13) and bits & 0x200 else rd
            return 0xF000 | bits & 0x400 | op << 5 | s << 4 | rn, bits & 0x7000 | rd << 8 | (imm or 1)
        if kind == 19:                                  # plain immediate
            op = data((0, 10, 4, 12, 16, 18, 20, 22, 24, 28))
            lsb, more = r.randrange(32), r.randrange(32)
            if op in (0, 10):
                return 0xF200 | bits & 0x400 | op << 4 | data((rn, 15, 13)), bits & 0x7000 | rd << 8 | imm
            if op in (4, 12):
                return 0xF200 | bits & 0x40F | op << 4, bits & 0x7000 | rd << 8 | imm
            if op in (20, 28):
                more = min(more, 31 - lsb)
            elif op == 22:
                more, rn = max(lsb, more), data((rn, 15))
            return 0xF200 | op << 4 | rn, (lsb & 0x1C) << 10 | (lsb & 3) << 6 | rd << 8 | more
        if kind == 20:
            return 0xFA00 | bits & 0x70 | rn, 0xF000 | rd << 8 | data((rm, 5))
        if kind == 21:
            return data((0xFA00, 0xFA10, 0xFA40, 0xFA50, 0xFA20, 0xFA30)) | data((rn, 15)), 0xF080 | rd << 8 | bits & 0x30 | rm
        if kind == 22:                                  # reverse, count, parallel, saturating
            hw, op2 = data(((0xFA90, 0x80), (0xFA90, 0x90), (0xFA90, 0xA0), (0xFA90, 0xB0), (0xFAB0, 0x80), (0xFAA0, 0x80),
                            (0xFA80 | bits & 0x50, data((0x00, 0x10, 0x20, 0x40, 0x50, 0x60))), (0xFA80, 0x80 | bits & 0x30)))
            return hw | (rm if hw in (0xFA90, 0xFAB0) and op2 & 0x80 else rn), 0xF000 | rd << 8 | op2 | rm
        if kind == 23:
            op, op2 = data(((0, 0), (0, 0x10), (0, 0), (5, 0), (5, 0x10), (1, bits & 0x30), (2, bits & 0x10), (3, bits & 0x10), (4, bits & 0x10), (6, 0), (7, 0)))
            return 0xFB00 | op << 4 | rn, data((ra, 15) if (op, op2) != (0, 0x10) and op != 6 else (ra,)) << 12 | rd << 8 | op2 | rm
        if kind == 24:
            op, op2 = data(((1, 0xF0), (3, 0xF0), (0, 0), (2, 0), (4, 0), (6, 0), (6, 0x60), (4, 0x80 | bits & 0x30), (4, 0xC0), (5, 0xD0)))
            return 0xFB80 | op << 4 | rn, (15 if op in (1, 3) else ra if ra != rd else (rd + 1) % 4) << 12 | rd << 8 | op2 | rm
        return self.floating()

    def floating(self) -> tuple[int, int]:
        r = self.rng
        d, n, m, rt = r.randrange(16), r.randrange(16), r.randrange(16), r.choice(DATA)
        d1, n1, m1 = r.randrange(2) << 6, r.randrange(2) << 7, r.randrange(2) << 5
        kind = r.randrange(7)
        if kind < 2:                                    # VMOV
            return 0xEE00 | r.randrange(2) << 4 | n, rt << 12 | 0x0A10 | n1
        if kind < 5:
            op, low = r.choice((0x20, 0x30, 0x80, 0x00, 0x10, 0x90, 0xA0)), r.choice((0, 0x40))
            return 0xEE00 | op | d1 | n, d << 12 | 0x0A00 | n1 | low | m1 | m
        if kind == 5:                                   # VABS, VNEG, VCVT, VMOV with a constant
            return 0xEEB0 | d1 | r.choice((0, 1, 8, 12, 13)), d << 12 | 0x0A40 | r.choice((0, 0x80)) | m1 | m
        if r.random() < 0.05:                          # VMSR
            return 0xEEE1, rt << 12 | 0x0A10
        return r.choice(((0xEEB4 | d1, d << 12 | 0x0A40 | m1 | m), (0xEEB5 | d1, d << 12 | 0x0A40), (0xEEF4 | d1 & 0, d << 12 | 0x0AC0 | m1 | m), (0xEEF1, r.choice((rt, 15)) << 12 | 0x0A10)))

    def memory(self) -> None:
        r, rt, low = self.rng, self.rng.choice(DATA), self.rng.choice(LOW)
        kind, bits = r.randrange(16), r.randrange(65536)
        imm = r.randrange(32)
        if kind == 15:                                  # one address with several sizes, aligned or not
            for _ in range(3):
                self(r.choice((0xF8C4, 0xF8D4, 0xF884, 0xF894, 0xF8A4, 0xF8B4)), r.choice(DATA) << 12 | imm)
        elif kind == 0:
            self(0x5000 | bits & 0xE00 | 5 << 6 | 4 << 3 | low)
        elif kind < 3:
            self(r.choice((0x6000, 0x6800, 0x7000, 0x7800, 0x8000, 0x8800)) | imm << 6 | 4 << 3 | low)
        elif kind < 5:
            self(r.choice((0x9000, 0x9800)) | low << 8 | imm & 15)
        elif kind == 5:                                 # STM, LDM, PUSH and POP
            mask = r.randrange(1, 16) | r.choice((0, 0x40))
            self(r.choice((0xC000, 0xC800)) | 4 << 8 | mask)
        elif kind == 6:
            mask = r.randrange(1, 16)
            self(0xB400 | mask)
            self(0xBC00 | r.choice((mask, mask << 1 & 15 | mask >> 3)))
        elif kind == 7:
            self(r.choice((0xF8C4, 0xF8D4, 0xF884, 0xF894, 0xF8A4, 0xF8B4, 0xF994, 0xF9B4, 0xF88D, 0xF89D, 0xF8AD, 0xF9BD)), rt << 12 | imm)
        elif kind == 8:                                 # with write-back, before or after
            self(r.choice((0xF844, 0xF854, 0xF804, 0xF814, 0xF824, 0xF834, 0xF914, 0xF934)),
                 rt << 12 | r.choice((0x900, 0xB00, 0xD00, 0xF00, 0xC00)) | r.choice((4, 8, 1)))
        elif kind == 9:
            self(r.choice((0xF844, 0xF854, 0xF814, 0xF834)), rt << 12 | r.randrange(4) << 4 | 5)
        elif kind == 10:                                # constants
            self(r.choice((0xF8D9, 0xF899, 0xF8B9, 0xF9B9)), rt << 12 | 4 * imm)
        elif kind == 11:
            self(r.choice((0xE9C4, 0xE9D4, 0xE9E4, 0xE9F4, 0xE8E4, 0xE8F4, 0xE94D, 0xE9DD)), r.choice((0x0100, 0x2300, 0x6C00)) | imm & 15)
        elif kind == 12:
            self(*r.choice(((0xE884, bits & 0x100F | 0x42), (0xE894, bits & 0x100F | 0x42), (0xE924, bits & 0x100F | 0x42), (0xE8B4, bits & 0x100F | 0x42))))
        elif kind == 13:
            self(r.choice((0xED84, 0xED94, 0xEDC4, 0xEDD4, 0xED8D, 0xED9D, 0xED99)), r.randrange(16) << 12 | 0x0A00 | imm & 15)
        else:
            self(*r.choice(((0xE854, rt << 12 | 0xF00 | imm), (0xE844, rt << 12 | 0x600 | imm), (0xED2D, 0x2A04), (0xED94, 0x2B02))))
            if self.code[-2:] == [0xED2D, 0x2A04]:
                self(0xECBD, 0x4A04)

    def peripheral(self) -> None:
        r, rt = self.rng, self.rng.choice(DATA)
        kind = r.randrange(9)
        if kind == 0:
            self(0xF8DA, rt << 12 | r.choice((0x10, 0x14)))     # GPIOA
        elif kind == 1:
            self(0xF8CA, rt << 12 | r.choice((0x14, 0x18)))
        elif kind == 2:
            self(0xF8DB, rt << 12 | r.choice((0, 4, 8)))        # SysTick
        else:
            self.constant(12, r.choice((0x40020010, 0x40000010, 0x40000024, 0x4001204C, 0x40012000, 0xE0001004, 0xE000E018, 0x40020418)))
            if kind == 3:
                self.constant(12, 0x40012008)
                self.constant(3, 1 << 30 | 1)
                self(0xF8CC, 0x3000)
            elif kind == 4:
                self.constant(12, 0x40020014)
                self(0xF88C, 0x2000 | r.randrange(2))
            self(0xF8DC, r.choice(LOW) << 12)

    def some(self, depth: int) -> None:
        r = self.rng
        for _ in range(r.randrange(1, 8)):
            kind = r.random()
            if kind < 0.5:
                words = self.simple()
                if self.valid(*words):
                    self(*words)
            elif kind < 0.7:
                self.memory()
            elif kind < 0.78:                           # IT block
                chosen = []
                while len(chosen) < r.randrange(1, 5):
                    words = self.simple()
                    if self.valid(*words):
                        chosen.append(words)
                    if r.random() < 0.15:
                        chosen.append((r.choice((0x6800, 0x7000)) | 4 << 3 | r.choice(LOW),))
                chosen = chosen[:4]
                cond, mask = r.randrange(14), 1 << 4 - len(chosen)
                for i in range(len(chosen) - 1):
                    mask |= (cond & 1 ^ r.randrange(2)) << 3 - i
                self(0xBF00 | cond << 4 | mask)
                for words in chosen:
                    self(*words)
            elif kind < 0.9:
                name = f"skip{next(self.names)}"
                if r.random() < 0.6:
                    self(r.choice((0x2800 | r.choice(LOW) << 8 | r.choice((0, 1, 77)), 0x4280 | r.choice(LOW) << 3 | r.choice(LOW))))
                self.jump(name, r.randrange(14))
                if depth:
                    self.some(depth - 1)
                self.label(name)
            elif kind < 0.92:
                self.hop()
            elif kind < 0.937:
                self.jump(r.choice(("f0", "f1", "f2", "f3")), 15)
                self(0xEA82, 0x0203)                    # f3 may skip this
            elif kind < 0.94:
                self.constant(r.choice(DATA), r.choice(EDGES[32]))
            elif kind < 0.95:                           # BLX, LDR.W from here, PLD
                self.constant(12, 0x08000101 + 2 * self.labels["f1"])
                self(0x47E0)
                self(0xF8DF, r.choice(DATA) << 12 | r.randrange(64))
                self(0xF895, 0xF000)
                self.constant(12, self.here() + 10)     # MOV PC
                self(0x46E7)
            elif kind < 0.99:
                self.peripheral()
            else:
                self(0xB672)                            # CPSID, MRS, CPSIE
                self(0xF3EF, 0x8010 | r.choice(DATA) << 8)
                self(0xB662)


def random_thumb(seed: int) -> bytes:
    rng = random.Random(seed)
    p = ThumbProgram(rng)
    loop_names = iter(range(1000))
    p.jump("start")
    for name in ("f0", "f1", "f2"):
        p.label(name)
        p(*{"f0": (0xB540,), "f1": (0xB507,), "f2": (0xB082,)}[name])       # PUSH {R6, LR}; PUSH {R0-R2, LR}; SUB SP, #8
        for _ in range(3):
            words = p.simple()
            if p.valid(*words):
                p(*words)
        if name == "f2":
            p(0xB002)
            p(0x4770)                                   # BX LR
        else:
            p(0xBD40 if name == "f0" else 0xBD07)
    p.label("f3")                                       # changes its return address
    p(0xB501)                                           # PUSH {R0, LR}
    p(0xF006, 0x0604)                                   # AND.W R6, R6, #4
    p(0x9801)
    p(0x1980)
    p(0x9001)
    p(0xBD01)
    p.label("start")
    for address, value in ((0x40023830, 3), (0x40023840, 1), (0x40023844, 0x100), (0xE000ED88, 0xF << 20), (0x40020000, 1 << 10 | 1 << 2),
                           (0xE000E014, rng.randrange(300, 2000)), (0xE000E018, 0), (0xE000E010, rng.choice((7, 7, 3, 5))),
                           (0x4000002C, rng.randrange(50, 999)), (0x40000028, rng.randrange(3)), (0x40000034, 40),
                           (0x4000000C, rng.choice((0, 1, 2))), (0x40000000, 1), (0xE000E100, 1 << 28)):
        p.constant(0, address)
        p.constant(1, value)
        p(0x6001)
    for reg in (0, 1, 2, 3, 6, 12):
        p.constant(reg, rng.choice((rng.randrange(1 << 32), rng.randrange(256), *EDGES[32])))
    p.constant(9, 0x08000100)
    p.constant(10, 0x40020000)
    p.constant(11, 0xE000E010)
    p(0xB090)                                           # SUB SP, #64
    for i in range(32):
        p.constant(0, struct.unpack("<I", struct.pack("<f", rng.choice((rng.uniform(-9, 9), rng.uniform(-1e10, 1e10), 0.0, -0.0, 3e38, -2e38, 1e-39, 1e-20, float("inf"), float("nan")))))[0])
        p(0xEE00 | i >> 1, (i & 1) << 7 | 0x0A10)
    p.label("main")
    for _ in range(rng.randrange(2, 5)):
        loop = f"loop{next(loop_names)}"
        kind = rng.random()
        if kind < 0.5:
            p.constant(7, rng.randrange(1, 40))
            p.label(loop)
            p.constant(4, VARIABLES)
            p(0x2500 | rng.randrange(16) * 4)           # MOVS R5, #...
            p.some(2)
            if rng.random() < 0.7:
                p(0x3F01)                               # SUBS R7, #1
                p.jump(loop, 1)
            else:                                       # the flags of the body stay
                p(0xF1A7, 0x0701)
                p(0xB10F)                               # CBZ R7
                p.jump(loop)
        elif kind < 0.72:                               # a delay
            rising = rng.random() < 0.4
            p.constant(8, rng.choice((rng.randrange(1, 4000), rng.randrange(90), rng.randrange(90), *EDGES[32])))
            p.constant(3, rng.choice((rng.randrange(1, 9000), rng.randrange(200), rng.randrange(200), rng.randrange(200), *EDGES[32])))
            p.label(loop)
            if rng.random() < 0.5:
                p(0xF100 | 6, 0x0600 | rng.randrange(1, 9))     # ADD.W R6, R6, #...
            step, cond = rng.choice(((0xF1B8, 1), (0xF1B8, 2), (0xF1B8, 8), (0xF1B8, 10), (0xF1B8, 12), (0xF118, 3)))
            if rising:
                p(0xF118, 0x0800 | rng.choice((1, 1, 4)))
                p(0x4598)                                       # CMP R8, R3
                cond = rng.choice((1, 3, 9, 11, 13))
            else:
                p(step, 0x0800 | rng.randrange(1, 4) if cond != 1 else 0x0801)
            if not rising and rng.random() < 0.3:
                p(0xF1B8, 0x0F00 | rng.randrange(100))          # CMP.W R8, #...
                cond = rng.choice((8, 12, 10, 2))
            p.jump(loop, cond)
        elif kind < 0.9:                                # wait for the interrupt
            p.constant(4, TICKS)
            p(0x6820)                                   # LDR R0, [R4]
            p.label(loop)
            if rng.random() < 0.3:
                p(0xBF30)                               # WFI
            p(0x6821)
            p(0x4281)
            p.jump(loop, 0)
        else:                                           # poll a flag
            p.constant(4, rng.choice((0x40000010, 0xE000E018)))
            p(0x2600 | 200)
            p.label(loop)
            p(0x6820)
            p(0x3E01)
            p.jump(loop + "x", 0)
            p(0x07C1)                                   # LSLS R1, R0, #31
            p.jump(loop, 5)
            p.label(loop + "x")
        p.constant(4, VARIABLES)
        p(0x2508)
        p.some(1)
    p.jump("main")
    p.label("isr")
    p.constant(0, TICKS)
    p(0x6801)
    p(0x3101)
    p(0x6001)
    p.constant(0, 0x40000010)
    p(0x2100)
    p(0x6001)
    p(0x4770)
    code = p.link()
    handler = 0x08000100 + 2 * p.labels["isr"] | 1
    return struct.pack("<II", 0x20002000, 0x08000101) + struct.pack("<I", handler) * 62 + code


def thumb_core(image: bytes, translate: bool) -> CortexMCore:
    core = CortexMCore(strict_clock_gate=False)
    core.load_binary(image)
    core.translate, core.hot = translate, 2
    core.native = False         # the translator is under test; `test_native.py` has the compiled library
    core.lockstep = True
    return core


def thumb_state(core: CortexMCore) -> dict:
    state = {name: getattr(core, name) for name in ("n", "z", "c", "v", "q", "ge", "it", "fpscr", "control", "cycles", "ipsr", "primask", "waiting",
                                                    "monitor", "pending", "active", "systick", "adc", "adc_eoc", "adc_result")}
    timer = core.timers["TIM2"]
    return {**state, "regs": core.regs[:], "s": list(core.s), "sram": bytes(core.sram[:0x2000]), "pins": list(core.pin_events),
            "timer": (timer.cnt, timer.sr, timer.cr1, timer.rest), "odr": core.gpio["GPIOA"].odr}


@pytest.mark.parametrize("seed", range(20))
@pytest.mark.parametrize("kind", ["msp430", "thumb"])
def test_breakpoints_stop_at_the_same_cycles(kind, seed):
    """At every breakpoint once, also in the interrupt handler, and the run goes on after it."""
    rng, stops = random.Random(seed), []
    for translate in (False, True):
        if kind == "thumb":
            core, state = thumb_core(random_thumb(seed), translate), thumb_state
        else:
            program, vectors = random_msp430(seed)
            core, state = program.core(translate, **vectors), msp430_state
        if not translate:
            visited = []
            while core.cycles < 6000:
                visited.append(core.regs[core.PC])
                core.pin_events.clear()
                core.run_until(core.cycles + 1)
            places = sorted(set(visited[len(visited) // 2:]))
            chosen = {*rng.sample(places, min(3, len(places))), (core.read32(0x0800003C) if kind == "thumb" else core._word(0xFFF2)) & ~1}
            core = thumb_core(random_thumb(seed), False) if kind == "thumb" else program.core(False, **vectors)
        found = []
        for end in range(2000, 30_000, 2000):
            core.breakpoints = frozenset(chosen if end > 6000 else ())
            while core.cycles < end and len(found) < 200:
                core.pin_events.clear()
                core.run_until(end)
                found.append((core.stopped, state(core)))
        stops.append(found)
    assert stops[0] == stops[1]
    assert any(stopped for stopped, _ in stops[0])


@pytest.mark.parametrize("seed", range(40))
def test_thumb_programs(seed):
    image = random_thumb(seed)
    cores = [thumb_core(image, translate) for translate in (False, True)]
    rng = random.Random(seed)
    for _ in range(50):
        target = cores[0].cycles + rng.choice((1, 2, 5, 30, 200, 1000, 5000))
        inputs = rng.randrange(65536)
        for core in cores:
            core.pin_events.clear()
            core.gpio["GPIOA"].ext_in = inputs
            core.run_until(target)
        assert thumb_state(cores[0]) == thumb_state(cores[1])
    assert any(cores[1].blocks.values())


@pytest.mark.parametrize("start", [0x80000002, 0x7FFFFFFF, 90])
def test_a_delay_that_ends_at_any_cycle(start):
    """The flags and the counter are right even if the run ends in the middle of the last pass."""
    p = ThumbProgram(random.Random(0))
    p.constant(0, 0x80000000)
    p.constant(8, start)
    p.label("loop")
    p(0xF106, 0x0601)                                   # ADD.W R6, R6, #1
    p(0xF1B8, 0x0801)                                   # SUBS.W R8, R8, #1
    p.jump("loop", 1)
    p(0xF110, 0x0100)                                   # ADDS.W R1, R0, #0
    p.jump("negative", 4)
    p(0x2607)
    p.label("negative")
    p.jump("negative")
    image = struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link()
    for end in range(250, 420):
        cores = [thumb_core(image, translate) for translate in (False, True)]
        for core in cores:
            core.run_until(end)
        assert thumb_state(cores[0]) == thumb_state(cores[1])


@pytest.mark.parametrize("control", [0, 1 << 24, 1 << 25, 3 << 22])
def test_floating_point_with_every_kind_of_number(control):
    """All operations on table entries that include ties, denormals, infinities and NaN payloads. `control` goes to FPSCR."""
    rng = random.Random(control)
    edges = [0, 1 << 31, 0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFC12345, 0x7F7FFFFF, 0xFF7FFFFF, 1, 0x807FFFFF, 0x00800000,
             0x3F800000, 0xBF800000, 0x3F000000, 0x4B000001, 0x4EFFFFFF, 0x4F000000, 0xCF000000, 0x4F7FFFFF, 0x4F800000]
    table = [(rng.choice(edges) if rng.random() < 0.4 else rng.randrange(0x3E000000, 0x42000000) | rng.randrange(2) << 31
              if rng.random() < 0.7 else rng.randrange(1 << 32)) for _ in range(3000)]
    # The sum is just at the limit of the format, or a tie that a small term decides.
    for i, triple in enumerate(((0x7F7FFFFF, 0x73000000, 1), (0x7F7FFFFF, 0x72FFFFFF, 1), (0x3F800800, 0x3F800800, 0x0DA24260), (0x3F800800, 0x3F800800, 0x8DA24260))):
        table[30 * i:30 * i + 3] = triple
    p = ThumbProgram(rng)
    p.constant(0, 0xE000ED88)
    p.constant(1, 0xF << 20)
    p(0x6001)
    p.constant(1, control)
    p.constant(5, 0x20010000)
    p.label("main")
    p.constant(4, 0x20002000)
    p.constant(7, 990)
    p.label("loop")
    p(0xEEE1, 0x1A10)                                   # VMSR FPSCR, R1
    p(0xECB4, 0x0A03)                                   # VLDM R4!, {S0-S2}
    for hw, hw2 in ((0xEE30, 0x2A20), (0xEE70, 0x2A61), (0xEEA0, 0x1A20), (0xEE21, 0x3A00), (0xEEC0, 0x3A20), (0xEE00, 0x1A20), (0xEE00, 0x1A60),
                    (0xEE10, 0x1A20), (0xEEA0, 0x1A20), (0xEEA0, 0x1A60), (0xEE90, 0x0A21), (0xEEB1, 0x4AC0), (0xEEF0, 0x4AC1),
                    (0xEEB1, 0x5A41), (0xEEB8, 0x6AC0), (0xEEF8, 0x6A40), (0xEEBC, 0x7AC0), (0xEEFD, 0x7AC0), (0xEEBD, 0x8A40)):
        p(hw, hw2)
    p(0xECA5, 0x0A20)                                   # VSTM R5!, {S0-S31}
    for hw, hw2 in ((0xEEB4, 0x0A60), (0xEEF1, 0x2A10), (0xEEB5, 0x0AC0), (0xEEF1, 0x3A10), (0xEEB4, 0x0A60), (0xEEF1, 0xFA10)):
        p(hw, hw2)                                      # VCMP S0, S1; VMRS R2; VCMPE S0, #0; VMRS R3; VCMP; VMRS APSR
    p(0xBF48)                                           # IT MI
    p(0x3601)
    p(0xE8A5, 0x004C)                                   # STM.W R5!, {R2, R3, R6}
    p(0xF425, 0x5580)                                   # BIC R5, R5, #0x1000
    p(0x3F01)
    p.jump("loop", 1)
    p.jump("main")
    image = struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link()
    cores = [thumb_core(image, translate) for translate in (False, True)]
    for core in cores:
        core.sram[0x2000:0x2000 + 12000] = struct.pack("<3000I", *table)
    for i in range(40):
        if i == 25:
            assert any("fused" in block.source for block in cores[1].blocks.values() if block) == (control != 1 << 24)
        for core in cores:
            if i == 25:                                 # the other way to treat small numbers, in code that is translated
                core.regs[1] ^= 1 << 24
            core.run_until(core.cycles + 2111)
        assert thumb_state(cores[0]) == thumb_state(cores[1])
        assert cores[0].sram == cores[1].sram


@pytest.mark.parametrize("register, bit", [(0x40020010, 0), (0x40020014, 2), (0x4001204C, 0)])
def test_a_single_bit_of_a_peripheral(register, bit):
    """Bit banding. An input may wait for the circuit in the middle of a block: nothing gets lost."""
    p, port = ThumbProgram(random.Random(0)), 0x40020014
    p.constant(4, 0x40023830)
    for opcode in (0x2001, 0x6020, 0x2100, 0x2200, 0x2700):     # clock of port A; R1 = R2 = R7 = 0
        p(opcode)
    p.label("loop")
    p.constant(5, port)
    p.constant(6, 0x42000000 + (register - 0x40000000) * 32 + 4 * bit)
    for opcode in (0x3101, 0x6029, 0x3701, 0x6833, 0x18D2):     # R1 += 1; port = R1; R7 += 1; R3 = the bit; R2 += R3
        p(opcode)
    p.jump("loop")
    image = struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link()
    cores = [thumb_core(image, translate) for translate in (False, True)]
    for i in range(60):
        for core in cores:
            core.pin_events.clear()
            core.gpio["GPIOA"].ext_in = i // 7 & 1
            core.run_until(core.cycles + 500)
        assert thumb_state(cores[0]) == thumb_state(cores[1])
    assert any(cores[1].blocks.values()) and cores[1].regs[7] > 50


def test_reset_switches_the_fpu_off_for_translated_code_too():
    p = ThumbProgram(random.Random(0))
    p.constant(4, 0x2000_0000)
    p(0x6820)                                                   # R0 = mark: 0 after power-on, then 1
    p(0x2800)
    p.jump("ready", 1)                                          # the second time the firmware forgets the FPU
    p.constant(5, 0xE000ED88)
    p.constant(6, 0xF << 20)
    p(0x602E)
    p(0x2001)
    p(0x6020)
    p.label("ready")
    p(0xEE30, 0x0A00)                                           # VADD.F32 S0, S0, S0
    p.jump("ready")
    core = thumb_core(struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link(), True)
    core.run_until(5000)
    assert any(core.blocks.values())
    core.reset()
    with pytest.raises(CortexMFault):
        core.run_until(5000)


@pytest.mark.parametrize("kind", ["msp430", "thumb"])
def test_going_back_in_time(kind):
    """A live session returns to a snapshot; the translated code stays and gives the same results."""
    if kind == "thumb":
        core, state = thumb_core(random_thumb(5), True), thumb_state
    else:
        program, vectors = random_msp430(5)
        core, state = program.core(True, **vectors), msp430_state
    live = SimpleNamespace(cpu=core, constant=_CycleCore.constant, uart_out=bytearray(), _last={}, _origin=None)
    core.lockstep = False
    core.run_until(30_000)
    saved, blocks, at = _CycleCore.snapshot(live), dict(core.blocks), core.cycles
    core.pin_events.clear()
    core.run_until(47_001)
    first = state(core)
    _CycleCore.restore(live, saved)
    core.pin_events.clear()
    assert core.cycles == at and blocks.items() <= core.blocks.items()
    core.run_until(47_001)
    assert state(core) == first


def test_a_new_program_forgets_the_old_code():
    core = thumb_core(random_thumb(1), True)
    core.run_until(20_000)
    assert core.blocks
    core.load_binary(random_thumb(2))
    assert not core.blocks
