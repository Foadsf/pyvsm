"""ARMv7-M Thumb decoder: instruction words -> (closure, size, cycles).

Written from the encodings in the ARMv7-M Architecture Reference Manual (DDI 0403), chapters
A5 (encoding) and A7 (instruction details). `core` provides regs, flags (n z c v), read/write.
"""

from __future__ import annotations

from .block_translate import LOOK
from .thumb_fpu import decode_extra

M = 0xFFFFFFFF


def _signed(value: int, bits: int = 32) -> int:
    return value - (1 << bits) if value >> bits - 1 & 1 else value


def _sext(value: int, bits: int) -> int:
    return _signed(value, bits) & M


def shift(value: int, kind: int, amount: int, carry: int) -> tuple[int, int]:
    """LSL/LSR/ASR/ROR with carry out; amounts 0..255 as for register shifts."""
    if amount == 0:
        return value, carry
    if kind == 0:
        return (value << amount & M, value >> 32 - amount & 1) if amount <= 32 else (0, 0)
    if kind == 1:
        return (value >> amount, value >> amount - 1 & 1) if amount <= 32 else (0, 0)
    if kind == 2:
        amount = min(amount, 32)
        s = _signed(value)
        return s >> amount & M, s >> amount - 1 & 1
    amount &= 31
    if amount:
        value = (value >> amount | value << 32 - amount) & M
    return value, value >> 31


def expand_imm(imm12: int) -> tuple[int, int | None]:
    """ThumbExpandImm_C: (value, carry out or None when the carry is unchanged)."""
    byte = imm12 & 0xFF
    if not imm12 >> 10:
        return {0: byte, 1: byte << 16 | byte, 2: byte << 24 | byte << 8, 3: byte * 0x01010101}[imm12 >> 8], None
    rotation = imm12 >> 7
    value = byte | 0x80
    value = (value >> rotation | value << 32 - rotation) & M
    return value, value >> 31


