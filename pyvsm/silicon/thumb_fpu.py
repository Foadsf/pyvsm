"""Cortex-M4 additions to the ARMv7-M decoder: the FPv4-SP floating-point unit and the DSP extension.

Written from the ARMv7-M Architecture Reference Manual (DDI 0403), chapters A5 to A7. `decode_extra`
returns (closure, size, cycles) like `thumb_decode.decode`, or None for an instruction that is not one
of these. The 32 single registers are kept as bit patterns in `core.s`.

Python calculates in double precision. For + - * / and the square root, rounding that to single precision
gives the correctly rounded result; the fused multiply-add rounds its sum to odd first. FPSCR gets the
flags for an invalid operation, a division by zero and an overflow, not those for inexact results and
underflow. Arithmetic rounds to nearest whatever FPSCR asks for; conversions to integers obey it.
"""

from __future__ import annotations

import math
import struct

M = 0xFFFFFFFF
DEFAULT_NAN, INFINITY, SIGN, QUIET = 0x7FC00000, 0x7F800000, 0x80000000, 0x00400000
IOC, DZC, OFC = 1, 2, 4                                 # flags in FPSCR
_FLOAT, _WORD = struct.Struct("<f"), struct.Struct("<I")


def _signed(value: int, bits: int = 32) -> int:
    return value - (1 << bits) if value >> bits - 1 & 1 else value


def to_float(bits: int) -> float:
    return _FLOAT.unpack(_WORD.pack(bits))[0]


def is_nan(bits: int) -> bool:
    return bits & 0x7FFFFFFF > INFINITY


