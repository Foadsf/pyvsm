"""The 74 and 4000 series packages against their function tables, simulated by ngspice."""

import bisect

import pytest

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.model.logic_parts import DEVICES, logic
from pyvsm.netlist.logic_families import subcircuit
from pyvsm.netlist.spice_writer import NetlistCompiler

ENGINE = LibNgspiceEngine()


class Bench:
    """A package alone: each step changes some inputs and reads the pins at its end."""

    def __init__(self, device, vcc=5.0, period=2e-6, pull=None, extra=()):
        self.part, (self.name, self.text) = logic(device), subcircuit(device, float(vcc))
        self.vcc, self.period, self.pull, self.extra = float(vcc), period, pull or {}, list(extra)
        self.pins = [*self.part.left, *self.part.right]
        self.node = {pin: f"n{i}" for i, pin in enumerate(self.pins)}
        self.node |= {pin[1:]: self.node[pin] for pin in self.pins if pin.startswith("/") and pin[1:] not in self.node}
        self.levels, self.steps = {}, []

    def set(self, **levels):
        return self.do({**levels})

    def do(self, levels):
        self.levels.update(levels)
        self.steps.append(dict(self.levels))
        return len(self.steps) - 1

    def clock(self, pin="CLK", idle=0, **levels):
        """A pulse on `pin`, with the data set up a step before; returns the step after it."""
        if levels:
            self.do(levels)
        self.do({pin: 1 - idle})
        return self.do({pin: idle})

    def run(self):
        lines = ["* bench", self.text, f"Vdd vdd 0 {self.vcc:g}", *self.extra]
        driven = {s for step in self.steps for s in step}
        for signal in driven:
            points, level = [], self.steps[0].get(signal, 0)
            points.append(f"0 {level * self.vcc:g}")
            for k, step in enumerate(self.steps[1:], 1):
                new = step.get(signal, level)
                if new != level:
                    points.append(f"{k * self.period:.9g} {level * self.vcc:g} {k * self.period + 2e-9:.9g} {new * self.vcc:g}")
                    level = new
            lines.append(f"V_{self.node[signal]} {self.node[signal]} 0 PWL({' '.join(points)})")
        for pin in self.pins:
            node = self.node[pin]
            pull = next((self.pull[name] for name, n in self.node.items() if n == node and name in self.pull), None)
            if pull is not None:
                lines.append(f"Rl_{node} {node} {'vdd' if pull else '0'} 4.7k")
            elif not any(self.node[s] == node for s in driven):
                lines.append(f"Rl_{node} {node} 0 1Meg")
        lines.append("Xdut " + " ".join(self.node[s] for s in self.pins) + f" {self.name}")
        stop = len(self.steps) * self.period
        result = ENGINE.run_transient("\n".join(lines) + "\n.end\n", self.period / 20, stop, uic=False)
        self.time, self.result = result.time_s, result
        return self

    def volts(self, signal, step, at=0.97):
        i = bisect.bisect_left(self.time, (step + at) * self.period)
        return self.result.node_voltages[self.node[signal]][min(i, len(self.time) - 1)]

    def read(self, step, signals):
        """The levels as a number, the first signal the lowest bit."""
        return sum((self.volts(s, step) > self.vcc / 2.6) << i for i, s in enumerate(signals.split()))


def table(device, inputs, outputs, function, vcc=5.0, pull=None, period=2e-6):
    """Every combination of the inputs against `function(values) -> int` over the outputs."""
    bench, names = Bench(device, vcc, period, pull), inputs.split()
    steps = []
    for n in range(1 << len(names)):
        values = {name: n >> i & 1 for i, name in enumerate(names)}
        steps.append((bench.do(values), values))
    bench.run()
    wrong = [(values, bench.read(step, outputs), function(values)) for step, values in steps if bench.read(step, outputs) != function(values)]
    assert not wrong, wrong[:4]


@pytest.mark.parametrize("device,outputs,function", [
    ("74HC00", "1Y", lambda a, b: not (a and b)), ("74LS02", "1Y", lambda a, b: not (a or b)),
    ("74HCT08", "1Y", lambda a, b: a and b), ("74LS32", "1Y", lambda a, b: a or b),
    ("74HC86", "1Y", lambda a, b: a != b), ("74HC132", "1Y", lambda a, b: not (a and b)),
    ("CD4001", "1Y", lambda a, b: not (a or b)), ("CD4011", "1Y", lambda a, b: not (a and b)),
    ("CD4070", "1Y", lambda a, b: a != b), ("CD4077", "1Y", lambda a, b: a == b)])
def test_two_input_gates(device, outputs, function):
    table(device, "1A 1B", outputs, lambda v: int(function(v["1A"], v["1B"])))


def test_inverters_and_wide_gates():
    table("74HC04", "6A", "6Y", lambda v: 1 - v["6A"])
    table("74HC10", "1A 1B 1C", "1Y", lambda v: int(not (v["1A"] and v["1B"] and v["1C"])))
    table("74HC30", "A B C D E F G H", "Y", lambda v: int(not all(v.values())), period=5e-7)
    table("CD4072", "2A 2B 2C 2D", "2Y", lambda v: int(any(v.values())))