def decode(core, pc: int, hw: int, hw2: int, in_it: bool) -> tuple:
    from .arm_cortex_m import CortexMFault
    r = core.regs

    def undefined(what: str = "instruction"):
        code = f"{hw:04X} {hw2:04X}" if hw >> 11 in (29, 30, 31) else f"{hw:04X}"
        raise CortexMFault(f"unsupported {what} {code} at 0x{pc:08X}")

    # ------------------------------------------------------------ shared operations
    def nz(value: int) -> None:
        core.n, core.z = value >> 31, int(value == 0)

    def add_carry(a: int, b: int, carry: int, flags: bool) -> int:
        total = a + b + carry
        value = total & M
        if flags:
            core.n, core.z, core.c = value >> 31, int(value == 0), int(total > M)
            core.v = (~(a ^ b) & (a ^ value)) >> 31 & 1
        return value

    def set_reg(rd: int, value: int) -> None:
        if rd == 15:
            r[15] = value & ~1
        elif rd == 13:
            r[13] = value & ~3
        else:
            r[rd] = value

    def reg(n: int) -> int:
        return pc + 4 if n == 15 else r[n]

    def data(op: int, rd: int, rn: int, operand, s: bool):
        """Data processing of the Thumb-32 encodings; operand() -> (value, carry)."""
        logical = {0: lambda a, b: a & b, 1: lambda a, b: a & ~b, 2: lambda a, b: a | b,
                   3: lambda a, b: a | ~b & M, 4: lambda a, b: a ^ b}
        discard = rd == 15 and s
        if op in logical:
            fn = logical[op]
            if rn == 15 and op in (2, 3):               # MOV / MVN
                fn = (lambda a, b: b) if op == 2 else (lambda a, b: ~b & M)

            def run():
                b, carry = operand()
                value = fn(r[rn], b)
                if s:
                    nz(value)
                    core.c = carry
                if not discard:
                    set_reg(rd, value)
            return run
        if op not in (8, 10, 11, 13, 14):
            undefined()

        def arithmetic():
            b = operand()[0]
            a = reg(rn)
            if op == 8:
                value = add_carry(a, b, 0, s)
            elif op == 10:
                value = add_carry(a, b, core.c, s)
            elif op == 11:
                value = add_carry(a, ~b & M, core.c, s)
            elif op == 13:
                value = add_carry(a, ~b & M, 1, s)
            else:
                value = add_carry(~a & M, b, 1, s)
            if not discard:
                set_reg(rd, value)
        return arithmetic

    def load(rt: int, address, size: int, signed: bool = False):
        bits = 8 * size

        def run():
            value = core.read(address() & M, size)
            if signed:
                value = _sext(value, bits)
            if rt == 15:
                core._bx(value)
            else:
                r[rt] = value
        return run

    def store(rt: int, address, size: int):
        return lambda: core.write(address() & M, r[rt], size)

    def load_multiple(rn: int, mask: int, start, writeback):
        """start/writeback are functions of the base; the PC is loaded last."""
        regs = [i for i in range(16) if mask >> i & 1]

        def run():
            base = r[rn]
            addr = start(base)
            values = [core.read(addr + 4 * k & M, 4) for k in range(len(regs))]
            if writeback is not None and not mask >> rn & 1:
                r[rn] = writeback(base) & M
            for i, value in zip(regs, values):
                if i == 15:
                    core._bx(value)
                else:
                    r[i] = value
        return run

    def store_multiple(rn: int, mask: int, start, writeback):
        regs = [i for i in range(16) if mask >> i & 1]

        def run():
            base = r[rn]
            addr = start(base)
            for k, i in enumerate(regs):
                core.write(addr + 4 * k & M, r[i], 4)
            if writeback is not None:
                r[rn] = writeback(base) & M
        return run

    def branch(offset: int):
        target = pc + 4 + offset & M

        def run():
            r[15] = target
        return run

    s16 = not in_it             # the 16-bit data processing instructions set flags outside of IT blocks only

    # ------------------------------------------------------------------ 16 bit
    if hw >> 11 not in (29, 30, 31):
        top = hw >> 11
        rd, rn, rm = hw & 7, hw >> 3 & 7, hw >> 6 & 7
        if top <= 2:                                        # shift by immediate
            amount = hw >> 6 & 31
            kind = top
            amount = amount or (32 if kind else 0)

            def shift_imm():
                value, carry = shift(r[rn], kind, amount, core.c)
                if s16:
                    nz(value)
                    core.c = carry
                r[rd] = value
            return shift_imm, 2, 1
        if top == 3:                                        # add/sub register or imm3
            immediate, subtract = hw >> 10 & 1, hw >> 9 & 1

            def add3():
                b = rm if immediate else r[rm]
                r[rd] = add_carry(r[rn], ~b & M if subtract else b, subtract, s16)
            return add3, 2, 1
        if top <= 7:                                        # MOV/CMP/ADD/SUB imm8
            rdn, imm = hw >> 8 & 7, hw & 0xFF
            if top == 4:
                def mov_imm():
                    r[rdn] = imm
                    if s16:
                        core.n, core.z = 0, int(imm == 0)
                return mov_imm, 2, 1
            if top == 5:
                return _discard(lambda: add_carry(r[rdn], ~imm & M, 1, True)), 2, 1

            def addsub8():
                r[rdn] = add_carry(r[rdn], imm if top == 6 else ~imm & M, int(top == 7), s16)
            return addsub8, 2, 1
        if hw >> 10 == 0x10:                                # register ALU operations
            op, rm = hw >> 6 & 15, rn
            if op in (2, 3, 4, 7):
                kind = {2: 0, 3: 1, 4: 2, 7: 3}[op]

                def shift_reg():
                    value, carry = shift(r[rd], kind, r[rm] & 0xFF, core.c)
                    if s16:
                        nz(value)
                        core.c = carry
                    r[rd] = value
                return shift_reg, 2, 1
            if op in (5, 6, 9, 10, 11):
                def arith():
                    a, b = r[rd], r[rm]
                    if op == 5:
                        r[rd] = add_carry(a, b, core.c, s16)
                    elif op == 6:
                        r[rd] = add_carry(a, ~b & M, core.c, s16)
                    elif op == 9:
                        r[rd] = add_carry(~b & M, 0, 1, s16)
                    elif op == 10:
                        add_carry(a, ~b & M, 1, True)
                    else:
                        add_carry(a, b, 0, True)
                return arith, 2, 1
            fn = {0: lambda a, b: a & b, 1: lambda a, b: a ^ b, 8: lambda a, b: a & b, 12: lambda a, b: a | b,
                  13: lambda a, b: a * b & M, 14: lambda a, b: a & ~b, 15: lambda a, b: ~b & M}[op]

            def logic():
                value = fn(r[rd], r[rm])
                if s16 or op == 8:
                    nz(value)
                if op != 8:
                    r[rd] = value
            return logic, 2, 1
        if hw >> 10 == 0x11:                                # high registers, BX/BLX
            op, rm = hw >> 8 & 3, hw >> 3 & 15
            rdn = hw & 7 | hw >> 4 & 8
            if op == 0:
                return (lambda: set_reg(rdn, reg(rdn) + reg(rm) & M)), 2, 1
            if op == 1:
                return _discard(lambda: add_carry(reg(rdn), ~reg(rm) & M, 1, True)), 2, 1
            if op == 2:
                return (lambda: set_reg(rdn, reg(rm))), 2, 1

            def bx():
                target = reg(rm)
                if hw & 0x80:
                    r[14] = pc + 2 | 1
                core._bx(target)
            return bx, 2, 3
        if top == 9:                                        # LDR literal
            return load(hw >> 8 & 7, lambda a=(pc + 4 & ~3) + 4 * (hw & 0xFF): a, 4), 2, 2
        if hw >> 12 == 5:                                   # load/store register offset
            op = hw >> 9 & 7
            address = lambda: r[rn] + r[rm]
            size, signed = {0: (4, 0), 1: (2, 0), 2: (1, 0), 3: (1, 1), 4: (4, 0), 5: (2, 0), 6: (1, 0), 7: (2, 1)}[op]
            return (store(rd, address, size) if op < 3 else load(rd, address, size, bool(signed))), 2, 2
        if 12 <= top <= 17:                                 # load/store imm5
            size = {12: 4, 13: 4, 14: 1, 15: 1, 16: 2, 17: 2}[top]
            offset = (hw >> 6 & 31) * size
            address = lambda: r[rn] + offset
            return (load if top & 1 else store)(rd, address, size), 2, 2
        if top in (18, 19):                                 # SP relative
            offset = 4 * (hw & 0xFF)
            address = lambda: r[13] + offset
            return (load if top & 1 else store)(hw >> 8 & 7, address, 4), 2, 2
        if top in (20, 21):                                 # ADR / ADD Rd,SP
            rt, offset = hw >> 8 & 7, 4 * (hw & 0xFF)
            base = pc + 4 & ~3

            def address_of():
                r[rt] = (base if top == 20 else r[13]) + offset & M
            return address_of, 2, 1
        if top in (24, 25):                                 # STM / LDM
            rb, mask = hw >> 8 & 7, hw & 0xFF
            size = 4 * bin(mask).count("1")
            multiple = load_multiple if top == 25 else store_multiple
            return multiple(rb, mask, lambda b: b, lambda b: b + size), 2, 1 + size // 4
        if top in (26, 27) and hw >> 8 & 15 < 14:           # conditional branch
            cond, target = hw >> 8 & 15, pc + 4 + _signed(hw & 0xFF, 8) * 2 & M

            def bcond():
                if core._cond(cond):
                    r[15] = target
                    core.cycles += 1
            return bcond, 2, 1
        if hw >> 8 == 0xDF:
            def svc():
                core.pending.add(11)
                core._dirty = LOOK
            return svc, 2, 1
        if top == 28:
            return branch(_signed(hw & 0x7FF, 11) * 2), 2, 2
        if hw >> 12 == 11:                                  # miscellaneous
            if hw >> 8 == 0xB0:
                delta = 4 * (hw & 0x7F) * (-1 if hw & 0x80 else 1)

                def add_sp():
                    r[13] = r[13] + delta & M
                return add_sp, 2, 1
            if hw & 0x0500 == 0x0100:                       # CBZ / CBNZ
                target, nonzero = pc + 4 + ((hw >> 3 & 31) | (hw >> 4 & 32)) * 2, hw >> 11 & 1

                def cbz():
                    if (r[rd] != 0) == bool(nonzero):
                        r[15] = target
                        core.cycles += 1
                return cbz, 2, 1
            if hw >> 9 == 0x5A or hw >> 9 == 0x5E:          # PUSH / POP
                pop = hw >> 11 & 1
                mask = hw & 0xFF | (hw >> 8 & 1) << (15 if pop else 14)
                size = 4 * bin(mask).count("1")
                if pop:
                    return load_multiple(13, mask, lambda b: b, lambda b: b + size), 2, 1 + size // 4
                return store_multiple(13, mask, lambda b: b - size, lambda b: b - size), 2, 1 + size // 4
            if hw >> 8 == 0xB2:
                op = hw >> 6 & 3
                extend = (lambda v: _sext(v & 0xFFFF, 16), lambda v: _sext(v & 0xFF, 8),
                          lambda v: v & 0xFFFF, lambda v: v & 0xFF)[op]
                return (lambda: r.__setitem__(rd, extend(r[rn]))), 2, 1
            if hw >> 8 == 0xBA and hw >> 6 & 3 != 2:
                fn = _REVERSE[hw >> 6 & 3]
                return (lambda: r.__setitem__(rd, fn(r[rn]))), 2, 1
            if hw & 0xFFE8 == 0xB660:                       # CPS
                def cps():
                    if hw & 2:
                        core.primask = hw >> 4 & 1
                    if hw & 1:
                        core.faultmask = hw >> 4 & 1
                    core._dirty = LOOK
                return cps, 2, 1
            if hw >> 8 == 0xBE:
                undefined("breakpoint (BKPT)")
            if hw >> 8 == 0xBF:
                if hw & 15:
                    def it():
                        core.it = hw & 0xFF
                    return it, 2, 1
                return _hint(core, hw >> 4 & 15), 2, 1
        undefined()

    # ------------------------------------------------------------------ 32 bit
    if core.m3 and _needs_m4(hw, hw2):
        undefined("floating point / coprocessor instruction: the Cortex-M3 has no FPU" if hw & 0xEC00 == 0xEC00 else
                  "instruction of the DSP extension, which the Cortex-M3 does not have")
    extra = decode_extra(core, pc, hw, hw2, undefined)      # floating point and DSP
    if extra is not None:
        return extra
    rn, rd, rm = hw & 15, hw2 >> 8 & 15, hw2 & 15
    rt = hw2 >> 12
    s = bool(hw >> 4 & 1)
    group = hw >> 11
    if group == 29:
        if hw >> 10 & 1:
            undefined("floating point / coprocessor instruction")
        if hw >> 9 & 1:                                     # shifted register
            kind, amount = hw2 >> 4 & 3, (hw2 >> 10 & 0x1C) | (hw2 >> 6 & 3)
            rrx = kind == 3 and amount == 0
            amount = amount or (32 if kind in (1, 2) else 0)
            if hw >> 5 & 15 == 6:
                undefined("instruction (PKH)") if hw2 & 0x10 else None
                top_half = hw2 >> 5 & 1

                def pkh():
                    operand = shift(r[rm], 2 if top_half else 0, amount, 0)[0]
                    r[rd] = r[rn] & 0xFFFF0000 | operand & 0xFFFF if top_half else operand & 0xFFFF0000 | r[rn] & 0xFFFF
                return pkh, 4, 1

            def operand():
                if rrx:
                    return core.c << 31 | r[rm] >> 1, r[rm] & 1
                return shift(r[rm], kind, amount, core.c)
            return data(hw >> 5 & 15, rd, rn, operand, s), 4, 1
        if not hw >> 6 & 1:                                 # LDM / STM
            down = hw >> 7 & 3 == 2
            writeback = hw >> 5 & 1
            size = 4 * bin(hw2).count("1")
            start = (lambda b: b - size) if down else (lambda b: b)
            after = ((lambda b: b - size) if down else (lambda b: b + size)) if writeback else None
            return (load_multiple if s else store_multiple)(rn, hw2, start, after), 4, 1 + size // 4
        p, u, w = hw >> 8 & 1, hw >> 7 & 1, hw >> 5 & 1
        if not p and not w:                                 # exclusive access, table branch
            if hw & 0xFFF0 == 0xE8D0 and hw2 >> 5 == 0x780:
                half = hw2 >> 4 & 1

                def table_branch():
                    base = reg(rn)
                    entry = core.read(base + (r[rm] << half) & M, 1 + half)
                    r[15] = pc + 4 + 2 * entry
                return table_branch, 4, 3
            if not u:
                offset = 4 * (hw2 & 0xFF)
                size, status = 4, rd
            else:
                offset = 0
                size, status = {4: 1, 5: 2}.get(hw2 >> 4 & 15, 0), rm
                if not size:
                    undefined()

            def ldrex():
                core.monitor = r[rn] + offset & M
                r[rt] = core.read(core.monitor, size)

            def strex():
                ok = core.monitor == (r[rn] + offset & M)
                if ok:
                    core.write(core.monitor, r[rt], size)
                core.monitor = None
                r[status] = 0 if ok else 1
            return (ldrex if s else strex), 4, 2
        offset = 4 * (hw2 & 0xFF) * (1 if u else -1)
        rt2 = rd

        def dual():
            base = pc + 4 & ~3 if rn == 15 else r[rn]
            addr = base + offset if p else base
            if s:
                low, high = core.read(addr & M, 4), core.read(addr + 4 & M, 4)
                r[rt], r[rt2] = low, high
            else:
                core.write(addr & M, r[rt], 4)
                core.write(addr + 4 & M, r[rt2], 4)
            if w:
                r[rn] = base + offset & M
        return dual, 4, 3

    if group == 30:
        if hw2 >> 15:                                       # branches and system
            sign, j1, j2 = hw >> 10 & 1, hw2 >> 13 & 1, hw2 >> 11 & 1
            if hw2 >> 12 & 1:                               # B.W (T4) / BL
                i1, i2 = 1 - (j1 ^ sign), 1 - (j2 ^ sign)
                offset = _signed(sign << 24 | i1 << 23 | i2 << 22 | (hw & 0x3FF) << 12 | (hw2 & 0x7FF) << 1, 25)
                if not hw2 >> 14 & 1:
                    return branch(offset), 4, 2
                target, link = pc + 4 + offset & M, pc + 4 | 1

                def bl():
                    r[14], r[15] = link, target
                return bl, 4, 3
            if hw2 >> 14 & 1:
                undefined("BLX to ARM state")
            cond = hw >> 6 & 15
            if cond < 14:
                target = pc + 4 + _signed(sign << 20 | j2 << 19 | j1 << 18 | (hw & 0x3F) << 12 | (hw2 & 0x7FF) << 1, 21) & M

                def bcond_wide():
                    if core._cond(cond):
                        r[15] = target
                        core.cycles += 1
                return bcond_wide, 4, 1
            op = hw >> 4 & 0x7F
            if op in (0x38, 0x39):
                return _msr(core, rn, hw2 & 0xFF, undefined, hw2 >> 10 & 3), 4, 2
            if op in (0x3E, 0x3F):
                return _mrs(core, rd, hw2 & 0xFF, undefined), 4, 2
            if op == 0x3A and not hw2 & 0xFF >= 5:
                return _hint(core, hw2 & 0xFF), 4, 1
            if op == 0x3B:                                  # CLREX, DSB, DMB, ISB
                def barrier():
                    if hw2 >> 4 & 15 == 2:
                        core.monitor = None
                return barrier, 4, 1
            undefined()
        imm12 = (hw >> 10 & 1) << 11 | (hw2 >> 12 & 7) << 8 | hw2 & 0xFF
        if not hw >> 9 & 1:                                 # modified immediate
            value, carry = expand_imm(imm12)
            return data(hw >> 5 & 15, rd, rn, lambda: (value, core.c if carry is None else carry), s), 4, 1
        op = hw >> 4 & 31
        if op in (0, 10):                                   # ADDW / SUBW / ADR.W
            delta = imm12 if op == 0 else -imm12

            def add_wide():
                set_reg(rd, (pc + 4 & ~3 if rn == 15 else r[rn]) + delta & M)
            return add_wide, 4, 1
        if op in (4, 12):
            imm16 = rn << 12 | imm12
            if op == 4:
                return (lambda: r.__setitem__(rd, imm16)), 4, 1
            return (lambda: r.__setitem__(rd, r[rd] & 0xFFFF | imm16 << 16)), 4, 1
        lsb, last = (hw2 >> 10 & 0x1C) | (hw2 >> 6 & 3), hw2 & 31
        if op in (16, 18, 24, 26):                          # SSAT / USAT
            signed_sat = op < 24
            kind = 2 if op & 2 else 0

            low, high = (-(1 << last), (1 << last) - 1) if signed_sat else (0, (1 << last) - 1)

            def saturate():
                value = _signed(shift(r[rn], kind, lsb, 0)[0])
                clipped = min(max(value, low), high)
                if clipped != value:
                    core.q = 1
                r[rd] = clipped & M
            return saturate, 4, 1
        if op in (20, 28):                                  # SBFX / UBFX
            width, signed = last + 1, op == 20

            def extract():
                value = r[rn] >> lsb & (1 << width) - 1
                r[rd] = _sext(value, width) if signed else value
            return extract, 4, 1
        if op == 22:                                        # BFI / BFC
            mask = (1 << last + 1) - (1 << lsb)

            def insert():
                source = 0 if rn == 15 else r[rn] << lsb
                r[rd] = r[rd] & ~mask | source & mask
            return insert, 4, 1
        undefined()

    # group 31
    if hw >> 9 & 3 == 0:                                    # single load/store
        size_code, is_load, signed = hw >> 5 & 3, hw >> 4 & 1, bool(hw >> 8 & 1)
        if size_code == 3 or signed and size_code == 2:
            undefined()
        size = 1 << size_code
        if is_load and rt == 15 and size < 4:
            return (lambda: None), 4, 1                     # PLD / PLI
        make = (lambda address: load(rt, address, size, signed)) if is_load else (lambda address: store(rt, address, size))
        if rn == 15:
            if not is_load:
                undefined()
            literal = (pc + 4 & ~3) + (hw2 & 0xFFF) * (1 if hw >> 7 & 1 else -1)
            return make(lambda: literal), 4, 2
        if hw >> 7 & 1:
            offset = hw2 & 0xFFF
            return make(lambda: r[rn] + offset), 4, 2
        if not hw2 >> 11 & 1:
            if hw2 >> 6 & 31:
                undefined()
            amount = hw2 >> 4 & 3
            return make(lambda: r[rn] + (r[rm] << amount)), 4, 2
        p, u, w = hw2 >> 10 & 1, hw2 >> 9 & 1, hw2 >> 8 & 1
        offset = (hw2 & 0xFF) * (1 if u else -1)
        if p and not w:
            return make(lambda: r[rn] + offset), 4, 2

        def indexed():
            base = r[rn]
            address = base + offset if p else base
            if is_load:
                value = core.read(address & M, size)
                r[rn] = base + offset & M
                if rt == 15:
                    core._bx(value)
                else:
                    r[rt] = _sext(value, 8 * size) if signed else value
            else:
                core.write(address & M, r[rt], size)
                r[rn] = base + offset & M
        return indexed, 4, 2
    if hw >> 8 == 0xFA:                                     # register data processing
        op, op2 = hw >> 4 & 15, hw2 >> 4 & 15
        if op2 == 0 and op < 8:
            kind = op >> 1

            def shift_wide():
                value, carry = shift(r[rn], kind, r[rm] & 0xFF, core.c)
                if s:
                    nz(value)
                    core.c = carry
                r[rd] = value
            return shift_wide, 4, 1
        if op2 & 8 and op < 6:                              # (S|U)XT(A)(B|H)
            rotation, bits, signed = 8 * (op2 & 3), {0: 16, 1: 16, 4: 8, 5: 8}.get(op, 0), not op & 1


            def extend_add():
                value = shift(r[rm], 3, rotation, 0)[0] & (1 << bits) - 1
                value = _sext(value, bits) if signed else value
                r[rd] = value if rn == 15 else r[rn] + value & M
            return extend_add, 4, 1
        if op == 9 and op2 & 0xC == 8:
            fn = {0: _REVERSE[0], 1: _REVERSE[1], 2: lambda v: int(f"{v:032b}"[::-1], 2), 3: _REVERSE[3]}[op2 & 3]
            return (lambda: r.__setitem__(rd, fn(r[rm]))), 4, 1
        if op == 11 and op2 == 8:
            return (lambda: r.__setitem__(rd, 32 - r[rm].bit_length())), 4, 1
        undefined("instruction (parallel / saturating arithmetic)")
    if hw >> 7 == 0x1F6:                                    # 32-bit multiply
        op, op2, ra = hw >> 4 & 7, hw2 >> 4 & 15, rt
        if op == 0 and op2 < 2:
            def mla():
                product = r[rn] * r[rm]
                r[rd] = (r[ra] - product if op2 else product + (0 if ra == 15 else r[ra])) & M
            return mla, 4, 1 if ra == 15 else 2

        if op == 5 and op2 < 2:                             # SMMUL / SMMLA
            def smmul():
                total = _signed(r[rn]) * _signed(r[rm]) + (0 if ra == 15 else r[ra] << 32) + (1 << 31 if op2 else 0)
                r[rd] = total >> 32 & M
            return smmul, 4, 1
        undefined("instruction (DSP multiply)")
    if hw >> 7 == 0x1F7:                                    # long multiply, divide
        op, op2 = hw >> 4 & 7, hw2 >> 4 & 15
        if op in (1, 3) and op2 == 15:
            signed = op == 1

            def divide():
                a, b = r[rn], r[rm]
                if not b:
                    r[rd] = 0
                elif signed:
                    a, b = _signed(a), _signed(b)
                    quotient = abs(a) // abs(b)
                    r[rd] = (quotient if (a < 0) == (b < 0) else -quotient) & M
                else:
                    r[rd] = a // b
            return divide, 4, 6
        if op in (0, 2, 4, 6) and op2 == 0 or op == 6 and op2 == 6:
            signed, accumulate = op in (0, 4), op >= 4
            umaal = op2 == 6

            def long_multiply():
                a, b = (_signed(r[rn]), _signed(r[rm])) if signed else (r[rn], r[rm])
                total = a * b
                if umaal:
                    total += r[rt] + r[rd]
                elif accumulate:
                    total += r[rd] << 32 | r[rt]
                r[rt], r[rd] = total & M, total >> 32 & M
            return long_multiply, 4, 1
        undefined()
    undefined("floating point / coprocessor instruction" if hw >> 10 & 1 else "instruction")