class FloatingPoint:
    """Arithmetic on bit patterns with the special cases of the manual (FPAdd, FPMul, ...)."""

    def __init__(self, core) -> None:
        self.core = core

    def flag(self, bit: int) -> None:
        self.core.fpscr |= bit

    def flush(self, bits: int) -> int:
        """FPSCR.FZ: numbers too small for a full mantissa count as zero."""
        return bits & SIGN if self.core.fpscr >> 24 & 1 and not bits & INFINITY else bits

    def round(self, value: float) -> int:
        try:
            return self.flush(_WORD.unpack(_FLOAT.pack(value))[0])
        except OverflowError:
            self.flag(OFC)
            return SIGN | INFINITY if value < 0 else INFINITY

    def nan(self, *operands: int) -> int:
        """The NaN that an operation passes on: the first signalling one, else the first quiet one."""
        nans = [b for b in operands if is_nan(b)]
        signalling = [b for b in nans if not b & QUIET]
        if signalling:
            self.flag(IOC)
        if self.core.fpscr >> 25 & 1:                   # FPSCR.DN
            return DEFAULT_NAN
        return (signalling or nans)[0] | QUIET

    def invalid(self) -> int:
        self.flag(IOC)
        return DEFAULT_NAN

    def add(self, a: int, b: int) -> int:
        a, b = self.flush(a), self.flush(b)
        if is_nan(a) or is_nan(b):
            return self.nan(a, b)
        if a & 0x7FFFFFFF == b & 0x7FFFFFFF == INFINITY and a != b:
            return self.invalid()
        return self.round(to_float(a) + to_float(b))

    def sub(self, a: int, b: int) -> int:
        return self.nan(a, b) if is_nan(a) or is_nan(b) else self.add(a, b ^ SIGN)

    def mul(self, a: int, b: int) -> int:
        a, b = self.flush(a), self.flush(b)
        if is_nan(a) or is_nan(b):
            return self.nan(a, b)
        x, y = to_float(a), to_float(b)
        if math.isinf(x) and not y or math.isinf(y) and not x:
            return self.invalid()
        return self.round(x * y)

    def div(self, a: int, b: int) -> int:
        a, b = self.flush(a), self.flush(b)
        if is_nan(a) or is_nan(b):
            return self.nan(a, b)
        x, y = to_float(a), to_float(b)
        if math.isinf(x) and math.isinf(y) or not x and not y:
            return self.invalid()
        if not y:
            if not math.isinf(x):
                self.flag(DZC)
            return (a ^ b) & SIGN | INFINITY
        return self.round(x / y)

    def sqrt(self, a: int) -> int:
        a = self.flush(a)
        if is_nan(a):
            return self.nan(a)
        if a & SIGN and a != SIGN:
            return self.invalid()
        return self.round(math.sqrt(to_float(a))) if a != SIGN else a

    def fused(self, d: int, n: int, m: int) -> int:
        """d + n * m, rounded once."""
        d, n, m = self.flush(d), self.flush(n), self.flush(m)
        x, y, z = to_float(n), to_float(m), to_float(d)
        undefined = math.isinf(x) and not y or math.isinf(y) and not x
        if is_nan(d) or is_nan(n) or is_nan(m):
            if undefined and is_nan(d) and d & QUIET:
                return self.invalid()
            return self.nan(d, n, m)
        if undefined or math.isinf(z) and (math.isinf(x) or math.isinf(y)) and (x * y > 0) != (z > 0):
            return self.invalid()
        product = x * y                                 # exact: 48 bits
        total = product + z
        if math.isfinite(total) and total:
            # What the sum lost decides ties: make the last bit odd, so that one rounding is left.
            part = total - product
            lost = (product - (total - part)) + (z - part)
            if lost:
                raw = struct.unpack("<q", struct.pack("<d", total))[0]
                if not raw & 1:
                    raw += 1 if (lost > 0) == (total > 0) else -1
                    total = struct.unpack("<d", struct.pack("<q", raw))[0]
        return self.round(total)

    def compare(self, a: int, b: int, signalling: bool) -> None:
        a, b, core = self.flush(a), self.flush(b), self.core
        if is_nan(a) or is_nan(b):
            if signalling or any(is_nan(x) and not x & QUIET for x in (a, b)):
                self.flag(IOC)
            flags = 0b0011
        else:
            x, y = to_float(a), to_float(b)
            flags = 0b0110 if x == y else 0b1000 if x < y else 0b0010
        core.fpscr = core.fpscr & 0x0FFFFFFF | flags << 28

    def to_integer(self, a: int, signed: bool, to_zero: bool, fraction: int = 0, size: int = 32) -> int:
        a = self.flush(a)
        low, high = (-(1 << size - 1), (1 << size - 1) - 1) if signed else (0, (1 << size) - 1)
        if is_nan(a):
            self.flag(IOC)
            return 0
        x = to_float(a)
        if math.isinf(x):
            value = high + 1 if x > 0 else low - 1
        else:
            x *= 1 << fraction                          # exact in double precision
            mode = 3 if to_zero else self.core.fpscr >> 22 & 3
            value = (round, math.ceil, math.floor, math.trunc)[mode](x)
        if not low <= value <= high:
            self.flag(IOC)
            value = low if value < low else high
        return value & M

    def half_to_single(self, half: int) -> int:
        sign, exponent, mantissa = (half & 0x8000) << 16, half >> 10 & 31, half & 0x3FF
        if exponent == 31 and not self.core.fpscr >> 26 & 1:            # FPSCR.AHP: no infinities
            if not mantissa:
                return sign | INFINITY
            return self.nan(sign | INFINITY | mantissa << 13)
        value = math.ldexp(mantissa + (1024 if exponent else 0), max(exponent, 1) - 25)
        return sign | _WORD.unpack(_FLOAT.pack(value))[0]

    def single_to_half(self, a: int) -> int:
        a, sign, alternative = self.flush(a), a >> 16 & 0x8000, self.core.fpscr >> 26 & 1
        if is_nan(a):
            if alternative:
                self.flag(IOC)
                return sign
            a = self.nan(a)
            return a >> 16 & 0x8000 | 0x7C00 | a >> 13 & 0x3FF
        x = abs(to_float(a))
        if alternative:
            if x >= 131008 + 32:                        # also infinity, which this format does not have
                self.flag(IOC)
                return sign | 0x7FFF
        elif x >= 65520:                                # rounds to more than the largest number
            if not math.isinf(x):
                self.flag(OFC)
            return sign | 0x7C00
        if not x:
            return sign
        exponent = max(math.frexp(x)[1] - 1, -14)
        units = round(math.ldexp(x, 10 - exponent))     # ties to even; a carry moves into the exponent
        return sign | units + (exponent + 14 << 10)


def _immediate(imm8: int) -> int:
    """VFPExpandImm: the numbers that a VMOV can hold."""
    return (imm8 >> 7) << 31 | (0b011111 if imm8 >> 6 & 1 else 0b100000) << 25 | (imm8 & 0x3F) << 19


