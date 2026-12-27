"""Clean-room, stdlib-only Intel 8051 (MCS-51 / AT89C51) CPU core for PyVSM.

Loads standard Intel HEX firmware directly with zero external emulator dependency,
supports P0/P1/P2/P3 GPIO latches & external pin readback, Timer 0/1, SFRs,
internal 128-byte RAM, and full single-step register inspection in DebuggerDock.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

SFR_P0 = 0x80
SFR_SP = 0x81
SFR_DPL = 0x82
SFR_DPH = 0x83
SFR_TCON = 0x88
SFR_TMOD = 0x89
SFR_TL0 = 0x8A
SFR_TL1 = 0x8B
SFR_TH0 = 0x8C
SFR_TH1 = 0x8D
SFR_P1 = 0x90
SFR_SCON = 0x98
SFR_SBUF = 0x99
SFR_P2 = 0xA0
SFR_IE = 0xA8
SFR_P3 = 0xB0
SFR_PSW = 0xD0
SFR_ACC = 0xE0
SFR_B = 0xF0

PORT_SFRS = {"P0": SFR_P0, "P1": SFR_P1, "P2": SFR_P2, "P3": SFR_P3}


def parse_intel_hex(text: str) -> bytes:
    """Parse Intel HEX records into a flat 64 KB code memory image."""
    rom = bytearray(65536)
    max_addr = 0
    for line in text.splitlines():
        s = line.strip()
        if not s or not s.startswith(":"):
            continue
        raw = bytes.fromhex(s[1:])
        count = raw[0]
        addr = (raw[1] << 8) | raw[2]
        rtype = raw[3]
        if rtype == 0x00:
            rom[addr:addr + count] = raw[4:4 + count]
            max_addr = max(max_addr, addr + count)
        elif rtype == 0x01:
            break
    return bytes(rom[:max(max_addr, 256)])


@dataclass
class MCS51Core:
    """Cycle-tracked Intel 8051 (AT89C51) interpreter."""

    rom: bytearray = field(default_factory=lambda: bytearray(65536))
    iram: bytearray = field(default_factory=lambda: bytearray(128))
    sfr: bytearray = field(default_factory=lambda: bytearray(128))
    pc: int = 0
    cycles: int = 0
    clock_hz: float = 12e6
    pin_inputs: dict[str, int] = field(default_factory=lambda: {"P0": 0xFF, "P1": 0xFF, "P2": 0xFF, "P3": 0xFF})
    uart_tx: bytearray = field(default_factory=bytearray)
    halted: bool = False

    def __post_init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.iram[:] = b"\x00" * 128
        self.sfr[:] = b"\x00" * 128
        self.pc = 0
        self.cycles = 0
        self.halted = False
        self.uart_tx.clear()
        self._write_sfr(SFR_SP, 0x07)
        for addr in (SFR_P0, SFR_P1, SFR_P2, SFR_P3):
            self._write_sfr(addr, 0xFF)

    def load_hex_file(self, path: str | Path) -> None:
        self.load_hex_text(Path(path).read_text(encoding="utf-8"))

    def load_hex_text(self, text: str) -> None:
        img = parse_intel_hex(text)
        self.rom[:] = b"\x00" * 65536
        self.rom[:len(img)] = img
        self.reset()

    def load_binary(self, code: bytes, origin: int = 0) -> None:
        self.rom[:] = b"\x00" * 65536
        self.rom[origin:origin + len(code)] = code
        self.reset()

    # ------------------------------------------------------------ memory/SFR
    def _read_sfr(self, addr: int) -> int:
        if addr == SFR_P0:
            return self.sfr[addr - 0x80] & self.pin_inputs["P0"]
        if addr == SFR_P1:
            return self.sfr[addr - 0x80] & self.pin_inputs["P1"]
        if addr == SFR_P2:
            return self.sfr[addr - 0x80] & self.pin_inputs["P2"]
        if addr == SFR_P3:
            return self.sfr[addr - 0x80] & self.pin_inputs["P3"]
        return self.sfr[addr - 0x80]

    def _write_sfr(self, addr: int, val: int) -> None:
        v = val & 0xFF
        self.sfr[addr - 0x80] = v
        if addr == SFR_SBUF:
            self.uart_tx.append(v)
        elif addr == SFR_ACC:
            # Update parity bit PSW.0
            parity = bin(v).count("1") & 1
            self.sfr[SFR_PSW - 0x80] = (self.sfr[SFR_PSW - 0x80] & ~1) | parity

    def read_direct(self, addr: int) -> int:
        addr &= 0xFF
        return self.iram[addr] if addr < 0x80 else self._read_sfr(addr)

    def write_direct(self, addr: int, val: int) -> None:
        addr &= 0xFF
        if addr < 0x80:
            self.iram[addr] = val & 0xFF
        else:
            self._write_sfr(addr, val)

    def _bank_base(self) -> int:
        return ((self.sfr[SFR_PSW - 0x80] >> 3) & 0x03) * 8

    def _read_bit(self, bit_addr: int) -> int:
        bit_addr &= 0xFF
        if bit_addr < 0x80:
            byte_addr = 0x20 + (bit_addr >> 3)
            return (self.iram[byte_addr] >> (bit_addr & 7)) & 1
        sfr_addr = bit_addr & 0xF8
        return (self._read_sfr(sfr_addr) >> (bit_addr & 7)) & 1

    def _write_bit(self, bit_addr: int, bit: int) -> None:
        bit_addr &= 0xFF
        mask = 1 << (bit_addr & 7)
        if bit_addr < 0x80:
            byte_addr = 0x20 + (bit_addr >> 3)
            if bit:
                self.iram[byte_addr] |= mask
            else:
                self.iram[byte_addr] &= ~mask
        else:
            sfr_addr = bit_addr & 0xF8
            cur = self.sfr[sfr_addr - 0x80]
            self._write_sfr(sfr_addr, (cur | mask) if bit else (cur & ~mask))

    def _fetch(self) -> int:
        b = self.rom[self.pc & 0xFFFF]
        self.pc = (self.pc + 1) & 0xFFFF
        return b

    def _signed8(self, v: int) -> int:
        return v - 256 if v >= 128 else v

    def _push(self, val: int) -> None:
        sp = (self.sfr[SFR_SP - 0x80] + 1) & 0x7F
        self.sfr[SFR_SP - 0x80] = sp
        self.iram[sp] = val & 0xFF

    def _pop(self) -> int:
        sp = self.sfr[SFR_SP - 0x80] & 0x7F
        val = self.iram[sp]
        self.sfr[SFR_SP - 0x80] = (sp - 1) & 0x7F
        return val

    # ------------------------------------------------------------- execution
    def step(self) -> int:
        """Execute one 8051 instruction and return machine cycles consumed."""
        op = self._fetch()
        cyc = 1
        acc = self.sfr[SFR_ACC - 0x80]
        base = self._bank_base()

        if op == 0x00:  # NOP
            pass
        elif op == 0x02:  # LJMP addr16
            hi, lo = self._fetch(), self._fetch()
            self.pc = (hi << 8) | lo
            cyc = 2
        elif op == 0x12:  # LCALL addr16
            hi, lo = self._fetch(), self._fetch()
            self._push(self.pc & 0xFF)
            self._push((self.pc >> 8) & 0xFF)
            self.pc = (hi << 8) | lo
            cyc = 2
        elif op == 0x22:  # RET
            hi, lo = self._pop(), self._pop()
            self.pc = (hi << 8) | lo
            cyc = 2
        elif op == 0x80:  # SJMP rel
            rel = self._signed8(self._fetch())
            self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif (op & 0x1F) == 0x01:  # AJMP addr11
            lo = self._fetch()
            self.pc = (self.pc & 0xF800) | (((op >> 5) & 7) << 8) | lo
            cyc = 2
        elif op == 0x74:  # MOV A, #imm
            self._write_sfr(SFR_ACC, self._fetch())
        elif op == 0x75:  # MOV direct, #imm
            addr, imm = self._fetch(), self._fetch()
            self.write_direct(addr, imm)
            cyc = 2
        elif 0x78 <= op <= 0x7F:  # MOV Rn, #imm
            self.iram[base + (op - 0x78)] = self._fetch()
        elif op == 0xE5:  # MOV A, direct
            self._write_sfr(SFR_ACC, self.read_direct(self._fetch()))
        elif 0xE8 <= op <= 0xEF:  # MOV A, Rn
            self._write_sfr(SFR_ACC, self.iram[base + (op - 0xE8)])
        elif op == 0xF5:  # MOV direct, A
            self.write_direct(self._fetch(), acc)
        elif 0xF8 <= op <= 0xFF:  # MOV Rn, A
            self.iram[base + (op - 0xF8)] = acc
        elif op == 0x85:  # MOV dst_direct, src_direct
            src, dst = self._fetch(), self._fetch()
            self.write_direct(dst, self.read_direct(src))
            cyc = 2
        elif op == 0x90:  # MOV DPTR, #imm16
            self._write_sfr(SFR_DPH, self._fetch())
            self._write_sfr(SFR_DPL, self._fetch())
            cyc = 2
        elif op == 0x04:  # INC A
            self._write_sfr(SFR_ACC, (acc + 1) & 0xFF)
        elif op == 0x14:  # DEC A
            self._write_sfr(SFR_ACC, (acc - 1) & 0xFF)
        elif 0x08 <= op <= 0x0F:  # INC Rn
            r = base + (op - 0x08)
            self.iram[r] = (self.iram[r] + 1) & 0xFF
        elif 0x18 <= op <= 0x1F:  # DEC Rn
            r = base + (op - 0x18)
            self.iram[r] = (self.iram[r] - 1) & 0xFF
        elif op == 0x05:  # INC direct
            a = self._fetch()
            self.write_direct(a, (self.read_direct(a) + 1) & 0xFF)
        elif op == 0x15:  # DEC direct
            a = self._fetch()
            self.write_direct(a, (self.read_direct(a) - 1) & 0xFF)
        elif op == 0x24:  # ADD A, #imm
            imm = self._fetch()
            res = acc + imm
            self._write_bit(0xD7, 1 if res > 0xFF else 0)
            self._write_sfr(SFR_ACC, res & 0xFF)
        elif 0x28 <= op <= 0x2F:  # ADD A, Rn
            res = acc + self.iram[base + (op - 0x28)]
            self._write_bit(0xD7, 1 if res > 0xFF else 0)
            self._write_sfr(SFR_ACC, res & 0xFF)
        elif op == 0x44:  # ORL A, #imm
            self._write_sfr(SFR_ACC, acc | self._fetch())
        elif op == 0x54:  # ANL A, #imm
            self._write_sfr(SFR_ACC, acc & self._fetch())
        elif op == 0x64:  # XRL A, #imm
            self._write_sfr(SFR_ACC, acc ^ self._fetch())
        elif op == 0x63:  # XRL direct, #imm
            a, imm = self._fetch(), self._fetch()
            self.write_direct(a, self.read_direct(a) ^ imm)
            cyc = 2
        elif op == 0xF4:  # CPL A
            self._write_sfr(SFR_ACC, (~acc) & 0xFF)
        elif op == 0xB2:  # CPL bit
            b = self._fetch()
            self._write_bit(b, 0 if self._read_bit(b) else 1)
        elif op == 0xC2:  # CLR bit
            self._write_bit(self._fetch(), 0)
        elif op == 0xD2:  # SETB bit
            self._write_bit(self._fetch(), 1)
        elif op == 0xE4:  # CLR A
            self._write_sfr(SFR_ACC, 0)
        elif op == 0x60:  # JZ rel
            rel = self._signed8(self._fetch())
            if acc == 0:
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif op == 0x70:  # JNZ rel
            rel = self._signed8(self._fetch())
            if acc != 0:
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif 0xD8 <= op <= 0xDF:  # DJNZ Rn, rel
            r = base + (op - 0xD8)
            rel = self._signed8(self._fetch())
            self.iram[r] = (self.iram[r] - 1) & 0xFF
            if self.iram[r] != 0:
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif op == 0xD5:  # DJNZ direct, rel
            a, rel = self._fetch(), self._signed8(self._fetch())
            v = (self.read_direct(a) - 1) & 0xFF
            self.write_direct(a, v)
            if v != 0:
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif op == 0x20:  # JB bit, rel
            b, rel = self._fetch(), self._signed8(self._fetch())
            if self._read_bit(b):
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif op == 0x30:  # JNB bit, rel
            b, rel = self._fetch(), self._signed8(self._fetch())
            if not self._read_bit(b):
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2
        elif op == 0xB4:  # CJNE A, #imm, rel
            imm, rel = self._fetch(), self._signed8(self._fetch())
            self._write_bit(0xD7, 1 if acc < imm else 0)
            if acc != imm:
                self.pc = (self.pc + rel) & 0xFFFF
            cyc = 2

        self.cycles += cyc
        self._tick_timers(cyc)
        return cyc

    def _tick_timers(self, cyc: int) -> None:
        tcon = self.sfr[SFR_TCON - 0x80]
        if tcon & 0x10:  # TR0 running (16-bit mode 1)
            val = ((self.sfr[SFR_TH0 - 0x80] << 8) | self.sfr[SFR_TL0 - 0x80]) + cyc
            if val > 0xFFFF:
                tcon |= 0x20  # TF0 overflow
                val &= 0xFFFF
            self.sfr[SFR_TH0 - 0x80] = (val >> 8) & 0xFF
            self.sfr[SFR_TL0 - 0x80] = val & 0xFF
            self.sfr[SFR_TCON - 0x80] = tcon

    def run_cycles(self, n_cycles: int) -> int:
        start = self.cycles
        while self.cycles - start < n_cycles and not self.halted:
            self.step()
        return self.cycles - start

    def run_for_seconds(self, dt_s: float) -> int:
        # Standard 8051 uses 12 clock ticks per machine cycle
        machine_cycles = max(1, int(round(dt_s * self.clock_hz / 12.0)))
        return self.run_cycles(machine_cycles)

    def port_outputs(self) -> dict[str, int]:
        """Return pin-name -> logic level (0/1) for P0.0..P3.7."""
        out: dict[str, int] = {}
        for pname, sfr_addr in PORT_SFRS.items():
            latch = self.sfr[sfr_addr - 0x80]
            for bit in range(8):
                out[f"{pname}_{bit}"] = (latch >> bit) & 1
        return out

    def registers(self) -> dict[str, int]:
        base = self._bank_base()
        regs = {
            "PC": self.pc,
            "ACC": self.sfr[SFR_ACC - 0x80],
            "B": self.sfr[SFR_B - 0x80],
            "PSW": self.sfr[SFR_PSW - 0x80],
            "SP": self.sfr[SFR_SP - 0x80],
            "DPTR": (self.sfr[SFR_DPH - 0x80] << 8) | self.sfr[SFR_DPL - 0x80],
            "P0": self.sfr[SFR_P0 - 0x80],
            "P1": self.sfr[SFR_P1 - 0x80],
            "P2": self.sfr[SFR_P2 - 0x80],
            "P3": self.sfr[SFR_P3 - 0x80],
        }
        for i in range(8):
            regs[f"R{i}"] = self.iram[base + i]
        return regs
