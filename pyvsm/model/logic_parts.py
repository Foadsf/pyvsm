"""The 74 and 4000 series logic packages, as tables of what each pin does.

One description per function number, written from the function tables of the public data sheets (TI,
Nexperia, ON Semiconductor). `pyvsm.netlist.logic_families` turns a description into XSPICE elements
with the levels and delays of the family. A pin name that starts with "/" is active low; in the
functions below a signal always means the level at the pin, without the slash.
"""

from __future__ import annotations

from functools import lru_cache


class Logic:
    """What is inside a package. Signals are pins and internal nodes; "~x" is x inverted."""

    def __init__(self) -> None:
        self.left: list[str] = []               # pins, with "/" for active low
        self.right: list[str] = []
        self.inputs: list[str] = []             # signal names of pins that are read
        self.nodes: list[tuple] = []            # (name, deps, function)
        self.outputs: dict[str, tuple] = {}     # pin -> (source signal, enable signal or "", "" | "oc" | "weak")
        self.ffs: list[tuple] = []              # (name, "ff" | "latch", data, clock or enable, set, reset)
        self.delays: list[tuple] = []           # (name, source, seconds)
        self.switches: list[tuple] = []         # (pin, pin, control signal)
        self.schmitt: set[str] = set()
        self.linear: list[tuple] = []           # (input, output pin, pin that forces high): inverters that also amplify
        self.monostables: list[tuple] = []      # (RC pin, C pin, discharge signal, low node, done node)

    def pin(self, name: str, side: str = "") -> str:
        signal = name.lstrip("/")
        pins = self.right if side == "right" else self.left
        if name not in self.left and name not in self.right:
            pins.append(name)
        return signal

    def read(self, names: str) -> None:
        for name in names.split():
            signal = self.pin(name)
            if signal not in self.inputs:
                self.inputs.append(signal)

    def node(self, name: str, deps: str, function) -> str:
        self.nodes.append((name, tuple(deps.split()), function))
        return name

    def out(self, pin: str, deps: str, function=None, enable: str = "", kind: str = "") -> None:
        self.pin(pin, "right")
        if function is not None:
            source = self.node("out:" + pin, deps, function)
        else:
            source = deps
        self.outputs[pin] = (source, enable, kind)

    def ff(self, name: str, data: str, clock: str, set_: str = "", reset: str = "") -> str:
        self.ffs.append((name, "ff", data, clock, set_, reset))
        return name

    def latch(self, name: str, data: str, enable: str, set_: str = "", reset: str = "") -> str:
        self.ffs.append((name, "latch", data, enable, set_, reset))
        return name

    def switch(self, a: str, b: str, control: str) -> None:
        self.pin(a)
        self.pin(b, "right")
        self.switches.append((a, b, control))


# ------------------------------------------------------------------------------ gates
def _and(v):
    return all(v)


def _or(v):
    return any(v)


def _xor(v):
    return sum(v) & 1


def gates(count: int, width: int, function, invert: bool, kind: str = "", schmitt: bool = False):
    def build(p: Logic) -> None:
        for g in range(1, count + 1):
            prefix = str(g) if count > 1 else ""
            names = [prefix + "ABCDEFGH"[i] for i in range(width)]
            p.read(" ".join(names))
            if width == 1 and invert and not schmitt and not kind:
                p.pin(prefix + "Y", "right")
                p.linear.append((names[0], prefix + "Y", ""))      # inverters make RC and crystal oscillators
                continue
            p.out(prefix + "Y", " ".join(names), lambda v, n=names: bool(function([v[x] for x in n])) != invert, kind=kind)
            if schmitt:
                p.schmitt.update(names)
    return build


def buffers(count: int, invert: bool, enables: list[tuple[str, range]]):
    """Three-state drivers; `enables` gives each enable pin and the drivers it serves."""
    def build(p: Logic) -> None:
        for enable, served in enables:
            p.read(enable)
            signal = enable.lstrip("/")
            on = p.node("on " + signal, signal, (lambda v, s=signal: not v[s]) if enable.startswith("/") else (lambda v, s=signal: v[s]))
            for n in served:
                p.read(f"A{n}" if count > 4 else f"{n}A")
                a = f"A{n}" if count > 4 else f"{n}A"
                p.out(f"Y{n}" if count > 4 else f"{n}Y", "~" + a if invert else a, enable=on)
    return build


def transceiver(p: Logic) -> None:
    p.read("DIR /G " + " ".join(f"A{n}" for n in range(1, 9)))
    for n in range(1, 9):
        p.pin(f"B{n}", "right")
        p.inputs.append(f"B{n}")
    p.node("ab", "DIR G", lambda v: v["DIR"] and not v["G"])
    p.node("ba", "DIR G", lambda v: not v["DIR"] and not v["G"])
    for n in range(1, 9):
        p.outputs[f"B{n}"] = (f"A{n}", "ab", "")
        p.outputs[f"A{n}"] = (f"B{n}", "ba", "")


# ------------------------------------------------------------------ decoders, multiplexers
def _number(v, names: str) -> int:
    """The binary number on these signals, the first one the lowest bit."""
    return sum(bool(v[name]) << i for i, name in enumerate(names.split()))


def d42(p):
    p.read("A B C D")
    for n in range(10):
        p.out(f"/Y{n}", "A B C D", lambda v, n=n: _number(v, "A B C D") != n)


def d4028(p):
    p.read("A B C D")
    for n in range(10):
        p.out(f"Q{n}", "A B C D", lambda v, n=n: _number(v, "A B C D") == n)


# Which numbers light each segment. The '47/'48 show 6 without the top bar and 9 without the bottom one.
SEGMENTS_7448 = {"a": (0, 2, 3, 5, 7, 8, 9, 13), "b": (0, 1, 2, 3, 4, 7, 8, 9, 12), "c": (0, 1, 3, 4, 5, 6, 7, 8, 9, 11),
                 "d": (0, 2, 3, 5, 6, 8, 10, 11, 13, 14), "e": (0, 2, 6, 8, 10, 14), "f": (0, 4, 5, 6, 8, 9, 12, 13, 14),
                 "g": (2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14)}
# The 4511 has the same digits 0..9 and blanks the rest; the 4026 draws 6 and 9 with their bars.
SEGMENTS_4511 = {s: tuple(n for n in numbers if n < 10) for s, numbers in SEGMENTS_7448.items()}
SEGMENTS_4026 = {s: tuple(sorted({*numbers, *((6,) if s == "a" else ()), *((9,) if s == "d" else ())})) for s, numbers in SEGMENTS_4511.items()}


