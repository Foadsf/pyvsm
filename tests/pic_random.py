"""Random programs for the three PIC instruction sets, used against gpsim (`scripts/compare_gpsim.py`).

They use every instruction of the core (peripherals are left alone), keep indirect addresses inside the
general purpose memory and always move forward, so that a run of a given length never leaves the program.
"""
from __future__ import annotations

import random

_BYTE = ("addwf", "andwf", "comf", "decf", "incf", "iorwf", "movf", "rlf", "rrf", "subwf", "swapf", "xorwf")
_LITERAL = ("movlw", "iorlw", "andlw", "xorlw", "sublw", "addlw")


class _Writer:
    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.lines: list[str] = []
        self.labels = 0

    def label(self) -> str:
        self.labels += 1
        return f"l{self.labels}"

    def add(self, *lines: str) -> None:
        self.lines.extend(lines)

    def k(self) -> int:
        return self.random.choice((0, 1, 0x0F, 0x10, 0x7F, 0x80, 0xFF, self.random.randrange(256), self.random.randrange(256)))


def mid_program(seed: int, enhanced: bool = False, items: int = 500) -> str:
    """For the PIC16F877A, or for the PIC16F1847 with `enhanced`."""
    w = _Writer(seed)
    r = w.random
    status = 3
    pool = [*range(0x20, 0x28), 0x70, 0x71]

    def f() -> int:
        return r.choice(pool)

    def d() -> str:
        return r.choice("fw")

    def simple() -> str:
        """One instruction that may follow a skip."""
        choice = r.randrange(8)
        if choice == 0:
            return f"{r.choice(_LITERAL)} {w.k()}"
        if choice == 1:
            return f"{r.choice(('bcf', 'bsf'))} {f()}, {r.randrange(8)}"
        if choice == 2:
            return r.choice((f"movwf {f()}", f"clrf {f()}", "clrw", "nop"))
        if choice == 3 and enhanced:
            return f"{r.choice(('addwfc', 'subwfb', 'lslf', 'lsrf', 'asrf'))} {f()}, {d()}"
        return f"{r.choice(_BYTE)} {f()}, {d()}"

    # Subroutines first, behind a jump.
    w.add("goto start",
          "table: addwf PCL, f", *[f"retlw {w.k()}" for _ in range(4)],
          "sub: " + simple(), simple(), "return",
          "sub2: call sub", simple(), f"retlw {w.k()}",
          "start:")
    for a in pool:
        w.add(f"movlw {w.k()}", f"movwf {a}")
    for _ in range(items):
        choice = r.randrange(100)
        if choice < 40:
            w.add(simple())
        elif choice < 46:                                   # flags, also as operand and destination
            w.add(r.choice((f"{r.choice(('bcf', 'bsf'))} {status}, {r.randrange(3)}", f"movf {status}, w", f"swapf {status}, w",
                            f"addwf {status}, w", f"btfsc {status}, {r.randrange(3)}\n{simple()}",
                            f"btfss {status}, {r.randrange(3)}\n{simple()}")))
        elif choice < 54:
            w.add(f"{r.choice(('btfsc', 'btfss'))} {f()}, {r.randrange(8)}", simple())
        elif choice < 60:
            w.add(f"movlw {r.choice((0, 1, 2, 0xFF, 0xFE))}", f"movwf {0x27}", f"{r.choice(('decfsz', 'incfsz'))} 0x27, {d()}", simple())
        elif choice < 66:                                   # goto over something
            after = w.label()
            w.add(f"goto {after}", simple(), simple(), f"{after}:")
        elif choice < 71:
            w.add(f"call {r.choice(('sub', 'sub2'))}")
        elif choice < 75:
            w.add(f"movlw {r.randrange(4)}", "call table")
        elif choice < 78:                                   # banks
            if enhanced:
                w.add(f"movlb {r.randrange(4)}", simple(), simple(), "movlb 0")
            else:
                bit = r.choice((5, 6))
                w.add(f"bsf {status}, {bit}", simple(), simple(), f"bcf {status}, {bit}")
        elif choice < 92 and not enhanced:                  # indirect, also with IRP
            w.add(f"movlw {r.choice((0x20, 0x27, 0x30, 0x70, 0xA0, 0xA5))}", "movwf FSR")
            if r.randrange(3) == 0:
                w.add(f"bsf {status}, 7")
            for _ in range(r.randrange(1, 4)):
                w.add(r.choice((f"{r.choice(_BYTE)} INDF, {d()}", "movwf INDF", "clrf INDF", f"bsf INDF, {r.randrange(8)}",
                                "incf FSR, f", "decf FSR, f", "movf FSR, w")))
            w.add(f"bcf {status}, 7")
        elif choice < 92:
            n = r.randrange(2)
            low, high = ("FSR0L", "FSR0H") if not n else ("FSR1L", "FSR1H")
            # The offsets stay in memory: gpsim counts no cycle for a write to an unimplemented address.
            address = r.choice((0x30, 0x48, 0xC0, 0x2020, 0x2050, 0x204F, 0x2100, 0x70, 0x140))
            w.add(f"movlw {address & 0xFF}", f"movwf {low}", f"movlw {address >> 8}", f"movwf {high}")
            for _ in range(r.randrange(1, 5)):
                w.add(r.choice((f"moviw {n}, {r.randrange(4)}", f"movwi {n}, {r.randrange(4)}", f"moviwk {n}, {r.randrange(-8, 8)}",
                                f"movwik {n}, {r.randrange(-8, 8)}", f"addfsr {n}, {r.randrange(-6, 7)}",
                                f"{r.choice(_BYTE)} {r.choice(('INDF0', 'INDF1'))}, {d()}", f"movf {low}, w")))
        elif enhanced and choice < 95:
            after = w.label()
            w.add(f"bra {after}", simple(), f"{after}:")
        elif enhanced and choice < 97:
            skip = r.randrange(3)
            w.add(f"movlw {skip}", "brw", simple(), simple(), simple())
        elif enhanced and choice < 99:
            w.add("movlp 0", "movlw 6", "callw")            # 6 is the address of "sub"
        else:
            w.add(f"movf {f()}, w")
    w.add("done: goto done")
    return "\n".join(w.lines)


