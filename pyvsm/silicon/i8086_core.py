"""Clean-room Intel 8086 16-bit silicon core + 8255 PPI peripheral controller."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PPI8255:
    """Intel 8255 Programmable Peripheral Interface (Ports A, B, C + Control)."""

    base_port: int = 0x60
    port_a: int = 0
    port_b: int = 0
    port_c: int = 0
    ctrl: int = 0x9B

    def read(self, port: int) -> int:
        off = port - self.base_port
        return {0: self.port_a, 1: self.port_b, 2: self.port_c, 3: self.ctrl}.get(off, 0xFF)

    def write(self, port: int, val: int) -> None:
        off = port - self.base_port
        v = val & 0xFF
        if off == 0:
            self.port_a = v
        elif off == 1:
            self.port_b = v
        elif off == 2:
            self.port_c = v
        elif off == 3:
            self.ctrl = v


@dataclass
class I8086Core:
    """Clean-room Intel 8086 16-bit microprocessor with segmented memory and port I/O."""

    clock_hz: float = 5e6
    mem: bytearray = field(default_factory=lambda: bytearray(1048576))
    regs: dict[str, int] = field(default_factory=lambda: {
        "AX": 0, "CX": 0, "DX": 0, "BX": 0, "SP": 0xFFFE, "BP": 0, "SI": 0, "DI": 0,
        "CS": 0, "DS": 0, "SS": 0, "ES": 0, "IP": 0x0100, "FLAGS": 0x0002,
    })
    ports: dict[int, int] = field(default_factory=dict)
    ppi: PPI8255 = field(default_factory=PPI8255)
    cycles: int = 0
    halted: bool = False

    def reset(self) -> None:
        for k in self.regs:
            self.regs[k] = 0
        self.regs["SP"] = 0xFFFE
        self.regs["IP"] = 0x0100
        self.regs["FLAGS"] = 0x0002
        self.cycles = 0
        self.halted = False

    def load_com(self, code: bytes, ip: int = 0x0100) -> None:
        self.reset()
        self.regs["IP"] = ip
        self.mem[ip:ip + len(code)] = code

    def _phys(self, seg: str, off: int) -> int:
        return ((self.regs[seg] << 4) + (off & 0xFFFF)) & 0xFFFFF

    def _fetch8(self) -> int:
        v = self.mem[self._phys("CS", self.regs["IP"])]
        self.regs["IP"] = (self.regs["IP"] + 1) & 0xFFFF
        return v

    def _fetch16(self) -> int:
        lo = self._fetch8()
        hi = self._fetch8()
        return (hi << 8) | lo

    def _set_zf(self, val: int) -> int:
        v = val & 0xFFFF
        if v == 0:
            self.regs["FLAGS"] |= 0x40
        else:
            self.regs["FLAGS"] &= ~0x40
        return v

    _REG16 = ("AX", "CX", "DX", "BX", "SP", "BP", "SI", "DI")

    def step(self) -> int:
        op = self._fetch8()
        if op == 0x90:  # NOP
            pass
        elif op == 0xF4:  # HLT
            self.halted = True
        elif 0xB8 <= op <= 0xBF:  # MOV reg16, imm16
            self.regs[self._REG16[op - 0xB8]] = self._fetch16()
        elif 0xB0 <= op <= 0xB7:  # MOV reg8, imm8
            imm = self._fetch8()
            idx = op - 0xB0
            rname = self._REG16[idx & 3]
            if idx < 4:
                self.regs[rname] = (self.regs[rname] & 0xFF00) | imm
            else:
                self.regs[rname] = (self.regs[rname] & 0x00FF) | (imm << 8)
        elif 0x40 <= op <= 0x47:  # INC reg16
            r = self._REG16[op - 0x40]
            self.regs[r] = self._set_zf(self.regs[r] + 1)
        elif 0x48 <= op <= 0x4F:  # DEC reg16
            r = self._REG16[op - 0x48]
            self.regs[r] = self._set_zf(self.regs[r] - 1)
        elif op == 0x05:  # ADD AX, imm16
            self.regs["AX"] = self._set_zf(self.regs["AX"] + self._fetch16())
        elif op == 0x2D:  # SUB AX, imm16
            self.regs["AX"] = self._set_zf(self.regs["AX"] - self._fetch16())
        elif op == 0xE6:  # OUT imm8, AL
            p = self._fetch8()
            val = self.regs["AX"] & 0xFF
            self.ports[p] = val
            if self.ppi.base_port <= p < self.ppi.base_port + 4:
                self.ppi.write(p, val)
        elif op == 0xE4:  # IN AL, imm8
            p = self._fetch8()
            val = self.ppi.read(p) if self.ppi.base_port <= p < self.ppi.base_port + 4 else self.ports.get(p, 0xFF)
            self.regs["AX"] = (self.regs["AX"] & 0xFF00) | (val & 0xFF)
        elif op == 0xEB:  # JMP rel8
            rel = self._fetch8()
            self.regs["IP"] = (self.regs["IP"] + (rel - 256 if rel >= 128 else rel)) & 0xFFFF
        elif op == 0xE2:  # LOOP rel8
            rel = self._fetch8()
            self.regs["CX"] = (self.regs["CX"] - 1) & 0xFFFF
            if self.regs["CX"] != 0:
                self.regs["IP"] = (self.regs["IP"] + (rel - 256 if rel >= 128 else rel)) & 0xFFFF
        self.cycles += 1
        return 1

    def run_cycles(self, n: int) -> int:
        ran = 0
        while ran < n and not self.halted:
            ran += self.step()
        return ran
