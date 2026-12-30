"""Instruction decoder of the AVR core in the megaAVR chips (AVRe+).

`decode` returns (name, a, b, c, words). Register operands are numbers 0..31, I/O operands are
data-space addresses (0x20 added), code addresses are word addresses.
"""

from __future__ import annotations

ILLEGAL = ("ILLEGAL", 0, 0, 0, 1)
FLASH_WORDS = 0x4000
_TWO_REGISTERS = {0x0400: "CPC", 0x0800: "SBC", 0x0C00: "ADD", 0x1000: "CPSE", 0x1400: "CP", 0x1800: "SUB", 0x1C00: "ADC",
                  0x2000: "AND", 0x2400: "EOR", 0x2800: "OR", 0x2C00: "MOV", 0x9C00: "MUL"}
_IMMEDIATE = {3: "CPI", 4: "SBCI", 5: "SUBI", 6: "ORI", 7: "ANDI", 14: "LDI"}
_ONE_REGISTER = {0: "COM", 1: "NEG", 2: "SWAP", 3: "INC", 5: "ASR", 6: "LSR", 7: "ROR", 10: "DEC"}
_MISC = {0x9508: "RET", 0x9518: "RETI", 0x9588: "SLEEP", 0x9598: "BREAK", 0x95A8: "WDR", 0x9409: "IJMP", 0x9509: "ICALL",
         0x95E8: "SPM", 0x95C8: "LPM0", 0x95D8: "ELPM0", 0x9419: "EIJMP", 0x9519: "EICALL"}
# low nibble of LD/ST: pointer register, step (+1 after, -1 before the access)
_POINTER = {1: (30, 1), 2: (30, -1), 9: (28, 1), 10: (28, -1), 12: (26, 0), 13: (26, 1), 14: (26, -1)}


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >> (bits - 1) else value


def is_two_words(op: int) -> bool:
    return op & 0xFE0F in (0x9000, 0x9200) or op & 0xFE0C == 0x940C


def decode(op: int, following: int, pc: int, flash_words: int = FLASH_WORDS) -> tuple:
    d, r = op >> 4 & 31, op >> 5 & 16 | op & 15
    top = op >> 12
    if op == 0:
        return "NOP", 0, 0, 0, 1
    if op & 0xFC00 in _TWO_REGISTERS:
        return _TWO_REGISTERS[op & 0xFC00], d, r, 0, 1
    if top in _IMMEDIATE:
        return _IMMEDIATE[top], 16 + (op >> 4 & 15), op >> 4 & 0xF0 | op & 15, 0, 1
    if op & 0xFF00 == 0x0100:
        return "MOVW", (op >> 4 & 15) * 2, (op & 15) * 2, 0, 1
    if op & 0xFF00 == 0x0200:
        return "MULS", 16 + (op >> 4 & 15), 16 + (op & 15), 0, 1
    if op & 0xFF00 == 0x0300:
        name = ("MULSU", "FMUL", "FMULS", "FMULSU")[op >> 6 & 2 | op >> 3 & 1]
        return name, 16 + (op >> 4 & 7), 16 + (op & 7), 0, 1
    if op & 0xD000 == 0x8000:                               # LDD/STD with displacement; LD/ST Y, Z have none
        q = op >> 8 & 0x20 | op >> 7 & 0x18 | op & 7
        return "ST" if op & 0x200 else "LD", d, (28 if op & 8 else 30, 0), q, 1
    if op & 0xF800 == 0xB000:
        return "IN", d, 0x20 + (op >> 5 & 0x30 | op & 15), 0, 1
    if op & 0xF800 == 0xB800:
        return "OUT", d, 0x20 + (op >> 5 & 0x30 | op & 15), 0, 1
    if top == 12 or top == 13:
        return "RJMP" if top == 12 else "RCALL", (pc + 1 + _signed(op & 0xFFF, 12)) % flash_words, 0, 0, 1
    if top == 15:
        if op & 0x0800:
            if op & 8:
                return ILLEGAL
            return ("BLD", "BST", "SBRC", "SBRS")[op >> 9 & 3], d, op & 7, 0, 1
        return "BRBC" if op & 0x400 else "BRBS", op & 7, (pc + 1 + _signed(op >> 3 & 127, 7)) % flash_words, 0, 1
    if top != 9:
        return ILLEGAL
    if op & 0xFE0F in (0x9000, 0x9200):
        return "STS" if op & 0x200 else "LDS", d, following, 0, 2
    if op & 0xFC00 == 0x9000:
        low = op & 15
        if low == 15:
            return "PUSH" if op & 0x200 else "POP", d, 0, 0, 1
        if low in _POINTER:
            return "ST" if op & 0x200 else "LD", d, _POINTER[low], 0, 1
        if low in (4, 5) and not op & 0x200:
            return "LPM", d, low - 4, 0, 1
        if low in (6, 7) and not op & 0x200:
            return "ELPM", d, low - 6, 0, 1
        return ILLEGAL
    if op in _MISC:
        return _MISC[op], 0, 0, 0, 1
    if op & 0xFF0F == 0x9408:
        return "BCLR" if op & 0x80 else "BSET", op >> 4 & 7, 0, 0, 1
    if op & 0xFE0C == 0x940C:
        target = (op >> 3 & 0x3E | op & 1) << 16 | following
        return "CALL" if op & 2 else "JMP", target % flash_words, 0, 0, 2
    if op & 0xFE00 == 0x9400 and op & 15 in _ONE_REGISTER:
        return _ONE_REGISTER[op & 15], d, 0, 0, 1
    if op & 0xFE00 == 0x9600:
        return "SBIW" if op & 0x100 else "ADIW", 24 + (op >> 3 & 6), op >> 2 & 0x30 | op & 15, 0, 1
    if op & 0xFC00 == 0x9800:
        return ("CBI", "SBIC", "SBI", "SBIS")[op >> 8 & 3], 0x20 + (op >> 3 & 31), op & 7, 0, 1
    return ILLEGAL
