"""MSP430 machine code as Python functions; `block_translate.py` explains the method.

Left to the interpreter: writes to the status register that change more than the flags, RETI, DADD, `JMP $`, and every access to an
address below 0x200 that is not known when the code is translated.
"""

from __future__ import annotations

from .block_translate import Generator, Path, Refused, fold

RAM, RAM_END, FLASH = 0x200, 0x1000, 0x1000             # as the interpreter sees them
WDTCTL = 0x120
_FLAGS = {"c": 0, "z": 1, "n": 2, "v": 8}
# Words whose reading waits for the circuit, or in which a serial unit may do so.
_STOPS = {0x20, 0x28, 0x1B4, 0x118, 0x11A, *range(0x60, 0x70, 2)}


class Msp430Generator(Generator):
    MASK, SIGN = 0xFFFF, 0x8000
    STACK = "r1"
    PARAMETERS = ",m=m,w=w"

    def space(self):
        return {"m": self.core.mem, "w": self.core.words}

    def load_flag(self, name):
        return f"(r[2]>>{_FLAGS[name]}&1)"

    def store_flags(self, values):
        keep = 0xFFFF & ~sum(1 << _FLAGS[f] for f in values)
        return [f"r[2]=r[2]&{keep}" + "".join(f"|{value}<<{_FLAGS[f]}" for f, value in values.items() if value != 0)]

    def translatable(self, pc):
        return FLASH <= pc < 0xFFE0 and not pc & 1

    # ------------------------------------------------------------------- pieces
    def fetch(self) -> int:
        self.after = self.at + 2 & 0xFFFF
        word, self.at = self.core._word(self.at), self.after
        return word


    def guard(self, path: Path, address, writes: bool) -> None:
        """Leave this instruction to the interpreter unless the address is in memory."""
        if isinstance(address, int):
            if writes and address >= self.core.ram_end or address & ~1 == WDTCTL and writes:
                raise Refused
            return
        if path.safe.get("?" + address, "") >= ("w" if writes else "r"):
            return
        path.safe["?" + address] = "w" if writes else "r"
        self.emit(path, f"if not {RAM - 1}<{address}<{self.core.ram_end}:" if writes else f"if {address}<{RAM}:")
        side = self.start.copy()
        side.depth = path.depth + 1
        self.leave(side, self.pc)

    def load(self, path: Path, address, byte: int):
        if isinstance(address, int):
            if address >= FLASH:
                return self.core.mem[address] if byte else self.core._word(address & 0xFFFE)
            if address < RAM:
                self.emit(path, f"core.at={self.pc};core.cycles=c+{path.k}")
                path.ask = path.polls = True
                return self.new(path, f"core.read8({address})" if byte else f"core.read16({address})")
            return self.new(path, f"m[{address}]" if byte else f"w[{address >> 1}]")
        return self.new(path, f"m[{address}]" if byte else f"w[{address}>>1]")

    def store(self, path: Path, address, value, byte: int) -> bool:
        """Returns whether it was a peripheral."""
        if isinstance(address, int) and address < RAM:
            self.emit(path, f"core.at={self.pc};core.cycles=c+{path.k};core.write{8 if byte else 16}({address},{value})")
            return True
        path.pure = False
        where = address if byte else address >> 1 if isinstance(address, int) else f"{address}>>1"
        self.emit(path, f"{'m' if byte else 'w'}[{where}]={value}")
        return False

    def push(self, path: Path, value) -> None:
        sp = self.offset(path, self.register(path, 1), -2)
        path.stale.add(1)
        path.values[1] = sp
        self.store(path, sp, value, 0)

    def operand(self, path: Path, reg: int, mode: int, byte: int) -> tuple:
        """(value or None, address or None, register to increment or None, its new value, cycles)"""
        if reg == 3:
            return (0, 1, 2, 0xFF if byte else 0xFFFF)[mode], None, None, 0, 0
        if reg == 2 and mode > 1:
            return 4 << mode - 2, None, None, 0, 0
        if mode == 0:
            if reg == 2:
                value = "(r[2]&65272" + "".join(f"|{self.flag(path, f)}<<{_FLAGS[f]}" for f in self.FLAGS) + ")"
            else:
                value = self.at if reg == 0 else self.register(path, reg)
            return self.new(path, f"{value}&255" if byte else f"{value}"), None, None, 0, 0
        if mode == 1:
            base = self.at if reg == 0 else 0 if reg == 2 else self.register(path, reg)
            return None, self.offset(path, base, self.fetch()), None, 0, 2
        if reg == 0:
            address = self.at
            if mode == 3:
                self.fetch()
            return None, address, None, 0, 1
        address = self.register(path, reg)
        if mode == 2:
            return None, address, None, 0, 1
        return None, address, reg, self.offset(path, address, 1 if byte and reg > 1 else 2), 1

    def outcome(self, path: Path, value, bits: int, carry, overflow) -> None:
        self.set_flags(path, n=f"({value}>>{bits - 1})", z=f"({value}==0)", c=carry, v=overflow)
        path.result = value

    # -------------------------------------------------------------- instructions
    def instruction(self, path, pc):
        self.pc, self.at, self.start = pc, pc, path.copy()
        ins = self.fetch()
        op = ins >> 12
        try:
            if op in (2, 3):
                return self.jump_on(path, ins, pc)
            after = self.single(path, ins) if op == 1 else self.double(path, ins, op)
        except Refused:
            self.start.depth = path.depth
            self.refuse(self.start, pc)
            return None
        if after is not None and path.ask:
            path.ask = False
            self.emit(path, "if core._dirty:")
            path.depth += 1
            self.leave(path, after)
            path.depth -= 1
        return after

    def test(self, path: Path, cond: int) -> tuple:
        """What `branch` needs to know about a condition."""
        x, y, byte = path.compared or (None, None, 0)
        if cond < 2:
            if path.result is not None:
                x, y = path.result, 0
            if x is not None:
                return f"{x}{'==' if cond else '!='}{y}", "=", x, y, bool(cond)
        elif cond < 4 and x is not None:
            return f"{x}{'>=' if cond == 3 else '<'}{y}", "<", x, y, cond == 2
        elif cond > 4 and x is not None:
            half = 0x80 if byte else 0x8000
            a, b = (fold(f"({value}^{half})") for value in (x, y))
            text = f"{a}{'<' if cond == 6 else '>='}{b}"
            return (text, "?", text, 0, True) if byte else (text, "s<", x, y, cond == 6)
        if cond < 5:
            flag = self.flag(path, "zcn"[cond >> 1])
            text = f"{flag}" if cond in (1, 3, 4) else f"not {flag}"
        else:
            text = f"{self.flag(path, 'n')}{'==' if cond == 5 else '!='}{self.flag(path, 'v')}"
        return text, "?", text, 0, True

    def jump_on(self, path: Path, ins: int, pc: int):
        offset = ins & 0x3FF
        target = pc + 2 + 2 * (offset - 1024 if offset & 512 else offset) & 0xFFFF
        cond = ins >> 10 & 7
        if target == pc and cond == 7 or not self.translatable(target):
            raise Refused
        if cond == 7:
            path.k += 2
            return self.jump(path, pc, target)
        return self.branch(path, self.test(path, cond), pc, target, pc + 2, 2, 2)

    def go(self, path: Path, value):
        """Continue at the address that was written to PC."""
        if isinstance(value, int):
            return self.jump(path, self.pc, value & 0xFFFE)
        if not path.calls:
            self.leave(path, f"{value}&65534")
            return None
        path.calls, expected = path.calls[:-1], path.calls[-1]
        self.emit(path, f"if {value}!={expected}:")
        path.depth += 1
        self.leave(path, f"{value}&65534")
        path.depth -= 1
        return expected

    def access(self, path: Path, address, writes: bool = False) -> None:
        """Checks before an instruction changes anything."""
        if address is not None:
            self.guard(path, address, writes)
            if isinstance(address, int) and address < RAM and (writes or address & ~1 in _STOPS):
                self.flush(path)

    def single(self, path: Path, ins: int):
        op, byte, mode, reg = ins >> 7 & 7, ins >> 6 & 1, ins >> 4 & 3, ins & 15
        if ins >> 10 & 3 or op > 5 or byte and op in (1, 3, 5):
            raise Refused
        value, address, inc, new, cost = self.operand(path, reg, mode, byte)
        if op > 3:
            if op == 5 and (reg == 2 and mode == 0 or isinstance(address, int) and address < RAM):
                raise Refused
            self.guard(path, self.offset(path, new if inc == 1 else self.register(path, 1), -2), True)
            self.access(path, address)
        else:
            if address is None and reg in (0, 2, 3):
                raise Refused
            self.access(path, address, address is not None)
        if inc is not None:
            self.put(path, inc, new)
        if address is not None:
            value = self.load(path, address, byte)
        after = self.at
        if op == 4:
            self.push(path, value)
            path.k += 3 + cost
            return after
        if op == 5:
            self.push(path, after)
            path.k += 4 + (cost if mode != 2 else 0)
            if isinstance(value, int):
                path.calls = [*path.calls, after]
                return value & 0xFFFE
            self.leave(path, f"{value}&65534")
            return None
        bits = 8 if byte else 16
        if op == 0:
            result = self.new(path, f"{value}>>1|{self.flag(path, 'c')}<<{bits - 1}")
            self.outcome(path, result, bits, f"({value}&1)", 0)
        elif op == 1:
            result = self.new(path, f"{value}>>8|{value}<<8&65280")
        elif op == 2:
            result = self.new(path, f"{value}>>1|{value}&{1 << bits - 1}")
            self.outcome(path, result, bits, f"({value}&1)", 0)
        else:
            result = self.new(path, f"{value}&255|(65280 if {value}&128 else 0)")
            self.outcome(path, result, 16, f"({result}!=0)", 0)
        if address is None:
            self.put(path, reg, result)
            path.k += 1
            return after
        return self.finish(path, address, result, byte, 2 + cost)

    def finish(self, path: Path, address, value, byte: int, cost: int):
        """Store a result in memory."""
        peripheral = self.store(path, address, value, byte)
        path.k += cost
        if peripheral:
            path.pure, path.ask = False, True
            if not byte or address not in (0x21, 0x29):     # after an output the program often just goes on
                self.leave(path, self.at)
                return None
        return self.at

    def double(self, path: Path, ins: int, op: int):
        byte, dreg = ins >> 6 & 1, ins & 15
        if op == 10 or op < 4:
            raise Refused
        writes = op not in (9, 11)
        mask, bits = (0xFF, 8) if byte else (0xFFFF, 16)
        s, source, inc, new, cost = self.operand(path, ins >> 8 & 15, ins >> 4 & 3, byte)
        address = None
        if ins >> 7 & 1:
            base = self.at if dreg == 0 else 0 if dreg == 2 else new if dreg == inc else self.register(path, dreg)
            address = self.offset(path, base, self.fetch())
            cost += 4
            self.access(path, address, writes)
        else:
            if dreg == 2 and op in (12, 13) and not byte and isinstance(s, int) and not s & ~0x107:
                self.set_flags(path, **{f: op - 12 for f, bit in _FLAGS.items() if s >> bit & 1})      # CLRC, SETC, ...
                path.k += cost + 1
                return self.at
            if dreg == 2 or dreg == 0 and (not writes or isinstance(source, int) and source < RAM):
                raise Refused
            cost += 2 if dreg == 0 else 1
        self.access(path, source)
        if inc is not None:
            self.put(path, inc, new)
        if source is not None:
            s = self.load(path, source, byte)
        d = 0
        if op != 4:
            if address is not None:
                d = self.load(path, address, byte)
            else:
                d = self.at if dreg == 0 else self.register(path, dreg)
                if byte:
                    d = self.new(path, f"{d}&255")
        top = bits - 1
        if op == 4:
            value = s
        elif op == 5:
            value = self.offset(path, d, s) if isinstance(s, int) and not byte else self.new(path, f"{d}+{s}&{mask}")
            self.outcome(path, value, bits, f"({d}+{s}>>{bits})", f"((~({d}^{s})&({d}^{value}))>>{top}&1)")
        elif op in (6, 7):
            total = self.new(path, f"{d}+{s}+{self.flag(path, 'c')}" if op == 6 else f"{d}+{mask}-{s}+{self.flag(path, 'c')}")
            value = self.new(path, f"{total}&{mask}")
            self.outcome(path, value, bits, f"({total}>>{bits})", f"(({'~' if op == 6 else ''}({d}^{s})&({d}^{value}))>>{top}&1)")
        elif op == 8:
            value = self.offset(path, d, -s) if isinstance(s, int) and not byte else self.new(path, f"{d}-{s}&{mask}")
            self.outcome(path, value, bits, f"({d}>={s})", f"((({d}^{s})&({d}^{value}))>>{top}&1)")
            path.compared = d, s, byte
        elif op == 9 and s == 0:                            # TST
            self.outcome(path, d, bits, 1, 0)
            path.compared = d, s, byte
        elif op == 9:
            value = f"({d}-{s}&{mask})"
            self.set_flags(path, n=f"({value}>>{top})", z=f"({d}=={s})", c=f"({d}>={s})", v=f"((({d}^{s})&({d}^{value}))>>{top}&1)")
            path.compared = d, s, byte
        elif op in (11, 15):
            value = self.new(path, f"{d}&{s}")
            self.outcome(path, value, bits, f"({value}!=0)", 0)
        elif op == 12:
            value = self.new(path, f"{d}&{mask ^ s if isinstance(s, int) else f'~{s}'}")
        elif op == 13:
            value = self.new(path, f"{d}|{s}")
        else:
            value = self.new(path, f"{d}^{s}")
            self.outcome(path, value, bits, f"({value}!=0)", f"(({d}&{s})>>{top})")
        if writes and address is not None:
            return self.finish(path, address, value, byte, cost)
        path.k += cost
        if writes and dreg == 0:
            return self.go(path, value)
        if writes and dreg != 3:
            self.put(path, dreg, value)
        return self.at


__all__ = ["Msp430Generator"]