def decoder47(open_collector: bool):
    def build(p):
        p.read("A B C D /LT /RBI /BI")
        inputs = "A B C D LT RBI BI"

        def lit(v, numbers):
            n = _number(v, "A B C D")
            if not v["BI"]:
                return False
            if not v["LT"]:
                return True
            return not (not v["RBI"] and n == 0) and n in numbers

        for segment, numbers in SEGMENTS_7448.items():
            if open_collector:          # '47: the output sinks current to light the segment
                p.out("/" + segment, inputs, lambda v, m=numbers: not lit(v, m), kind="oc")
            else:                       # '48: 2 kohm pull-up inside
                p.out(segment, inputs, lambda v, m=numbers: lit(v, m), kind="weak")
        p.out("/RBO", "A B C D LT RBI BI", lambda v: v["BI"] and not (v["LT"] and not v["RBI"] and _number(v, "A B C D") == 0))
    return build


def d4511(p):
    p.read("A B C D /LT /BL LE")
    p.node("open", "LE", lambda v: not v["LE"])
    for name in "ABCD":
        p.latch("h" + name, name, "open")
    for segment, numbers in SEGMENTS_4511.items():
        p.out(segment, "hA hB hC hD LT BL",
              lambda v, m=numbers: not v["LT"] or v["BL"] and _number(v, "hA hB hC hD") in m)


def d138(p):
    p.read("A B C G1 /G2A /G2B")
    for n in range(8):
        p.out(f"/Y{n}", "A B C G1 G2A G2B",
              lambda v, n=n: not (v["G1"] and not v["G2A"] and not v["G2B"] and _number(v, "A B C") == n))


def d139(p):
    for u in "12":
        p.read(f"{u}A {u}B /{u}G")
        for n in range(4):
            p.out(f"/{u}Y{n}", f"{u}A {u}B {u}G", lambda v, u=u, n=n: v[f"{u}G"] or _number(v, f"{u}A {u}B") != n)


def d154(p):
    p.read("A B C D /G1 /G2")
    for n in range(16):
        p.out(f"/Y{n}", "A B C D G1 G2", lambda v, n=n: v["G1"] or v["G2"] or _number(v, "A B C D") != n)


def d147(p):
    names = " ".join(str(n) for n in range(1, 10))
    p.read(" ".join(f"/{n}" for n in range(1, 10)))
    for bit, pin in enumerate(("/A", "/B", "/C", "/D")):
        p.out(pin, names, lambda v, bit=bit: not max((n for n in range(1, 10) if not v[str(n)]), default=0) >> bit & 1)


def d148(p):
    p.read(" ".join(f"/{n}" for n in range(8)) + " /EI")
    names = "0 1 2 3 4 5 6 7 EI"
    p.node("any", "0 1 2 3 4 5 6 7", lambda v: not all(v.values()))

    def highest(v):
        return max((n for n in range(8) if not v[str(n)]), default=0)

    for bit, pin in enumerate(("/A0", "/A1", "/A2")):
        p.out(pin, names, lambda v, bit=bit: v["EI"] or not highest(v) >> bit & 1)
    p.out("/GS", "EI any", lambda v: v["EI"] or not v["any"])
    p.out("/EO", "EI any", lambda v: v["EI"] or v["any"])


def d151(p):
    data = " ".join(f"D{n}" for n in range(8))
    p.read(data + " A B C /G")
    # Two halves of four, so that no table has more than eleven inputs.
    p.node("low", "D0 D1 D2 D3 A B", lambda v: v[f"D{_number(v, 'A B')}"])
    p.node("high", "D4 D5 D6 D7 A B", lambda v: v[f"D{4 + _number(v, 'A B')}"])
    p.out("Y", "low high C G", lambda v: not v["G"] and v["high" if v["C"] else "low"])
    p.out("/W", "~out:Y")


def d153(p):
    p.read("A B")
    for u in "12":
        data = " ".join(f"{u}C{n}" for n in range(4))
        p.read(f"/{u}G {data}")
        p.out(f"{u}Y", f"{data} A B {u}G", lambda v, u=u: not v[f"{u}G"] and v[f"{u}C{_number(v, 'A B')}"])


def mux157(invert: bool):
    def build(p):
        p.read("SEL /G")
        for u in "1234":
            p.read(f"{u}A {u}B")
            p.out(f"{u}Y", f"{u}A {u}B SEL G",
                  lambda v, u=u: (not v["G"] and v[f"{u}B" if v["SEL"] else f"{u}A"]) != invert)
    return build


# ------------------------------------------------------------------- flip-flops, latches
def _flip_flop(p: Logic, unit: str, data: str, clock: str, preset: str, clear: str, active_low: bool) -> None:
    """A flip-flop with asynchronous preset and clear: while both act, both outputs are high ('74, '112) or
    low (4013, 4027), as the function tables say."""
    ff = "q" + unit
    on = (lambda v, n: not v[n]) if active_low else (lambda v, n: v[n])
    signals = [s for s in (preset, clear) if s]
    set_ = reset = ""
    if preset and clear:
        set_ = p.node("set" + unit, f"{preset} {clear}", lambda v: on(v, preset) and not on(v, clear))
        reset = p.node("rst" + unit, f"{preset} {clear}", lambda v: on(v, clear) and not on(v, preset))
    elif clear:
        reset = "~" + clear if active_low else clear
    p.ff(ff, data, clock, set_, reset)
    if not signals:
        p.out(f"{unit}Q", ff)
        p.out(f"/{unit}Q", "~" + ff)
        return
    deps = " ".join([ff, *signals])

    def q(v):
        if preset and on(v, preset):
            return True if active_low else not (clear and on(v, clear))
        return False if clear and on(v, clear) else v[ff]

    def not_q(v):
        if clear and on(v, clear):
            return True if active_low else not (preset and on(v, preset))
        return False if preset and on(v, preset) else not v[ff]

    p.out(f"{unit}Q", deps, q)
    p.out(f"/{unit}Q", deps, not_q)


def d74(p):
    for u in "12":
        p.read(f"{u}D {u}CLK /{u}PRE /{u}CLR")
        _flip_flop(p, u, f"{u}D", f"{u}CLK", f"{u}PRE", f"{u}CLR", True)


def d4013(p):
    for u in "12":
        p.read(f"{u}D {u}CLK {u}S {u}R")
        _flip_flop(p, u, f"{u}D", f"{u}CLK", f"{u}S", f"{u}R", False)


