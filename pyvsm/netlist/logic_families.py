"""The logic packages of `pyvsm.model.logic_parts` as XSPICE subcircuits with the levels of their family.

Typical figures at 25 C from the public data sheets of the gates (TI SN74HC00, SN74HCT00, SN74LS00,
CD4011B, SN74HC14, CD40106B): input threshold, Schmitt thresholds, output levels and resistance,
propagation and transition time. Data tables are functions of the supply where the data sheet shows it.
Simplifications: one threshold per input, one delay per gate level, no supply pins (the supply is a
parameter of the part), no input or output clamp diodes, no setup or hold time checks.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
from typing import Callable

from ..model.logic_parts import DEVICES, FUNCTIONS, logic


@dataclass(frozen=True)
class Family:
    threshold: Callable[[float], float]
    schmitt: Callable[[float], tuple[float, float]]     # rising, falling
    high: Callable[[float], float]
    low: float
    ohms: Callable[[float], float]                      # of an output
    delay: Callable[[float], float]                     # of one gate, s
    edge: Callable[[float], float]                      # transition time of an output, s
    switch: Callable[[float], float]                    # on resistance of an analog switch
    pull_up: float = 0.0                                # TTL inputs float high


FAMILIES = {
    "74HC": Family(lambda v: 0.5 * v, lambda v: (0.52 * v, 0.31 * v), lambda v: v, 0.0, lambda v: 40 * 4.5 / v,
                   lambda v: 9e-9 * (4.5 / v) ** 1.3, lambda v: 6e-9, lambda v: max(50.0, 80 * 4.5 / v)),
    "74HCT": Family(lambda v: 1.4, lambda v: (1.6, 0.9), lambda v: v, 0.0, lambda v: 40.0,
                    lambda v: 10e-9, lambda v: 6e-9, lambda v: 80.0),
    "74LS": Family(lambda v: 1.3, lambda v: (1.6, 0.8), lambda v: v - 1.6, 0.2, lambda v: 100.0,
                   lambda v: 10e-9, lambda v: 10e-9, lambda v: 80.0, 20e3),
    "CD": Family(lambda v: 0.5 * v, lambda v: (0.58 * v, 0.39 * v), lambda v: v, 0.0, lambda v: max(120.0, 2000 / v),
                 lambda v: 625e-9 / v, lambda v: 500e-9 / v, lambda v: max(125.0, 2350 / v)),
}
# Pulse width of a monostable is K * R * C (data sheet of the part; the others take the value of the family).
MONOSTABLE_K = {"74LS121": 0.7, "74LS123": 0.37, "74LS122": 0.37, "74LS221": 0.7, "74HC121": 0.7, "74HC221": 0.7,
                "74HC122": 0.45, "74HC123": 0.45, "74HCT121": 0.7, "74HCT221": 0.7, "74HCT122": 0.45, "74HCT123": 0.45,
                "CD4538": 1.0, "CD4098": 0.5, "74HC4538": 0.7}


@lru_cache(maxsize=256)
def subcircuit(device: str, vcc: float) -> tuple[str, str]:
    """The name and the text of the .subckt; its ports are the pins in the order of the symbol."""
    part, family = logic(device), FAMILIES[DEVICES[device][0]]
    tpd, edge = family.delay(vcc) * FUNCTIONS[DEVICES[device][1]][3], family.edge(vcc)
    name = f"PVL_{device}_{f'{vcc:g}'.replace('.', 'p').replace('+', '')}"
    pins = [*part.left, *part.right]
    port = {pin: f"p{i}" for i, pin in enumerate(pins)}                    # "Q" and "/Q" are two pins
    port |= {pin[1:]: port[pin] for pin in pins if pin.startswith("/") and pin[1:] not in port}
    signals: dict[str, str] = {}

    def sig(ref: str) -> str:
        """The digital node of a signal; "~x" is x inverted."""
        if not ref:
            return "NULL"
        bare = ref.lstrip("~")
        node = signals.setdefault(bare, f"s{len(signals)}")
        return "~" + node if ref.startswith("~") else node

    models: dict[str, str] = {}

    def model(kind: str, card: str) -> str:
        return models.setdefault(card, f"{kind}{len(models)}")

    def adc(volts: float) -> str:
        return model("adc", f"adc_bridge(in_low={volts:.6g} in_high={volts:.6g})")

    def switch(volts: float, hysteresis: float, ohms: float) -> str:
        return model("sw", f"SW(VT={volts:.6g} VH={hysteresis:.6g} RON={ohms:.6g} ROFF=1G)")

    body: list[str] = []
    elements = 0

    def element(kind: str, text: str) -> None:
        nonlocal elements
        elements += 1
        body.append(f"{kind}{elements} {text}")

    state = {f[0] for f in part.ffs}
    amplified = {out for _in, out, _force in part.linear}
    for signal in dict.fromkeys([*part.inputs, *(signal for signal, _out, _force in part.linear)]):
        pin = port[signal]
        if signal in amplified:
            pass                                                    # an output of an inverter that is read again
        elif family.pull_up:
            body.append(f"Rin_{pin} {pin} vr {family.pull_up:g}")
        else:
            body.append(f"Rin_{pin} {pin} 0 10Meg")
        if signal not in part.inputs:
            continue
        if signal in part.schmitt:
            rise, fall = family.schmitt(vcc)
            element("S", f"one h_{pin} {pin} 0 {switch((rise + fall) / 2, (rise - fall) / 2, 1)}")
            body.append(f"Rh_{pin} h_{pin} 0 10k")
            element("A", f"[h_{pin}] [{sig(signal)}] {adc(0.5)}")
        else:
            element("A", f"[{pin}] [{sig(signal)}] {adc(family.threshold(vcc))}")

    for node, deps, function in part.nodes:
        table = "".join("1" if function({d: n >> i & 1 for i, d in enumerate(deps)}) else "0" for n in range(1 << len(deps)))
        delay = max(1e-10, tpd * (0.1 if state.intersection(deps) else 1.0))
        card = f'd_genlut(table_values="{table}" rise_delay=[{delay:.4g}] fall_delay=[{delay:.4g}])'
        element("A", f"[{' '.join(sig(d) for d in deps)}] [{sig(node)}] {model('lut', card)}")

    ff_model = model("ff", f"d_dff(clk_delay={tpd:.4g} set_delay={tpd:.4g} reset_delay={tpd:.4g} ic=0 "
                           "rise_delay=0.1n fall_delay=0.1n)") if part.ffs else ""
    latch_model = ""
    for output, what, data, clock, set_, reset in part.ffs:
        if what == "latch":
            latch_model = latch_model or model("lat", f"d_dlatch(data_delay={tpd:.4g} enable_delay={tpd:.4g} "
                                                      f"set_delay={tpd:.4g} reset_delay={tpd:.4g} ic=0 rise_delay=0.1n fall_delay=0.1n)")
        element("A", f"{sig(data)} {sig(clock)} {sig(set_)} {sig(reset)} {sig(output)} n_{sig(output)} "
                     f"{latch_model if what == 'latch' else ff_model}")
    for output, source, seconds in part.delays:
        card = f"d_buffer(rise_delay={seconds:.4g} fall_delay={seconds:.4g})"
        element("A", f"{sig(source)} {sig(output)} {model('dly', card)}")

    ctl = model("ctl", "dac_bridge(out_low=0 out_high=1 t_rise=1n t_fall=1n)")

    def control(source: str) -> str:
        node = f"c{elements + 1}"
        element("A", f"[{sig(source)}] [{node}] {ctl}")
        return node

    for k, (rc, c, discharge, low, done) in enumerate(part.monostables):
        ratio = 1 - math.exp(-MONOSTABLE_K.get(device, 0.7))
        body.append(f"Rcx{k} {port[c]} 0 1")
        body.append(f"Rrc{k} {port[rc]} 0 1G")
        element("A", f"[{port[rc]}] [{sig('above' + str(k))}] {adc(0.1 * vcc)}")
        element("A", f"{sig('~above' + str(k))} {sig(low)} {model('inv', 'd_buffer(rise_delay=1n fall_delay=1n)')}")
        element("A", f"[{port[rc]}] [{sig(done)}] {adc(ratio * vcc)}")
        gate = control(discharge)
        element("S", f"{port[rc]} {port[c]} {gate} 0 {switch(0.5, 0.1, 5)}")

    dac = model("out", f"dac_bridge(out_low={family.low:g} out_high={family.high(vcc):.6g} out_undef={family.high(vcc) / 2:.6g} "
                       f"t_rise={edge:.4g} t_fall={edge:.4g})")
    ohms = family.ohms(vcc)
    for k, (signal, pin, force) in enumerate(part.linear):
        # An analog stage with a finite gain (about 15, CD4069UB) and the delay as a low pass, so that R-C and crystal
        # oscillators start and run. The pulse at the start leaves the balance point.
        high, low, node = family.high(vcc), family.low, port[pin]
        inverted = f"{low:g}+{(high - low) / 2:.6g}*(1-tanh({30 / vcc:.6g}*(v({port[signal]})-{family.threshold(vcc):.6g})))"
        if force:
            inverted = f"v({port[force]}) > {family.threshold(vcc):.6g} ? {high:.6g} : {inverted}"
        body.append(f"Bl{k} b{k} 0 V = {inverted}")
        body += [f"Rl{k} b{k} m{k} 1k", f"Cl{k} m{k} 0 {tpd / 0.69 / 1e3:.4g}", f"Il{k} 0 m{k} PULSE(0 20u 0 1n 1n {tpd * 5:.4g} 1)",
                 f"El{k} o_{node} 0 m{k} 0 1", f"Ro_{node} o_{node} {node} {ohms:.6g}"]
    for pin, (source, enable, kind) in part.outputs.items():
        node = port[pin]
        if kind == "oc":
            gate = control(source[1:] if source.startswith("~") else "~" + source)
            element("S", f"{node} 0 {gate} 0 {switch(0.5, 0.1, ohms)}")
            body.append(f"Roff_{node} {node} 0 100Meg")
            continue
        element("A", f"[{sig(source)}] [o_{node}] {dac}")
        if enable:
            gate = control(enable)
            element("S", f"o_{node} {node} {gate} 0 {switch(0.5, 0.1, ohms)}")
            body.append(f"Roff_{node} {node} 0 100Meg")
        else:
            body.append(f"Ro_{node} o_{node} {node} {2000 if kind == 'weak' else ohms:.6g}")
    for a, b, on in part.switches:
        gate = control(on)
        element("S", f"{port[a]} {port[b]} {gate} 0 {switch(0.5, 0.1, family.switch(vcc))}")

    for constant, kind in (("one", "d_pullup"), ("zero", "d_pulldown")):
        if constant in signals:
            element("A", f"{signals[constant]} {model(constant, kind)}")
    lines = [f".subckt {name} {' '.join(f'p{i}' for i in range(len(pins)))}"]
    if family.pull_up:
        lines.append(f"Vr vr 0 DC {vcc:g}")
    if part.schmitt:
        lines.append("Vone one 0 DC 1")
    lines += [f".model {ref} {card}" for card, ref in models.items()]
    lines += body
    lines.append(f".ends {name}")
    return name, "\n".join(lines)
