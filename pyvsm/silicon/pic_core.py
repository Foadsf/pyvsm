"""The 14-bit PICs, mid-range and enhanced mid-range: CPU, data memory, reset and interrupts.

The PIC18 CPU is in `pic18_core.py`, the peripherals of all three in `pic_periph.py`. Every instruction is
decoded once into a method and its operands. Time is counted in instruction cycles (Fosc / 4); peripherals
are not stepped with the CPU but planned on an agenda and worked out when they are looked at.
Source: the "Instruction set summary" and "Memory organization" chapters of the data sheets in `pic_chips.py`.
"""
from __future__ import annotations

from .pic_chips import CHIPS, Chip
from .pic_periph import NEVER, PicError, SyncNeeded, Peripherals, read_hex

C, DC, Z = 1, 2, 4
NOT_TO, NOT_PD = 0x10, 0x08


class PicCore(Peripherals):
    """`clock_hz` is the oscillator frequency Fosc; `cycles` counts instruction cycles of four clocks."""

    CONSTANT = {"flash", "chip", "_code", "_read", "_write", "_amap", "R", "names", "_where", "_pin_at", "pin_events",
                "link", "linked", "prompt", "breakpoints", "watch"}
    vector = 4

    def __init__(self, clock_hz: float = 4e6, chip: Chip | str = "PIC16F877A") -> None:
        self.chip = chip = CHIPS[chip] if isinstance(chip, str) else chip
        self.enhanced = chip.family == "enhanced"
        self.clock_hz = clock_hz
        self.depth = 16 if self.enhanced else 8                # of the return stack
        self.size = 0x1000 if self.enhanced else 0x200
        self.void = self.size                                  # where unimplemented addresses lead: reads 0
        self.mem = bytearray(self.size + 2)                     # the last one: a byte of program memory read by FSR
        self.flash = [0x3FFF] * chip.flash
        self._read: list = [None] * (self.size + 2)
        self._write: list = [None] * (self.size + 2)
        self._amap = self._banks()
        super().__init__()
        self.reset("power")

    # ------------------------------------------------------------------ memory
    def _banks(self) -> list[int]:
        """Data address to the address at which the value is kept: mirrors and holes of the banks."""
        chip, regs = self.chip, self.chip.regs
        amap = [self.void] * self.size
        for first, last in chip.ram:
            for a in range(first, last + 1):
                amap[a] = a
        for a in regs.values():
            amap[a] = a
        banks = self.size // 128
        if self.enhanced:
            for bank in range(banks):
                base = bank * 128
                for a in range(0x0C):
                    amap[base + a] = a
                for a in range(0x70, 0x80):
                    amap[base + a] = a
            return amap
        narrow = max(max(regs.values()), max(last for _, last in chip.ram)) < 0x100
        for name in ("INDF", "PCL", "STATUS", "FSR", "PCLATH", "INTCON"):
            for bank in range(4):
                amap[bank * 128 + regs[name]] = regs[name]
        last0 = chip.ram[0][1]
        if chip.ram == ((0x20, 0x5F),) or chip.ram == ((0x0C, 0x4F),):          # 12F6xx, 16F630/676 and 16F84A
            for a in range(chip.ram[0][0], last0 + 1):
                amap[0x80 + a] = a
        if narrow:
            amap[0x100:0x200] = amap[0:0x100]
            return amap
        amap[0x101], amap[0x181] = regs["TMR0"], regs["OPTION"]
        if "PORTB" in regs:
            amap[0x106], amap[0x186] = regs["PORTB"], regs["TRISB"]
        if chip.ram[1] == (0xA0, 0xFF):                        # 192 bytes: banks 2 and 3 repeat banks 0 and 1
            for a in range(0x20, 0x80):
                amap[0x100 + a], amap[0x180 + a] = a, 0x80 + a
        elif last0 == 0x7F or last0 == 0x6F:
            for bank in (1, 2, 3):
                for a in range(0x70, 0x80):
                    if amap[bank * 128 + a] == self.void:
                        amap[bank * 128 + a] = a
        return amap

    def canonical(self, address: int) -> int:
        """The address at which the byte at a banked address is kept."""
        return self._amap[address]

    def data(self, f: int) -> int:
        """Address of the file register `f` of an instruction, in the present bank and through INDF."""
        if self.enhanced:
            if f < 2:
                return self._indirect(f)
            return self._amap[self.mem[8] << 7 | f]
        if not f:
            status = self.mem[3]
            a = self._amap[(status & 0x80) << 1 | self.mem[4]]
            return self.void if a == 0 else a
        return self._amap[(self.mem[3] & 0x60) << 2 | f]

    def _fsr(self, n: int) -> int:
        return self.mem[4 + 2 * n] | self.mem[5 + 2 * n] << 8

    def _set_fsr(self, n: int, value: int) -> None:
        self.mem[4 + 2 * n], self.mem[5 + 2 * n] = value & 0xFF, value >> 8 & 0xFF

    def _indirect(self, n: int) -> int:
        return self._linear(self._fsr(n))

    def _linear(self, a: int) -> int:
        """An FSR address of the enhanced chips: banked, linear RAM from 0x2000, program memory from 0x8000."""
        if a < 0x1000:
            at = self._amap[a]
            return self.void if at < 2 else at
        if 0x2000 <= a < 0x2000 + 31 * 80:
            bank, offset = divmod(a - 0x2000, 80)
            return self._amap[bank * 128 + 0x20 + offset]
        if a >= 0x8000:
            self.mem[self.void + 1] = self.flash[(a - 0x8000) % len(self.flash)] & 0xFF
            return self.void + 1
        return self.void

    def read(self, a: int) -> int:
        hook = self._read[a]
        return self.mem[a] if hook is None else hook(a)

    def write(self, a: int, value: int) -> None:
        hook = self._write[a]
        if hook is None:
            self.mem[a] = value
        else:
            hook(a, value)

    def _core_hooks(self) -> None:
        """PCL, STATUS and, on the enhanced chips, WREG."""
        r, w = self._read, self._write
        pcl = self.R["PCL"]
        r[pcl] = lambda a: self.pc & 0xFF

        def set_pcl(a, value):
            self.pc = (self.mem[0x0A] << 8 | value) % len(self.flash)
            self.cycles += 1
        w[pcl] = set_pcl
        status = self.R["STATUS"]
        mask = 0x07 if self.enhanced else 0xE7

        def set_status(a, value):
            self.mem[a] = value & mask | self.mem[a] & ~mask & 0xFF
        w[status] = set_status
        w[self.void] = w[self.void + 1] = lambda a, value: None
        if self.enhanced:
            self._stack_hooks()
            r[0x09] = lambda a: self.w

            def set_w(a, value):
                self.w = value
            w[0x09] = set_w
            w[0x08] = lambda a, value: self.mem.__setitem__(8, value & 0x1F)
            w[0x0A] = lambda a, value: self.mem.__setitem__(0x0A, value & 0x7F)
        else:
            w[0x0A] = lambda a, value: self.mem.__setitem__(0x0A, value & 0x1F)

    def _stack_hooks(self) -> None:
        """STKPTR, TOSL and TOSH of the enhanced chips (DS41453 3.4). STKPTR is 0x1F while the stack is empty."""
        r, w = self._read, self._write
        pointer, low, high = self.R["STKPTR"], self.R["TOSL"], self.R["TOSH"]
        r[pointer] = lambda a: len(self.stack) - 1 & 0x1F

        def set_pointer(a, value):
            count = min((value + 1) & 0x1F, self.depth)
            del self.stack[count:]
            self.stack.extend([0] * (count - len(self.stack)))
        w[pointer] = set_pointer
        for address, shift in ((low, 0), (high, 8)):
            r[address] = lambda a, s=shift: self.stack[-1] >> s & 0xFF if self.stack else 0

            def set_top(a, value, s=shift):
                if self.stack:
                    self.stack[-1] = (self.stack[-1] & ~(0xFF << s) | value << s) & 0x7FFF
            w[address] = set_top

    # ------------------------------------------------------------------- reset
    def _reset_cpu(self, cause: str) -> None:
        mem = self.mem
        status = mem[3] & 0x07
        if cause == "power":
            mem[:] = bytes(len(mem))
            self.w, status = 0, 0
        # TO and PD stay at a reset by MCLR, RESET or the stack (DS39582 table 14-5).
        to_pd = {"power": NOT_TO | NOT_PD, "wdt": NOT_PD, "sleep_mclr": NOT_TO}.get(cause, mem[3] & (NOT_TO | NOT_PD))
        mem[3] = status | to_pd
        if self.enhanced:
            mem[8] = 0
        mem[0x0A] = 0
        mem[0x0B] &= 1
        self.pc = 0
        self.stack: list[int] = []

    def _push(self, address: int) -> None:
        self.stack.append(address)
        if len(self.stack) > self.depth:
            del self.stack[0]
            if self.enhanced:
                self.notes["stack"] = "the return stack overflowed"
                self.mem[self.R["PCON"]] |= 0x80               # STKOVF
                if self.stvren:
                    self._later_reset("stack")

    def _pop(self) -> int:
        if not self.stack:
            self.notes["stack"] = "a return without a call: the return stack underflowed"
            if self.enhanced:
                self.mem[self.R["PCON"]] |= 0x40               # STKUNF
                if self.stvren:
                    self._later_reset("stack")
            return 0
        return self.stack.pop()

    def _enter_interrupt(self) -> None:
        mem = self.mem
        if self.enhanced:
            mem[0xFE4:0xFEC] = bytes((mem[3] & 7, self.w, mem[8], mem[0x0A], mem[4], mem[5], mem[6], mem[7]))
        self._push(self.pc)
        mem[0x0B] &= 0x7F
        self.pc = self.vector
        self.cycles += 4 if self.enhanced else 3
        self.interrupt_count += 1
        self.interrupt_depth += 1

    def _interrupt_taken(self) -> bool:
        return bool(self.irq and self.mem[0x0B] & 0x80)

    # ------------------------------------------------------------------ decode
    def decode(self, pc: int) -> tuple:
        """(method, operand, operand) of the instruction at a word address."""
        op = self.flash[pc]
        f, high = op & 0x7F, op >> 8
        top = op >> 12
        if top == 0:
            if high:
                d = op >> 7 & 1
                if high == 1:
                    return (self.i_clrf, f, 0) if d else (self.i_clrw, 0, 0)
                name = ("", "", "subwf", "decf", "iorwf", "andwf", "xorwf", "addwf", "movf", "comf", "incf", "decfsz", "rrf", "rlf",
                        "swapf", "incfsz")[high]
                return getattr(self, "i_" + name), f, d
            if op & 0x80:
                return self.i_movwf, f, 0
            if op == 8:
                return self.i_return, 0, 0
            if op == 9:
                return self.i_retfie, 0, 0
            if op == 0x63:
                return self.i_sleep, 0, 0
            if op == 0x64:
                return self.i_clrwdt, 0, 0
            if op == 0x62:
                return self.i_option, 0, 0
            if 0x65 <= op <= 0x67:
                return self.i_tris, op & 7, 0
            if self.enhanced:
                if op == 1:
                    return self.i_reset, 0, 0
                if op == 0x0A:
                    return self.i_callw, 0, 0
                if op == 0x0B:
                    return self.i_brw, 0, 0
                if 0x10 <= op <= 0x1F:
                    return (self.i_movwi if op & 8 else self.i_moviw), op >> 2 & 1, op & 3
                if 0x20 <= op <= 0x3F:
                    return self.i_movlb, op & 0x1F, 0
            if op & 0x9F == 0:
                return self.i_nop, 0, 0
            return self.i_unknown, op, pc
        if top == 1:
            return (self.i_bcf, self.i_bsf, self.i_btfsc, self.i_btfss)[op >> 10 & 3], f, 1 << (op >> 7 & 7)
        if top == 2:
            return (self.i_goto if op & 0x800 else self.i_call), op & 0x7FF, 0
        k, group = op & 0xFF, high & 0x0F
        if self.enhanced:
            if group == 1:
                if op & 0x80:
                    return self.i_movlp, f, 0
                return self.i_addfsr, op >> 6 & 1, (op & 0x3F) - (op & 0x20) * 2
            if group in (2, 3):
                return self.i_bra, (op & 0x1FF) - (op & 0x100) * 2, 0
            if group in (5, 6, 7):
                return (self.i_lslf, self.i_lsrf, self.i_asrf)[group - 5], f, op >> 7 & 1
            if group == 0xB:
                return self.i_subwfb, f, op >> 7 & 1
            if group == 0xD:
                return self.i_addwfc, f, op >> 7 & 1
            if group == 0xF:
                offset = (op & 0x3F) - (op & 0x20) * 2
                return (self.i_movwik if op & 0x80 else self.i_moviwk), op >> 6 & 1, offset
        if group < 4:
            return self.i_movlw, k, 0
        if group < 8:
            return self.i_retlw, k, 0
        if group == 8:
            return self.i_iorlw, k, 0
        if group == 9:
            return self.i_andlw, k, 0
        if group == 0xA:
            return self.i_xorlw, k, 0
        if group in (0xC, 0xD):
            return self.i_sublw, k, 0
        if group >= 0xE:
            return self.i_addlw, k, 0
        return self.i_unknown, op, pc

    # ----------------------------------------------------------- waiting loops
    # "decfsz f, f" or a bit test, followed by a jump back to it, is how PIC programs wait. Nothing but the
    # loop's own counter changes until the next planned event, so the passes up to then are taken at once.
    def _with_loops(self, pc: int, entry: tuple) -> tuple:
        method, a, b = entry
        op, after = self.flash[pc], self.flash[(pc + 1) % len(self.flash)]
        if after != self._jump_back(pc):
            return entry
        kind = self._loop_kind(op)
        if kind is None:
            return entry
        return (self.w_count, entry, kind) if kind in (-1, 1) else (self.w_flag, entry, None)

    def _jump_back(self, pc: int) -> int:
        return 0x2800 | pc & 0x7FF

    def _loop_kind(self, op: int) -> int | None:
        """-1 or 1 for a loop that counts down or up in a register, 0 for a bit test."""
        if op >> 8 == 0x0B and op & 0x80:
            return -1
        if op >> 8 == 0x0F and op & 0x80:
            return 1
        return 0 if op >> 11 == 3 else None                 # btfsc and btfss

    def _operand_address(self, entry: tuple) -> int:
        return self.data(entry[1])

    def _passes(self) -> int:
        """Whole passes of three cycles that certainly fit before the next event; the last one runs as written."""
        return (self.limit - self.cycles) // 3 - 1

    def w_count(self, entry, step):
        method, f, b = entry
        a = self._operand_address(entry)
        if self._read[a] is None and self._write[a] is None:
            value = self.mem[a]
            # Passes that jump back before the counter reaches zero.
            passes = min((value - 1 if step < 0 else 255 - value) & 0xFF, self._passes())
            if passes > 0:
                self.mem[a] = value + step * passes & 0xFF
                self.cycles += 3 * passes
        method(f, b)

    def w_flag(self, entry, _):
        method, f, b = entry
        before = self.pc
        method(f, b)
        if self.pc == before and self._read[self._operand_address(entry)] is None:      # it did not skip
            passes = self._passes()
            if passes > 0:
                self.cycles += 3 * passes

    # ------------------------------------------------------------ instructions
    def _store(self, a: int, d: int, value: int) -> None:
        if d:
            hook = self._write[a]
            if hook is None:
                self.mem[a] = value
            else:
                hook(a, value)
        else:
            self.w = value

    def _flags(self, mask: int, value: int) -> None:
        self.mem[3] = self.mem[3] & ~mask | value

    def _logic(self, a: int, d: int, value: int) -> None:
        self._store(a, d, value)
        self.mem[3] = self.mem[3] & ~Z | (0 if value else Z)

    def _add(self, a: int, d: int, x: int, y: int, carry: int = 0) -> None:
        total = x + y + carry
        value = total & 0xFF
        self._store(a, d, value)
        self.mem[3] = (self.mem[3] & 0xF8 | total >> 8 | (DC if (x & 15) + (y & 15) + carry > 15 else 0) | (0 if value else Z))

    def i_nop(self, a, b):
        pass

    def i_unknown(self, op, pc):
        self.notes["instruction"] = f"0x{op:04X} at 0x{pc:04X} is not an instruction of the {self.chip.name}; it was skipped"

    def i_movwf(self, f, _):
        self.write(self.data(f), self.w)

    def i_clrf(self, f, _):
        self._logic(self.data(f), 1, 0)

    def i_clrw(self, a, b):
        self.w = 0
        self.mem[3] |= Z

    def i_addwf(self, f, d):
        a = self.data(f)
        self._add(a, d, self.read(a), self.w)

    def i_addwfc(self, f, d):
        a = self.data(f)
        self._add(a, d, self.read(a), self.w, self.mem[3] & C)

    def i_subwf(self, f, d):
        a = self.data(f)
        self._add(a, d, self.read(a), self.w ^ 0xFF, 1)

    def i_subwfb(self, f, d):
        a = self.data(f)
        self._add(a, d, self.read(a), self.w ^ 0xFF, self.mem[3] & C)

    def i_iorwf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a) | self.w)

    def i_andwf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a) & self.w)

    def i_xorwf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a) ^ self.w)

    def i_movf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a))

    def i_comf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a) ^ 0xFF)

    def i_incf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a) + 1 & 0xFF)

    def i_decf(self, f, d):
        a = self.data(f)
        self._logic(a, d, self.read(a) - 1 & 0xFF)

    def _skip(self) -> None:
        self.pc = (self.pc + 1) % len(self.flash)
        self.cycles += 1

    def i_decfsz(self, f, d):
        a = self.data(f)
        value = self.read(a) - 1 & 0xFF
        self._store(a, d, value)
        if not value:
            self._skip()

    def i_incfsz(self, f, d):
        a = self.data(f)
        value = self.read(a) + 1 & 0xFF
        self._store(a, d, value)
        if not value:
            self._skip()

    def i_swapf(self, f, d):
        a = self.data(f)
        value = self.read(a)
        self._store(a, d, (value << 4 | value >> 4) & 0xFF)

    def i_rrf(self, f, d):
        a = self.data(f)
        value = self.read(a)
        carry = self.mem[3] & C
        self._store(a, d, value >> 1 | carry << 7)
        self._flags(C, value & 1)

    def i_rlf(self, f, d):
        a = self.data(f)
        value = self.read(a)
        carry = self.mem[3] & C
        self._store(a, d, (value << 1 | carry) & 0xFF)
        self._flags(C, value >> 7)

    def _shifted(self, a: int, d: int, value: int, carry: int) -> None:
        self._store(a, d, value)
        self._flags(C | Z, carry | (0 if value else Z))

    def i_lslf(self, f, d):
        a = self.data(f)
        value = self.read(a)
        self._shifted(a, d, value << 1 & 0xFF, value >> 7)

    def i_lsrf(self, f, d):
        a = self.data(f)
        value = self.read(a)
        self._shifted(a, d, value >> 1, value & 1)

    def i_asrf(self, f, d):
        a = self.data(f)
        value = self.read(a)
        self._shifted(a, d, value >> 1 | value & 0x80, value & 1)

    def i_bcf(self, f, mask):
        a = self.data(f)
        self.rmw = True                                     # a port is read here only to be written again
        value = self.read(a)
        self.rmw = False
        self.write(a, value & ~mask)

    def i_bsf(self, f, mask):
        a = self.data(f)
        self.rmw = True
        value = self.read(a)
        self.rmw = False
        self.write(a, value | mask)

    def i_btfsc(self, f, mask):
        if not self.read(self.data(f)) & mask:
            self._skip()

    def i_btfss(self, f, mask):
        if self.read(self.data(f)) & mask:
            self._skip()

    def i_goto(self, k, _):
        self.pc = ((self.mem[0x0A] & 0x78) << 8 | k) % len(self.flash)
        self.cycles += 1

    def i_call(self, k, _):
        self._push(self.pc)
        self.i_goto(k, 0)

    def i_return(self, a, b):
        self.pc = self._pop()
        if self.pc >= len(self.flash):
            self._beyond()
        self.cycles += 1

    def _beyond(self) -> None:
        """A return address written through TOS, above the program memory: zeros there run on to address 0."""
        self.notes["beyond"] = "the program returned to an address above its program memory; it went on at 0"
        self.pc = 0

    def i_retlw(self, k, _):
        self.w = k
        self.i_return(0, 0)

    def i_retfie(self, a, b):
        mem = self.mem
        self.i_return(0, 0)
        if self.enhanced:
            shadow = mem[0xFE4:0xFEC]
            mem[3] = mem[3] & 0xF8 | shadow[0] & 7
            self.w, mem[8], mem[0x0A] = shadow[1], shadow[2], shadow[3]
            mem[4:8] = shadow[4:8]
        mem[0x0B] |= 0x80
        self.interrupt_depth -= 1
        self.state[0] = 1

    def i_movlw(self, k, _):
        self.w = k

    def _literal(self, value: int) -> None:
        self.w = value
        self.mem[3] = self.mem[3] & ~Z | (0 if value else Z)

    def i_iorlw(self, k, _):
        self._literal(self.w | k)

    def i_andlw(self, k, _):
        self._literal(self.w & k)

    def i_xorlw(self, k, _):
        self._literal(self.w ^ k)

    def i_addlw(self, k, _):
        self._add(self.void, 0, k, self.w)

    def i_sublw(self, k, _):
        self._add(self.void, 0, k, self.w ^ 0xFF, 1)

    def i_sleep(self, a, b):
        self._sleep()

    def i_clrwdt(self, a, b):
        self._clear_watchdog()
        self.mem[3] |= NOT_TO | NOT_PD

    def i_option(self, a, b):
        self.write(self.R["OPTION"], self.w)

    def i_tris(self, n, _):
        a = self.R.get("TRIS" + "ABC"[n - 5])
        if a is not None:
            self.write(a, self.w)

    def i_reset(self, a, b):
        self._later_reset("instruction")

    def i_callw(self, a, b):
        self._push(self.pc)
        self.pc = (self.mem[0x0A] << 8 | self.w) % len(self.flash)
        self.cycles += 1

    def i_brw(self, a, b):
        self.pc = (self.pc + self.w) % len(self.flash)
        self.cycles += 1

    def i_bra(self, k, _):
        self.pc = (self.pc + k) % len(self.flash)
        self.cycles += 1

    def i_movlb(self, k, _):
        self.mem[8] = k

    def i_movlp(self, k, _):
        self.mem[0x0A] = k

    def i_addfsr(self, n, k):
        self._set_fsr(n, self._fsr(n) + k & 0xFFFF)

    def _moved(self, n: int, mode: int) -> int:
        """The address of MOVIW and MOVWI: ++FSR, --FSR, FSR++ and FSR--."""
        fsr = self._fsr(n)
        after = fsr + (1, -1, 1, -1)[mode] & 0xFFFF
        self._set_fsr(n, after)
        return self._linear(after if mode < 2 else fsr)

    def _moviw_from(self, a: int) -> None:
        self._literal(self.read(a))

    def i_moviw(self, n, mode):
        self._moviw_from(self._moved(n, mode))

    def i_movwi(self, n, mode):
        self.write(self._moved(n, mode), self.w)

    def i_moviwk(self, n, k):
        self._moviw_from(self._linear(self._fsr(n) + k & 0xFFFF))

    def i_movwik(self, n, k):
        self.write(self._linear(self._fsr(n) + k & 0xFFFF), self.w)

    # -------------------------------------------------------------------- load
    def load_image(self, memory: dict[int, int]) -> None:
        """The words of an Intel HEX file of gpasm, XC8 or SDCC: bytes by address, two for each word."""
        self.flash[:] = [0x3FFF] * self.chip.flash
        self._code = [None] * self.chip.flash
        words = {}
        for address, value in memory.items():
            words[address >> 1] = words.get(address >> 1, 0x3FFF) & (0xFF00 if not address & 1 else 0x00FF) | value << 8 * (address & 1)
        config, data_at = (0x8007, 0xF000) if self.enhanced else (0x2007, 0x2100)
        found: dict[int, int] = {}
        outside = 0
        for at, word in words.items():
            if at < self.chip.flash:
                self.flash[at] = word & 0x3FFF
            elif at in (config, config + 1):
                found[at - config] = word & 0x3FFF
            elif data_at <= at < data_at + self.chip.eeprom:
                self.eeprom[at - data_at] = word & 0xFF
            elif not config - 7 <= at < config:             # ID locations
                outside += 1
        if outside:
            raise PicError(f"the HEX file has {outside} words outside the {self.chip.flash} words of the {self.chip.name}: "
                           "was it built for another chip?")
        self.configure(found)


def make_core(chip: str, clock_hz: float) -> "PicCore":
    if CHIPS[chip].family == "pic18":
        from .pic18_core import Pic18Core
        return Pic18Core(clock_hz, chip)
    return PicCore(clock_hz, chip)


__all__ = ["CHIPS", "NEVER", "PicCore", "PicError", "SyncNeeded", "make_core", "read_hex"]