def _fpu(core, pc: int, hw: int, hw2: int, undefined):
    from .arm_cortex_m import CortexMFault
    if core.scs.get(0xE000ED88, 0) >> 20 & 15 != 15:
        raise CortexMFault(f"floating point instruction at 0x{pc:08X}, but the firmware has not enabled the unit (CPACR)")
    s, r, fp = core.s, core.regs, core.fp
    double = hw2 >> 8 & 1
    d, n, m = (hw2 >> 12) << 1 | hw >> 6 & 1, (hw & 15) << 1 | hw2 >> 7 & 1, (hw2 & 15) << 1 | hw2 >> 5 & 1
    dd, dm = (hw >> 6 & 1) << 4 | hw2 >> 12, (hw2 >> 5 & 1) << 4 | hw2 & 15
    rt, rn = hw2 >> 12, hw & 15

    def used(fn):
        """The first use marks the context, so that an interrupt saves it."""
        def run():
            if core.fpccr >> 31:
                core.control |= 4
            fn()
        return run

    def pair(number: int) -> int:                       # the first single of a double register
        if number > 15:
            undefined("double register above D15")
        return 2 * number

    if hw >> 8 == 0xEE and hw2 >> 4 & 1:                # one register to or from the CPU
        op, load = hw >> 5 & 7, hw >> 4 & 1
        if op == 7 and rn == 1 and not double:          # VMRS / VMSR
            if not load:
                return used(lambda: setattr(core, "fpscr", r[rt] & 0xF7C0009F)), 4, 1
            if rt == 15:
                def flags():
                    core.n, core.z, core.c, core.v = (core.fpscr >> b & 1 for b in (31, 30, 29, 28))
                return used(flags), 4, 1
            return used(lambda: r.__setitem__(rt, core.fpscr)), 4, 1
        if double and op in (0, 1):                     # one half of a double register
            index = pair((hw2 >> 7 & 1) << 4 | rn) + op
        elif not double and op == 0:
            index = n
        else:
            undefined("floating point instruction")
        if load:
            return used(lambda: r.__setitem__(rt, s[index])), 4, 1
        return used(lambda: s.__setitem__(index, r[rt])), 4, 1

    if hw >> 8 == 0xEE:                                 # data processing
        if double:
            undefined("double precision instruction")
        op, low = hw >> 4 & 0b1011, hw2 >> 6 & 1
        binary = {(2, 0): fp.mul, (3, 0): fp.add, (3, 1): fp.sub, (8, 0): fp.div}.get((op, low))
        if binary:
            return used(lambda: s.__setitem__(d, binary(s[n], s[m]))), 4, 14 if op == 8 else 1
        if op == 2:                                     # VNMUL
            return used(lambda: s.__setitem__(d, fp.mul(s[n], s[m]) ^ SIGN)), 4, 1
        if op in (0, 1):                                # VMLA, VMLS, VNMLS, VNMLA: rounds twice
            minus_d, minus_product = SIGN if op else 0, SIGN if low else 0
            return used(lambda: s.__setitem__(d, fp.add(s[d] ^ minus_d, fp.mul(s[n], s[m]) ^ minus_product))), 4, 3
        if op in (9, 10):                               # VFMA, VFMS, VFNMS, VFNMA: rounds once
            minus_d, minus_n = SIGN if op == 9 else 0, SIGN if low else 0
            return used(lambda: s.__setitem__(d, fp.fused(s[d] ^ minus_d, s[n] ^ minus_n, s[m]))), 4, 3
        if op != 11:
            undefined("floating point instruction")
        if not low:
            constant = _immediate((hw & 15) << 4 | hw2 & 15)
            return used(lambda: s.__setitem__(d, constant)), 4, 1
        kind, top = hw & 15, hw2 >> 7 & 1
        if kind in (0, 1):
            unary = {(0, 0): lambda a: a, (0, 1): lambda a: a & 0x7FFFFFFF, (1, 0): lambda a: a ^ SIGN, (1, 1): fp.sqrt}[kind, top]
            return used(lambda: s.__setitem__(d, unary(s[m]))), 4, 14 if kind and top else 1
        if kind == 2:                                   # VCVTB / VCVTT from half precision
            return used(lambda: s.__setitem__(d, fp.half_to_single(s[m] >> 16 * top & 0xFFFF))), 4, 1
        if kind == 3:
            return used(lambda: s.__setitem__(d, s[d] & 0xFFFF0000 >> 16 * top | fp.single_to_half(s[m]) << 16 * top)), 4, 1
        if kind in (4, 5):                              # VCMP, VCMPE
            return used(lambda: fp.compare(s[d], 0 if kind == 5 else s[m], bool(top))), 4, 1
        if kind == 8:
            return used(lambda: s.__setitem__(d, fp.round(float(_signed(s[m]) if top else s[m])))), 4, 1
        if kind in (12, 13):
            return used(lambda: s.__setitem__(d, fp.to_integer(s[m], kind == 13, bool(top)))), 4, 1
        if kind in (10, 11, 14, 15):                    # fixed point
            signed, size = not kind & 1, 32 if top else 16
            fraction = size - m
            if fraction < 0:
                undefined("floating point instruction")
            if kind < 12:
                def from_fixed():
                    value = s[d] & (1 << size) - 1
                    s[d] = fp.round((_signed(value, size) if signed else value) / (1 << fraction))
                return used(from_fixed), 4, 1
            return used(lambda: s.__setitem__(d, fp.to_integer(s[d], signed, True, fraction, size))), 4, 1
        undefined("floating point instruction")

    if hw & 0xFFE0 == 0xEC40:                           # two registers to or from the CPU
        first = pair(dm) if double else m
        if first == 31 or not hw2 >> 4 & 1:
            undefined("floating point instruction")

        def two():
            if hw >> 4 & 1:
                r[rt], r[rn] = s[first], s[first + 1]
            else:
                s[first], s[first + 1] = r[rt], r[rn]
        return used(two), 4, 2

    # load and store
    p, u, w, load = hw >> 8 & 1, hw >> 7 & 1, hw >> 5 & 1, hw >> 4 & 1
    first, words = pair(dd) if double else d, hw2 & 0xFF
    offset = 4 * words
    if p and not w:                                     # VLDR, VSTR
        count, delta = 1 + double, offset if u else -offset

        def single():
            address = (pc + 4 & ~3 if rn == 15 else r[rn]) + delta
            for i in range(count):
                if load:
                    s[first + i] = core.read(address + 4 * i & M, 4)
                else:
                    core.write(address + 4 * i & M, s[first + i], 4)
        return used(single), 4, 1 + count
    if p == u or double and words & 1 or not words or first + words > 32:
        undefined("floating point instruction")

    def multiple():                                     # VLDM, VSTM, VPUSH, VPOP
        address = r[rn] - offset if p else r[rn]
        for i in range(words):
            if load:
                s[first + i] = core.read(address + 4 * i & M, 4)
            else:
                core.write(address + 4 * i & M, s[first + i], 4)
        if w:
            r[rn] = (address if p else address + offset) & M
    return used(multiple), 4, 1 + words