def test_open_collector_needs_a_pull_up():
    bench = Bench("74LS05", pull={"1Y": 1, "2Y": 0})
    low, high = bench.set(**{"1A": 1, "2A": 0}), bench.set(**{"1A": 0})
    bench.run()
    assert bench.volts("1Y", low) < 0.6 and bench.volts("1Y", high) > 4.6
    assert bench.volts("2Y", high) < 0.1            # nothing drives it high


def test_three_state_outputs_release_the_line():
    for pull, idle in ((1, 1), (0, 0)):
        bench = Bench("74HC125", pull={"1Y": pull})
        on = bench.set(**{"1A": 1 - pull, "1OE": 0})
        off = bench.set(**{"1OE": 1})
        bench.run()
        assert bench.read(on, "1Y") == 1 - pull and bench.read(off, "1Y") == idle
    bench = Bench("74HC244", pull={"Y1": 1, "Y5": 1})
    both = bench.set(A1=0, A5=0, **{"1G": 0, "2G": 0})
    half = bench.set(**{"2G": 1})
    bench.run()
    assert bench.read(both, "Y1 Y5") == 0 and bench.read(half, "Y1 Y5") == 2


def test_bus_transceiver_works_both_ways():
    bench = Bench("74HC245")
    ab = bench.set(A1=1, A2=0, DIR=1, G=0)
    bench.run()
    assert bench.read(ab, "B1 B2") == 1
    bench = Bench("74HC245")
    ba = bench.set(B1=1, B2=0, DIR=0, G=0)
    bench.run()
    assert bench.read(ba, "A1 A2") == 1


def test_output_levels_of_the_families():
    for device, high, low in (("74HC04", 4.9, 0.1), ("74LS04", 3.4, 0.3), ("CD4069", 4.9, 0.1)):
        bench = Bench(device, period=4e-6)
        one, zero = bench.set(**{"1A": 0}), bench.set(**{"1A": 1})
        bench.run()
        assert bench.volts("1Y", one) == pytest.approx(high, abs=0.12) and bench.volts("1Y", zero) <= low, device
    # CD4000B at 12 V, and its delay shrinks with the supply (CD4069UB: about 55 ns at 5 V, 25 ns at 12 V for the buffered parts)
    bench = Bench("CD4069", vcc=12, period=4e-6)
    one = bench.set(**{"1A": 0})
    bench.run()
    assert bench.volts("1Y", one) == pytest.approx(12, abs=0.1)


@pytest.mark.parametrize("device,vcc,least,most", [("74HC04", 5, 5e-9, 25e-9), ("74HC04", 2, 18e-9, 60e-9),
                                                   ("74LS04", 5, 7e-9, 30e-9), ("CD4069", 5, 90e-9, 220e-9),
                                                   ("CD4069", 15, 25e-9, 90e-9)])
def test_propagation_delay(device, vcc, least, most):
    bench = Bench(device, vcc, period=1e-6)
    bench.set(**{"1A": 0})
    bench.set(**{"1A": 1})
    bench.run()
    fall = next(t for t, v in zip(bench.time, bench.result.node_voltages[bench.node["1Y"]]) if t > 1e-6 and v < vcc / 2)
    assert least < fall - 1e-6 < most


def test_thresholds():
    """HCT switches at 1.4 V and HC at half the supply."""
    for device, at_2v in (("74HC04", 1), ("74HCT04", 0), ("74LS04", 0)):
        name, text = subcircuit(device, 5.0)
        deck = f"* t\n{text}\nV1 a 0 2\nX1 a x1 x2 x3 x4 x5 y y2 y3 y4 y5 y6 {name}\nR1 y 0 1Meg\n.end\n"
        assert (ENGINE.run_dc_op(deck).v("y") > 2) == bool(at_2v), device


@pytest.mark.parametrize("device", ["74HC14", "CD40106"])
def test_schmitt_trigger_has_hysteresis(device):
    name, text = subcircuit(device, 5.0)
    pins = [p.lstrip("/") for p in (*logic(device).left, *logic(device).right)]
    nodes = " ".join({"1A": "a", "1Y": "y"}.get(p, f"u{i}") for i, p in enumerate(pins))
    deck = f"* s\n{text}\nV1 a 0 PWL(0 0 1m 5 2m 0)\nX1 {nodes} {name}\nR1 y 0 1Meg\n.end\n"
    result = ENGINE.run_transient(deck, 1e-6, 2e-3)
    a, y = result.node_voltages["a"], result.node_voltages["y"]
    edges = [a[i] for i in range(1, len(y)) if (y[i] > 2.5) != (y[i - 1] > 2.5)]
    assert len(edges) == 2 and edges[0] - edges[1] > 0.6, edges


