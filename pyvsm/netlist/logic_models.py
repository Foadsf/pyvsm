"""XSPICE digital macro models built only from ngspice's own digital.cm primitives.

No third-party logic library is used: each part is a gate-level network of d_and /
d_or / d_xor / d_dff code models, joined to the analog schematic by adc_bridge (pin
thresholds) and dac_bridge (output levels). The hidden supply is 5 V, as Proteus
assumes for its logic primitives; electrical fidelity beyond the levels, thresholds
and output resistances stated here is not claimed. See docs/PDF_MWE_ADAPTATIONS.md.
"""

from __future__ import annotations

LOGIC_HIGH_V = 5.0

# Segment patterns of the SN7448 function table for BCD inputs 0..15 (LT = RBI = BI = 1).
# 6 has no top bar and 9 no bottom bar on the '48; 10..14 are the datasheet's symbols, 15 is blank.
SN7448_SEGMENTS: dict[str, frozenset[int]] = {
    "a": frozenset((0, 2, 3, 5, 7, 8, 9, 13)),
    "b": frozenset((0, 1, 2, 3, 4, 7, 8, 9, 12)),
    "c": frozenset((0, 1, 3, 4, 5, 6, 7, 8, 9, 11)),
    "d": frozenset((0, 2, 3, 5, 6, 8, 10, 11, 13, 14)),
    "e": frozenset((0, 2, 6, 8, 10, 14)),
    "f": frozenset((0, 4, 5, 6, 8, 9, 12, 13, 14)),
    "g": frozenset((2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 14)),
}

COMMON_MODELS = "\n".join((
    "* PyVSM XSPICE logic primitives (ngspice digital.cm); 5 V hidden supply",
    ".model PYVSM_CMOS_IN adc_bridge(in_low=2.4 in_high=2.6)",
    ".model PYVSM_TTL_IN adc_bridge(in_low=1.3 in_high=1.5)",
    f".model PYVSM_LOGIC_OUT dac_bridge(out_low=0 out_high={LOGIC_HIGH_V:g} out_undef={LOGIC_HIGH_V / 2:g} "
    "t_rise=20n t_fall=20n)",
    ".model PYVSM_AND d_and(rise_delay=20n fall_delay=20n)",
    ".model PYVSM_OR d_or(rise_delay=20n fall_delay=20n)",
    ".model PYVSM_NAND d_nand(rise_delay=20n fall_delay=20n)",
    ".model PYVSM_NOR d_nor(rise_delay=20n fall_delay=20n)",
    ".model PYVSM_XOR d_xor(rise_delay=20n fall_delay=20n)",
    ".model PYVSM_INV d_inverter(rise_delay=20n fall_delay=20n)",
    ".model PYVSM_DFF d_dff(clk_delay=50n set_delay=50n reset_delay=50n ic=0 rise_delay=20n fall_delay=20n)",
))

GATE_SUBCKTS: dict[str, str] = {
    "AND2": """\
.subckt PYVSM_AND2 a b y
Rla a 0 10Meg
Rlb b 0 10Meg
Ain [a b] [da db] PYVSM_CMOS_IN
Ag [da db] dy PYVSM_AND
Aout [dy] [oy] PYVSM_LOGIC_OUT
Ro oy y 200
.ends PYVSM_AND2""",
    "OR2": """\
.subckt PYVSM_OR2 a b y
Rla a 0 10Meg
Rlb b 0 10Meg
Ain [a b] [da db] PYVSM_CMOS_IN
Ag [da db] dy PYVSM_OR
Aout [dy] [oy] PYVSM_LOGIC_OUT
Ro oy y 200
.ends PYVSM_OR2""",
    "NAND2": """\
.subckt PYVSM_NAND2 a b y
Rla a 0 10Meg
Rlb b 0 10Meg
Ain [a b] [da db] PYVSM_CMOS_IN
Ag [da db] dy PYVSM_NAND
Aout [dy] [oy] PYVSM_LOGIC_OUT
Ro oy y 200
.ends PYVSM_NAND2""",
    "NOR2": """\
.subckt PYVSM_NOR2 a b y
Rla a 0 10Meg
Rlb b 0 10Meg
Ain [a b] [da db] PYVSM_CMOS_IN
Ag [da db] dy PYVSM_NOR
Aout [dy] [oy] PYVSM_LOGIC_OUT
Ro oy y 200
.ends PYVSM_NOR2""",
    "XOR2": """\
.subckt PYVSM_XOR2 a b y
Rla a 0 10Meg
Rlb b 0 10Meg
Ain [a b] [da db] PYVSM_CMOS_IN
Ag [da db] dy PYVSM_XOR
Aout [dy] [oy] PYVSM_LOGIC_OUT
Ro oy y 200
.ends PYVSM_XOR2""",
    "NOT1": """\
.subckt PYVSM_NOT1 a y
Rla a 0 10Meg
Ain [a] [da] PYVSM_CMOS_IN
Ag da dy PYVSM_INV
Aout [dy] [oy] PYVSM_LOGIC_OUT
Ro oy y 200
.ends PYVSM_NOT1""",
    "DFF": """\
.subckt PYVSM_DFF d clk rst q qn
Rld d 0 10Meg
Rlc clk 0 10Meg
Rlr rst 0 10Meg
Ain [d clk rst] [dd dclk drst] PYVSM_CMOS_IN
Aff dd dclk NULL drst dq dqn PYVSM_DFF
Aout [dq dqn] [oq oqn] PYVSM_LOGIC_OUT
Roq oq q 200
Roqn oqn qn 200
.ends PYVSM_DFF""",
}