def _needs_m4(hw: int, hw2: int) -> bool:
    """A 32-bit instruction that a Cortex-M3 does not have: floating point, coprocessor or DSP extension."""
    if hw & 0xEC00 == 0xEC00:
        return True
    if hw & 0xFFE0 == 0xEAC0:                               # PKH
        return True
    if hw & 0xFFF0 in (0xF320, 0xF3A0) and not hw2 & 0xF0F0:       # SSAT16, USAT16
        return True
    op, op2 = hw >> 4 & 15, hw2 >> 4 & 15
    if hw >> 8 == 0xFA:                                     # left: shifts, extensions without addition, reversals, CLZ
        return not (op < 8 and not op2 or op in (0, 1, 4, 5) and op2 >= 8 and hw & 15 == 15 or op == 9 and 8 <= op2 < 12
                    or op == 11 and op2 == 8)
    if hw >> 7 == 0x1F6:                                    # left: MUL, MLA, MLS
        return op & 7 != 0 or op2 > 1
    if hw >> 7 == 0x1F7:                                    # left: divisions and long multiplications of whole words
        return (op & 7, op2) not in ((0, 0), (1, 15), (2, 0), (3, 15), (4, 0), (6, 0))
    return False


_REVERSE = {
    0: lambda v: int.from_bytes(v.to_bytes(4, "little"), "big"),
    1: lambda v: (v & 0x00FF00FF) << 8 | v >> 8 & 0x00FF00FF,
    3: lambda v: _sext((v & 0xFF) << 8 | v >> 8 & 0xFF, 16),
}