def jk(preset: bool, clear: bool = True, falling: bool = True, k_low: bool = False, active_low: bool = True):
    def build(p):
        for u in "12":
            bar = "/" if active_low else ""
            j, k = f"{u}J", f"{u}K"
            p.read(f"{j} {'/' if k_low else ''}{k} {'/' if falling else ''}{u}CLK")
            if preset:
                p.read(f"{bar}{u}{'PRE' if active_low else 'S'}")
            if clear:
                p.read(f"{bar}{u}{'CLR' if active_low else 'R'}")
            ff = "q" + u
            data = p.node("d" + u, f"{j} {k} {ff}",
                          lambda v, j=j, k=k, ff=ff: (v[j] and not v[ff]) or ((v[k] if k_low else not v[k]) and v[ff]))
            _flip_flop(p, u, data, ("~" if falling else "") + f"{u}CLK",
                       f"{u}{'PRE' if active_low else 'S'}" if preset else "",
                       f"{u}{'CLR' if active_low else 'R'}" if clear else "", active_low)
    return build


def d75(p):
    p.read("1D 2D 3D 4D E12 E34")
    for n in "1234":
        q = p.latch("q" + n, n + "D", "E12" if n in "12" else "E34")
        p.out(f"{n}Q", q)
        p.out(f"/{n}Q", "~" + q)


def register(bits: int, latch: bool, clear: bool, enable: bool, complement: bool = False):
    def build(p):
        names = [f"{n}D" for n in range(1, bits + 1)]
        p.read(" ".join(names) + (" LE" if latch else " CLK") + (" /CLR" if clear else "") + (" /OE" if enable else ""))
        on = p.node("on", "OE", lambda v: not v["OE"]) if enable else ""
        for n, name in enumerate(names, 1):
            q = f"q{n}"
            if latch:
                p.latch(q, name, "LE")
            else:
                p.ff(q, name, "CLK", reset="~CLR" if clear else "")
            p.out(f"{n}Q", q, enable=on)
            if complement:
                p.out(f"/{n}Q", "~" + q)
    return build


def d173(p):
    p.read("1D 2D 3D 4D CLK /G1 /G2 CLR /M /N")
    on = p.node("on", "M N", lambda v: not v["M"] and not v["N"])
    p.node("take", "G1 G2", lambda v: not v["G1"] and not v["G2"])
    for n in "1234":
        data = p.node("d" + n, f"{n}D q{n} take", lambda v, n=n: v[f"{n}D"] if v["take"] else v[f"q{n}"])
        p.ff("q" + n, data, "CLK", reset="CLR")
        p.out(f"{n}Q", "q" + n, enable=on)


def shift595(p):
    p.read("SER SRCLK /SRCLR RCLK /OE")
    on = p.node("on", "OE", lambda v: not v["OE"])
    previous = "SER"
    for letter in "ABCDEFGH":
        previous = p.ff("s" + letter, previous, "SRCLK", reset="~SRCLR")
        p.ff("r" + letter, previous, "RCLK")
        p.out("Q" + letter, "r" + letter, enable=on)
    p.out("QH'", "sH")


def shift164(p):
    p.read("A B CLK /CLR")
    previous = p.node("in", "A B", lambda v: v["A"] and v["B"])
    for letter in "ABCDEFGH":
        previous = p.ff("q" + letter, previous, "CLK", reset="~CLR")
        p.out("Q" + letter, previous)


def shift165(p):
    p.read("/PL CLK INH SER A B C D E F G H")
    clock = p.node("clock", "CLK INH", lambda v: v["CLK"] or v["INH"])
    previous = "SER"
    for letter in "ABCDEFGH":
        set_ = p.node("set" + letter, f"PL {letter}", lambda v, x=letter: not v["PL"] and v[x])
        reset = p.node("rst" + letter, f"PL {letter}", lambda v, x=letter: not v["PL"] and not v[x])
        previous = p.ff("q" + letter, previous, clock, set_, reset)
    p.out("QH", "qH")
    p.out("/QH", "~qH")


def shift166(p):
    p.read("SH CLK INH /CLR SER A B C D E F G H")
    clock = p.node("clock", "CLK INH", lambda v: v["CLK"] or v["INH"])
    previous = "SER"
    for letter in "ABCDEFGH":
        data = p.node("d" + letter, f"SH {letter} {previous}", lambda v, x=letter, y=previous: v[y] if v["SH"] else v[x])
        previous = p.ff("q" + letter, data, clock, reset="~CLR")
    p.out("QH", "qH")


def shift194(p):
    p.read("A B C D SR SL S0 S1 CLK /CLR")
    q = ["qA", "qB", "qC", "qD"]
    for i, letter in enumerate("ABCD"):
        right, left = q[i - 1] if i else "SR", q[i + 1] if i < 3 else "SL"
        deps = f"S0 S1 {letter} {right} {left} {q[i]}"
        data = p.node("d" + letter, deps,
                      lambda v, names=(q[i], right, left, letter): v[names[_number(v, "S0 S1")]])
        p.ff(q[i], data, "CLK", reset="~CLR")
        p.out("Q" + letter, q[i])


def shift299(p):
    p.read("SR SL S0 S1 CLK /CLR /G1 /G2")
    letters = "ABCDEFGH"
    on = p.node("on", "S0 S1 G1 G2", lambda v: not v["G1"] and not v["G2"] and not (v["S0"] and v["S1"]))
    for i, letter in enumerate(letters):
        pin = f"IO{letter}"
        p.pin(pin, "right")
        p.inputs.append(pin)
        right, left = f"q{letters[i - 1]}" if i else "SR", f"q{letters[i + 1]}" if i < 7 else "SL"
        data = p.node("d" + letter, f"S0 S1 {pin} {right} {left} q{letter}",
                      lambda v, names=("q" + letter, right, left, pin): v[names[_number(v, "S0 S1")]])
        p.ff("q" + letter, data, "CLK", reset="~CLR")
        p.outputs[pin] = ("q" + letter, on, "")
    p.out("QA'", "qA")
    p.out("QH'", "qH")


