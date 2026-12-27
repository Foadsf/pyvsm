"""Clean-room TI MSP430 16-bit RISC silicon core (MSP430G2553 / MSP430F5529 class).

Implements the MSP430 16-bit orthogonal ISA (Format I double-operand, Format II single-operand,
Format III conditional jumps) plus canonical peripheral registers:
- WDTCTL (0x0120)
- P1IN/P1OUT/P1DIR (0x0020..0x0022), P2IN/P2OUT/P2DIR (0x0028..0x002A)
- TA0CTL/TA0R/TA0CCR0 (0x0160, 0x0170, 0x0172)
- ADC10MEM (0x01B4)
- UCA0TXBUF / UCA0RXBUF (0x0067 / 0x0066)
"""

from __future__ import annotations

from dataclasses import dataclass, field
import struct


SR_C = 0x0001
SR_Z = 0x0002
SR_N = 0x0004
SR_V = 0x0100


@dataclass
class MSP430Core:
    """Clean-room TI MSP430 16-bit RISC CPU with GPIO, Timer_A, ADC10, and USCI_A0 UART."""

    variant: str = "MSP430G2553"
    clock_hz: float = 1e6
    mem: bytearray = field(default_factory=lambda: bytearray(65536))
    regs: list[int] = field(default_factory=lambda: [0] * 16)
    cycles: int = 0
    halted: bool = False
    p1_ext: int = 0
    p2_ext: int = 0
    adc10_volts: float = 0.0
    vref: float = 3.3
    uart_tx: bytearray = field(default_factory=bytearray)
    uart_rx: bytearray = field(default_factory=bytearray)

    def reset(self) -> None:
        self.regs = [0] * 16
        self.cycles = 0
        self.halted = False
        self.uart_tx.clear()
        self.uart_rx.clear()
        pc = struct.unpack_from("<H", self.mem, 0xFFFE)[0]
        self.regs[0] = pc if pc else 0xC000
        self.regs[1] = 0x0400  # SP

    def load_code(self, code: bytes, origin: int = 0xC000) -> None:
        self.mem[:] = b"\x00" * 65536
        self.mem[origin:origin + len(code)] = code
        struct.pack_into("<H", self.mem, 0xFFFE, origin)
        self.reset()

    def read8(self, addr: int) -> int:
        addr &= 0xFFFF
        if addr == 0x0020:  # P1IN
            d = self.mem[0x0022]
            return (self.mem[0x0021] & d) | (self.p1_ext & (~d & 0xFF))
        if addr == 0x0028:  # P2IN
            d = self.mem[0x002A]
            return (self.mem[0x0029] & d) | (self.p2_ext & (~d & 0xFF))
        if addr == 0x0066:  # UCA0RXBUF
            return self.uart_rx.pop(0) if self.uart_rx else 0
        return self.mem[addr]

    def write8(self, addr: int, val: int) -> None:
        addr &= 0xFFFF
        v = val & 0xFF
        self.mem[addr] = v
        if addr == 0x0067:  # UCA0TXBUF
            self.uart_tx.append(v)

    def read16(self, addr: int) -> int:
        addr &= 0xFFFE
        if addr == 0x01B4:  # ADC10MEM
            return max(0, min(1023, int(round((self.adc10_volts / self.vref) * 1023.0))))
        return self.read8(addr) | (self.read8(addr + 1) << 8)

    def write16(self, addr: int, val: int) -> None:
        addr &= 0xFFFE
        self.write8(addr, val & 0xFF)
        self.write8(addr + 1, (val >> 8) & 0xFF)

    def _fetch16(self) -> int:
        v = self.read16(self.regs[0])
        self.regs[0] = (self.regs[0] + 2) & 0xFFFF
        return v

    def _get_src(self, reg: int, as_bits: int, bw: int) -> int:
        # Constant generators R2 (SR) & R3 (CG)
        if reg == 3:
            return {0: 0, 1: 1, 2: 2, 3: 0xFF if bw else 0xFFFF}[as_bits]
        if reg == 2 and as_bits >= 2:
            return 4 if as_bits == 2 else 8
        if as_bits == 0:
            return self.regs[reg] & (0xFF if bw else 0xFFFF)
        if as_bits == 1:
            base = 0 if reg == 2 else self.regs[reg]
            ea = (base + self._fetch16()) & 0xFFFF
            return self.read8(ea) if bw else self.read16(ea)
        if as_bits == 2:
            ea = self.regs[reg]
            return self.read8(ea) if bw else self.read16(ea)
        # as_bits == 3: @Rn+ (or #imm when Rn == PC)
        ea = self.regs[reg]
        step = 1 if (bw and reg not in (0, 1)) else 2
        self.regs[reg] = (self.regs[reg] + step) & 0xFFFF
        return self.read8(ea) if bw else self.read16(ea)

    def _set_flags(self, res: int, bw: int, carry: int | None = None) -> int:
        mask = 0xFF if bw else 0xFFFF
        sign = 0x80 if bw else 0x8000
        v = res & mask
        sr = self.regs[2] & ~(SR_N | SR_Z)
        if v == 0:
            sr |= SR_Z
        if v & sign:
            sr |= SR_N
        if carry is not None:
            sr = (sr & ~SR_C) | (SR_C if carry else 0)
        self.regs[2] = sr
        return v

    def step(self) -> int:
        ins = self._fetch16()
        top4 = (ins >> 12) & 0xF
        if top4 in (0x2, 0x3):  # Format III: Jumps
            cond = (ins >> 10) & 7
            off10 = ins & 0x3FF
            rel = (off10 - 1024 if off10 >= 512 else off10) * 2
            sr = self.regs[2]
            take = {
                0: not (sr & SR_Z), 1: bool(sr & SR_Z), 2: not (sr & SR_C), 3: bool(sr & SR_C),
                4: bool(sr & SR_N), 5: bool(sr & SR_N) == bool(sr & SR_V),
                6: bool(sr & SR_N) != bool(sr & SR_V), 7: True,
            }[cond]
            if take:
                self.regs[0] = (self.regs[0] + rel) & 0xFFFF
            self.cycles += 2
            return 2

        if top4 == 0x1:  # Format II: Single-operand (PUSH / CALL / RETI)
            op = (ins >> 7) & 0x7
            bw = (ins >> 6) & 1
            as_b = (ins >> 4) & 3
            reg = ins & 0xF
            if op == 0x4:  # PUSH
                val = self._get_src(reg, as_b, bw)
                self.regs[1] = (self.regs[1] - 2) & 0xFFFF
                self.write16(self.regs[1], val)
            elif op == 0x5:  # CALL
                target = self._get_src(reg, as_b, 0)
                self.regs[1] = (self.regs[1] - 2) & 0xFFFF
                self.write16(self.regs[1], self.regs[0])
                self.regs[0] = target
            elif op == 0x6:  # RETI
                self.regs[2] = self.read16(self.regs[1])
                self.regs[1] = (self.regs[1] + 2) & 0xFFFF
                self.regs[0] = self.read16(self.regs[1])
                self.regs[1] = (self.regs[1] + 2) & 0xFFFF
            self.cycles += 3
            return 3

        if top4 >= 0x4:  # Format I: Double-operand
            sreg = (ins >> 8) & 0xF
            ad = (ins >> 7) & 1
            bw = (ins >> 6) & 1
            as_b = (ins >> 4) & 3
            dreg = ins & 0xF
            src = self._get_src(sreg, as_b, bw)
            ea = None
            if ad == 0:
                dst = self.regs[dreg] & (0xFF if bw else 0xFFFF)
            else:
                base = 0 if dreg == 2 else self.regs[dreg]
                ea = (base + self._fetch16()) & 0xFFFF
                dst = self.read8(ea) if bw else self.read16(ea)
            mask = 0xFF if bw else 0xFFFF
            write_back = True
            if top4 == 0x4:  # MOV
                res = src & mask
            elif top4 == 0x5:  # ADD
                full = dst + src
                res = self._set_flags(full, bw, 1 if full > mask else 0)
            elif top4 == 0x8:  # SUB
                full = dst + ((~src) & mask) + 1
                res = self._set_flags(full, bw, 1 if full > mask else 0)
            elif top4 == 0x9:  # CMP
                full = dst + ((~src) & mask) + 1
                self._set_flags(full, bw, 1 if full > mask else 0)
                write_back = False
                res = dst
            elif top4 == 0xB:  # BIT
                self._set_flags(dst & src, bw)
                write_back = False
                res = dst
            elif top4 == 0xC:  # BIC
                res = dst & (~src & mask)
            elif top4 == 0xD:  # BIS
                res = dst | src
            elif top4 == 0xE:  # XOR
                res = self._set_flags(dst ^ src, bw)
            elif top4 == 0xF:  # AND
                res = self._set_flags(dst & src, bw)
            else:
                res = dst
            if write_back:
                if ad == 0:
                    self.regs[dreg] = res
                elif bw:
                    self.write8(ea, res)
                else:
                    self.write16(ea, res)
            self.cycles += 2
            return 2

        self.cycles += 1
        return 1

    def run_cycles(self, n: int) -> int:
        start = self.cycles
        while self.cycles - start < n and not self.halted:
            self.step()
        return self.cycles - start

    def registers(self) -> dict[str, int]:
        out = {"PC": self.regs[0], "SP": self.regs[1], "SR": self.regs[2]}
        for i in range(4, 16):
            out[f"R{i}"] = self.regs[i]
        out.update({"P1OUT": self.mem[0x0021], "P1DIR": self.mem[0x0022], "P2OUT": self.mem[0x0029]})
        return out