def test_decoders_and_encoders():
    table("74HC138", "A B C G1 G2A G2B", "Y0 Y1 Y2 Y3 Y4 Y5 Y6 Y7",
          lambda v: 0xFF & ~(1 << v["A"] + 2 * v["B"] + 4 * v["C"]) if v["G1"] and not v["G2A"] and not v["G2B"] else 0xFF)
    table("74LS139", "1A 1B 1G", "1Y0 1Y1 1Y2 1Y3", lambda v: 15 if v["1G"] else 15 & ~(1 << v["1A"] + 2 * v["1B"]))
    table("74LS42", "A B C D", " ".join(f"Y{n}" for n in range(10)),
          lambda v: 1023 & ~(1 << sum(v[x] << i for i, x in enumerate("ABCD"))) if sum(v[x] << i for i, x in enumerate("ABCD")) < 10 else 1023)
    table("CD4028", "A B C D", " ".join(f"Q{n}" for n in range(10)),
          lambda v: (1 << sum(v[x] << i for i, x in enumerate("ABCD"))) & 1023)
    table("74HC154", "A B C D G1", " ".join(f"Y{n}" for n in range(16)),
          lambda v: 0xFFFF if v["G1"] else 0xFFFF & ~(1 << sum(v[x] << i for i, x in enumerate("ABCD"))), period=5e-7)
    bench = Bench("74LS148")
    idle = bench.do({**{str(n): 1 for n in range(8)}, "EI": 0})
    five = bench.do({"5": 0, "2": 0})
    off = bench.do({"EI": 1})
    bench.run()
    assert bench.read(idle, "A0 A1 A2 GS EO") == 0b01111
    assert bench.read(five, "A0 A1 A2 GS EO") == 0b10010       # 5 is inverted: 010
    assert bench.read(off, "A0 A1 A2 GS EO") == 0b11111
    bench = Bench("74HC147")
    none = bench.do({str(n): 1 for n in range(1, 10)})
    nine = bench.do({"9": 0, "3": 0})
    bench.run()
    assert bench.read(none, "A B C D") == 15 and bench.read(nine, "A B C D") == 15 - 9


def test_multiplexers():
    bench = Bench("74HC151")
    steps = []
    for n in range(8):
        steps.append((bench.do({**{f"D{i}": int(i == n) for i in range(8)}, "A": n & 1, "B": n >> 1 & 1, "C": n >> 2, "G": 0}), 1))
        steps.append((bench.do({f"D{n}": 0}), 0))
    bench.run()
    assert [bench.read(s, "Y W") for s, _ in steps] == [1 if y else 2 for _, y in steps]
    table("74HC153", "1C0 1C1 1C2 1C3 A B", "1Y", lambda v: v[f"1C{v['A'] + 2 * v['B']}"], period=5e-7)
    table("74HC157", "1A 1B SEL G", "1Y", lambda v: 0 if v["G"] else v["1B" if v["SEL"] else "1A"])
    table("74LS158", "1A 1B SEL G", "1Y", lambda v: 1 - (0 if v["G"] else v["1B" if v["SEL"] else "1A"]))


DIGITS = ("abcdef", "bc", "abdeg", "abcdg", "bcfg", "acdfg", "cdefg", "abc", "abcdefg", "abcfg")


def segments(lit):
    return sum(1 << "abcdefg".index(s) for s in lit)


def test_seven_segment_decoders():
    outputs = "a b c d e f g"
    bench = Bench("74LS47", pull={s: 1 for s in "abcdefg"})
    steps = [bench.do({"A": n & 1, "B": n >> 1 & 1, "C": n >> 2 & 1, "D": n >> 3, "LT": 1, "RBI": 1, "BI": 1}) for n in range(10)]
    test_all, blank = bench.do({"LT": 0}), bench.do({"LT": 1, "BI": 0})
    zero = bench.do({"A": 0, "B": 0, "C": 0, "D": 0, "BI": 1, "RBI": 0})
    bench.run()
    assert [127 & ~bench.read(s, outputs) for s in steps] == [segments(d) for d in DIGITS]
    assert bench.read(test_all, outputs) == 0 and bench.read(blank, outputs) == 127
    assert bench.read(zero, outputs) == 127 and bench.read(zero, "RBO") == 0
    bench = Bench("CD4511")
    steps = [bench.do({"A": n & 1, "B": n >> 1 & 1, "C": n >> 2 & 1, "D": n >> 3, "LT": 1, "BL": 1, "LE": 0}) for n in range(12)]
    bench.do({"A": 1, "B": 1, "C": 0, "D": 0})
    bench.do({"LE": 1})
    held = bench.do({"A": 0, "B": 0, "C": 0})
    bench.run()
    assert [bench.read(s, outputs) for s in steps] == [segments(d) for d in DIGITS] + [0, 0]
    assert bench.read(held, outputs) == segments(DIGITS[3])