def sr_latches(active_low: bool):
    def build(p):
        p.read("EN")
        for u in "1234":
            bar = "/" if active_low else ""
            p.read(f"{bar}{u}S {bar}{u}R")
            if active_low:          # 4044: reset wins
                set_ = lambda v, u=u: not v[f"{u}S"] and v[f"{u}R"]
                reset = lambda v, u=u: not v[f"{u}R"]
            else:                   # 4043: set wins
                set_ = lambda v, u=u: v[f"{u}S"]
                reset = lambda v, u=u: v[f"{u}R"] and not v[f"{u}S"]
            p.latch("q" + u, "zero", "zero", p.node("s" + u, f"{u}S {u}R", set_), p.node("r" + u, f"{u}S {u}R", reset))
            p.out(f"{u}Q", "q" + u, enable="EN")
    return build


def d4094(p):
    p.read("D CLK STR OE")
    previous = "D"
    for n in range(1, 9):
        previous = p.ff(f"s{n}", previous, "CLK")
        p.latch(f"r{n}", previous, "STR")
        p.out(f"Q{n}", f"r{n}", enable="OE")
    p.out("QS", "s8")
    p.ff("late", "s8", "~CLK")
    p.out("QS'", "late")


# ----------------------------------------------------------------------------- counters
def _count(p: Logic, names: list[str], clock: str, step, reset: str = "", set_: str = "", extra: str = "") -> None:
    """A synchronous counter: `step(value, v)` gives the next value from the present one and the signals in `extra`."""
    deps = " ".join([*names, *extra.split()])
    for i, name in enumerate(names):
        data = p.node("next " + name, deps, lambda v, i=i: step(_number(v, " ".join(names)), v) >> i & 1)
        p.ff(name, data, clock, set_, reset)


def _ripple(p: Logic, names: list[str], clock: str, reset: str) -> None:
    """A chain of toggling stages; each one is clocked by the falling edge of the one before."""
    for name in names:
        p.ff(name, "~" + name, clock, reset=reset)
        clock = "~" + name


def _loadable(p: Logic, names: list[str], data: list[str], load: str, clear: str) -> tuple[list[str], list[str]]:
    """Set and reset signals for an asynchronous load and clear; `load` and `clear` are (deps, active)."""
    sets, resets = [], []
    deps = " ".join(dict.fromkeys((*load[0].split(), *clear[0].split())))
    for name, pin in zip(names, data):
        sets.append(p.node("set " + name, f"{deps} {pin}", lambda v, pin=pin: load[1](v) and v[pin] and not clear[1](v)))
        resets.append(p.node("rst " + name, f"{deps} {pin}", lambda v, pin=pin: clear[1](v) or load[1](v) and not v[pin]))
    return sets, resets


def _toggle_and_five(p: Logic, unit: str, clock_a: str, clock_b: str, set9: str, clear: str) -> None:
    """The two halves of a '90: divide by two, and by five."""
    a, b, c, d = (f"{unit}Q{x}" for x in "ABCD")
    p.ff(a, "~" + a, "~" + clock_a, set9, clear)
    five = [b, c, d]
    for i, name in enumerate(five):
        data = p.node("next " + name, " ".join(five), lambda v, i=i: ((_number(v, " ".join(five)) + 1) % 5) >> i & 1)
        set_ = set9 if i == 2 else ""
        reset = clear if i == 2 else p.node("off " + name, f"{set9} {clear}", lambda v: any(v.values())) if set9 else clear
        p.ff(name, data, "~" + clock_b, set_, reset)
    for name in (a, *five):
        p.out(name, name)


def d90(p):
    p.read("/CKA /CKB R01 R02 R91 R92")
    nine = p.node("nine", "R91 R92", lambda v: v["R91"] and v["R92"])
    zero = p.node("zero", "R01 R02 R91 R92", lambda v: v["R01"] and v["R02"] and not (v["R91"] and v["R92"]))
    _toggle_and_five(p, "", "CKA", "CKB", nine, zero)


def d390(p):
    for u in "12":
        p.read(f"/{u}CKA /{u}CKB {u}CLR")
        _toggle_and_five(p, u, f"{u}CKA", f"{u}CKB", "", f"{u}CLR")


def d92(p):
    p.read("/CKA /CKB R01 R02")
    zero = p.node("zero", "R01 R02", lambda v: v["R01"] and v["R02"])
    p.ff("QA", "~QA", "~CKA", reset=zero)
    six = (0, 1, 2, 4, 5, 6)                    # QD QC QB as the data sheet lists them
    _count(p, ["QB", "QC", "QD"], "~CKB", lambda n, v: six[(six.index(n) + 1) % 6] if n in six else 0, reset=zero)
    for name in ("QA", "QB", "QC", "QD"):
        p.out(name, name)


def d93(p):
    p.read("/CKA /CKB R01 R02")
    zero = p.node("zero", "R01 R02", lambda v: v["R01"] and v["R02"])
    p.ff("QA", "~QA", "~CKA", reset=zero)
    _ripple(p, ["QB", "QC", "QD"], "~CKB", zero)
    for name in ("QA", "QB", "QC", "QD"):
        p.out(name, name)


def d393(p):
    for u in "12":
        p.read(f"/{u}CLK {u}CLR")
        names = [f"{u}Q{x}" for x in "ABCD"]
        _ripple(p, names, f"~{u}CLK", f"{u}CLR")
        for name in names:
            p.out(name, name)


def _up(value: int, top: int) -> int:
    return 0 if value == top else value + 1 & 15


def _down(value: int, top: int) -> int:
    return top if value == 0 else value - 1


def d160(top: int, sync_clear: bool):
    def build(p):
        p.read("A B C D ENP ENT /LOAD /CLR CLK")
        q = ["QA", "QB", "QC", "QD"]
        for i, (name, pin) in enumerate(zip(q, "ABCD")):
            def data(v, i=i, pin=pin):
                if sync_clear and not v["CLR"]:
                    return False
                if not v["LOAD"]:
                    return v[pin]
                n = _number(v, "QA QB QC QD")
                return (_up(n, top) if v["ENP"] and v["ENT"] else n) >> i & 1
            d = p.node("next " + name, f"QA QB QC QD {pin} ENP ENT LOAD" + (" CLR" if sync_clear else ""), data)
            p.ff(name, d, "CLK", reset="" if sync_clear else "~CLR")
            p.out(name, name)
        p.out("RCO", "QA QB QC QD ENT", lambda v: v["ENT"] and _number(v, "QA QB QC QD") == top)
    return build