def _discard(fn):
    def run():
        fn()
    return run


def _hint(core, kind: int):
    if kind in (2, 3):                                      # WFE / WFI
        def wait():
            if kind == 2 and core._event:
                core._event = False
            else:
                core.waiting = True
            core._dirty = LOOK
        return wait
    if kind == 4:
        def sev():
            core._event = True
        return sev
    return lambda: None


def _mrs(core, rd: int, special: int, undefined):
    getters = {8: lambda: core.other_sp if core.control & 2 else core.regs[13],
               9: lambda: core.regs[13] if core.control & 2 else core.other_sp,
               16: lambda: core.primask, 17: lambda: core.basepri, 18: lambda: core.basepri,
               19: lambda: core.faultmask, 20: lambda: core.control}
    if special < 8:
        return lambda: core.regs.__setitem__(rd, core.xpsr & (0xF80F0000 if special < 4 else 0) | (core.ipsr if special & 1 else 0))
    if special not in getters:
        undefined("special register")
    return lambda: core.regs.__setitem__(rd, getters[special]())


def _msr(core, rn: int, special: int, undefined, mask: int):
    if special not in (*range(4), 8, 9, 16, 17, 18, 19, 20):
        undefined("special register")

    def run():
        value = core.regs[rn]
        if special < 4:
            if mask & 2:
                core.n, core.z, core.c, core.v, core.q = (value >> b & 1 for b in (31, 30, 29, 28, 27))
            if mask & 1 and not core.m3:
                core.ge = value >> 16 & 15
        elif special in (8, 9):
            if (special == 9) == bool(core.control & 2):
                core.regs[13] = value & ~3
            else:
                core.other_sp = value & ~3
        elif special == 16:
            core.primask = value & 1
        elif special == 17 or special == 18 and value & 0xF0 and (not core.basepri or value & 0xF0 < core.basepri):
            core.basepri = value & 0xF0
        elif special == 19:
            core.faultmask = value & 1
        elif special == 20:
            if not core.active and (value ^ core.control) & 2:
                core.regs[13], core.other_sp = core.other_sp, core.regs[13]
                core.control = core.control & ~2 | value & 2
            core.control = core.control & ~5 | value & (1 if core.m3 else 5)
        core._dirty = LOOK
    return run
