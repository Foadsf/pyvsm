"""Random programs for the AVR core: arithmetic on every register, memory, skips, branches, calls and loops."""
from __future__ import annotations

import random

from avr_asm import assemble

from pyvsm.silicon.avr_chips import ATMEGA328P, Chip
from pyvsm.silicon.avr_core import AvrCore

_PAIRS = ("ADD", "ADC", "SUB", "SBC", "AND", "OR", "EOR", "MOV", "CP", "CPC", "MUL")
_SINGLE = ("COM", "NEG", "SWAP", "INC", "DEC", "ASR", "LSR", "ROR")
_BRANCHES = ("BRCS", "BREQ", "BRMI", "BRVS", "BRLT", "BRHS", "BRTS", "BRCC", "BRNE", "BRPL", "BRVC", "BRGE", "BRHC", "BRTC")


def _arithmetic(rng: random.Random, free: range = range(26), multiply: bool = True):
    kind = rng.randrange(20 if multiply else 19)
    high = [r for r in free if r >= 16]
    if kind < 9:
        name = rng.choice(_PAIRS if multiply else _PAIRS[:-1])       # the last is MUL
        return name, rng.choice(free), rng.choice(free)
    if kind < 13:
        return rng.choice(("SUBI", "SBCI", "ANDI", "ORI", "CPI", "LDI")), rng.choice(high), rng.randrange(256)
    if kind < 17:
        return rng.choice(_SINGLE), rng.choice(free)
    if kind == 17:
        return rng.choice(("ADIW", "SBIW")), 24, rng.randrange(64)
    if kind == 18:
        return rng.choice((("BST", rng.choice(free), rng.randrange(8)), ("BLD", rng.choice(free), rng.randrange(8)),
                           (rng.choice(("BSET", "BCLR")), rng.randrange(7)), ("MOVW", 2 * rng.randrange(13), 2 * rng.randrange(13))))
    name = rng.choice(("MULS", "MULSU", "FMUL", "FMULS", "FMULSU"))
    top = 26 if name == "MULS" else 24
    return name, rng.randrange(16, top), rng.randrange(16, top)


def _memory(rng: random.Random, above: int = 0):
    """`above`: distance of the SRAM from 0x100."""
    pointer, low = rng.choice((("X", 26), ("Y", 28), ("Z", 30)))
    yield "LDI", low, rng.randrange(256)
    yield "LDI", low + 1, rng.randrange(2, 7) + above // 256
    for _ in range(rng.randrange(1, 5)):
        r = rng.randrange(26)
        kind = rng.randrange(6)
        form = rng.choice((pointer, pointer + "+", "-" + pointer))
        if form in ("Y", "Z"):
            q = rng.randrange(64)
            yield ("LDD", r, form, q) if kind < 3 else ("STD", form, q, r)
        else:
            yield ("LD", r, form) if kind < 3 else ("ST", form, r)
    yield rng.choice((("LDS", rng.randrange(26), rng.randrange(0x100, 0x800) + above), ("STS", rng.randrange(0x100, 0x800) + above, rng.randrange(26)),
                      ("IN", rng.randrange(26), 0x3E), ("OUT", 0x3E, rng.randrange(26)), ("IN", rng.randrange(26), 0x5F),
                      ("LPM Z+", rng.randrange(26)) if pointer == "Z" else ("NOP",)))