def d168(top: int):
    def build(p):
        p.read("A B C D /ENP /ENT /LOAD UD CLK")
        q = ["QA", "QB", "QC", "QD"]
        for i, (name, pin) in enumerate(zip(q, "ABCD")):
            def data(v, i=i, pin=pin):
                if not v["LOAD"]:
                    return v[pin]
                n = _number(v, "QA QB QC QD")
                if not v["ENP"] and not v["ENT"]:
                    n = _up(n, top) if v["UD"] else _down(n, top)
                return n >> i & 1
            p.ff(name, p.node("next " + name, f"QA QB QC QD {pin} ENP ENT LOAD UD", data), "CLK")
            p.out(name, name)
        p.out("/RCO", "QA QB QC QD ENT UD",
              lambda v: v["ENT"] or _number(v, "QA QB QC QD") != (top if v["UD"] else 0))
    return build


def d190(top: int):
    def build(p):
        p.read("A B C D /CTEN DU /LOAD CLK")
        q = ["QA", "QB", "QC", "QD"]
        sets, resets = _loadable(p, q, list("ABCD"), ("LOAD", lambda v: not v["LOAD"]), ("", lambda v: False))
        for i, name in enumerate(q):
            def data(v, i=i):
                n = _number(v, "QA QB QC QD")
                if not v["CTEN"]:
                    n = _down(n, top) if v["DU"] else _up(n, top)
                return n >> i & 1
            p.ff(name, p.node("next " + name, "QA QB QC QD CTEN DU", data), "CLK", sets[i], resets[i])
            p.out(name, name)
        p.out("MAXMIN", "QA QB QC QD DU", lambda v: _number(v, "QA QB QC QD") == (0 if v["DU"] else top))
        p.out("/RCO", "out:MAXMIN CLK CTEN", lambda v: not (v["out:MAXMIN"] and not v["CLK"] and not v["CTEN"]))
    return build


def d192(top: int):
    def build(p):
        p.read("A B C D UP DOWN /LOAD CLR")
        q = ["QA", "QB", "QC", "QD"]
        clock = p.node("clock", "UP DOWN", lambda v: v["UP"] and v["DOWN"])
        # Which input was low tells the direction of the count at the rising edge.
        p.latch("up", "zero", "zero", p.node("su", "UP DOWN", lambda v: not v["UP"] and v["DOWN"]),
                p.node("sd", "UP DOWN", lambda v: not v["DOWN"] and v["UP"]))
        sets, resets = _loadable(p, q, list("ABCD"), ("LOAD", lambda v: not v["LOAD"]), ("CLR", lambda v: v["CLR"]))
        for i, name in enumerate(q):
            data = p.node("next " + name, "QA QB QC QD up",
                          lambda v, i=i: (_up if v["up"] else _down)(_number(v, "QA QB QC QD"), top) >> i & 1)
            p.ff(name, data, clock, sets[i], resets[i])
            p.out(name, name)
        p.out("/CO", "QA QB QC QD UP", lambda v: v["UP"] or _number(v, "QA QB QC QD") != top)
        p.out("/BO", "QA QB QC QD DOWN", lambda v: v["DOWN"] or _number(v, "QA QB QC QD") != 0)
    return build


def d4017(p):
    p.read("CLK CE RST")
    q = ["c0", "c1", "c2", "c3"]
    clock = p.node("clock", "CLK CE", lambda v: v["CLK"] and not v["CE"])
    _count(p, q, clock, lambda n, v: 0 if n >= 9 else n + 1, reset="RST")
    for n in range(10):
        p.out(f"Q{n}", "c0 c1 c2 c3", lambda v, n=n: _number(v, "c0 c1 c2 c3") == n)
    p.out("CO", "c0 c1 c2 c3", lambda v: _number(v, "c0 c1 c2 c3") < 5)


def binary_chain(stages: int, shown: tuple[int, ...]):
    def build(p):
        p.read("/CLK RST")
        names = [f"q{n}" for n in range(1, stages + 1)]
        _ripple(p, names, "~CLK", "RST")
        for n in shown:
            p.out(f"Q{n}", f"q{n}")
    return build


def d4060(p):
    p.read("RS MR")
    p.pin("RTC", "right")
    p.pin("CTC", "right")
    p.linear += [("RS", "RTC", "MR"), ("RTC", "CTC", "")]       # reset also stops the oscillator
    p.inputs.append("CTC")
    names = [f"q{n}" for n in range(1, 15)]
    _ripple(p, names, "~CTC", "MR")
    for n in (4, 5, 6, 7, 8, 9, 10, 12, 13, 14):
        p.out(f"Q{n}", f"q{n}")


def d4510(top: int):
    def build(p):
        p.read("P1 P2 P3 P4 /CI UD PE RST CLK")
        q = ["Q1", "Q2", "Q3", "Q4"]
        sets, resets = _loadable(p, q, ["P1", "P2", "P3", "P4"], ("PE", lambda v: v["PE"]), ("RST", lambda v: v["RST"]))
        for i, name in enumerate(q):
            def data(v, i=i):
                n = _number(v, "Q1 Q2 Q3 Q4")
                if not v["CI"]:
                    n = _up(n, top) if v["UD"] else _down(n, top)
                return n >> i & 1
            p.ff(name, p.node("next " + name, "Q1 Q2 Q3 Q4 CI UD", data), "CLK", sets[i], resets[i])
            p.out(name, name)
        p.out("/CO", "Q1 Q2 Q3 Q4 CI UD", lambda v: v["CI"] or _number(v, "Q1 Q2 Q3 Q4") != (top if v["UD"] else 0))
    return build


def d4029(p):
    p.read("J1 J2 J3 J4 /CI UD BD PE CLK")
    q = ["Q1", "Q2", "Q3", "Q4"]
    sets, resets = _loadable(p, q, ["J1", "J2", "J3", "J4"], ("PE", lambda v: v["PE"]), ("", lambda v: False))
    for i, name in enumerate(q):
        def data(v, i=i):
            n, top = _number(v, "Q1 Q2 Q3 Q4"), 15 if v["BD"] else 9
            if not v["CI"]:
                n = _up(n, top) if v["UD"] else _down(n, top)
            return n >> i & 1
        p.ff(name, p.node("next " + name, "Q1 Q2 Q3 Q4 CI UD BD", data), "CLK", sets[i], resets[i])
        p.out(name, name)
    p.out("/CO", "Q1 Q2 Q3 Q4 CI UD BD",
          lambda v: v["CI"] or _number(v, "Q1 Q2 Q3 Q4") != ((15 if v["BD"] else 9) if v["UD"] else 0))