# One section of a CD4518 dual synchronous BCD up-counter. The count advances on a rising
# CLK while E is high, or on a falling E while CLK is low: both are a rising edge of
# CLK + /E. MR (high) clears asynchronously. CMOS inputs get a 10 Meg leakage path so an
# open pin is a defined low; outputs drive through 200 ohm.
CD4518_SECTION = """\
.subckt PYVSM_4518 clk e mr q0 q1 q2 q3
Rlk_clk clk 0 10Meg
Rlk_e e 0 10Meg
Rlk_mr mr 0 10Meg
Ain [clk e mr] [dclk de dmr] PYVSM_CMOS_IN
Aedge [dclk ~de] count PYVSM_OR
Aff0 dq0n count NULL dmr dq0 dq0n PYVSM_DFF
Ac1 [dq0 ~dq3] c1 PYVSM_AND
Ax1 [dq1 c1] d1 PYVSM_XOR
Aff1 d1 count NULL dmr dq1 dq1n PYVSM_DFF
Ac2 [dq0 dq1] c2 PYVSM_AND
Ax2 [dq2 c2] d2 PYVSM_XOR
Aff2 d2 count NULL dmr dq2 dq2n PYVSM_DFF
Ah3 [dq3 ~dq0] h3 PYVSM_AND
As3 [dq0 dq1 dq2] s3 PYVSM_AND
Ao3 [h3 s3] d3 PYVSM_OR
Aff3 d3 count NULL dmr dq3 dq3n PYVSM_DFF
Aout [dq0 dq1 dq2 dq3] [o0 o1 o2 o3] PYVSM_LOGIC_OUT
Ro0 o0 q0 200
Ro1 o1 q1 200
Ro2 o2 q2 200
Ro3 o3 q3 200
.ends PYVSM_4518"""


def _sn7448_subckt() -> str:
    """SN7448 BCD-to-seven-segment decoder: a 4-to-16 minterm decoder ORed per segment.

    TTL inputs float high (10k internal pull-ups to the hidden 5 V). BI/RBO is modelled as
    the BI input only (its RBO output is not driven). Outputs are the '48's 2k pull-ups,
    represented as a 2k Thevenin source.
    """
    pins = ("a", "b", "c", "d", "bi", "rbi", "lt")
    lines = [".subckt PYVSM_7448 a b c d bi rbi lt qa qb qc qd qe qf qg",
             "Vcc vcc 0 DC 5"]
    lines += [f"Rpu_{pin} {pin} vcc 10k" for pin in pins]
    lines.append(f"Ain [{' '.join(pins)}] [{' '.join('d' + pin for pin in pins)}] PYVSM_TTL_IN")
    for n in range(16):
        bits = " ".join(("" if n >> k & 1 else "~") + f"d{name}" for k, name in enumerate("abcd"))
        lines.append(f"Am{n} [{bits}] m{n} PYVSM_AND")
    lines.append("Arbb [~drbi m0 dlt] rbblank PYVSM_AND")
    lines.append("Ablank [~dbi rbblank] blank PYVSM_OR")
    for segment, numbers in SN7448_SEGMENTS.items():
        lines.append(f"Araw_{segment} [{' '.join(f'm{n}' for n in sorted(numbers))}] raw_{segment} PYVSM_OR")
        lines.append(f"Alt_{segment} [raw_{segment} ~dlt] lit_{segment} PYVSM_OR")
        lines.append(f"Aseg_{segment} [lit_{segment} ~blank] s_{segment} PYVSM_AND")
    lines.append("Aout [" + " ".join(f"s_{s}" for s in "abcdefg") + "] ["
                 + " ".join(f"o_{s}" for s in "abcdefg") + "] PYVSM_LOGIC_OUT")
    lines += [f"Ro_{s} o_{s} q{s} 2k" for s in "abcdefg"]
    lines.append(".ends PYVSM_7448")
    return "\n".join(lines)


SN7448 = _sn7448_subckt()


def digit_from_segments(lit: dict[str, bool] | str) -> int | None:
    """Inverse of the SN7448 table for 0..9: the digit a lit-segment pattern shows, else None."""
    on = {s for s in "abcdefg" if (s in lit if isinstance(lit, str) else lit.get(s))}
    for n in range(10):
        if on == {s for s, numbers in SN7448_SEGMENTS.items() if n in numbers}:
            return n
    return None