def count(device, names, pulses, levels, clock="CLK", idle=0, outputs=None, period=2e-6, vcc=5.0, clear=""):
    """The count after each clock pulse; `levels` are set first, after a pulse on the `clear` inputs.

    A clock that is high from the start leaves some flip-flops at 1 in ngspice 42."""
    bench = Bench(device, vcc, period)
    if clear:
        bench.do({clock: idle, **levels, **dict.fromkeys(clear.split(), 1)})
    bench.do({clock: idle, **levels})
    steps = [bench.clock(clock, idle) for _ in range(pulses)]
    bench.run()
    return [bench.read(s, outputs or names) for s in steps]


Q = "QA QB QC QD"


def test_synchronous_counters():
    ready = {"ENP": 1, "ENT": 1, "LOAD": 1, "CLR": 1}
    assert count("74HC160", Q, 12, ready) == [n % 10 for n in range(1, 13)]
    assert count("74HC161", Q, 18, ready) == [n % 16 for n in range(1, 19)]
    assert count("74HC161", Q, 3, {**ready, "ENP": 0}) == [0, 0, 0]
    bench = Bench("74LS163")
    bench.do({**ready, "A": 1, "B": 0, "C": 1, "D": 1, "LOAD": 0, "CLK": 0})
    loaded = bench.clock()
    top = [bench.clock(LOAD=1) for _ in range(2)]
    waiting = bench.do({"CLR": 0})
    cleared = bench.clock()
    bench.run()
    assert bench.read(loaded, Q) == 13 and [bench.read(s, Q) for s in top] == [14, 15]
    assert bench.read(top[1], "RCO") == 1 and bench.read(top[0], "RCO") == 0
    assert bench.read(waiting, Q) == 15 and bench.read(cleared, Q) == 0             # synchronous clear


def test_up_down_counters():
    ready = {"CTEN": 0, "DU": 0, "LOAD": 1}
    assert count("74HC190", Q, 11, ready)[-3:] == [9, 0, 1]
    assert count("74HC191", Q, 3, {**ready, "DU": 1}) == [15, 14, 13]
    assert count("74HC169", Q, 2, {"ENP": 0, "ENT": 0, "LOAD": 1, "UD": 0}) == [15, 14]
    bench = Bench("74LS193")
    bench.do({"UP": 1, "DOWN": 1, "LOAD": 1, "CLR": 0, "A": 0, "B": 1, "C": 1, "D": 1})
    bench.do({"LOAD": 0})
    loaded = bench.do({"LOAD": 1})
    ups = [bench.clock("UP", 1) for _ in range(2)]
    carry = bench.do({"UP": 0})
    wrapped = bench.do({"UP": 1})
    down = bench.clock("DOWN", 1)
    cleared = bench.do({"CLR": 1})
    bench.run()
    assert bench.read(loaded, Q) == 14 and bench.read(ups[0], Q) == 15
    assert bench.read(ups[1], Q) == 0 and bench.read(wrapped, Q) == 1 and bench.read(down, Q) == 0
    assert bench.read(carry, "CO") == 1                      # carry only while the count is full
    assert bench.read(cleared, Q) == 0


def test_ripple_counters():
    assert count("74LS90", Q, 11, {"R01": 0, "R02": 0, "R91": 0, "R92": 0, "CKB": 1}, "CKA", 1, "QA", clear="R01 R02") == [1, 0] * 5 + [1]
    bench = Bench("74LS90")
    bench.do({"R01": 1, "R02": 1, "R91": 0, "R92": 0, "CKA": 1, "CKB": 1})
    bench.do({"R01": 0, "R02": 0})
    five = [bench.clock("CKB", 1) for _ in range(6)]
    nine = bench.do({"R91": 1, "R92": 1})
    zero = bench.do({"R91": 0, "R92": 0, "R01": 1, "R02": 1})
    bench.run()
    assert [bench.read(s, "QB QC QD") for s in five] == [1, 2, 3, 4, 0, 1]
    assert bench.read(nine, Q) == 9 and bench.read(zero, Q) == 0
    six = count("74LS92", "", 7, {"R01": 0, "R02": 0, "CKA": 1}, "CKB", 1, "QB QC QD", clear="R01 R02")
    assert six == [1, 2, 4, 5, 6, 0, 1]
    assert count("74LS93", "", 9, {"R01": 0, "R02": 0, "CKA": 1}, "CKB", 1, "QB QC QD", clear="R01 R02") == [1, 2, 3, 4, 5, 6, 7, 0, 1]
    assert count("74HC393", "", 18, {"1CLR": 0}, "1CLK", 1, "1QA 1QB 1QC 1QD", clear="1CLR") == [n % 16 for n in range(1, 19)]
    assert count("74LS390", "", 6, {"1CLR": 0, "1CKA": 1}, "1CKB", 1, "1QB 1QC 1QD", clear="1CLR") == [1, 2, 3, 4, 0, 1]
    assert count("CD4040", "", 9, {"RST": 0}, "CLK", 1, "Q1 Q2 Q3 Q4", clear="RST") == list(range(1, 10))
    assert count("74HC4020", "", 17, {"RST": 0}, "CLK", 1, "Q1 Q4 Q5", clear="RST")[-3:] == [3, 4, 5]