def dual_counter(top: int):
    def build(p):
        for u in "12":
            p.read(f"{u}CLK {u}EN {u}MR")
            q = [f"{u}Q{i}" for i in range(4)]
            clock = p.node("clock" + u, f"{u}CLK {u}EN", lambda v, u=u: v[f"{u}CLK"] or not v[f"{u}EN"])
            _count(p, q, clock, lambda n, v: _up(n, top), reset=f"{u}MR")
            for name in q:
                p.out(name, name)
    return build


def d4026(p):
    p.read("CLK INH RST DEI")
    q = ["c0", "c1", "c2", "c3"]
    clock = p.node("clock", "CLK INH", lambda v: v["CLK"] and not v["INH"])
    _count(p, q, clock, lambda n, v: 0 if n >= 9 else n + 1, reset="RST")
    for segment, numbers in SEGMENTS_4026.items():
        p.out(segment, "c0 c1 c2 c3 DEI", lambda v, m=numbers: v["DEI"] and _number(v, "c0 c1 c2 c3") in m)
    p.out("DEO", "DEI")
    p.out("CO", "c0 c1 c2 c3", lambda v: _number(v, "c0 c1 c2 c3") < 5)
    p.out("UCS", "c0 c1 c2 c3", lambda v: _number(v, "c0 c1 c2 c3") != 2)


# --------------------------------------------------------------------------- arithmetic
def adder(p):
    p.read("A1 A2 A3 A4 B1 B2 B3 B4 C0")
    carry = "C0"
    for n in "1234":
        p.out("S" + n, f"A{n} B{n} {carry}", lambda v, n=n, c=carry: (v[f"A{n}"] + v[f"B{n}"] + v[c]) & 1)
        carry = p.node("C" + n + "i", f"A{n} B{n} {carry}", lambda v, n=n, c=carry: v[f"A{n}"] + v[f"B{n}"] + v[c] > 1)
    p.out("C4", carry)


def d85(p):
    data = "A0 A1 A2 A3 B0 B1 B2 B3"
    p.read(data + " IAGB IALB IAEB")

    def compare(v):
        a, b = _number(v, "A0 A1 A2 A3"), _number(v, "B0 B1 B2 B3")
        return (a > b) - (a < b)

    p.node("greater", data, lambda v: compare(v) > 0)
    p.node("less", data, lambda v: compare(v) < 0)
    deps = "greater less IAGB IALB IAEB"

    def result(v):
        """(greater, less, equal) with the cascade inputs, as in the function table of the '85."""
        if v["greater"] or v["less"]:
            return v["greater"], v["less"], 0
        if v["IAEB"]:
            return 0, 0, 1
        return int(not v["IALB"]), int(not v["IAGB"]), 0

    for i, pin in enumerate(("QAGB", "QALB", "QAEB")):
        p.out(pin, deps, lambda v, i=i: result(v)[i])


def d181(p):
    p.read("A0 A1 A2 A3 B0 B1 B2 B3 S0 S1 S2 S3 M /CN")
    carry = p.node("c0", "CN", lambda v: not v["CN"])
    for n in range(4):
        a, b = f"A{n}", f"B{n}"
        p.node(f"p{n}", f"{a} {b} S0 S1", lambda v, a=a, b=b: v[a] or v[b] and v["S0"] or not v[b] and v["S1"])
        p.node(f"g{n}", f"{a} {b} S2 S3", lambda v, a=a, b=b: v[a] and not v[b] and v["S2"] or v[a] and v[b] and v["S3"])
        p.out(f"F{n}", f"p{n} g{n} {carry} M",
              lambda v, n=n, c=carry: not (v[f"p{n}"] ^ v[f"g{n}"]) if v["M"] else v[f"p{n}"] ^ v[f"g{n}"] ^ v[c])
        carry = p.node(f"c{n + 1}", f"g{n} p{n} {carry}", lambda v, n=n, c=carry: v[f"g{n}"] or v[f"p{n}"] and v[c])
    p.out("/CN4", "~" + carry)
    p.out("AEQB", "out:F0 out:F1 out:F2 out:F3", lambda v: all(v.values()), kind="oc")
    p.out("/P", "p0 p1 p2 p3", lambda v: not all(v.values()))
    p.out("/G", "g0 g1 g2 g3 p1 p2 p3",
          lambda v: not (v["g3"] or v["p3"] and (v["g2"] or v["p2"] and (v["g1"] or v["p1"] and v["g0"]))))


def d180(p):
    bits = "A B C D E F G H"
    p.read(bits + " EVEN ODD")
    p.node("odd", bits, lambda v: sum(v.values()) & 1)
    p.out("SEVEN", "odd EVEN ODD", lambda v: not v["ODD"] if v["EVEN"] == v["ODD"] else v["ODD" if v["odd"] else "EVEN"])
    p.out("SODD", "odd EVEN ODD", lambda v: not v["EVEN"] if v["EVEN"] == v["ODD"] else v["EVEN" if v["odd"] else "ODD"])


def d280(p):
    bits = "A B C D E F G H I"
    p.read(bits)
    p.out("SEVEN", bits, lambda v: not sum(v.values()) & 1)
    p.out("SODD", bits, lambda v: sum(v.values()) & 1)


# ------------------------------------------------------------------------- monostables
def monostable(units: tuple[str, ...], pins: str, trigger, retrigger: bool, clear: str = ""):
    """A pulse that lasts until the external capacitor on RC has charged again (the discharge is ours)."""
    def build(p):
        for u in units:
            names = [u + name if not name.startswith("/") else "/" + u + name[1:] for name in pins.split()]
            p.read(" ".join(names))
            signals = [name.lstrip("/") for name in names]
            p.node("trig" + u, " ".join(signals), lambda v, u=u: trigger(lambda n: v[u + n]))
            rc, c = f"{u}RC", f"{u}CX"
            p.pin(rc)
            p.pin(c)
            low, done = f"low{u}", f"done{u}"
            clock = "trig" + u if retrigger else p.node("first" + u, f"trig{u} q{u}", lambda v, u=u: v[f"trig{u}"] and not v[f"q{u}"])
            p.delays.append((f"old{u}", done, 100e-9))
            stop = p.node("end" + u, f"{done} old{u}" + (f" {u}{clear}" if clear else ""),
                          lambda v, done=done, u=u: v[done] and not v[f"old{u}"] or bool(clear) and not v[u + clear])
            p.ff("q" + u, "one", clock, reset=stop)
            empty = p.node("empty" + u, low + (f" {u}{clear}" if clear else ""),
                           lambda v, low=low, u=u: v[low] or bool(clear) and not v[u + clear])
            p.ff("dis" + u, "one", "trig" + u if retrigger else clock, reset=empty)
            p.monostables.append((rc, c, "dis" + u, low, done))
            p.out(f"{u}Q", "q" + u)
            p.out(f"/{u}Q", "~q" + u)
    return build


