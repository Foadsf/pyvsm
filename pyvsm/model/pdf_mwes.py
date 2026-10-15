"""Editable PDF-derived circuits; see docs/PDF_MWE_ADAPTATIONS.md for provenance.

Layout idioms follow demos.py; each network below reproduces the selected exercise
with explicit, documented choices where its PDF omits essential parameters.
"""
from pathlib import Path
from .circuit import CircuitGraph
from .types import ComponentKind as K


def _finish(c, duration, step, uic=False):
    c.simulation = {"duration_s": duration, "max_step_s": step, "uic": uic}
    c.clear_history()
    return c


def timer_astable():
    """exp-6 p9: 39k/68k/10u 555 astable with opposed LED loads."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 10), params={"dc": "5"}, ref="V1")
    c.add_component(K.NE555, (24, 18), params={"model_variant": "TLC555ng"}, ref="U1")
    for ref, pos, value in [("R1", (10, 8), "39k"), ("R2", (10, 16), "68k"),
                            ("R3", (36, 8), "220"), ("R4", (36, 24), "220")]:
        c.add_component(K.RESISTOR, pos, 90, {"value": value}, ref=ref)
    c.add_component(K.CAPACITOR, (10, 26), 90, {"value": "10u"}, ref="C1")
    c.add_component(K.LED, (36, 14), 90, ref="D1")
    c.add_component(K.LED, (36, 30), 90, ref="D2")
    c.add_component(K.GND, (24, 36))
    for points in [
        [(4, 8), (4, 4), (36, 4), (36, 6)], [(10, 6), (10, 4)],
        [(24, 14), (24, 4)], [(22, 14), (22, 12), (24, 12)],
        [(10, 10), (10, 14)], [(10, 12), (16, 12), (16, 20), (20, 20)],
        [(10, 18), (10, 24)], [(10, 22), (14, 22), (14, 18), (20, 18)],
        [(20, 16), (18, 16), (18, 18)],
        [(28, 18), (36, 18)], [(36, 10), (36, 12)],
        [(36, 16), (36, 22)], [(36, 26), (36, 28)],
        [(4, 12), (4, 36), (36, 36), (36, 32)],
        [(24, 22), (24, 36)], [(10, 28), (10, 36)],
    ]:
        c.add_wire_path(points)
    c.add_probe((10, 22), "TIMING")
    c.add_probe((36, 18), "OUT")
    c.add_current_probe("D1", "LED_SINK")
    c.add_current_probe("D2", "LED_SOURCE")
    # 0.2 ms max step: at 2 ms the TLC555 macro's internal latch is stepped over and
    # OUT chatters (measured with C1 = 5u or 2u); 1 ms and finer gave identical periods.
    return _finish(c, 6.0, 0.0002, True)


def bridge_rectifier():
    """PROTEUS-d pp5-8: center-grounded AC stack, bridge, 500u smoothing."""
    c = CircuitGraph()
    for ref, pos in [("V1", (16, 14)), ("V2", (16, 22))]:
        c.add_component(K.V_SOURCE, pos, params={"dc": "0", "waveform": "SIN",
                        "amplitude": "6", "frequency": "50", "offset": "0", "phase": "0"}, ref=ref)
    for ref, pos in [("D1", (22, 10)), ("D2", (22, 26)),
                     ("D3", (10, 26)), ("D4", (10, 10))]:
        c.add_component(K.DIODE, pos, ref=ref)
    c.add_component(K.RESISTOR, (40, 18), 90, {"value": "24"}, ref="RLOAD")
    c.add_component(K.CAPACITOR, (32, 28), 90, {"value": "500u"}, ref="C1")
    c.add_component(K.GND, (16, 18))
    for points in [
        [(12, 10), (20, 10)], [(16, 10), (16, 12)],
        [(16, 16), (16, 20)], [(16, 24), (16, 26)], [(12, 26), (20, 26)],
        [(24, 10), (32, 10), (32, 26), (24, 26)],
        [(8, 10), (4, 10), (4, 34), (40, 34), (40, 20)],
        [(8, 26), (4, 26)], [(32, 30), (32, 34)],
        [(32, 14), (40, 14), (40, 16)],
    ]:
        c.add_wire_path(points)
    c.add_probe((16, 10), "AC_TOP")
    c.add_probe((16, 26), "AC_BOTTOM")
    c.add_probe((32, 18), "VOUT", reference=(4, 18))
    c.add_current_probe("RLOAD", "LOAD")
    return _finish(c, 0.2, 0.00005)


def biased_741_amplifier():
    """vsmtut intended graph exercise: explicitly reconstructed AC amplifier."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (44, 10), params={"dc": "5"}, ref="VCC")
    c.add_component(K.V_SOURCE, (4, 19), params={"dc": "0", "waveform": "PULSE",
                    "low": "0", "high": "10m", "delay": "10u", "rise": "100n",
                    "fall": "100n", "width": "50u", "period": "100u"}, ref="VIN")
    c.add_component(K.LM741, (28, 16), ref="U1")
    c.add_component(K.RESISTOR, (20, 8), 90, {"value": "470k"}, ref="R1")
    c.add_component(K.RESISTOR, (20, 24), 90, {"value": "470k"}, ref="R2")
    c.add_component(K.RESISTOR, (24, 27), 90, {"value": "1k"}, ref="R3")
    c.add_component(K.RESISTOR, (32, 22), params={"value": "10k"}, ref="R4")
    c.add_component(K.CAPACITOR, (10, 15), params={"value": "15n"}, ref="C1")
    c.add_component(K.CAPACITOR, (24, 32), 90, {"value": "100u"}, ref="C2")
    c.add_component(K.GND, (20, 34))
    for points in [
        [(44, 8), (44, 4), (20, 4), (20, 6)], [(28, 4), (28, 14)],
        [(20, 10), (20, 22)], [(20, 15), (26, 15)],
        [(4, 17), (4, 15), (8, 15)], [(12, 15), (20, 15)],
        [(26, 17), (24, 17), (24, 25)], [(24, 22), (30, 22)],
        [(34, 22), (38, 22), (38, 16), (30, 16)],
        [(24, 29), (24, 30)],
        [(4, 21), (4, 34), (44, 34), (44, 12)],
        [(20, 26), (20, 34)],
        [(28, 18), (28, 30), (32, 30), (32, 34)],
    ]:
        c.add_wire_path(points)
    c.add_probe((4, 15), "IN")
    c.add_probe((20, 15), "BIASED_IN")
    c.add_probe((38, 18), "VOUT")
    c.add_current_probe("R4", "FEEDBACK", direction=-1)
    return _finish(c, 0.002, 0.0000005)