def test_decade_counters_of_the_4000_series():
    ten = " ".join(f"Q{n}" for n in range(10))
    assert count("CD4017", ten, 12, {"RST": 0, "CE": 0}) == [1 << n % 10 for n in range(1, 13)]
    assert count("CD4017", "", 10, {"RST": 0, "CE": 0}, outputs="CO") == [1, 1, 1, 1, 0, 0, 0, 0, 0, 1]
    assert count("CD4017", ten, 3, {"RST": 0, "CE": 1}) == [1, 1, 1]
    assert count("CD4518", "", 11, {"1EN": 1, "1MR": 0}, "1CLK", outputs="1Q0 1Q1 1Q2 1Q3")[-3:] == [9, 0, 1]
    assert count("CD4520", "", 17, {"1EN": 1, "1MR": 0}, "1CLK", outputs="1Q0 1Q1 1Q2 1Q3")[-3:] == [15, 0, 1]
    base = {"CI": 0, "PE": 0, "RST": 0}
    q = "Q1 Q2 Q3 Q4"
    assert count("CD4510", q, 11, {**base, "UD": 1})[-3:] == [9, 0, 1]
    assert count("CD4516", q, 2, {**base, "UD": 0}) == [15, 14]
    assert count("CD4029", q, 11, {"CI": 0, "PE": 0, "UD": 1, "BD": 0})[-3:] == [9, 0, 1]
    assert count("CD4029", q, 2, {"CI": 0, "PE": 0, "UD": 0, "BD": 1}) == [15, 14]
    seg = count("CD4026", "", 10, {"RST": 0, "INH": 0, "DEI": 1}, outputs="a b c d e f g")
    assert seg[0] == segments("bc") and seg[2] == segments("abcdg") and seg[9] == segments("abcdef")


def test_4060_oscillates_with_its_resistor_and_capacitor():
    """f = 1 / (2.3 Rt Ct) (HEF4060B data sheet); here 10 kohm and 1 nF."""
    name, text = subcircuit("CD4060", 10.0)
    pins = [p.lstrip("/") for p in (*logic("CD4060").left, *logic("CD4060").right)]
    nodes = " ".join(p.lower() for p in pins)
    deck = (f"* o\n{text}\nX1 {nodes} {name}\nVm mr 0 PWL(0 10 2u 10 2.1u 0)\nRt rtc j 10k\nCt ctc j 1n\nRs j rs 100k\n"
            + "".join(f"Rl{p} {p.lower()} 0 1Meg\n" for p in pins if p.startswith("Q")) + ".end\n")
    result = ENGINE.run_transient(deck, 2e-7, 1.3e-3)
    q4 = result.node_voltages["q4"]
    rises = [result.time_s[i] for i in range(1, len(q4)) if q4[i] > 5 >= q4[i - 1]]
    assert (rises[2] - rises[1]) / 16 == pytest.approx(2.3 * 10e3 * 1e-9, rel=0.15)


def test_relaxation_oscillator_of_two_inverters():
    """The textbook astable of a CD4069: two inverters, R and C. T = 2.2 R C without clamp diodes."""
    name, text = subcircuit("CD4069", 5.0)
    pins = [*logic("CD4069").left, *logic("CD4069").right]
    node = {"1A": "a", "1Y": "b", "2A": "b", "2Y": "c"}
    deck = (f"* o\n{text}\nX1 " + " ".join(node.get(p, f"u{i}") for i, p in enumerate(pins)) + f" {name}\n"
            "Rt b j 100k\nCt c j 1n\nRs j a 1Meg\n.end\n")
    result = ENGINE.run_transient(deck, 2e-6, 3e-3)
    b = result.node_voltages["b"]
    rises = [result.time_s[i] for i in range(1, len(b)) if b[i] > 2.5 >= b[i - 1]]
    assert rises[-1] - rises[-2] == pytest.approx(2.2 * 100e3 * 1e-9, rel=0.15)


def test_flip_flops():
    bench = Bench("74HC74")
    bench.do({"1PRE": 1, "1CLR": 1, "1D": 1, "1CLK": 0})
    one = bench.clock("1CLK")
    held = bench.do({"1D": 0})
    zero = bench.clock("1CLK")
    preset = bench.do({"1PRE": 0})
    both = bench.do({"1CLR": 0})
    cleared = bench.do({"1PRE": 1})
    bench.run()
    assert [bench.read(s, "1Q") for s in (one, held, zero)] == [1, 1, 0]
    assert bench.read(preset, "1Q") == 1 and bench.read(both, "1Q") == 1 and bench.read(cleared, "1Q") == 0
    assert bench.volts("1Q", one) > 4 and bench.read(one, "1Q") != 0
    bench = Bench("CD4013")
    bench.do({"1S": 0, "1R": 0, "1D": 1, "1CLK": 0})
    one = bench.clock("1CLK")
    reset = bench.do({"1R": 1})
    bench.run()
    assert bench.read(one, "1Q") == 1 and bench.read(reset, "1Q") == 0


