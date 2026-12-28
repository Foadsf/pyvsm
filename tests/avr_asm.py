"""A small assembler for the ATmega328P, so that the tests of the built-in core need no toolchain.

    assemble("loop:", ("LDI", 16, 5), ("RJMP", "loop"))

Registers and I/O registers are numbers; I/O registers are data-space addresses (PORTB = 0x25). Code
addresses are labels or word addresses.
"""
from __future__ import annotations

_TWO = {"CPC": 0x0400, "SBC": 0x0800, "ADD": 0x0C00, "CPSE": 0x1000, "CP": 0x1400, "SUB": 0x1800, "ADC": 0x1C00, "AND": 0x2000,
        "EOR": 0x2400, "OR": 0x2800, "MOV": 0x2C00, "MUL": 0x9C00}
_IMMEDIATE = {"CPI": 0x3000, "SBCI": 0x4000, "SUBI": 0x5000, "ORI": 0x6000, "ANDI": 0x7000, "LDI": 0xE000}
_ONE = {"COM": 0x9400, "NEG": 0x9401, "SWAP": 0x9402, "INC": 0x9403, "ASR": 0x9405, "LSR": 0x9406, "ROR": 0x9407, "DEC": 0x940A,
        "PUSH": 0x920F, "POP": 0x900F, "LPM": 0x9004, "LPM Z+": 0x9005}
_PLAIN = {"NOP": 0, "RET": 0x9508, "RETI": 0x9518, "SLEEP": 0x9588, "BREAK": 0x9598, "WDR": 0x95A8, "IJMP": 0x9409, "ICALL": 0x9509,
          "SPM": 0x95E8, "LPM0": 0x95C8, "SEI": 0x9478, "CLI": 0x94F8, "SEC": 0x9408, "CLC": 0x9488, "SET": 0x9468, "CLT": 0x94E8}
_FRACTION = {"MULSU": 0x0300, "FMUL": 0x0308, "FMULS": 0x0380, "FMULSU": 0x0388}
_BRANCH = {"BRCS": (0, 0), "BREQ": (0, 1), "BRMI": (0, 2), "BRVS": (0, 3), "BRLT": (0, 4), "BRHS": (0, 5), "BRTS": (0, 6), "BRIE": (0, 7),
           "BRCC": (1, 0), "BRNE": (1, 1), "BRPL": (1, 2), "BRVC": (1, 3), "BRGE": (1, 4), "BRHC": (1, 5), "BRTC": (1, 6), "BRID": (1, 7)}
_POINTER = {"X": 0x900C, "X+": 0x900D, "-X": 0x900E, "Y+": 0x9009, "-Y": 0x900A, "Z+": 0x9001, "-Z": 0x9002}
_IO_BIT = {"CBI": 0x9800, "SBIC": 0x9900, "SBI": 0x9A00, "SBIS": 0x9B00}
_REGISTER_BIT = {"BLD": 0xF800, "BST": 0xFA00, "SBRC": 0xFC00, "SBRS": 0xFE00}


def encode(name: str, *args, at: int = 0) -> list[int]:
    """The words of one instruction at word address `at`."""
    a, b, c = (*args, 0, 0, 0)[:3]
    if name in _TWO:
        return [_TWO[name] | a << 4 | (b & 16) << 5 | b & 15]
    if name in _IMMEDIATE:
        return [_IMMEDIATE[name] | (a - 16) << 4 | (b & 0xF0) << 4 | b & 15]
    if name in _ONE:
        return [_ONE[name] | a << 4]
    if name in _PLAIN:
        return [_PLAIN[name]]
    if name in _FRACTION:
        return [_FRACTION[name] | (a - 16) << 4 | b - 16]
    if name in _BRANCH:
        clear, bit = _BRANCH[name]
        return [0xF000 | clear << 10 | (a - at - 1 & 127) << 3 | bit]
    if name in _IO_BIT:
        return [_IO_BIT[name] | (a - 0x20) << 3 | b]
    if name in _REGISTER_BIT:
        return [_REGISTER_BIT[name] | a << 4 | b]
    if name in ("RJMP", "RCALL"):
        return [(0xC000 if name == "RJMP" else 0xD000) | a - at - 1 & 0xFFF]
    if name in ("JMP", "CALL"):
        return [0x940C if name == "JMP" else 0x940E, a]
    if name == "MOVW":
        return [0x0100 | a // 2 << 4 | b // 2]
    if name == "MULS":
        return [0x0200 | (a - 16) << 4 | b - 16]
    if name in ("ADIW", "SBIW"):
        return [(0x9600 if name == "ADIW" else 0x9700) | (a - 24) // 2 << 4 | (b & 0x30) << 2 | b & 15]
    if name in ("BSET", "BCLR"):
        return [(0x9408 if name == "BSET" else 0x9488) | a << 4]
    if name in ("IN", "OUT"):
        register, address = (a, b - 0x20) if name == "IN" else (b, a - 0x20)
        return [(0xB000 if name == "IN" else 0xB800) | (address & 0x30) << 5 | register << 4 | address & 15]
    if name in ("LDS", "STS"):
        return [0x9000 | a << 4, b] if name == "LDS" else [0x9200 | b << 4, a]
    if name in ("LD", "LDD", "ST", "STD"):          # ("LD", 5, "X+"), ("LDD", 5, "Y", 12), ("ST", "X+", 5), ("STD", "Y", 12, 5)
        load = name[0] == "L"
        register, pointer, q = (a, b, c) if load else (args[-1], a, b if name == "STD" else 0)
        if pointer in _POINTER:
            word = _POINTER[pointer]
        else:
            word = 0x8000 | (8 if pointer == "Y" else 0) | (q & 0x20) << 8 | (q & 0x18) << 7 | q & 7
        return [word | register << 4 | (0 if load else 0x200)]
    raise ValueError(name)


def assemble(*program, origin: int = 0) -> bytes:
    """Machine code of a list of instructions, labels ("name:") and byte strings."""
    labels: dict[str, int] = {}
    for final in (False, True):
        words: list[int] = []
        for item in program:
            at = origin + len(words)
            if isinstance(item, str):
                labels[item.rstrip(":")] = at
            elif isinstance(item, bytes):
                data = item + b"\0" * (len(item) % 2)
                words += [data[i] | data[i + 1] << 8 for i in range(0, len(data), 2)]
            elif isinstance(item, int):                                     # .org, in words
                words += [0] * (item - at)
            else:
                name, *args = item
                pointer = name in ("LD", "LDD", "ST", "STD")
                args = [labels.get(x, at if not final else None) if isinstance(x, str) and not pointer else x for x in args]
                words += encode(name, *args, at=at)
    return b"".join(word.to_bytes(2, "little") for word in words)


def intel_hex(code: bytes) -> str:
    lines = []
    for at in range(0, len(code), 16):
        block = code[at:at + 16]
        record = bytes([len(block), at >> 8, at & 0xFF, 0]) + block
        lines.append(":" + (record + bytes([-sum(record) & 0xFF])).hex().upper())
    return "\n".join([*lines, ":00000001FF"])