MONO_121 = monostable(("",), "/A1 /A2 B", lambda v: v("B") and not (v("A1") and v("A2")), False)
MONO_122 = monostable(("",), "/A1 /A2 B1 B2 /CLR",
                      lambda v: v("B1") and v("B2") and v("CLR") and not (v("A1") and v("A2")), True, "CLR")
MONO_123 = monostable(("1", "2"), "/A B /CLR", lambda v: not v("A") and v("B") and v("CLR"), True, "CLR")
MONO_221 = monostable(("1", "2"), "/A B /CLR", lambda v: not v("A") and v("B") and v("CLR"), False, "CLR")
MONO_4538 = monostable(("1", "2"), "A /B /RD", lambda v: (v("A") or not v("B")) and v("RD"), True, "RD")


# --------------------------------------------------------------------- analog switches
def d4066(p):
    for u in "1234":
        p.read(f"{u}C")
        p.switch(f"{u}A", f"{u}B", f"{u}C")


def analog_mux(commons: str, ways: int, selects: str):
    """4051: one of eight; 4052: two of one in four; 4053: three of one in two, each with its own select."""
    def build(p):
        p.read(selects + " INH")
        for k, common in enumerate(commons.split()):
            used = selects.split()[k] if ways == 2 else selects
            for n in range(ways):
                on = p.node(f"on {common}{n}", f"{used} INH", lambda v, n=n, used=used: not v["INH"] and _number(v, used) == n)
                p.switch(common, f"{common}{n}", on)
    return build


# ------------------------------------------------------------------------------ table
_LS = ("74HC", "74HCT", "74LS")
_ONLY_LS = ("74LS",)
_CD = ("CD",)
_BOTH = ("CD", "74HC")

# number: (families, title, build, delay in gate delays)
FUNCTIONS: dict[str, tuple] = {}


def _add(families, delay: float, *entries) -> None:
    for number, title, build in entries:
        FUNCTIONS[number + "/" + families[0]] = (families, title, build, delay)


_add(_LS, 1.0,
     ("00", "Quad 2-input NAND", gates(4, 2, _and, True)), ("02", "Quad 2-input NOR", gates(4, 2, _or, True)),
     ("04", "Hex inverter", gates(6, 1, _and, True)), ("05", "Hex inverter, open collector", gates(6, 1, _and, True, "oc")),
     ("06", "Hex inverter, open collector", gates(6, 1, _and, True, "oc")), ("07", "Hex buffer, open collector", gates(6, 1, _and, False, "oc")),
     ("08", "Quad 2-input AND", gates(4, 2, _and, False)), ("10", "Triple 3-input NAND", gates(3, 3, _and, True)),
     ("11", "Triple 3-input AND", gates(3, 3, _and, False)), ("14", "Hex Schmitt-trigger inverter", gates(6, 1, _and, True, schmitt=True)),
     ("20", "Dual 4-input NAND", gates(2, 4, _and, True)), ("21", "Dual 4-input AND", gates(2, 4, _and, False)),
     ("27", "Triple 3-input NOR", gates(3, 3, _or, True)), ("30", "8-input NAND", gates(1, 8, _and, True)),
     ("32", "Quad 2-input OR", gates(4, 2, _or, False)), ("86", "Quad 2-input XOR", gates(4, 2, _xor, False)),
     ("132", "Quad 2-input Schmitt-trigger NAND", gates(4, 2, _and, True, schmitt=True)),
     ("125", "Quad buffer, three-state, /OE", buffers(4, False, [(f"/{n}OE", range(n, n + 1)) for n in range(1, 5)])),
     ("126", "Quad buffer, three-state, OE", buffers(4, False, [(f"{n}OE", range(n, n + 1)) for n in range(1, 5)])),
     ("240", "Octal inverting buffer, three-state", buffers(8, True, [("/1G", range(1, 5)), ("/2G", range(5, 9))])),
     ("244", "Octal buffer, three-state", buffers(8, False, [("/1G", range(1, 5)), ("/2G", range(5, 9))])),
     ("245", "Octal bus transceiver, three-state", transceiver))
_add(_LS, 1.6,
     ("42", "BCD to decimal decoder", d42), ("138", "3-to-8 line decoder", d138), ("139", "Dual 2-to-4 line decoder", d139),
     ("147", "10-to-4 priority encoder", d147), ("148", "8-to-3 priority encoder", d148), ("151", "8-input multiplexer", d151),
     ("153", "Dual 4-input multiplexer", d153), ("154", "4-to-16 line decoder", d154),
     ("157", "Quad 2-input multiplexer", mux157(False)), ("158", "Quad 2-input multiplexer, inverting", mux157(True)))
_add(_ONLY_LS, 3.0, ("47", "BCD to 7-segment decoder, open collector", decoder47(True)),
     ("48", "BCD to 7-segment decoder", decoder47(False)))
_add(_LS, 1.6,
     ("73", "Dual JK flip-flop with clear", jk(False)), ("74", "Dual D flip-flop with preset and clear", d74),
     ("75", "4-bit transparent latch", d75), ("76", "Dual JK flip-flop with preset and clear", jk(True)),
     ("107", "Dual JK flip-flop with clear", jk(False)), ("109", "Dual J /K flip-flop, rising edge", jk(True, falling=False, k_low=True)),
     ("112", "Dual JK flip-flop, falling edge", jk(True)), ("173", "4-bit D register, three-state", d173),
     ("174", "Hex D flip-flop with clear", register(6, False, True, False)),
     ("175", "Quad D flip-flop with clear", register(4, False, True, False, True)),
     ("273", "Octal D flip-flop with clear", register(8, False, True, False)),
     ("373", "Octal transparent latch, three-state", register(8, True, False, True)),
     ("374", "Octal D flip-flop, three-state", register(8, False, False, True)),
     ("573", "Octal transparent latch, three-state", register(8, True, False, True)),
     ("574", "Octal D flip-flop, three-state", register(8, False, False, True)),
     ("595", "8-bit shift register with output register", shift595), ("164", "8-bit serial-in shift register", shift164),
     ("165", "8-bit parallel-load shift register", shift165), ("166", "8-bit shift register, synchronous load", shift166),
     ("194", "4-bit bidirectional shift register", shift194), ("299", "8-bit universal shift register", shift299))
