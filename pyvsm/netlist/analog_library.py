"""SPICE for analog parts chosen by part number, computed from the figures in `pyvsm.model.part_numbers`.

All models are our own: diodes, transistors and JFETs use the models built into ngspice with parameters
computed from the figures; the other parts are behavioural macromodels of B sources, switches and R-C
delays. What they leave out is listed in docs/PARTS.md.
"""

from __future__ import annotations

import math
import re

from ..model import ComponentKind as K, parse_spice_value
from ..model.part_numbers import TABLES, parts_of

VT = 0.025852                   # thermal voltage at 27 C, the temperature of ngspice


def _name(part: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", part)


def diode_model(name: str, row: dict, extra: str = "") -> str:
    """N and IS from two points of the forward curve, with the given series resistance."""
    i1, v1, i2, v2, rs = (row[key] for key in ("i1", "v1", "i2", "v2", "rs"))
    emission = min(4.0, max(1.0, (v2 - v1 - rs * (i2 - i1)) / (VT * math.log(i2 / i1))))
    saturation = i1 / math.exp((v1 - i1 * rs) / (emission * VT))
    return (f".model {name} D(IS={saturation:.4g} N={emission:.4g} RS={rs:g} CJO={row['cj']:g} TT={row.get('trr', 0):g} "
            f"BV={row['vr']:g} IBV=10u{extra})")


def led_model(part: str) -> str:
    """Forward voltage at 20 mA."""
    forward = parts_of("LED")[part]["vf"]
    emission = max(1.9, 1.1 * forward)
    return f".model LED_{_name(part)} D(IS={0.02 / math.exp((forward - 0.02 * 5) / (emission * VT)):.4g} N={emission:.4g} RS=5 CJO=20p)"


def _bjt(model: str, row: dict, beta: float | None = None) -> str:
    ic, polarity = row["ic"], row["type"]
    saturation = ic / math.exp(row.get("vbe", 0.75) / VT)
    return (f".model {model} {polarity}(IS={saturation:.4g} BF={beta or row['hfe']:g} VAF=100 BR=4 "
            f"RC={max(0.05, (row['vcesat'] - 0.08) / ic):.4g} RB={2 if ic > 1 else 10} CJC={2.4 * row.get('cob', 8e-12):.4g} "
            f"CJE={1.5 * row.get('cib', 25e-12):.4g} TF={1 / (2 * math.pi * row.get('ft', 5e6)):.4g} TR=100n)")


def transistor(kind: K, ref: str, part: str, c: str, b: str, e: str) -> list[str]:
    row, model = parts_of(kind.value)[part], f"Q_{_name(part)}"
    if "cob" in row:
        return [_bjt(model, row), f"Q{ref} {c} {b} {e} {model}"]
    # A Darlington: two transistors with the usual base-emitter resistors in one case.
    stage = {**row, "vcesat": 0.3, "vbe": 0.75}
    pair = [_bjt(model, stage, math.sqrt(row["hfe"])), f"Q{ref}_a {c} {b} {ref}_d {model}", f"Q{ref}_b {c} {ref}_d {e} {model}"]
    # The power types (TIP) have base-emitter resistors in the case, the small ones do not.
    return pair + ([f"R{ref}_a {b} {ref}_d 8k", f"R{ref}_b {ref}_d {e} 120"] if part.startswith("TIP") else [])


def mosfet(part: str, ref: str, d: str, g: str, s: str) -> list[str]:
    row, model = parts_of("NMOS" if _is_n(part) else "PMOS")[part], f"M_{_name(part)}"
    n_channel = row["type"] == "N"
    on = row["rds"] / 2                          # half of RDS(on) is the channel, half the drain
    gain = 1 / (on * (row["vgs"] - abs(row["vth"])))
    body = (s, d) if n_channel else (d, s)
    return [f".model {model} {'NMOS' if n_channel else 'PMOS'}(LEVEL=1 VTO={row['vth']:g} KP={gain:.4g} RD={on:.4g} LAMBDA=0.01 "
            f"CGSO={row['ciss'] - row['crss']:.4g} CGDO={row['crss']:.4g})",     # in the model: they are not power-on state
            f".model DB_{_name(part)} D(IS=1n N=1.3 RS={on / 2 + 0.005:.4g} BV={1.1 * row['vds']:g} IBV=250u)",
            f"M{ref} {d} {g} {s} {s} {model} W=1 L=1", f"D{ref}_body {body[0]} {body[1]} DB_{_name(part)}"]


def _is_n(part: str) -> bool:
    return part in parts_of("NMOS")


def jfet(part: str, ref: str, d: str, g: str, s: str) -> list[str]:
    row, model = parts_of("NJFET" if part in parts_of("NJFET") else "PJFET")[part], f"J_{_name(part)}"
    return [f".model {model} {'NJF' if row['type'] == 'N' else 'PJF'}(VTO={-row['vp']:g} BETA={row['idss'] / row['vp'] ** 2:.4g} "
            f"LAMBDA=2m IS=10f CGS={row['ciss'] - row['crss']:.4g} CGD={row['crss']:.4g})", f"J{ref} {d} {g} {s} {model}"]


def igbt(part: str, ref: str, c: str, g: str, e: str) -> list[str]:
    """A MOSFET that drives the base of a PNP transistor, each with half of the current."""
    row, name = parts_of("IGBT")[part], _name(part)
    half = row["ic"] / 2
    on = max(1e-3, (row["vcesat"] - 0.8) / half)
    return [f".model QI_{name} PNP(IS={half / math.exp(0.8 / VT):.4g} BF=1 TF={row['toff'] / 5:.4g} CJC=100p)",
            f".model MI_{name} NMOS(LEVEL=1 VTO={row['vth']:g} KP={1 / (on * (15 - row['vth'])):.4g} CGSO={row['cies']:.4g})",
            f"Q{ref}_p {e} {ref}_b {c} QI_{name}", f"M{ref}_n {ref}_b {g} {e} {e} MI_{name} W=1 L=1", f"R{ref}_ce {c} {e} 10Meg"]


def _latch_switch(ref: str, control: str, a: str, b: str, on_ohms: float) -> list[str]:
    """A switch that closes when `control` passes 1 and opens when it falls below 1, delayed by 1 us."""
    return [f"B{ref}_ctl {ref}_c 0 V = {control}", f"R{ref}_ctl {ref}_c {ref}_cd 1k", f"C{ref}_ctl {ref}_cd 0 1n",
            f".model SW_{ref} SW(VT=1 VH=0.01 RON={on_ohms:.4g} ROFF=10Meg)", f"S{ref} {a} {b} {ref}_cd 0 SW_{ref} OFF"]


def thyristor(kind: K, part: str, ref: str, a: str, k: str, g: str) -> list[str]:
    row = parts_of(kind.value)[part]
    drop = 1.5 * VT * math.log(row["it"] / 1e-12)               # of the diode that stands for the junctions
    series = max(0.005, (row["vt"] - drop) / row["it"])
    ohms = series / 2 + 0.002
    lines = [f".model DT_{_name(part)} D(IS=1p N=1.5 RS={series / 2:.4g})", f"V{ref}_a {a} {ref}_a 0", f"V{ref}_g {g} {ref}_g 0"]
    model = f"DT_{_name(part)}"
    if kind == K.SCR:
        gate, anode = f"i(V{ref}_g)", f"i(V{ref}_a)"
        lines += [f"D{ref}_g {ref}_g {k} {model}", f"D{ref} {ref}_s {k} {model}"]
    else:
        gate, anode = f"abs(i(V{ref}_g))", f"abs(i(V{ref}_a))"
        lines += [f"D{ref}_g1 {ref}_g {k} {model}", f"D{ref}_g2 {k} {ref}_g {model}",
                  f"D{ref}_1 {ref}_s {k} {model}", f"D{ref}_2 {k} {ref}_s {model}"]
    control = f"max({gate}/{row['igt']:g}, {anode}/{row['ih']:g})"
    return lines + _latch_switch(ref, control, f"{ref}_a", f"{ref}_s", ohms)


def diac(part: str, ref: str, a: str, b: str) -> list[str]:
    row = parts_of("DIAC")[part]
    lines = [f".model DZ_{_name(part)} D(BV={row['von'] - 0.7:g} IBV=1m RS=5)", f"V{ref}_a {a} {ref}_a 0",
             f"D{ref}_1 {ref}_s {ref}_m DZ_{_name(part)}", f"D{ref}_2 {b} {ref}_m DZ_{_name(part)}"]
    control = f"max(abs(v({a},{b}))/{row['vbo']:g}, abs(i(V{ref}_a))/{row['ih']:g})"
    return lines + _latch_switch(ref, control, f"{ref}_a", f"{ref}_s", 20.0)


def bridge(part: str, ref: str, ac1: str, ac2: str, plus: str, minus: str) -> list[str]:
    model = f"DB_{_name(part)}"
    return [diode_model(model, parts_of("BRIDGE")[part]), f"D{ref}_1 {ac1} {plus} {model}", f"D{ref}_2 {ac2} {plus} {model}",
            f"D{ref}_3 {minus} {ac1} {model}", f"D{ref}_4 {minus} {ac2} {model}"]


def regulator(part: str, ref: str, vin: str, com: str, out: str) -> list[str]:
    """Holds the output (or output minus ADJ) at its voltage while the input allows it; it only sources (or sinks)."""
    row = parts_of("REGULATOR")[part]
    kind, volts, drop, limit = row["kind"], row["vout"], row["dropout"], row["ilim"]
    if kind in ("pos", "adj"):
        error = f"min({volts:g} - v({out},{com}), v({vin},{out}) - {drop:g})"
        ends = f"{vin} {out}"
    else:
        error = f"min(v({out},{com}) + {volts:g}, v({out},{vin}) - {drop:g})"
        ends = f"{out} {vin}"
    lines = [f"B{ref}_o {ends} I = max(0, min({limit:g}, 30*({error})))", f"C{ref}_o {out} {com} 10n", f"R{ref}_o {out} {com} 1Meg"]
    if kind == "adj":
        lines.append(f"B{ref}_adj {vin} {com} I = {row['iq']:g} * min(max(v({vin},{com})/2, 0), 1)")
    elif kind == "nadj":
        lines.append(f"B{ref}_adj {com} {vin} I = {row['iq']:g} * min(max(v({com},{vin})/2, 0), 1)")
    else:
        a, b = (vin, com) if kind == "pos" else (com, vin)
        lines.append(f"B{ref}_iq {a} {b} I = {row['iq']:g} * min(max(v({a},{b})/2, 0), 1)")
    return lines


def shunt_reference(part: str, ref: str, k: str, a: str, r: str) -> list[str]:
    row = parts_of("SHUNT_REF")[part]
    return [f".model DR_{_name(part)} D(IS=1e-14 RS=0.5)", f"D{ref} {a} {k} DR_{_name(part)}",
            f"B{ref}_s {ref}_s 0 V = v({r},{a}) - {row['vref']:g}", f"R{ref}_s {ref}_s {ref}_f 1k", f"C{ref}_s {ref}_f 0 100p",
            f"B{ref}_k {k} {a} I = max(0, min({row['imax']:g}, v({ref}_f)/{row['rz']:g})) * min(max(v({k},{a}), 0), 1)",
            f"B{ref}_r {r} {a} I = 2u * min(max(v({r},{a}), 0), 1)"]


def opamp_subckt(part: str) -> tuple[str, str]:
    """A one-pole amplifier with slew limit, offset, bias current, output swing and short-circuit current."""
    row, name = parts_of("OPAMP")[part], f"OPA_{_name(part)}"
    gm = 1e-3
    capacitor = gm / (2 * math.pi * row["gbw"])
    most = row["sr"] * capacitor
    return name, "\n".join((
        f".subckt {name} inp inn out vp vn",
        f"Rin inp inn {row['rin']:g}",
        f"Bbp inp vn I = {row['ib']:g} * tanh(max(v(vp,vn), 0))",
        f"Bbn inn vn I = {row['ib']:g} * tanh(max(v(vp,vn), 0))",
        f"Bg 0 x I = {most:.4g}*(tanh({gm / most:.4g}*(v(inp,inn) + {row['vos']:g})) + 1e-4*{gm / most:.4g}*(v(inp,inn) + {row['vos']:g}))",
        "Bm m 0 V = (v(vp) + v(vn))/2",
        f"Rc x m {row['aol'] / gm:.4g}",
        f"Cc x 0 {capacitor:.4g}",
        f"Bc x 0 I = 0.1*(max(v(x) - v(vp) + {row['high']:g}, 0) - max(v(vn) + {row['low']:g} - v(x), 0))",
        f"Bo o 0 V = min(max(v(x), v(vn) + {row['low']:g}), v(vp) - {row['high']:g})",
        f"Bout 0 out I = {row['isc']:g}*tanh((v(o) - v(out))/{row['rout'] * row['isc']:.4g})",
        f"Bs vp vn I = {row['icc']:g} * tanh(max(v(vp,vn), 0))",
        f".ends {name}"))


def comparator(part: str, ref: str, inp: str, inn: str, out: str, vp: str, vn: str) -> list[str]:
    row = parts_of("COMPARATOR")[part]
    on = row["vol"] / 4e-3
    lines = [f"R{ref}_p {inp} 0 100Meg", f"R{ref}_n {inn} 0 100Meg", f"B{ref}_d {ref}_d 0 V = 0.5*(1 + tanh(2000*v({inp},{inn})))",
             f"R{ref}_d {ref}_d {ref}_f 1k", f"C{ref}_d {ref}_f 0 {row['tpd'] / 0.69 / 1e3:.4g}",
             f"B{ref}_s {vp} {vn} I = {row['icc']:g} * tanh(max(v({vp},{vn}), 0))"]
    if row["out"] == "oc":
        return lines + [f"B{ref}_n {ref}_n 0 V = 1 - v({ref}_f)", f".model SWC_{ref} SW(VT=0.5 VH=0.05 RON={on:.4g} ROFF=100Meg)",
                        f"S{ref} {out} {vn} {ref}_n 0 SWC_{ref}"]
    return lines + [f"B{ref}_o {ref}_o 0 V = v({vn}) + v({vp},{vn})*v({ref}_f)", f"R{ref}_o {ref}_o {out} {on:.4g}"]


def inamp(part: str, ref: str, inp: str, inn: str, rg1: str, rg2: str, reference: str, out: str, vp: str, vn: str) -> list[str]:
    """The three-amplifier circuit: two buffers across RG, then a difference amplifier of gain g0."""
    row = parts_of("INAMP")[part]
    feedback = row["factor"] / (2 * row["g0"])
    head = row["head"]
    return [f"R{ref}_p {inp} 0 1000Meg", f"R{ref}_n {inn} 0 1000Meg", f"R{ref}_r {reference} 0 1000Meg",
            f"E{ref}_1 {ref}_1 0 {inn} {rg1} 100k", f"R{ref}_1 {ref}_1 {rg1} {feedback:.6g}",
            f"E{ref}_2 {ref}_2 0 {inp} {rg2} 100k", f"R{ref}_2 {ref}_2 {rg2} {feedback:.6g}",
            f"B{ref}_x {ref}_x 0 V = {row['g0']:g}*v({ref}_2,{ref}_1) + v({reference})",
            f"R{ref}_x {ref}_x {ref}_y 1k", f"C{ref}_y {ref}_y 0 {1 / (2 * math.pi * 1e3 * row['gbw']):.4g}",
            f"B{ref}_o {ref}_o 0 V = min(max(v({ref}_y), v({vn}) + {head:g}), v({vp}) - {head:g})", f"R{ref}_o {ref}_o {out} 50"]


def multiplier(part: str, ref: str, x1: str, x2: str, y1: str, y2: str, z: str, w: str, vp: str, vn: str) -> list[str]:
    row = parts_of("MULTIPLIER")[part]
    return [f"R{ref}_{i} {node} 0 10Meg" for i, node in enumerate((x1, x2, y1, y2, z))] + [
        f"B{ref}_x {ref}_x 0 V = v({x1},{x2})*v({y1},{y2})/{row['scale']:g} + v({z})",
        f"R{ref}_x {ref}_x {ref}_y 1k", f"C{ref}_y {ref}_y 0 {1 / (2 * math.pi * 1e3 * row['bw']):.4g}",
        f"B{ref}_o {ref}_o 0 V = min(max(v({ref}_y), v({vn}) + {row['head']:g}), v({vp}) - {row['head']:g})", f"R{ref}_o {ref}_o {w} 5"]


def timer555(part: str, ref: str, gnd: str, trig: str, out: str, reset: str, ctrl: str, thr: str, dis: str, vcc: str) -> list[str]:
    """Divider, two comparators and a latch on a capacitor; the trigger wins over the threshold."""
    row = parts_of("TIMER555")[part]
    bipolar = row["type"] == "bipolar"
    third = 5e3 if bipolar else 100e3
    low = f"u(0.8 - v({reset},{gnd}))"
    set_ = f"0.5*(1 + tanh(500*(v({ref}_m) - v({trig}))))"
    clear = f"0.5*(1 + tanh(500*(v({thr}) - v({ctrl}))))"
    high = f"0.5*(1 + tanh(40*(v({ref}_q) - 0.5)))"
    return [f"R{ref}_1 {vcc} {ctrl} {third:g}", f"R{ref}_2 {ctrl} {ref}_m {third:g}", f"R{ref}_3 {ref}_m {gnd} {third:g}",
            f"R{ref}_rs {reset} {vcc} 100k", f"R{ref}_tr {trig} {gnd} 100Meg", f"R{ref}_th {thr} {gnd} 100Meg",
            f"B{ref}_s {ref}_s 0 V = (1 - {low})*{set_}", f"B{ref}_c {ref}_c 0 V = {low} + (1 - {low})*(1 - v({ref}_s))*{clear}",
            # The last term makes the latch bistable: it goes on to 0 or 1 once it has passed the middle.
            f"B{ref}_q 0 {ref}_q I = {1e-9 / row['tpd']:.4g}*(v({ref}_s)*(1 - v({ref}_q)) - v({ref}_c)*v({ref}_q)"
            f" + 2*v({ref}_q)*(1 - v({ref}_q))*(v({ref}_q) - 0.5))",
            f"C{ref}_q {ref}_q 0 1n", f"R{ref}_q {ref}_q 0 1e12",
            f"B{ref}_o {ref}_o {gnd} V = max(v({vcc},{gnd}) - {row['drop']:g}, 0)*{high}", f"R{ref}_o {ref}_o {out} {row['rlow']:g}",
            # The discharge transistor is a source, not a switch: after a live session ngspice can hang at a switch here. It
            # follows the latch with a delay, so that a change of the latch is complete before the capacitor turns.
            f"R{ref}_d {ref}_q {ref}_d 100k", f"C{ref}_d {ref}_d 0 {10 * row['tpd'] / 1e5:.4g}",
            f"B{ref}_dis {dis} {gnd} I = v({dis},{gnd})*(1e-8 + {0.5 / row['rlow']:.4g}*(1 - tanh(40*(v({ref}_d) - 0.5))))",
            f"B{ref}_i {vcc} {gnd} I = {row['icc']:g} * tanh(max(v({vcc},{gnd}), 0))"]


def driver_array(part: str, ref: str, node) -> list[str]:
    """ULN2003A / ULN2803A data sheet schematic: 2.7 kohm, a Darlington pair with 7.2 k and 3 k, a clamp diode to COM."""
    row = parts_of("DRIVER_ARRAY")[part]
    ground, common = node("GND"), node("COM")
    lines = [".model QULN NPN(IS=10f BF=80 RC=1.5 RB=10 CJC=5p CJE=10p TF=0.5n TR=200n)", ".model DULN D(IS=1n N=1.6 RS=0.5 BV=60)"]
    for n in range(1, int(row["channels"]) + 1):
        i, b, e, out = node(f"IN{n}"), f"{ref}_{n}b", f"{ref}_{n}e", node(f"OUT{n}")
        lines += [f"R{ref}_{n}i {i} {b} {row['rin']:g}", f"R{ref}_{n}1 {b} {e} 7.2k", f"R{ref}_{n}2 {e} {ground} 3k",
                  f"R{ref}_{n}c {out} {ref}_{n}c 1.2", f"Q{ref}_{n}a {ref}_{n}c {b} {e} QULN", f"Q{ref}_{n}b {ref}_{n}c {e} {ground} QULN",
                  f"D{ref}_{n} {out} {common} DULN",
                  f"R{ref}_{n}o {out} {ground} 10Meg"]
    return lines + [f"R{ref}_com {common} {ground} 10Meg"]


def lm35(ref: str, vcc: str, out: str, gnd: str, temp: float) -> list[str]:
    """10 mV per degree Celsius; with a single supply it cannot go below 0 V."""
    return [f"B{ref} {ref}_o {gnd} V = min({max(0.0, 0.01 * temp):.6g}, max(v({vcc},{gnd}) - 1, 0))", f"R{ref} {ref}_o {out} 1",
            f"B{ref}_i {vcc} {gnd} I = 60u * tanh(max(v({vcc},{gnd}), 0))"]


def relay(part: str, ref: str, node) -> list[str]:
    """The contacts follow the coil current through the operate time; pull-in and drop-out voltages give the hysteresis."""
    row = parts_of("RELAY")[part]
    pull, drop = row["pull"], row["drop"]
    lines = [f"V{ref}_i {node('COIL+')} {ref}_a 0", f"R{ref}_coil {ref}_a {ref}_b {row['coil']:g}",
             f"L{ref}_coil {ref}_b {node('COIL-')} {row['l']:g}",
             f"B{ref}_m {ref}_m 0 V = abs(i(V{ref}_i))*{row['coil']:g}",
             f"R{ref}_m {ref}_m {ref}_d 1k", f"C{ref}_d {ref}_d 0 {row['time'] / 0.7 / 1e3:.4g}",
             f"B{ref}_n {ref}_n 0 V = {pull + drop:g} - v({ref}_d)",
             f".model SWR_{ref} SW(VT={(pull + drop) / 2:g} VH={(pull - drop) / 2:g} RON=50m ROFF=1G)"]
    for pole in ("1", "2") if row["contacts"] == "DPDT" else ("",):
        if row["contacts"] != "SPST-NC":
            lines.append(f"S{ref}_no{pole} {node('COM' + pole)} {node('NO' + pole)} {ref}_d 0 SWR_{ref}")
        if row["contacts"] != "SPST-NO":
            lines.append(f"S{ref}_nc{pole} {node('COM' + pole)} {node('NC' + pole)} {ref}_n 0 SWR_{ref}")
    return lines


def lamp(part: str, ref: str, a: str, b: str) -> list[str]:
    """A filament: cold resistance a twelfth of the hot one; `<ref>_x` is its temperature (1: rated power)."""
    row = parts_of("LAMP")[part]
    cold = row["volts"] ** 2 / row["watts"] / 12
    ohms = f"({cold:.6g}*(1 + 11*max(v({ref}_x), 0)))"
    return [f"B{ref} {a} {b} I = v({a},{b})/{ohms}", f"B{ref}_t 0 {ref}_x I = v({a},{b})*v({a},{b})/{ohms}/{row['watts']:g}",
            f"R{ref}_x {ref}_x 0 1", f"C{ref}_x {ref}_x 0 0.1"]


def fuse(part: str, ref: str, a: str, b: str) -> list[str]:
    """Melts when the excess of I squared over 1.1 times the rating adds up to I2t; `<ref>_lat` is 1 when blown."""
    row = parts_of("FUSE")[part]
    amps = row["amps"]
    return [f"V{ref}_i {a} {ref}_a 0", f"B{ref}_n {ref}_n 0 V = 1 - v({ref}_lat)",
            f".model SWF_{ref} SW(VT=0.5 VH=0.1 RON={0.1 / amps:.4g} ROFF=100Meg)", f"S{ref} {ref}_a {b} {ref}_n 0 SWF_{ref}",
            f"B{ref}_e 0 {ref}_e I = time > 0 ? max(i(V{ref}_i)*i(V{ref}_i) - {(1.1 * amps) ** 2:.6g}, 0) : 0",
            f"C{ref}_e {ref}_e 0 1", f"R{ref}_e {ref}_e 0 10", f"V{ref}_one {ref}_one 0 1",
            f".model SWL_{ref} SW(VT={row['i2t'] / 2:g} VH={row['i2t'] / 2:g} RON=1 ROFF=1G)",
            f"S{ref}_l {ref}_one {ref}_lat {ref}_e 0 SWL_{ref}", f"R{ref}_lat {ref}_lat 0 10k"]


def resistance(kind: K, part: str, temp: float) -> float:
    row = parts_of(kind.value)[part]
    if kind == K.NTC:
        return row["r25"] * math.exp(row["beta"] * (1 / (temp + 273.15) - 1 / 298.15))
    over = max(0.0, temp - row["curie"]) if row["curie"] else 0.0
    return max(1e-3, row["ohms"] * (1 + row["alpha"] * (temp - row["at"]))) * math.exp(min(12.0, 0.2 * over))


def crystal(part: str, ref: str, a: str, b: str) -> list[str]:
    """Series resonance of the motional arm, the holder capacitance across it."""
    row = parts_of("CRYSTAL")[part]
    inductance = 1 / ((2 * math.pi * row["freq"]) ** 2 * row["c1"])
    return [f"R{ref} {a} {ref}_m {row['esr']:g}", f"L{ref} {ref}_m {ref}_n {inductance:.9g}",
            f"C{ref} {ref}_n {b} {row['c1']:.6g}", f"C{ref}_0 {a} {b} {row['c0']:.6g}"]


def varistor(part: str, ref: str, a: str, b: str) -> list[str]:
    volts, model = parts_of("VARISTOR")[part]["v1ma"], f"DV_{_name(part)}"
    return [f".model {model} D(IS=1f BV={volts - 0.6:g} IBV=1m NBV=3 RS=1 CJO=200p)",
            f"D{ref}_1 {a} {ref}_m {model}", f"D{ref}_2 {b} {ref}_m {model}", f"R{ref} {a} {b} 100Meg"]


def lines(comp, params: dict, node) -> list[str] | None:
    """The elements of a part that this module models, or None. `node` gives the node of a pin."""
    kind, ref, part = comp.kind, comp.ref, params.get("part", "")
    if kind.value in TABLES and part == TABLES[kind.value][1] and part:
        return None                                             # the model of the earlier versions
    n = lambda *pins: [node(pin) for pin in pins]               # noqa: E731
    if kind in (K.DIODE, K.SCHOTTKY):
        table, model = parts_of(kind.value), f"D_{_name(part)}"
        return [diode_model(model, table[part]), f"D{ref} {node('A')} {node('K')} {model}"]
    if kind == K.ZENER:
        row, model = parts_of("ZENER")[part], f"DZ_{_name(part)}"
        # The resistance belongs to the breakdown alone; a second diode carries the forward current past it.
        return [f".model {model} D(IS=1e-14 N=1 RS={row['rz']:g} BV={row['vz'] - row['iz'] * row['rz']:.6g} IBV={row['iz']:g} CJO=100p)",
                ".model DZ_FORWARD D(IS=1e-14 N=1 RS=0.5)",
                f"D{ref} {node('A')} {node('K')} {model}", f"D{ref}_f {node('A')} {node('K')} DZ_FORWARD"]
    if kind in (K.NPN, K.PNP):
        return transistor(kind, ref, part, *n("C", "B", "E"))
    if kind in (K.NMOS, K.PMOS):
        return mosfet(part, ref, *n("D", "G", "S"))
    if kind in (K.NJFET, K.PJFET):
        return jfet(part, ref, *n("D", "G", "S"))
    if kind == K.OPAMP:
        name, text = opamp_subckt(part)
        return [text, f"X{ref} {' '.join(n('IN+', 'IN-', 'OUT', 'V+', 'V-'))} {name}"]
    if kind == K.IGBT:
        return igbt(part, ref, *n("C", "G", "E"))
    if kind == K.SCR:
        return thyristor(kind, part, ref, *n("A", "K", "G"))
    if kind == K.TRIAC:
        return thyristor(kind, part, ref, *n("MT2", "MT1", "G"))
    if kind == K.DIAC:
        return diac(part, ref, *n("A", "B"))
    if kind == K.BRIDGE:
        return bridge(part, ref, *n("AC1", "AC2", "+", "-"))
    if kind == K.REGULATOR:
        return regulator(part, ref, *n("IN", "COM", "OUT"))
    if kind == K.SHUNT_REF:
        return shunt_reference(part, ref, *n("K", "A", "REF"))
    if kind == K.COMPARATOR:
        return comparator(part, ref, *n("IN+", "IN-", "OUT", "V+", "V-"))
    if kind == K.INAMP:
        return inamp(part, ref, *n("IN+", "IN-", "RG1", "RG2", "REF", "OUT", "V+", "V-"))
    if kind == K.MULTIPLIER:
        return multiplier(part, ref, *n("X1", "X2", "Y1", "Y2", "Z", "W", "V+", "V-"))
    if kind == K.TIMER555:
        return timer555(part, ref, *n("GND", "TRIG", "OUT", "RESET", "CTRL", "THR", "DIS", "VCC"))
    if kind == K.DRIVER_ARRAY:
        return driver_array(part, ref, node)
    if kind == K.LM35:
        return lm35(ref, *n("VCC", "OUT", "GND"), parse_spice_value(params["temp_c"]))
    if kind == K.RELAY:
        return relay(part, ref, node)
    if kind == K.LAMP:
        return lamp(part, ref, *n("A", "B"))
    if kind == K.FUSE:
        return fuse(part, ref, *n("A", "B"))
    if kind == K.VARISTOR:
        return varistor(part, ref, *n("A", "B"))
    if kind in (K.NTC, K.PTC):
        return [f"R{ref} {node('A')} {node('B')} {resistance(kind, part, parse_spice_value(params['temp_c'])):.6g}"]
    if kind == K.CRYSTAL:
        return crystal(part, ref, *n("A", "B"))
    if kind == K.TLINE:
        return [f"T{ref} {' '.join(n('A+', 'A-', 'B+', 'B-'))} Z0={params['z0']} TD={params['delay']}"]
    if kind == K.SEVEN_SEG_CA:
        return [f"D{ref}_{s} {node('COM')} {node(s)} DLED" for s in "ABCDEFG"]
    return None