def _saturate(core, value: int, bits: int = 32) -> int:
    limit = 1 << bits - 1
    if -limit <= value < limit:
        return value
    core.q = 1
    return limit - 1 if value > 0 else -limit


def _halves(value: int, signed: bool = True) -> tuple[int, int]:
    low, high = value & 0xFFFF, value >> 16
    return (_signed(low, 16), _signed(high, 16)) if signed else (low, high)


def _join(low: int, high: int) -> int:
    return (high & 0xFFFF) << 16 | low & 0xFFFF


def _parallel(core, operation: int, kind: int, unsigned: bool, a: int, b: int) -> int:
    """SADD8 ... UHSUB16. kind 0 sets the GE flags, 1 saturates, 2 halves."""
    bits = 8 if operation in (0, 4) else 16

    def lanes(value):
        parts = [value >> i & (1 << bits) - 1 for i in range(0, 32, bits)]
        return parts if unsigned else [_signed(p, bits) for p in parts]
    x, y = lanes(a), lanes(b)
    if operation in (2, 6):                             # ASX and SAX cross the halves of b
        y.reverse()
    minus = {0: (0,) * 4, 1: (0, 0), 2: (1, 0), 4: (1,) * 4, 5: (1, 1), 6: (0, 1)}[operation]
    out = ge = 0
    for i, sub in enumerate(minus):
        value = x[i] - y[i] if sub else x[i] + y[i]
        if kind == 0:
            if value >= (1 << bits if unsigned and not sub else 0):
                ge |= (1 if bits == 8 else 3) << i * bits // 8
        elif kind == 1:
            low, high = (0, (1 << bits) - 1) if unsigned else (-(1 << bits - 1), (1 << bits - 1) - 1)
            value = min(max(value, low), high)
        else:
            value >>= 1
        out |= (value & (1 << bits) - 1) << i * bits
    if kind == 0:
        core.ge = ge
    return out


