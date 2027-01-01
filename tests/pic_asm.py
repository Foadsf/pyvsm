"""A small PIC assembler for the tests: there is no gpasm here.

    hex_text = assemble(source, "PIC16F877A", config=0x3F32)

One instruction a line, "label:" before it or alone, ";" starts a comment. Registers by the names of
`pic_chips.py`, bits as numbers. The destination is "f" (default) or "w". On the PIC18 the access bit is
chosen from the address. "org N" sets the word address. Encodings: "Instruction set summary" of the data sheets.
"""
from __future__ import annotations

from pyvsm.silicon.pic_chips import CHIPS

_MID_BYTE = {"subwf": 2, "decf": 3, "iorwf": 4, "andwf": 5, "xorwf": 6, "addwf": 7, "movf": 8, "comf": 9, "incf": 10,
             "decfsz": 11, "rrf": 12, "rlf": 13, "swapf": 14, "incfsz": 15}
_MID_BIT = {"bcf": 0x1000, "bsf": 0x1400, "btfsc": 0x1800, "btfss": 0x1C00}
_MID_PLAIN = {"nop": 0, "return": 8, "retfie": 9, "sleep": 0x63, "clrwdt": 0x64, "option": 0x62, "reset": 1, "callw": 0x0A,
              "brw": 0x0B}
_MID_LITERAL = {"movlw": 0x3000, "retlw": 0x3400, "iorlw": 0x3800, "andlw": 0x3900, "xorlw": 0x3A00, "sublw": 0x3C00,
                "addlw": 0x3E00}
_E_SHIFT = {"lslf": 0x3500, "lsrf": 0x3600, "asrf": 0x3700, "subwfb": 0x3B00, "addwfc": 0x3D00}

_18_BYTE = {"iorwf": 0x10, "andwf": 0x14, "xorwf": 0x18, "comf": 0x1C, "addwfc": 0x20, "addwf": 0x24, "incf": 0x28,
            "decfsz": 0x2C, "rrcf": 0x30, "rlcf": 0x34, "swapf": 0x38, "incfsz": 0x3C, "rrncf": 0x40, "rlncf": 0x44,
            "infsnz": 0x48, "dcfsnz": 0x4C, "movf": 0x50, "subfwb": 0x54, "subwfb": 0x58, "subwf": 0x5C, "decf": 0x04}
_18_FILE = {"cpfslt": 0x60, "cpfseq": 0x62, "cpfsgt": 0x64, "tstfsz": 0x66, "setf": 0x68, "clrf": 0x6A, "negf": 0x6C,
            "movwf": 0x6E, "mulwf": 0x02}
_18_BIT = {"btg": 0x70, "bsf": 0x80, "bcf": 0x90, "btfss": 0xA0, "btfsc": 0xB0}
_18_PLAIN = {"nop": 0, "sleep": 3, "clrwdt": 4, "push": 5, "pop": 6, "daw": 7, "tblrd": 8, "tblrd+": 9, "tblrd-": 10,
             "tblrd+*": 11, "tblwt": 12, "retfie": 0x10, "return": 0x12, "reset": 0xFF}
_18_LITERAL = {"sublw": 8, "iorlw": 9, "xorlw": 10, "andlw": 11, "retlw": 12, "mullw": 13, "movlw": 14, "addlw": 15}
_18_BRANCH = ("bz", "bnz", "bc", "bnc", "bov", "bnov", "bn", "bnn")


def _size(name: str, pic18: bool) -> int:
    return 2 if pic18 and name in ("movff", "call", "goto", "lfsr") else 1


def words(source: str, chip: str) -> dict[int, int]:
    """Program words by word address."""
    info = CHIPS[chip]
    pic18 = info.family == "pic18"
    labels: dict[str, int] = {}
    lines, at = [], 0
    for raw in source.splitlines():
        text = raw.split(";")[0].strip()
        while text and ":" in text.split()[0]:
            label, _, text = text.partition(":")
            labels[label.strip()] = at
            text = text.strip()
        if not text:
            continue
        name, _, rest = text.partition(" ")
        operands = [part.strip() for part in rest.split(",") if part.strip()]
        if name == "org":
            at = int(operands[0], 0)
            continue
        lines.append((at, name.lower(), operands))
        at += _size(name.lower(), pic18)

    def value(text: str) -> int:
        if text in info.regs:
            return info.regs[text]
        if text in labels:
            return labels[text]
        return int(text, 0)

    out: dict[int, int] = {}
    for at, name, operands in lines:
        v = [value(x) if x not in ("f", "w") else x for x in operands]
        code = _encode18(at, name, v, info) if pic18 else _encode14(at, name, v, info.family == "enhanced")
        for k, word in enumerate(code if isinstance(code, list) else [code]):
            out[at + k] = word
    return out


def _destination(v: list, k: int) -> int:
    return 0 if len(v) > k and v[k] == "w" else 1


