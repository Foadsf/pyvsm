"""The PIC18 CPU with its traditional instruction set; the extended one (XINST) is not simulated.

The program counter counts 16-bit words here; PCL, TOS and TBLPTR show byte addresses, as on the chip. A skip
passes one word: the second word of a two-word instruction begins with 1111 and runs as a NOP.
Source: "Instruction set summary", "Memory organization" and "Interrupts" of the PIC18FXX2 and
PIC18F2455/2520/2550 data sheets. The peripherals are those of `pic_periph.py`.
"""
from __future__ import annotations

from .pic_core import PicCore

C, DC, Z, OV, N = 1, 2, 4, 8, 16
_FSR = (0xFE9, 0xFE1, 0xFD9)                               # FSRnL; FSRnH follows
# INDFn, POSTINCn, POSTDECn, PREINCn and PLUSWn: the address counts down from INDFn.
_INDIRECT = {base - k: (n, kind) for n, base in enumerate((0xFEF, 0xFE7, 0xFDF))
             for k, kind in enumerate(("indf", "postinc", "postdec", "preinc", "plusw"))}


class Pic18Core(PicCore):
    CONSTANT = PicCore.CONSTANT | {"_config", "split"}
    vector = 0x08 // 2

    def _banks(self):
        return []

    def canonical(self, address: int) -> int:
        return address if self._known(address) else self.void

    def _known(self, address: int) -> bool:
        return address < 0xF00 and any(first <= address <= last for first, last in self.chip.ram) or address in self.R.values()

    def __init__(self, clock_hz, chip) -> None:
        from .pic_chips import CHIPS
        self.chip = chip = CHIPS[chip] if isinstance(chip, str) else chip
        self.enhanced = False
        self.clock_hz = clock_hz
        self.depth = 31
        self.size = 0x1000
        self.void = self.size
        self.mem = bytearray(self.size + 1)
        self.flash = [0xFFFF] * chip.flash
        self._read = [None] * (self.size + 1)
        self._write = [None] * (self.size + 1)
        # Access bank: the start of bank 0 and the registers at the end of bank 15.
        self.split = 0x60 if chip.flash and chip.config == "f2550" else 0x80
        valid = bytearray(self.size + 1)
        for first, last in chip.ram:
            valid[first:last + 1] = bytes([1]) * (last - first + 1)
        for a in chip.regs.values():
            valid[a] = 1
        self._amap = [a if valid[a] else self.void for a in range(self.size)]
        super(PicCore, self).__init__()
        self.reset("power")

    # ------------------------------------------------------------------ memory
    def data(self, f: int, access: int = 0) -> int:
        """Address of the file register `f`, in the access bank (a = 0) or the bank of BSR."""
        a = self.mem[0xFE0] << 8 | f if access else f if f < self.split else 0xF00 | f
        return self._resolve(a)

    def _resolve(self, a: int) -> int:
        """Through the indirect registers, with their side effects; unimplemented memory leads to `void`."""
        if 0xFDB <= a <= 0xFEF:
            found = _INDIRECT.get(a)
            if found:
                n, kind = found
                low = _FSR[n]
                fsr = self.mem[low] | self.mem[low + 1] << 8
                if kind == "preinc":
                    fsr = fsr + 1 & 0xFFF
                    self._set_fsr(n, fsr)
                at = fsr
                if kind == "plusw":
                    at = fsr + self.w - (self.w & 0x80) * 2 & 0xFFF
                elif kind == "postinc":
                    self._set_fsr(n, fsr + 1)
                elif kind == "postdec":
                    self._set_fsr(n, fsr - 1)
                return self.void if at in _INDIRECT else self._amap[at]
        return self._amap[a]

    def _set_fsr(self, n: int, value: int) -> None:
        low = _FSR[n]
        self.mem[low], self.mem[low + 1] = value & 0xFF, value >> 8 & 0x0F

    def _core_hooks(self) -> None:
        r, w, mem = self._read, self._write, self.mem
        w[self.void] = lambda a, value: None

        def pcl(a):                                         # reading PCL latches the upper bytes
            address = self.pc * 2
            mem[0xFFA], mem[0xFFB] = address >> 8 & 0xFF, address >> 16 & 0xFF
            return address & 0xFF

        def set_pcl(a, value):
            self.pc = (mem[0xFFB] << 16 | mem[0xFFA] << 8 | value) // 2 % len(self.flash)
            self.cycles += 1
        r[0xFF9], w[0xFF9] = pcl, set_pcl
        r[0xFE8] = lambda a: self.w

        def set_w(a, value):
            self.w = value
        w[0xFE8] = set_w
        w[0xFE0] = lambda a, value: mem.__setitem__(a, value & 0x0F)
        w[0xFD8] = lambda a, value: mem.__setitem__(a, value & 0x1F)
        for low in _FSR:
            w[low + 1] = lambda a, value: mem.__setitem__(a, value & 0x0F)
        for address, shift in ((0xFFD, 0), (0xFFE, 8), (0xFFF, 16)):
            r[address] = lambda a, s=shift: (self.stack[-1] * 2 >> s) & 0xFF if self.stack else 0

            def set_tos(a, value, s=shift):
                if self.stack:
                    self.stack[-1] = (self.stack[-1] * 2 & ~(0xFF << s) | value << s) // 2
            w[address] = set_tos
        r[0xFFC] = lambda a: mem[a] & 0xC0 | len(self.stack) & 0x1F

        def set_stkptr(a, value):
            mem[a] &= value & 0xC0                          # STKFUL and STKUNF can only be cleared
            count = value & 0x1F
            self.stack[count:] = []
            self.stack.extend([0] * (count - len(self.stack)))
        w[0xFFC] = set_stkptr

    # ------------------------------------------------------------------- reset
    def _reset_cpu(self, cause: str) -> None:
        mem = self.mem
        if cause == "power":
            mem[:] = bytes(len(mem))
            self.w = 0
        stkptr = mem[0xFFC] & 0xC0                          # STKFUL, STKUNF: only power-on or the program clear them
        mem[0xFE0] = 0
        mem[0xFFC] = stkptr
        mem[0xFF2] &= 1
        mem[0xFFA] = mem[0xFFB] = 0
        self.pc = 0
        self.stack = []
        self._fast = (0, 0, 0)                              # shadow copies of W, STATUS and BSR
        self._levels_active: list[int] = []

    def _push(self, address: int) -> None:
        if len(self.stack) >= 31:
            self.mem[0xFFC] |= 0x80
            self.notes["stack"] = "the return stack overflowed"
            if self.stvren:
                self._later_reset("stack")
            self.stack[-1] = address
            return
        self.stack.append(address)

    def _pop(self) -> int:
        if not self.stack:
            self.mem[0xFFC] |= 0x40
            self.notes["stack"] = "a return without a call: the return stack underflowed"
            if self.stvren:
                self._later_reset("stack")
            return 0
        return self.stack.pop()

    # ------------------------------------------------------------- interrupts
    def _pending_interrupt(self) -> int:
        """The highest priority requested: 2, 1 or 0. The global enables are not looked at."""
        mem = self.mem
        intcon, second, third = mem[0xFF2], mem[0xFF1], mem[0xFF0]
        priorities = mem[0xFD0] & 0x80
        best = 0
        # (requested, high priority); INT0 is always high.
        for requested, high in ((intcon & 0x20 and intcon & 0x04, second & 0x04), (intcon & 0x10 and intcon & 0x02, 1),
                                (intcon & 0x08 and intcon & 0x01, second & 0x01), (third & 0x08 and third & 0x01, third & 0x40),
                                (third & 0x10 and third & 0x02, third & 0x80)):
            if requested:
                best = max(best, 2 if high or not priorities else 1)
        for pir, pie, ipr in ((0xF9E, 0xF9D, 0xF9F), (0xFA1, 0xFA0, 0xFA2)):
            pending = mem[pir] & mem[pie]
            if pending:
                if not priorities:
                    if intcon & 0x40:                       # PEIE
                        best = 2
                else:
                    best = max(best, 2 if pending & mem[ipr] else 1)
        return best

    def _interrupt_taken(self) -> bool:
        if not self.irq:
            return False
        intcon = self.mem[0xFF2]
        if not self.mem[0xFD0] & 0x80:
            return bool(intcon & 0x80)
        # GIEH and GIEL alone decide, as on the chip (DS39631 9.0): a handler may leave without RETFIE.
        return bool(intcon & 0x80) and (self.irq == 2 or bool(intcon & 0x40))

    def _enter_interrupt(self) -> None:
        mem = self.mem
        priorities = mem[0xFD0] & 0x80
        level = 2 if not priorities or self.irq == 2 else 1
        self._fast = (self.w, mem[0xFD8], mem[0xFE0])
        self._push(self.pc)
        mem[0xFF2] &= ~(0x80 if level == 2 else 0x40) & 0xFF
        self._levels_active.append(level)
        del self._levels_active[:-31]                       # handlers left without RETFIE
        self.pc = 0x08 // 2 if level == 2 else 0x18 // 2
        self.cycles += 3
        self.interrupt_count += 1
        self.interrupt_depth += 1
        self.state[0] = 1

    # ------------------------------------------------------------------ decode
    def _word(self, pc: int) -> int:
        return self.flash[pc % len(self.flash)]

    def decode(self, pc: int) -> tuple:
        op = self._word(pc)
        high, low = op >> 8, op & 0xFF
        nibble, f, a = op >> 12, low, high & 1
        if nibble == 0:
            if high == 0:
                single = {0x00: self.i_nop, 0x03: self.i_sleep, 0x04: self.i_clrwdt, 0x05: self.i_push, 0x06: self.i_pop,
                          0x07: self.i_daw, 0xFF: self.i_reset}.get(low)
                if single:
                    return single, 0, 0
                if 8 <= low <= 11:
                    return self.i_tblrd, low & 3, 0
                if 12 <= low <= 15:
                    return self.i_tblwt, low & 3, 0
                if low in (0x10, 0x11):
                    return self.i_retfie, low & 1, 0
                if low in (0x12, 0x13):
                    return self.i_return, low & 1, 0
            if high == 1 and not low & 0xF0:
                return self.i_movlb, low, 0
            if high & 0xFE == 0x02:
                return self.i_mulwf, f, a
            if high & 0xFC == 0x04:
                return self.i_decf, f, high & 3
            if high >= 8:
                return (self.i_sublw, self.i_iorlw, self.i_xorlw, self.i_andlw, self.i_retlw, self.i_mullw, self.i_movlw,
                        self.i_addlw)[high - 8], low, 0
            return self.i_unknown, op, pc
        if nibble <= 5:
            name = {0x10: "iorwf", 0x14: "andwf", 0x18: "xorwf", 0x1C: "comf", 0x20: "addwfc", 0x24: "addwf", 0x28: "incf",
                    0x2C: "decfsz", 0x30: "rrcf", 0x34: "rlcf", 0x38: "swapf", 0x3C: "incfsz", 0x40: "rrncf", 0x44: "rlncf",
                    0x48: "infsnz", 0x4C: "dcfsnz", 0x50: "movf", 0x54: "subfwb", 0x58: "subwfb", 0x5C: "subwf"}[high & 0xFC]
            return getattr(self, "i_" + name), f, high & 3
        if nibble == 6:
            return (self.i_cpfslt, self.i_cpfseq, self.i_cpfsgt, self.i_tstfsz, self.i_setf, self.i_clrf, self.i_negf,
                    self.i_movwf)[high >> 1 & 7], f, a
        if nibble == 7:
            return self.i_btg, f, (1 << (high >> 1 & 7)) << 8 | a
        if nibble <= 0xB:
            method = (self.i_bsf, self.i_bcf, self.i_btfss, self.i_btfsc)[nibble - 8]
            return method, f, (1 << (high >> 1 & 7)) << 8 | a
        if nibble == 0xC:
            return self.i_movff, op & 0xFFF, self._word(pc + 1) & 0xFFF
        if nibble == 0xD:
            offset = (op & 0x7FF) - (op & 0x400) * 2
            return (self.i_rcall if op & 0x800 else self.i_bra), offset, 0
        if nibble == 0xF:
            return self.i_nop, 0, 0
        group = high & 0x0F
        if group < 8:
            return self.i_branch, (low & 0x7F) - (low & 0x80), ((Z, 1), (Z, 0), (C, 1), (C, 0), (OV, 1), (OV, 0), (N, 1), (N, 0))[group]
        k = low | (self._word(pc + 1) & 0xFFF) << 8
        if group in (0xC, 0xD):
            return self.i_call, k, group & 1
        if group == 0xF:
            return self.i_goto, k, 0
        if group == 0xE and not low & 0xC0:
            return self.i_lfsr, low >> 4 & 3, (low & 0x0F) << 8 | self._word(pc + 1) & 0xFF
        self.notes["instruction"] = "an instruction of the extended set (or none) was skipped; only the traditional set is simulated"
        return self.i_unknown, op, pc

    # ----------------------------------------------------------- waiting loops
    def _jump_back(self, pc: int) -> int:
        return 0xD7FE                                       # bra back over one word

    def _loop_kind(self, op: int) -> int | None:
        if op >> 9 == 0x17:                                 # decfsz f, f
            return -1
        if op >> 9 == 0x1F:                                 # incfsz f, f
            return 1
        return 0 if op >> 12 in (0xA, 0xB) else None

    def _operand_address(self, entry: tuple) -> int:
        _, f, b = entry
        access = b & 1
        a = self.mem[0xFE0] << 8 | f if access else f if f < self.split else 0xF00 | f
        return self.void if 0xFDB <= a <= 0xFEF and a in _INDIRECT else self._amap[a]

    # ------------------------------------------------------------ instructions
    def _status(self, mask: int, value: int) -> None:
        self.mem[0xFD8] = self.mem[0xFD8] & ~mask | value

    def _nz(self, value: int) -> int:
        return (Z if not value else 0) | (N if value & 0x80 else 0)

    def _logic(self, a: int, d: int, value: int) -> None:
        self._store(a, d, value)
        self._status(Z | N, self._nz(value))

    def _add(self, a: int, d: int, x: int, y: int, carry: int = 0) -> None:
        total = x + y + carry
        value = total & 0xFF
        self._store(a, d, value)
        self.mem[0xFD8] = (total >> 8 | (DC if (x & 15) + (y & 15) + carry > 15 else 0) | (OV if ~(x ^ y) & (x ^ value) & 0x80 else 0)
                           | self._nz(value))

    def _operand(self, f: int, da: int) -> tuple[int, int]:
        """`da` holds the bits d and a of the opcode."""
        a = self.data(f, da & 1)
        return a, da >> 1

    def i_addwf(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.read(a), self.w)

    def i_addwfc(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.read(a), self.w, self.mem[0xFD8] & C)

    def i_subwf(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.read(a), self.w ^ 0xFF, 1)

    def i_subwfb(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.read(a), self.w ^ 0xFF, self.mem[0xFD8] & C)

    def i_subfwb(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.w, self.read(a) ^ 0xFF, self.mem[0xFD8] & C)

    def i_iorwf(self, f, da):
        a, d = self._operand(f, da)
        self._logic(a, d, self.read(a) | self.w)

    def i_andwf(self, f, da):
        a, d = self._operand(f, da)
        self._logic(a, d, self.read(a) & self.w)

    def i_xorwf(self, f, da):
        a, d = self._operand(f, da)
        self._logic(a, d, self.read(a) ^ self.w)

    def i_comf(self, f, da):
        a, d = self._operand(f, da)
        self._logic(a, d, self.read(a) ^ 0xFF)

    def i_movf(self, f, da):
        a, d = self._operand(f, da)
        self._logic(a, d, self.read(a))

    def i_incf(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.read(a), 1)

    def i_decf(self, f, da):
        a, d = self._operand(f, da)
        self._add(a, d, self.read(a), 0xFF)

    def _counted(self, f: int, da: int, step: int, skip_if_zero: bool) -> None:
        a, d = self._operand(f, da)
        value = self.read(a) + step & 0xFF
        self._store(a, d, value)
        if (not value) == skip_if_zero:
            self._skip()

    def i_decfsz(self, f, da):
        self._counted(f, da, -1, True)

    def i_incfsz(self, f, da):
        self._counted(f, da, 1, True)

    def i_infsnz(self, f, da):
        self._counted(f, da, 1, False)

    def i_dcfsnz(self, f, da):
        self._counted(f, da, -1, False)

    def i_swapf(self, f, da):
        a, d = self._operand(f, da)
        value = self.read(a)
        self._store(a, d, (value << 4 | value >> 4) & 0xFF)

    def i_rrcf(self, f, da):
        a, d = self._operand(f, da)
        value = self.read(a)
        result = value >> 1 | (self.mem[0xFD8] & C) << 7
        self._store(a, d, result)
        self._status(C | Z | N, value & 1 | self._nz(result))

    def i_rlcf(self, f, da):
        a, d = self._operand(f, da)
        value = self.read(a)
        result = (value << 1 | self.mem[0xFD8] & C) & 0xFF
        self._store(a, d, result)
        self._status(C | Z | N, value >> 7 | self._nz(result))

    def i_rrncf(self, f, da):
        a, d = self._operand(f, da)
        value = self.read(a)
        self._logic(a, d, (value >> 1 | value << 7) & 0xFF)

    def i_rlncf(self, f, da):
        a, d = self._operand(f, da)
        value = self.read(a)
        self._logic(a, d, (value << 1 | value >> 7) & 0xFF)

    def i_mulwf(self, f, access):
        a = self.data(f, access)
        product = self.read(a) * self.w
        self.mem[0xFF3], self.mem[0xFF4] = product & 0xFF, product >> 8

    def i_mullw(self, k, _):
        product = k * self.w
        self.mem[0xFF3], self.mem[0xFF4] = product & 0xFF, product >> 8

    def i_cpfslt(self, f, access):
        if self.read(self.data(f, access)) < self.w:
            self._skip()

    def i_cpfseq(self, f, access):
        if self.read(self.data(f, access)) == self.w:
            self._skip()

    def i_cpfsgt(self, f, access):
        if self.read(self.data(f, access)) > self.w:
            self._skip()

    def i_tstfsz(self, f, access):
        if not self.read(self.data(f, access)):
            self._skip()

    def i_setf(self, f, access):
        self.write(self.data(f, access), 0xFF)

    def i_clrf(self, f, access):
        a = self.data(f, access)
        self.write(a, 0)
        self.mem[0xFD8] |= Z

    def i_negf(self, f, access):
        a = self.data(f, access)
        self._add(a, 1, 0, self.read(a) ^ 0xFF, 1)

    def i_movwf(self, f, access):
        self.write(self.data(f, access), self.w)

    def _modify(self, f: int, code: int):
        a = self.data(f, code & 1)
        self.rmw = True
        value = self.read(a)
        self.rmw = False
        return a, value, code >> 8

    def i_btg(self, f, code):
        a, value, mask = self._modify(f, code)
        self.write(a, value ^ mask)

    def i_bsf(self, f, code):
        a, value, mask = self._modify(f, code)
        self.write(a, value | mask)

    def i_bcf(self, f, code):
        a, value, mask = self._modify(f, code)
        self.write(a, value & ~mask)

    def i_btfss(self, f, code):
        if self.read(self.data(f, code & 1)) & code >> 8:
            self._skip()

    def i_btfsc(self, f, code):
        if not self.read(self.data(f, code & 1)) & code >> 8:
            self._skip()

    def i_movff(self, source, target):
        value = self.read(self._resolve(source))
        self.pc = (self.pc + 1) % len(self.flash)
        self.cycles += 1
        if target not in (0xFF9, 0xFFD, 0xFFE, 0xFFF):
            self.write(self._resolve(target), value)

    def i_bra(self, offset, _):
        self.pc = (self.pc + offset) % len(self.flash)
        self.cycles += 1

    def i_rcall(self, offset, _):
        self._push(self.pc)
        self.i_bra(offset, 0)

    def i_branch(self, offset, condition):
        bit, want = condition
        if bool(self.mem[0xFD8] & bit) == want:
            self.i_bra(offset, 0)

    def i_goto(self, k, _):
        self.pc = k % len(self.flash)
        self.cycles += 1

    def i_call(self, k, fast):
        self.pc = (self.pc + 1) % len(self.flash)
        self._push(self.pc)
        if fast:
            self._fast = (self.w, self.mem[0xFD8], self.mem[0xFE0])
        self.i_goto(k, 0)

    def i_lfsr(self, n, value):
        self.pc = (self.pc + 1) % len(self.flash)
        self.cycles += 1
        if n < 3:
            self._set_fsr(n, value)

    def _restore(self) -> None:
        self.w, self.mem[0xFD8], self.mem[0xFE0] = self._fast

    def i_return(self, fast, _):
        self.pc = self._pop()
        if self.pc >= len(self.flash):                      # unimplemented memory reads as NOP (DS39631 5.1)
            self._beyond()
        self.cycles += 1
        if fast:
            self._restore()

    def i_retlw(self, k, _):
        self.w = k
        self.i_return(0, 0)

    def i_retfie(self, fast, _):
        self.i_return(fast, 0)
        level = self._levels_active.pop() if self._levels_active else 2 if not self.mem[0xFF2] & 0x80 else 1
        self.mem[0xFF2] |= 0x80 if level == 2 or not self.mem[0xFD0] & 0x80 else 0x40
        self.interrupt_depth -= 1
        self.state[0] = 1

    def i_movlb(self, k, _):
        self.mem[0xFE0] = k

    def _wreg(self, value: int) -> None:
        self.w = value
        self._status(Z | N, self._nz(value))

    def i_movlw(self, k, _):
        self.w = k

    def i_iorlw(self, k, _):
        self._wreg(self.w | k)

    def i_andlw(self, k, _):
        self._wreg(self.w & k)

    def i_xorlw(self, k, _):
        self._wreg(self.w ^ k)

    def i_addlw(self, k, _):
        self._add(self.void, 0, k, self.w)

    def i_sublw(self, k, _):
        self._add(self.void, 0, k, self.w ^ 0xFF, 1)

    def i_push(self, a, b):
        self._push(self.pc)

    def i_pop(self, a, b):
        self._pop()

    def i_daw(self, a, b):
        value, status = self.w, self.mem[0xFD8]
        if value & 15 > 9 or status & DC:
            value += 6
        carry = status & C
        if value >> 4 > 9 or carry:
            value += 0x60
        self.w = value & 0xFF
        self._status(C, carry | (1 if value > 0xFF else 0))

    def i_sleep(self, a, b):
        self._sleep()

    def i_clrwdt(self, a, b):
        self._clear_watchdog()
        self.mem[0xFD0] |= 0x0C

    def i_reset(self, a, b):
        self._later_reset("instruction")

    def i_unknown(self, op, pc):
        self.notes.setdefault("instruction", f"0x{op:04X} at 0x{2 * pc:04X} is not simulated; it was skipped")

    # ---------------------------------------------------------- program memory
    def _table(self, mode: int) -> int:
        """TBLPTR for one access, changed as the instruction says: none, post +, post -, pre +."""
        mem = self.mem
        pointer = mem[0xFF6] | mem[0xFF7] << 8 | mem[0xFF8] << 16
        if mode == 3:
            pointer += 1
        after = pointer + (0, 1, -1, 0)[mode] & 0x3FFFFF
        mem[0xFF6], mem[0xFF7], mem[0xFF8] = after & 0xFF, after >> 8 & 0xFF, after >> 16
        return pointer & 0x3FFFFF

    def i_tblrd(self, mode, _):
        at = self._table(mode)
        if at < 2 * len(self.flash):
            value = self.flash[at >> 1] >> 8 * (at & 1) & 0xFF
        elif 0x300000 <= at < 0x30000E:
            value = self._config.get(at - 0x300000, 0xFF)
        else:
            value = 0xFF if at < 0x3FFFFE else 0
        self.mem[0xFF5] = value
        self.cycles += 1

    def i_tblwt(self, mode, _):
        self._table(mode)
        self.cycles += 1
        self.notes["flash"] = "the program writes program memory (TBLWT); that is not simulated"

    _config: dict = {}

    # -------------------------------------------------------------------- load
    def load_image(self, memory: dict[int, int]) -> None:
        self.flash[:] = [0xFFFF] * self.chip.flash
        self._code = [None] * self.chip.flash
        config, outside = {}, 0
        for address, value in memory.items():
            if address < 2 * self.chip.flash:
                shift = 8 * (address & 1)
                self.flash[address >> 1] = self.flash[address >> 1] & ~(0xFF << shift) | value << shift
            elif 0x300000 <= address < 0x30000E:
                config[address - 0x300000] = value
            elif 0xF00000 <= address < 0xF00000 + self.chip.eeprom:
                self.eeprom[address - 0xF00000] = value
            elif not 0x200000 <= address < 0x200008:
                outside += 1
        if outside:
            from .pic_periph import PicError
            raise PicError(f"the HEX file has {outside} bytes outside the memory of the {self.chip.name}: was it built for another chip?")
        self._config = config
        self.configure(config)

    def registers(self) -> dict[str, int]:
        mem = self.mem
        out = {"PC": 2 * self.pc, "WREG": self.w, "STATUS": mem[0xFD8], "BSR": mem[0xFE0], "STACK": len(self.stack)}
        for n, low in enumerate(_FSR):
            out[f"FSR{n}"] = mem[low] | mem[low + 1] << 8
        out.update(PRODL=mem[0xFF3], PRODH=mem[0xFF4], INTCON=mem[0xFF2], TBLPTR=mem[0xFF6] | mem[0xFF7] << 8 | mem[0xFF8] << 16,
                   CYCLES=self.cycles)
        return out