@pytest.mark.parametrize("device,clock,idle,pre,clr,active", [
    ("74LS112", "1CLK", 1, "1PRE", "1CLR", 0), ("74LS73", "1CLK", 1, "", "1CLR", 0), ("74HC107", "1CLK", 1, "", "1CLR", 0),
    ("74LS76", "1CLK", 1, "1PRE", "1CLR", 0), ("CD4027", "1CLK", 0, "1S", "1R", 1)])
def test_jk_flip_flops(device, clock, idle, pre, clr, active):
    bench = Bench(device)
    bench.do({clock: idle, clr: 1 - active, "1J": 1, "1K": 0, **({pre: 1 - active} if pre else {})})
    steps = [bench.clock(clock, idle), bench.clock(clock, idle, **{"1J": 0, "1K": 0}), bench.clock(clock, idle, **{"1K": 1}),
             bench.clock(clock, idle, **{"1J": 1}), bench.clock(clock, idle), bench.do({clr: active})]
    bench.run()
    assert [bench.read(s, "1Q") for s in steps] == [1, 1, 0, 1, 0, 0]


def test_rising_edge_jk_has_an_inverted_k():
    bench = Bench("74HC109")
    bench.do({"1CLK": 0, "1CLR": 1, "1PRE": 1, "1J": 1, "1K": 1})
    steps = [bench.clock("1CLK"), bench.clock("1CLK", **{"1J": 0, "1K": 0}), bench.clock("1CLK", **{"1J": 1})]
    bench.run()
    assert [bench.read(s, "1Q") for s in steps] == [1, 0, 1]          # set, reset, toggle


def test_latches_and_registers():
    bench = Bench("74HC373")
    bench.do({"1D": 1, "2D": 0, "LE": 1, "OE": 0})
    follow = bench.do({"2D": 1})
    bench.do({"LE": 0})
    held = bench.do({"1D": 0, "2D": 0})
    bench.run()
    assert bench.read(follow, "1Q 2Q") == 3 and bench.read(held, "1Q 2Q") == 3
    bench = Bench("74HC574", pull={"1Q": 1, "2Q": 0})
    bench.do({"1D": 0, "2D": 1, "CLK": 0, "OE": 0})
    taken = bench.clock()
    off = bench.do({"OE": 1})
    bench.run()
    assert bench.read(taken, "1Q 2Q") == 2 and bench.read(off, "1Q 2Q") == 1
    bench = Bench("74LS175")
    bench.do({"1D": 1, "CLK": 0, "CLR": 1})
    one = bench.clock()
    zero = bench.do({"CLR": 0})
    bench.run()
    assert bench.read(one, "1Q") == 1 and bench.read(zero, "1Q") == 0
    bench = Bench("74HC173")
    bench.do({"1D": 1, "CLK": 0, "CLR": 0, "G1": 0, "G2": 0, "M": 0, "N": 0})
    one = bench.clock()
    kept = bench.clock(**{"1D": 0, "G1": 1})
    bench.run()
    assert bench.read(one, "1Q") == 1 and bench.read(kept, "1Q") == 1
    bench = Bench("74HC75")
    bench.do({"1D": 1, "E12": 1, "E34": 1, "3D": 0})
    bench.do({"E12": 0, "E34": 0})
    bench.do({"3D": 1})
    held = bench.do({"1D": 0})
    bench.run()
    assert bench.read(held, "1Q 3Q") == 1
    for device, set_, reset, on in (("CD4043", "1S", "1R", 1), ("CD4044", "1S", "1R", 0)):
        bench = Bench(device)
        bench.do({"EN": 1, set_: 1 - on, reset: 1 - on})
        bench.do({set_: on})
        was = bench.do({set_: 1 - on})
        bench.do({reset: on})
        gone = bench.do({reset: 1 - on})
        bench.run()
        assert bench.read(was, "1Q") == 1 and bench.read(gone, "1Q") == 0, device