def generator_oscilloscope():
    """exp-6 p9 Example 1: generator into a 10k/2k divider, scope A = source, B = divider."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 16), params={"dc": "0", "waveform": "SIN", "amplitude": "1",
                    "frequency": "1k", "offset": "0", "phase": "0"}, ref="V1")
    c.add_component(K.RESISTOR, (14, 10), params={"value": "10k"}, ref="R1")
    c.add_component(K.RESISTOR, (24, 16), 90, {"value": "2k"}, ref="R2")
    c.add_component(K.OSCILLOSCOPE, (40, 12), ref="OSC1")
    c.add_component(K.GND, (14, 24))
    for points in [
        [(4, 14), (4, 10), (12, 10)], [(16, 10), (24, 10), (24, 14)],
        [(8, 10), (8, 4), (32, 4), (32, 9), (36, 9)],
        [(24, 10), (30, 10), (30, 11), (36, 11)],
        [(24, 18), (24, 24), (14, 24)], [(4, 18), (4, 24), (14, 24)],
    ]:
        c.add_wire_path(points)
    c.add_probe((4, 12), "GEN")
    c.add_probe((24, 12), "DIVIDER")
    return _finish(c, 0.005, 0.000005)


def pic16f84a_led_blinker():
    """PROTEUS-d pp10-13 (fig 20): PIC16F84A blinks RB0 (original LED.asm, same timing); RB0-R2-LED, RB1-R1-button."""
    firmware = Path(__file__).resolve().parents[1] / "examples" / "pdf_mwes" / "pic16f84a_led" / "LED.hex"
    c = CircuitGraph()
    c.add_component(K.PIC16F84A, (16, 16), params={"firmware": str(firmware), "clock_hz": "4e6"}, ref="U1")
    c.add_component(K.V_SOURCE, (4, 10), params={"dc": "5"}, ref="V1")
    c.add_component(K.RESISTOR, (30, 19), 90, {"value": "1k"}, ref="R2")
    c.add_component(K.LED, (30, 25), 90, ref="D1")
    c.add_component(K.RESISTOR, (24, 21), 90, {"value": "1k"}, ref="R1")
    c.add_component(K.SWITCH, (24, 26), 90, ref="SW1")
    c.add_component(K.GND, (16, 32))
    for points in [
        [(4, 8), (4, 5), (12, 5)], [(4, 12), (4, 32), (16, 32)], [(12, 7), (10, 7), (10, 32)],
        [(20, 15), (30, 15), (30, 17)], [(30, 21), (30, 23)], [(30, 27), (30, 32), (16, 32)],
        [(20, 17), (24, 17), (24, 19)], [(24, 23), (24, 24)], [(24, 28), (24, 32)],
    ]:
        c.add_wire_path(points)
    c.add_probe((26, 15), "RB0")
    c.add_current_probe("D1", "LED")
    return _finish(c, 2.0, 0.002)


def counter_0_99():
    """exp-6 p10 Example 3: 4518 units/tens with a 2N2222A inverting carry, two 7448s, two displays.

    As drawn, both MR pins are grounded and both E pins are tied high; Q1 inverts units Q3
    into the tens CLK, so the tens advance when the units fall from 9 to 0.
    """
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 26), params={"dc": "5"}, ref="VCC")
    c.add_component(K.DCLOCK, (20, 31), params={"frequency": "10"}, ref="CLK")
    c.add_component(K.CD4518, (30, 10), ref="U1_B")
    c.add_component(K.CD4518, (30, 34), ref="U1_A")
    c.add_component(K.SN7448, (46, 13), ref="U4")
    c.add_component(K.SN7448, (46, 37), ref="U2")
    c.add_component(K.SEVEN_SEG, (58, 13), ref="DS1")   # tens
    c.add_component(K.SEVEN_SEG, (76, 13), ref="DS2")   # units
    c.add_component(K.RESISTOR, (16, 40), 90, {"value": "1k"}, ref="R2")
    c.add_component(K.RESISTOR, (8, 46), params={"value": "1k"}, ref="R1")
    c.add_component(K.NPN, (14, 46), ref="Q1")
    for pos in [(4, 30), (24, 15), (24, 39), (16, 50), (58, 24), (76, 24)]:
        c.add_component(K.GND, pos)
    for points in [
        # supply (the PDF's R2(1) DC terminal): both E pins and the R2 pull-up
        [(4, 24), (4, 22), (22, 22)], [(26, 9), (22, 9), (22, 22)],
        [(16, 38), (16, 22)], [(16, 33), (26, 33)], [(4, 28), (4, 30)],
        # both MR pins to ground, as drawn
        [(26, 13), (24, 13), (24, 15)], [(26, 37), (24, 37), (24, 39)],
        # clock into the units counter
        [(22, 31), (26, 31)],
        # carry: units Q3 -> R1 -> Q1 base; Q1 collector (R2 pull-up) -> tens CLK
        [(38, 37), (38, 54), (6, 54), (6, 46)], [(10, 46), (12, 46)],
        [(16, 42), (16, 44)], [(16, 48), (16, 50)],
        [(16, 42), (2, 42), (2, 7), (26, 7)],
        # display commons to ground
        [(58, 22), (58, 24)], [(76, 22), (76, 24)],
    ]:
        c.add_wire_path(points)
    for k in range(4):  # counters to decoders
        c.add_wire_path([(34, 7 + 2 * k), (42, 7 + 2 * k)])
        c.add_wire_path([(34, 31 + 2 * k), (42, 31 + 2 * k)])
    for i in range(7):  # decoders to displays: U4 -> tens DS1 directly, U2 -> units DS2 routed over
        c.add_wire_path([(50, 7 + 2 * i), (54, 7 + 2 * i)])
        c.add_wire_path([(50, 31 + 2 * i), (63 + i, 31 + 2 * i), (63 + i, 7 + 2 * i), (72, 7 + 2 * i)])
    c.add_probe((24, 31), "CLK")
    c.add_probe((36, 37), "UNITS_Q3")
    c.add_probe((2, 20), "CARRY")
    # 0.01 s max step = 10 samples per 10 Hz clock period; 10.5 s shows 00..99, the wrap and 00..05.
    return _finish(c, 10.5, 0.01)


PDF_MWES = {
    "PDF: Generator + Oscilloscope (exp-6 p9 Ex.1)": generator_oscilloscope,
    "PDF: 555 Astable (exp-6 p9)": timer_astable,
    "PDF: Bridge Rectifier (PROTEUS-d pp5-8)": bridge_rectifier,
    "PDF: PIC16F84A LED Blinker (PROTEUS-d pp10-13)": pic16f84a_led_blinker,
    "PDF: Biased 741 Amplifier (vsmtut pp40-51)": biased_741_amplifier,
    "PDF: 0-99 Counter (exp-6 p10 Ex.3)": counter_0_99,
}


def write_examples(directory):
    """Write the editable project files via the existing serializer."""
    from .io import save_project
    destination = Path(directory)
    destination.mkdir(parents=True, exist_ok=True)
    paths = []
    for builder in PDF_MWES.values():
        path = destination / f"{builder.__name__}.json"
        save_project(builder(), path)
        paths.append(path)
    return paths