def _dsp(core, hw: int, hw2: int):
    r = core.regs
    rn, rd, rm, ra = hw & 15, hw2 >> 8 & 15, hw2 & 15, hw2 >> 12
    op2 = hw2 >> 4 & 15
    if hw >> 8 == 0xFA and hw2 >> 12 == 15:
        op = hw >> 4 & 15
        if op >= 8 and op2 < 8 and op2 & 3 != 3 and op & 7 not in (3, 7):
            return (lambda: r.__setitem__(rd, _parallel(core, op & 7, op2 & 3, op2 >= 4, r[rn], r[rm]))), 4, 1
        if op == 8 and op2 >= 8 and op2 < 12:           # QADD, QDADD, QSUB, QDSUB
            twice, minus = op2 & 1, op2 & 2

            def saturating():
                b = _signed(r[rn])
                b = _saturate(core, 2 * b) if twice else b
                a = _signed(r[rm])
                r[rd] = _saturate(core, a - b if minus else a + b) & M
            return saturating, 4, 1
        if op == 10 and op2 == 8:                       # SEL
            def select():
                mask = sum(0xFF << 8 * i for i in range(4) if core.ge >> i & 1)
                r[rd] = r[rn] & mask | r[rm] & ~mask & M
            return select, 4, 1
        if op in (2, 3) and op2 >= 8 and op2 < 12:      # SXTB16, UXTB16, SXTAB16, UXTAB16
            rotation, signed = 8 * (op2 & 3), op == 2

            def extend():
                value = (r[rm] >> rotation | r[rm] << 32 - rotation) & M
                low, high = value & 0xFF, value >> 16 & 0xFF
                if signed:
                    low, high = _signed(low, 8), _signed(high, 8)
                base = 0 if rn == 15 else r[rn]
                r[rd] = _join((base & 0xFFFF) + low, (base >> 16) + high)
            return extend, 4, 1
        return None
    if hw & 0xFFF0 in (0xF320, 0xF3A0) and hw2 & 0xF0F0 == 0:       # SSAT16, USAT16
        signed, bits = hw & 0x80 == 0, hw2 & 15
        low, high = (-(1 << bits), (1 << bits) - 1) if signed else (0, (1 << bits) - 1)

        def saturate():
            parts = _halves(r[rn])
            clipped = [min(max(x, low), high) for x in parts]
            if clipped != list(parts):
                core.q = 1
            r[rd] = _join(*clipped)
        return saturate, 4, 1
    if hw >> 7 == 0x1F6:
        op = hw >> 4 & 7
        plus = (lambda: 0) if ra == 15 else (lambda: _signed(r[ra]))

        def finish(product: int) -> None:
            total = product + plus()
            if not -(1 << 31) <= total < 1 << 31:
                core.q = 1
            r[rd] = total & M
        if op == 1 and op2 < 4:                         # SMULBB ... SMLATT
            return (lambda: finish(_halves(r[rn])[op2 >> 1] * _halves(r[rm])[op2 & 1])), 4, 1
        if op == 3 and op2 < 2:                         # SMULWB ... SMLAWT
            return (lambda: finish(_signed(r[rn]) * _halves(r[rm])[op2] >> 16)), 4, 1
        if op in (2, 4) and op2 < 2:                    # SMUAD, SMUSD, SMLAD, SMLSD
            def dual():
                a, b = _halves(r[rn]), _halves(r[rm])
                if op2:
                    b = b[::-1]
                finish(a[0] * b[0] + (a[1] * b[1] if op == 2 else -a[1] * b[1]))
            return dual, 4, 1
        if op == 6 and op2 < 2:                         # SMMLS
            def smmls():
                r[rd] = (r[ra] << 32) - _signed(r[rn]) * _signed(r[rm]) + (1 << 31 if op2 else 0) >> 32 & M
            return smmls, 4, 1
        if op == 7 and op2 == 0:                        # USAD8, USADA8
            def differences():
                total = sum(abs((r[rn] >> i & 0xFF) - (r[rm] >> i & 0xFF)) for i in (0, 8, 16, 24))
                r[rd] = total + (0 if ra == 15 else r[ra]) & M
            return differences, 4, 1
        return None
    if hw >> 7 == 0x1F7 and (hw >> 4 & 7) in (4, 5) and op2 >= 8:
        subtract = hw >> 4 & 1
        if op2 < 12 and not subtract:                   # SMLALBB ... SMLALTT
            def product():
                return _halves(r[rn])[op2 >> 1 & 1] * _halves(r[rm])[op2 & 1]
        elif op2 in (12, 13):                           # SMLALD, SMLSLD
            def product():
                a, b = _halves(r[rn]), _halves(r[rm])
                if op2 & 1:
                    b = b[::-1]
                return a[0] * b[0] + (-a[1] * b[1] if subtract else a[1] * b[1])
        else:
            return None

        def accumulate():
            total = (r[rd] << 32 | r[ra]) + product()
            r[ra], r[rd] = total & M, total >> 32 & M
        return accumulate, 4, 1
    return None


def decode_extra(core, pc: int, hw: int, hw2: int, undefined):
    if hw >> 10 == 0b111011 and hw2 >> 9 & 7 == 0b101 and hw >> 8 != 0xEF:
        return _fpu(core, pc, hw, hw2, undefined)
    return _dsp(core, hw, hw2)


__all__ = ["FloatingPoint", "decode_extra"]