def test_shift_registers():
    out = " ".join(f"Q{x}" for x in "ABCDEFGH")
    bench = Bench("74HC595")
    bench.do({"SER": 1, "SRCLK": 0, "RCLK": 0, "SRCLR": 1, "OE": 0})
    for bit in (1, 0, 1, 1, 0, 0, 0, 1):
        bench.do({"SER": bit})
        last = bench.clock("SRCLK")
    stored = bench.clock("RCLK")
    bench.run()
    assert bench.read(last, out) == 0 and bench.read(stored, out) == int("10110001", 2)
    assert bench.read(stored, "QH'") == 1
    got = count("74HC164", "", 4, {"A": 1, "B": 1, "CLR": 1}, outputs=out)
    assert got == [1, 3, 7, 15]
    bench = Bench("74HC165")
    bench.do({**{x: int(x in "AH") for x in "ABCDEFGH"}, "PL": 0, "CLK": 0, "INH": 0, "SER": 0})
    first = bench.do({"PL": 1})
    serial = [bench.clock() for _ in range(7)]
    bench.run()
    assert [bench.read(s, "QH") for s in [first, *serial]] == [1, 0, 0, 0, 0, 0, 0, 1]
    bench = Bench("74LS166")
    bench.do({**{x: int(x == "H") for x in "ABCDEFGH"}, "SH": 0, "CLK": 0, "INH": 0, "SER": 0, "CLR": 1})
    loaded = bench.clock()
    shifted = bench.clock(SH=1)
    bench.run()
    assert bench.read(loaded, "QH") == 1 and bench.read(shifted, "QH") == 0
    bench = Bench("74HC194")
    q = "QA QB QC QD"
    bench.do({"A": 1, "B": 0, "C": 0, "D": 0, "S0": 1, "S1": 1, "CLK": 0, "CLR": 1, "SR": 0, "SL": 1})
    load = bench.clock()
    right = bench.clock(S1=0)
    left = [bench.clock(S0=0, S1=1) for _ in range(2)]
    hold = bench.clock(S1=0)
    bench.run()
    assert [bench.read(s, q) for s in (load, right, *left, hold)] == [1, 2, 0b1001, 0b1100, 0b1100]
    bench = Bench("74LS299")
    bench.do({"S0": 1, "S1": 0, "CLK": 0, "CLR": 1, "SR": 1, "SL": 0, "G1": 0, "G2": 0})
    steps = [bench.clock() for _ in range(3)]
    bench.run()
    assert [bench.read(s, "IOA IOB IOC") for s in steps] == [1, 3, 7]
    bench = Bench("CD4094")
    bench.do({"D": 1, "CLK": 0, "STR": 1, "OE": 1})
    steps = [bench.clock() for _ in range(2)]
    bench.run()
    assert [bench.read(s, "Q1 Q2 Q3") for s in steps] == [1, 3]


def test_adders_comparator_alu_parity():
    bench = Bench("74HC283", period=5e-7)
    sums = []
    for a, b, c in ((0, 0, 0), (5, 9, 0), (15, 1, 0), (7, 8, 1), (15, 15, 1), (6, 3, 1)):
        values = {f"A{i + 1}": a >> i & 1 for i in range(4)} | {f"B{i + 1}": b >> i & 1 for i in range(4)} | {"C0": c}
        sums.append((bench.do(values), a + b + c))
    bench.run()
    assert [bench.read(s, "S1 S2 S3 S4 C4") for s, _ in sums] == [n for _, n in sums]
    bench = Bench("74LS85")
    cases = []
    for a, b, cascade, expected in ((3, 9, (0, 0, 1), 0b010), (9, 3, (0, 0, 1), 0b001), (6, 6, (0, 0, 1), 0b100),
                                    (6, 6, (1, 0, 0), 0b001), (6, 6, (0, 1, 0), 0b010)):
        values = {f"A{i}": a >> i & 1 for i in range(4)} | {f"B{i}": b >> i & 1 for i in range(4)}
        cases.append((bench.do(values | {"IAGB": cascade[0], "IALB": cascade[1], "IAEB": cascade[2]}), expected))
    bench.run()
    assert [bench.read(s, "QAGB QALB QAEB") for s, _ in cases] == [e for _, e in cases]
    bench = Bench("74LS181", pull={"AEQB": 1})
    cases = []
    for a, b, s, m, cn, expected in ((5, 9, 0b1001, 0, 1, 14), (5, 9, 0b1001, 0, 0, 15), (9, 5, 0b0110, 0, 0, 4),
                                     (12, 10, 0b1011, 1, 1, 8), (12, 10, 0b1110, 1, 1, 14), (12, 10, 0b0110, 1, 1, 6),
                                     (12, 0, 0b0000, 1, 1, 3), (8, 0, 0b1100, 0, 1, 0), (7, 0, 0b0000, 0, 0, 8)):
        values = {f"A{i}": a >> i & 1 for i in range(4)} | {f"B{i}": b >> i & 1 for i in range(4)} | {f"S{i}": s >> i & 1 for i in range(4)}
        cases.append((bench.do(values | {"M": m, "CN": cn}), expected))
    bench.run()
    assert [bench.read(s, "F0 F1 F2 F3") for s, _ in cases] == [e for _, e in cases]
    bench = Bench("74HC280", period=5e-7)
    steps = [bench.do({x: n >> i & 1 for i, x in enumerate("ABCDEFGHI")}) for n in (0, 1, 3, 7, 0x1FF)]
    bench.run()
    assert [bench.read(s, "SEVEN SODD") for s in steps] == [1, 2, 1, 2, 2]


@pytest.mark.parametrize("device,pins,fire,k,retrigger", [
    ("74LS121", {"A1": 0, "A2": 0, "B": 0}, "B", 0.7, False), ("74HC123", {"1A": 0, "1B": 0, "1CLR": 1}, "1B", 0.45, True),
    ("74LS221", {"1A": 0, "1B": 0, "1CLR": 1}, "1B", 0.7, False), ("CD4538", {"1A": 0, "1B": 1, "1RD": 1}, "1A", 1.0, True),
    ("74LS122", {"A1": 0, "A2": 0, "B1": 0, "B2": 1, "CLR": 1}, "B1", 0.37, True)])