def pic18_program(seed: int, items: int = 350) -> str:
    """For the PIC18F452 and its relatives."""
    w = _Writer(seed)
    r = w.random
    status = 0xFD8
    pool = [*range(0x10, 0x18), 0x120, 0x121, 0x122, 0x123]
    byte = ("addwf", "addwfc", "andwf", "comf", "decf", "incf", "iorwf", "movf", "rlcf", "rlncf", "rrcf", "rrncf", "subfwb",
            "subwf", "subwfb", "swapf", "xorwf")
    single = ("setf", "clrf", "negf", "movwf", "mulwf")

    def f() -> int:
        return r.choice(pool)

    def d() -> str:
        return r.choice("fw")

    def simple() -> str:
        choice = r.randrange(9)
        if choice == 0:
            return f"{r.choice((*_LITERAL, 'mullw'))} {w.k()}"
        if choice == 1:
            return f"{r.choice(('bcf', 'bsf', 'btg'))} {f()}, {r.randrange(8)}"
        if choice == 2:
            return f"{r.choice(single)} {f()}"
        if choice == 3:
            # DAW after a sum of two BCD numbers, its use: gpsim differs from the data sheet on other values of W.
            x, y = (r.randrange(10) * 16 + r.randrange(10) for _ in range(2))
            if (x + y) >> 4 == 0xF and (x + y) & 15 > 9:    # gpsim loses the carry here (78 + 83 gives 01)
                y = 0
            bcd = f"movlw {x}\naddlw {y}\ndaw"
            return r.choice(("nop", f"movlb {r.choice((0, 1))}", bcd))
        return f"{r.choice(byte)} {f()}, {d()}"

    def any_one() -> str:
        """One instruction, also a two-word one, to stand behind a skip."""
        choice = r.randrange(6)
        if choice == 0:
            return f"movff {f()}, {f()}"
        if choice == 1:
            return f"lfsr {r.randrange(3)}, {0x200 + r.randrange(64)}"
        return simple().split("\n")[0]

    w.add("goto start",
          "sub: " + simple(), simple(), "return",
          "fast: " + simple(), "return 1",
          "sub2: rcall sub", simple(), f"retlw {w.k()}",
          "start:")
    w.add("movlb 1")
    for a in pool:
        w.add(f"movlw {w.k()}", f"movwf {a}")
    for n in range(3):
        w.add(f"lfsr {n}, {0x200 + 64 * n}")
    for _ in range(items):
        choice = r.randrange(100)
        if choice < 36:
            w.add(simple())
        elif choice < 42:
            # STATUS is not copied: gpsim computes OV differently (see scripts/compare_gpsim.py).
            bit = r.choice((0, 1, 2, 4))
            w.add(r.choice((f"{r.choice(('bcf', 'bsf', 'btg'))} {status}, {r.randrange(5)}",
                            f"btfsc {status}, {bit}\nnop", f"btfss {status}, {bit}\n{any_one()}")))
        elif choice < 52:
            skip = r.choice((f"btfsc {f()}, {r.randrange(8)}", f"btfss {f()}, {r.randrange(8)}", f"cpfslt {f()}", f"cpfseq {f()}",
                             f"cpfsgt {f()}", f"tstfsz {f()}", f"{r.choice(('decfsz', 'incfsz', 'infsnz', 'dcfsnz'))} {f()}, {d()}",
                             f"btfsc {status}, {r.choice((0, 1, 2, 4))}"))
            w.add(skip, any_one())
        elif choice < 56:
            value = r.choice((0, 1, 0xFF))
            w.add(f"movlw {value}", "movwf 0x17",
                  f"{r.choice(('tstfsz 0x17', 'decfsz 0x17, f', 'incfsz 0x17, w', 'cpfseq 0x17'))}", any_one())
        elif choice < 66:
            after = w.label()
            jump = r.choice(("bz", "bnz", "bc", "bnc", "bn", "bnn", "bra", "goto"))
            w.add(f"{jump} {after}", simple(), simple(), f"{after}:")
        elif choice < 74:
            w.add(r.choice(("call sub", "rcall sub", "call sub2", "rcall sub2", "call fast, 1")))
        elif choice < 88:
            n = r.randrange(3)
            names = [f"{kind}{n}" for kind in ("INDF", "POSTINC", "POSTDEC", "PREINC", "PLUSW")]
            name = r.choice(names)
            if name.startswith("PLUSW"):
                w.add(f"movlw {r.choice((0, 1, 5, 0xFF, 0xFB, 0x10))}")
            ways = [f"{r.choice(byte)} {name}, w", f"{r.choice(('setf', 'clrf', 'movwf', 'mulwf'))} {name}", f"movff {name}, {f()}",
                    f"movff {f()}, {name}", f"movf FSR{n}L, w"]
            if name.startswith(("INDF", "PLUSW")):          # gpsim reads another byte when the FSR moves in a read-modify-write
                ways += [f"{r.choice(byte)} {name}, f", f"negf {name}", f"{r.choice(('bsf', 'bcf', 'btg'))} {name}, {r.randrange(8)}"]
            w.add(r.choice(ways))
            if r.randrange(8) == 0:
                w.add(f"lfsr {n}, {0x200 + r.randrange(200)}")
        elif choice < 92:
            w.add(f"movlw {r.randrange(64)}", "movwf TBLPTRL", "clrf TBLPTRH", "clrf TBLPTRU",
                  r.choice(("tblrd", "tblrd+", "tblrd-", "tblrd+*")), "movf TABLAT, w", "movf TBLPTRL, w")
        elif choice < 95:
            w.add("push", r.choice(("movf TOSL, w", "movf STKPTR, w")), "pop")
        elif choice < 97:
            w.add(f"movff {f()}, {f()}")
        else:
            w.add(r.choice(("movf PRODL, w", "movf PRODH, w", "movf WREG, w", "incf WREG, f", "movf PCL, w", "movf BSR, w")))
    w.add("done: bra done")
    return "\n".join(w.lines)