def _encode14(at: int, name: str, v: list, enhanced: bool) -> int:
    if name == "dw":
        return v[0]
    if name in _MID_PLAIN:
        return _MID_PLAIN[name]
    if name in _MID_BYTE:
        return _MID_BYTE[name] << 8 | _destination(v, 1) << 7 | v[0] & 0x7F
    if name == "movwf":
        return 0x80 | v[0] & 0x7F
    if name == "clrf":
        return 0x180 | v[0] & 0x7F
    if name == "clrw":
        return 0x103                                        # as MPASM and gpasm; gpsim does not know 0x0100
    if name == "tris":
        return 0x60 | v[0]
    if name in _MID_BIT:
        return _MID_BIT[name] | v[1] << 7 | v[0] & 0x7F
    if name in _MID_LITERAL:
        return _MID_LITERAL[name] | v[0] & 0xFF
    if name == "call":
        return 0x2000 | v[0] & 0x7FF
    if name == "goto":
        return 0x2800 | v[0] & 0x7FF
    if name in _E_SHIFT:
        return _E_SHIFT[name] | _destination(v, 1) << 7 | v[0] & 0x7F
    if name == "movlb":
        return 0x20 | v[0]
    if name == "movlp":
        return 0x3180 | v[0]
    if name == "bra":
        offset = v[0] - at - 1
        assert -256 <= offset < 256, "bra out of range"
        return 0x3200 | offset & 0x1FF
    if name == "addfsr":
        return 0x3100 | v[0] << 6 | v[1] & 0x3F
    if name in ("moviw", "movwi"):                          # "moviw n, mode": ++FSR, --FSR, FSR++, FSR--
        return (0x18 if name == "movwi" else 0x10) | v[0] << 2 | v[1]
    if name in ("moviwk", "movwik"):                        # "moviwk n, offset"
        return (0x3F80 if name == "movwik" else 0x3F00) | v[0] << 6 | v[1] & 0x3F
    raise ValueError(f"unknown instruction: {name}")


def _encode18(at: int, name: str, v: list, info) -> int | list[int]:
    split = 0x60 if info.config == "f2550" else 0x80

    def file(address: int, k: int) -> tuple[int, int]:
        """The low byte and the access bit; operand k may give the bit itself."""
        if len(v) > k:
            return address & 0xFF, v[k]
        banked = not (address < split or address >= 0xF00 + split or 0x80 <= address < 0x100 and split == 0x80)
        return address & 0xFF, int(banked)
    if name == "dw":
        return v[0]
    if name in _18_PLAIN:
        return _18_PLAIN[name] | (v[0] if v else 0)
    if name in _18_BYTE:
        k = 1
        d = _destination(v, 1)
        if len(v) > 1 and v[1] in ("f", "w"):
            k = 2
        f, a = file(v[0], k)
        return (_18_BYTE[name] | d << 1 | a) << 8 | f
    if name in _18_FILE:
        f, a = file(v[0], 1)
        return (_18_FILE[name] | a) << 8 | f
    if name in _18_BIT:
        f, a = file(v[0], 2)
        return (_18_BIT[name] | v[1] << 1 | a) << 8 | f
    if name in _18_LITERAL:
        return _18_LITERAL[name] << 8 | v[0] & 0xFF
    if name == "movlb":
        return 0x0100 | v[0]
    if name == "movff":
        return [0xC000 | v[0], 0xF000 | v[1]]
    if name in ("call", "goto"):
        first = 0xEF00 if name == "goto" else 0xEC00 | (v[1] if len(v) > 1 else 0) << 8
        return [first | v[0] & 0xFF, 0xF000 | v[0] >> 8]
    if name == "lfsr":
        return [0xEE00 | v[0] << 4 | v[1] >> 8, 0xF000 | v[1] & 0xFF]
    if name in ("bra", "rcall"):
        offset = v[0] - at - 1
        assert -1024 <= offset < 1024, "branch out of range"
        return (0xD800 if name == "rcall" else 0xD000) | offset & 0x7FF
    if name in _18_BRANCH:
        offset = v[0] - at - 1
        assert -128 <= offset < 128, "branch out of range"
        return (0xE0 + _18_BRANCH.index(name)) << 8 | offset & 0xFF
    raise ValueError(f"unknown instruction: {name}")


def intel_hex(memory: dict[int, int]) -> str:
    """Intel HEX of bytes by address."""
    def record(address: int, kind: int, data: bytes) -> str:
        body = bytes([len(data), address >> 8 & 0xFF, address & 0xFF, kind]) + data
        return ":" + (body + bytes([-sum(body) & 0xFF])).hex().upper()
    out, upper, addresses = [], 0, sorted(memory)
    while addresses:
        start = addresses[0]
        count = 1
        while count < 16 and count < len(addresses) and addresses[count] == start + count and start + count & 0xFFFF:
            count += 1
        if start >> 16 != upper:
            upper = start >> 16
            out.append(record(0, 4, upper.to_bytes(2, "big")))
        out.append(record(start, 0, bytes(memory[start + k] for k in range(count))))
        addresses = addresses[count:]
    return "\n".join([*out, ":00000001FF", ""])


def image(program: dict[int, int], chip: str, config=None, eeprom: bytes = b"") -> dict[int, int]:
    """Bytes by HEX address. `config`: the word (or a tuple of two) of a 14-bit chip, or {offset: byte} of a PIC18."""
    info = CHIPS[chip]
    out = {}
    for at, word in program.items():
        out[2 * at], out[2 * at + 1] = word & 0xFF, word >> 8
    if info.family == "pic18":
        for offset, byte in (config or {}).items():
            out[0x300000 + offset] = byte
        for k, byte in enumerate(eeprom):
            out[0xF00000 + k] = byte
        return out
    enhanced = info.family == "enhanced"
    for k, word in enumerate(() if config is None else config if isinstance(config, tuple) else (config,)):
        at = (0x8007 if enhanced else 0x2007) + k
        out[2 * at], out[2 * at + 1] = word & 0xFF, word >> 8
    for k, byte in enumerate(eeprom):
        at = (0xF000 if enhanced else 0x2100) + k
        out[2 * at], out[2 * at + 1] = byte, 0
    return out


def assemble(source: str, chip: str, config=None, eeprom: bytes = b"") -> str:
    return intel_hex(image(words(source, chip), chip, config, eeprom))