def _small_memory(rng: random.Random, chip: Chip):
    """`_memory` for a chip whose SRAM begins at 0x60; the upper quarter is left to the stack."""
    first, last = chip.ram_start, chip.ram_end - max(48, (chip.ram_end + 1 - chip.ram_start) // 4)
    low_at, high_at = first + 4, last - 8
    reach = max(1, min(64, high_at - low_at))
    pointer, low = rng.choice((("X", 26), ("Y", 28), ("Z", 30)))
    at = rng.randrange(low_at, max(low_at + 1, high_at - reach))
    yield "LDI", low, at & 255
    yield "LDI", low + 1, at >> 8
    for _ in range(rng.randrange(1, 4)):
        r = rng.randrange(26)
        kind = rng.randrange(6)
        form = rng.choice((pointer, pointer + "+", "-" + pointer))
        if form in ("Y", "Z"):
            q = rng.randrange(reach)
            yield ("LDD", r, form, q) if kind < 3 else ("STD", form, q, r)
        else:
            yield ("LD", r, form) if kind < 3 else ("ST", form, r)
    yield rng.choice((("LDS", rng.randrange(26), rng.randrange(first, last)), ("STS", rng.randrange(first, last), rng.randrange(26)),
                      ("IN", rng.randrange(26), 0x5F), ("LPM Z+", rng.randrange(26)) if pointer == "Z" else ("NOP",)))


def _loop(rng: random.Random, name: str):
    """A loop around a counter of one to three bytes, with other work that may or may not change."""
    size = rng.randrange(1, 4)
    counter = [20, 21, 22][:size]
    step = rng.choice((1, 1, 1, 2, 3, 255, 254))
    down = rng.random() < 0.4
    for r in counter:
        yield "LDI", r, rng.randrange(256) if r == 20 or rng.random() < 0.3 else rng.randrange(3)
    yield "LDI", 18, rng.randrange(256)
    yield "LDI", 19, rng.randrange(4)
    yield f"{name}:"
    for _ in range(rng.randrange(3)):
        yield rng.choice((("NOP",), ("LDS", 10, 0x200), ("MOV", 11, 18), ("LDI", 17, 7), ("AND", 11, 18), ("INC", 12), ("MOV", 13, 20)))
    if size == 1 and rng.random() < 0.5:
        yield rng.choice(("INC", "DEC")), 20
    else:
        # adding a constant is subtracting its complement, which is how compilers do it
        value = step if down else (1 << 8 * size) - step
        for i, r in enumerate(counter):
            yield ("SBCI" if i else "SUBI"), r, value >> 8 * i & 255
    kind = rng.randrange(4)
    if kind:
        for i, r in enumerate(counter):
            if kind == 1:
                yield ("CPC" if i else "CP"), r, (18, 19, 19)[i]
            elif i == 0:
                yield "CPI", r, rng.randrange(256)
            else:
                yield "CPC", r, 19
    # a way out after some passes in any case, through a second counter now and then
    if rng.random() < 0.3:
        yield "SBRC", 20, 7
        yield "RJMP", name + "_out"
    yield rng.choice(("BRCS", "BRNE", "BRCC", "BRLT", "BRGE", "BRPL")), name
    yield f"{name}_out:"


def small_program(seed: int, chip: Chip, size: int = 0) -> bytes:
    """`random_program` for the chips with SRAM from 0x60: only the instructions that they have."""
    rng = random.Random(seed)
    size = size or {1024: 12, 2048: 30}.get(chip.flash, 60)          # the program has to fit
    multiply = "MUL" not in chip.missing
    free = range(26)
    code: list = [("LDI", 16, chip.ram_end & 255), ("OUT", 0x5D, 16)]
    if chip.ram_end > 0xFF:
        code += [("LDI", 16, chip.ram_end >> 8), ("OUT", 0x5E, 16)]
    code += [("LDI", 16 + r % 8, rng.randrange(256)) if r % 2 else ("MOV", rng.randrange(16), 16 + r % 8) for r in range(24)]
    code.append("start:")
    for i in range(size):
        kind = rng.randrange(16)
        if kind < 9:
            code.append(_arithmetic(rng, free, multiply))
        elif kind < 11:
            code += _small_memory(rng, chip)
        elif kind == 11:
            skip = rng.choice(("SBRC", "SBRS", "CPSE"))
            code += [(skip, rng.randrange(26), rng.randrange(26 if skip == "CPSE" else 8)),
                     rng.choice((_arithmetic(rng, free, multiply), ("STS", chip.ram_start + 3, 3), ("LDS", 7, chip.ram_start + 4)))]
        elif kind == 12:
            code.append((rng.choice(_BRANCHES), f"ahead{i}"))
            code += [_arithmetic(rng, free, multiply) for _ in range(rng.randrange(1, 6))]
            code.append(f"ahead{i}:")
        elif kind == 13:
            code += [("PUSH", rng.randrange(26)), _arithmetic(rng, free, multiply), ("POP", rng.randrange(26))]
        elif kind == 14:
            code.append(("RCALL", f"sub{rng.randrange(3)}"))
        else:
            loop = next((loop for loop in (list(_loop(rng, f"loop{i}")) for _ in range(12)) if _ends(loop)), [])
            code += [("LDS", 10, chip.ram_start + 5) if item == ("LDS", 10, 0x200) else item for item in loop]     # in the SRAM
    code.append(("RJMP", "start"))
    for i in range(3):
        code.append(f"sub{i}:")
        code += [_arithmetic(rng, free, multiply) for _ in range(rng.randrange(1, 8))]
        if i:
            code += [("PUSH", 5), ("RCALL", "sub0"), ("POP", 6)]
        code.append(("RET",))
    return assemble(*code)


def _ends(loop: list) -> bool:
    """Whether a loop comes to its end soon, so that the rest of the program gets its turn."""
    core = AvrCore()
    core.translate = False
    code = assemble(*loop, "end:", ("RJMP", "end"))
    core.load_flash(code)
    core.run_until(4000)
    return 2 * core.pc == len(code) - 2


def random_program(seed: int, size: int = 90, chip: Chip = ATMEGA328P) -> bytes:
    rng, above = random.Random(seed), chip.ram_start - 0x100
    code: list = [("LDI", 16, 0xFF), ("OUT", 0x5D, 16), ("LDI", 16, 0x08 + above // 256), ("OUT", 0x5E, 16)]
    code += [("LDI", 16 + r % 8, rng.randrange(256)) if r % 2 else ("MOV", rng.randrange(16), 16 + r % 8) for r in range(24)]
    code.append("start:")
    for i in range(size):
        kind = rng.randrange(16)
        if kind < 9:
            code.append(_arithmetic(rng))
        elif kind < 11:
            code += _memory(rng, above)
        elif kind == 11:
            skip = rng.choice(("SBRC", "SBRS", "CPSE"))
            code += [(skip, rng.randrange(26), rng.randrange(26 if skip == "CPSE" else 8)), rng.choice((_arithmetic(rng), ("STS", 0x180 + above, 3), ("LDS", 7, 0x181 + above)))]
        elif kind == 12:
            code.append((rng.choice(_BRANCHES), f"ahead{i}"))
            code += [_arithmetic(rng) for _ in range(rng.randrange(1, 6))]
            code.append(f"ahead{i}:")
        elif kind == 13:
            code += [("PUSH", rng.randrange(26)), _arithmetic(rng), ("POP", rng.randrange(26))]
        elif kind == 14:
            code.append((rng.choice(("RCALL", "CALL")), f"sub{rng.randrange(3)}"))
        else:
            code += next((loop for loop in (list(_loop(rng, f"loop{i}")) for _ in range(12)) if _ends(loop)), [])
    code.append(("JMP", "start"))
    for i in range(3):
        code.append(f"sub{i}:")
        code += [_arithmetic(rng) for _ in range(rng.randrange(1, 8))]
        if i:
            code += [("PUSH", 5), ("RCALL", "sub0"), ("POP", 6)]
        code.append(("RET",))
    return assemble(*code)