_add(_ONLY_LS, 1.6, ("90", "Decade counter (divide by 2 and 5)", d90), ("92", "Divide-by-12 counter (2 and 6)", d92),
     ("93", "4-bit binary ripple counter (2 and 8)", d93))
_add(_LS, 1.8,
     ("160", "Decade counter, asynchronous clear", d160(9, False)), ("161", "4-bit counter, asynchronous clear", d160(15, False)),
     ("162", "Decade counter, synchronous clear", d160(9, True)), ("163", "4-bit counter, synchronous clear", d160(15, True)),
     ("168", "Decade up/down counter", d168(9)), ("169", "4-bit up/down counter", d168(15)),
     ("190", "Decade up/down counter with load", d190(9)), ("191", "4-bit up/down counter with load", d190(15)),
     ("192", "Decade up/down counter, two clocks", d192(9)), ("193", "4-bit up/down counter, two clocks", d192(15)),
     ("390", "Dual decade counter", d390), ("393", "Dual 4-bit binary counter", d393))
_add(_LS, 2.0, ("83", "4-bit full adder", adder), ("85", "4-bit magnitude comparator", d85),
     ("181", "4-bit arithmetic logic unit", d181), ("283", "4-bit full adder", adder),
     ("180", "8-bit parity generator and checker", d180), ("280", "9-bit parity generator and checker", d280))
_add(_LS, 2.0, ("121", "Monostable multivibrator", MONO_121), ("122", "Retriggerable monostable", MONO_122),
     ("123", "Dual retriggerable monostable", MONO_123), ("221", "Dual monostable with Schmitt input", MONO_221))

_add(_CD, 1.0,
     ("4001", "Quad 2-input NOR", gates(4, 2, _or, True)), ("4011", "Quad 2-input NAND", gates(4, 2, _and, True)),
     ("4012", "Dual 4-input NAND", gates(2, 4, _and, True)), ("4023", "Triple 3-input NAND", gates(3, 3, _and, True)),
     ("4025", "Triple 3-input NOR", gates(3, 3, _or, True)), ("4049", "Hex inverting buffer", gates(6, 1, _and, True)),
     ("4050", "Hex buffer", gates(6, 1, _and, False)), ("4068", "8-input NAND", gates(1, 8, _and, True)),
     ("4069", "Hex inverter", gates(6, 1, _and, True)), ("4070", "Quad 2-input XOR", gates(4, 2, _xor, False)),
     ("4071", "Quad 2-input OR", gates(4, 2, _or, False)), ("4072", "Dual 4-input OR", gates(2, 4, _or, False)),
     ("4073", "Triple 3-input AND", gates(3, 3, _and, False)), ("4075", "Triple 3-input OR", gates(3, 3, _or, False)),
     ("4077", "Quad 2-input XNOR", gates(4, 2, _xor, True)), ("4078", "8-input NOR", gates(1, 8, _or, True)),
     ("4081", "Quad 2-input AND", gates(4, 2, _and, False)), ("4082", "Dual 4-input AND", gates(2, 4, _and, False)),
     ("4093", "Quad 2-input Schmitt-trigger NAND", gates(4, 2, _and, True, schmitt=True)),
     ("40106", "Hex Schmitt-trigger inverter", gates(6, 1, _and, True, schmitt=True)))
_add(_CD, 2.0, ("4013", "Dual D flip-flop with set and reset", d4013),
     ("4027", "Dual JK flip-flop with set and reset", jk(True, falling=False, active_low=False)),
     ("4028", "BCD to decimal decoder", d4028), ("4043", "Quad NOR set/reset latch, three-state", sr_latches(False)),
     ("4044", "Quad NAND set/reset latch, three-state", sr_latches(True)), ("4008", "4-bit full adder", adder))
_add(_BOTH, 2.2, ("4017", "Decade counter with ten decoded outputs", d4017),
     ("4020", "14-stage binary ripple counter", binary_chain(14, (1, *range(4, 15)))),
     ("4040", "12-stage binary ripple counter", binary_chain(12, tuple(range(1, 13)))),
     ("4060", "14-stage ripple counter with oscillator", d4060), ("4094", "8-stage shift-and-store register", d4094),
     ("4511", "BCD to 7-segment latch and decoder", d4511), ("4518", "Dual decade counter", dual_counter(9)),
     ("4520", "Dual 4-bit binary counter", dual_counter(15)))
_add(_CD, 2.2, ("4026", "Decade counter with 7-segment outputs", d4026), ("4029", "Presettable up/down counter, binary or BCD", d4029),
     ("4510", "Presettable BCD up/down counter", d4510(9)), ("4516", "Presettable binary up/down counter", d4510(15)))
_add(_BOTH, 2.0, ("4538", "Dual precision monostable", MONO_4538))
_add(_CD, 2.0, ("4098", "Dual monostable", MONO_4538))
_add(_BOTH, 1.0, ("4066", "Quad bilateral switch", d4066), ("4051", "8-channel analog multiplexer", analog_mux("X", 8, "A B C")),
     ("4052", "Dual 4-channel analog multiplexer", analog_mux("X Y", 4, "A B")),
     ("4053", "Triple 2-channel analog multiplexer", analog_mux("X Y Z", 2, "A B C")))


def _names() -> dict[str, tuple[str, str]]:
    """Part number -> (family, key in FUNCTIONS)."""
    out = {}
    for key, (families, *_rest) in FUNCTIONS.items():
        for family in families:
            out[family + key.split("/")[0]] = (family, key)
    return out


DEVICES = _names()


SUPPLY = {"74HC": (2.0, 6.0), "74HCT": (4.5, 5.5), "74LS": (4.75, 5.25), "CD": (3.0, 18.0)}


def check_supply(device: str, volts: float) -> None:
    least, most = SUPPLY[DEVICES[device][0]]
    if not least <= volts <= most:
        raise ValueError(f"{device}: the supply must be from {least:g} to {most:g} V")


@lru_cache(maxsize=None)
def logic(device: str) -> Logic:
    """What is inside a part such as 74HC138."""
    p = Logic()
    FUNCTIONS[DEVICES[device][1]][2](p)
    return p


def title(device: str) -> str:
    return FUNCTIONS[DEVICES[device][1]][1]


def layout(device: str) -> tuple[list[str], list[str]]:
    p = logic(device)
    return p.left, p.right