def test_monostables(device, pins, fire, k, retrigger):
    """The pulse is K R C long; a second trigger lengthens it only on the retriggerable parts."""
    unit = "1" if "1RC" in logic(device).left + logic(device).right else ""
    rc, c, q = f"{unit}RC", f"{unit}CX", f"{unit}Q"
    r, cap, period = 10e3, 10e-9, 5e-6
    width = k * r * cap

    def pulse(second):
        bench = Bench(device, period=period)
        bench.do(dict(pins))
        bench.do({fire: 1})
        for n in range(2, 60):
            bench.do({fire: int(n == second)})
        bench.extra = [f"Rt vdd {bench.node[rc]} {r:g}", f"Ct {bench.node[rc]} {bench.node[c]} {cap:g}"]
        bench.run()
        volts = bench.result.node_voltages[bench.node[q]]
        high = [t for t, v in zip(bench.time, volts) if v > 2]
        return high[0] - period, high[-1] - high[0]

    start, long = pulse(None)
    assert start < 1e-6 and long == pytest.approx(width, rel=0.12), (long, width)
    again = pulse(1 + max(2, int(0.5 * width / period)))[1]
    if retrigger:
        assert again > 1.3 * long
    else:
        assert again == pytest.approx(long, rel=0.05)


def test_analog_switches_pass_both_ways():
    deck_pins = lambda device: [p.lstrip("/") for p in (*logic(device).left, *logic(device).right)]
    for device, common, ways, selects in (("CD4051", "X", 8, "ABC"), ("74HC4052", "Y", 4, "AB"), ("CD4053", "Z", 2, "C")):
        name, text = subcircuit(device, 5.0)
        pins = deck_pins(device)
        for n in range(ways):
            node = {p: p.lower() for p in pins}
            lines = [f"* m\n{text}", "X1 " + " ".join(node[p] for p in pins) + f" {name}", "Vs sig 0 3.3", f"Rs sig {common.lower()} 1k"]
            lines += [f"V{s} {s.lower()} 0 {5 * (n >> i & 1)}" for i, s in enumerate(selects)]
            lines += ["Vinh inh 0 0"] + [f"R{p} {p.lower()} 0 100k" for p in pins if p.startswith(common) and p != common]
            result = ENGINE.run_dc_op("\n".join(lines) + "\n.end\n")
            assert [result.v(f"{common.lower()}{i}") > 3 for i in range(ways)] == [i == n for i in range(ways)], (device, n)
    name, text = subcircuit("CD4066", 10.0)
    pins = deck_pins("CD4066")
    deck = f"* s\n{text}\nX1 " + " ".join(p.lower() for p in pins) + f" {name}\nVc 1c 0 10\nV2 2c 0 0\nVs 1b 0 4\nRl 1a 0 10k\nRm 2a 0 10k\nVt 2b 0 4\n.end\n"
    result = ENGINE.run_dc_op(deck)
    assert result.v("1a") == pytest.approx(4 * 10e3 / (10e3 + 235), rel=0.03) and result.v("2a") < 0.01


def test_every_part_number_builds_and_solves():
    """All devices in one go per family: the decks are accepted and have an operating point."""
    failed = []
    for device in DEVICES:
        name, text = subcircuit(device, 5.0)
        pins = [*logic(device).left, *logic(device).right]
        deck = f"* a\n{text}\nX1 " + " ".join(f"n{i}" for i in range(len(pins))) + f" {name}\n" + "".join(
            f"R{i} n{i} 0 1Meg\n" for i in range(len(pins))) + ".end\n"
        try:
            ENGINE.run_dc_op(deck)
        except Exception as exc:  # collect them all
            failed.append((device, str(exc)[-300:]))
    assert not failed, (len(failed), failed[:3])


def test_from_the_schematic_to_the_deck():
    circuit = CircuitGraph()
    def add(kind, pos, **params):
        return circuit.components[circuit.add_component(kind, pos, params=params)]

    gate = add(K.LOGIC_IC, (0, 0), device="74HC00")
    high = add(K.V_SOURCE, (-12, 8), dc="5")
    load = add(K.RESISTOR, (10, -1), value="100k")
    ground, far = add(K.GND, (-12, 14)), add(K.GND, (14, 4))
    for a, b in ((high.pin_world("+"), gate.pin_world("1A")), (high.pin_world("+"), gate.pin_world("1B")),
                 (high.pin_world("-"), ground.pin_world("G")), (gate.pin_world("1Y"), load.pin_world("A")),
                 (load.pin_world("B"), far.pin_world("G"))):
        circuit.add_wire_path([a, (a[0], b[1]), b])
    assert len(gate.pins) == 12
    deck = NetlistCompiler().to_spice(circuit)
    assert ".subckt PVL_74HC00_5" in deck
    with pytest.raises(ValueError, match="from 4.75 to 5.25"):
        circuit.add_component(K.LOGIC_IC, (30, 0), params={"device": "74LS00", "vcc": "3.3"})
