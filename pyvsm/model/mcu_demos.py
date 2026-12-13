"""An editable, wired GPIO/LED circuit; all simulation comes from its graph."""
from . import CircuitGraph, ComponentKind as K


def mcu_led_circuit(kind, firmware, *, input_high=True, feedback=True):
    graph = CircuitGraph()
    graph.add_component(kind, (20, 25), params={"firmware": str(firmware)})
    mcu = graph.components["U1"]
    positive, negative = ("VCC", "GND") if kind == K.ATMEGA328P else ("VDD", "VSS")
    output = "GP0" if kind == K.PIC12F629 else "PB0" if kind == K.ATMEGA328P else "RB0"
    input_pin = "GP1" if kind == K.PIC12F629 else "PB1" if kind == K.ATMEGA328P else "RB1"
    supply = "3" if kind == K.PIC12F629 else "5"
    graph.add_component(K.V_SOURCE, (2, -10), params={"dc": supply})
    graph.add_component(K.GND, (0, 65))
    vdd, vss, out = (mcu.pin_world(p) for p in (positive, negative, output))
    graph.add_wire_path([(2, -12), (14, -12), (14, vdd[1]), vdd])
    graph.add_wire_path([(2, -8), (0, -8), (0, 65)])
    if vss[0] < 20:
        graph.add_wire_path([vss, (-4, vss[1]), (-4, 65), (0, 65)])
    else:
        graph.add_wire_path([vss, (45, vss[1]), (45, 65), (0, 65)])
    if out[0] < 20:
        graph.add_component(K.LED, (8, out[1]), 180)
        graph.add_component(K.RESISTOR, (2, out[1]), params={"value": "330"})
        graph.add_wire_path([out, (10, out[1])])
        graph.add_wire_path([(6, out[1]), (4, out[1])])
        graph.add_wire_path([(0, out[1]), (0, 65)])
    else:
        graph.add_component(K.LED, (31, out[1]))
        graph.add_component(K.RESISTOR, (37, out[1]), params={"value": "330"})
        graph.add_wire_path([out, (29, out[1])])
        graph.add_wire_path([(33, out[1]), (35, out[1])])
        graph.add_wire_path([(39, out[1]), (39, 65), (0, 65)])
    if feedback:
        inp = mcu.pin_world(input_pin)
        graph.add_component(K.RESISTOR, (8, inp[1]), params={"value": "1k"})
        graph.add_wire_path([(10, inp[1]), inp])
        if input_high:
            graph.add_wire_path([(6, inp[1]), (5, inp[1]), (5, 0), (14, 0)])
        else:
            graph.add_wire_path([(6, inp[1]), (0, inp[1])])
    graph.add_probe(out, "GPIO")
    graph.clear_history()
    return graph


def chc102_hmi_circuit(firmware):
    """CHC-102WR HMI thermal + digital I/O plant coupled to ATmega328P.

    - V1 (5 V) powers U1 (ATmega328P @ 16 MHz).
    - PB0 drives heater diode D1 -> R1 (4.7k) -> thermal node TEMP_V (wired to PC0/ADC0).
    - V2 (2.125 V = 74.5 degF ambient) couples to TEMP_V via R2 (10k); C1 (100uF) models thermal mass.
    - PB1 (OUT 34) and PB2 (OUT 35) each drive a real LED + 330 ohm load to GND.
    - PD2 (P3.0) and PD3 (P3.1) have 10k pull-downs to GND (driven by HIL switches).
    """
    graph = CircuitGraph()
    graph.add_component(K.ATMEGA328P, (34, 20), params={"firmware": str(firmware), "clock_hz": "16e6"})
    mcu = graph.components["U1"]

    vcc = mcu.pin_world("VCC")
    gnd = mcu.pin_world("GND")
    pb0 = mcu.pin_world("PB0")
    pb1 = mcu.pin_world("PB1")
    pb2 = mcu.pin_world("PB2")
    pc0 = mcu.pin_world("PC0")
    pd2 = mcu.pin_world("PD2")
    pd3 = mcu.pin_world("PD3")

    # 5 V MCU power supply (V1) and MCU GND
    graph.add_component(K.V_SOURCE, (20, 4), params={"dc": "5"})
    graph.add_component(K.GND, (20, 8))
    graph.add_wire_path([(20, 2), (28, 2), (28, vcc[1]), vcc])
    graph.add_wire_path([(20, 6), (20, 8)])
    graph.add_component(K.GND, (26, gnd[1]))
    graph.add_wire_path([gnd, (26, gnd[1])])

    # Heater output PB0 -> Diode D1 (A right, K left) -> R1 (4.7k) -> TEMP_V bus (x=10) -> PC0/ADC0
    graph.add_component(K.DIODE, (22, pb0[1]), 180)
    graph.add_component(K.RESISTOR, (16, pb0[1]), params={"value": "4.7k"})
    graph.add_wire_path([pb0, (24, pb0[1])])
    graph.add_wire_path([(20, pb0[1]), (18, pb0[1])])
    graph.add_wire_path([(14, pb0[1]), (10, pb0[1]), (10, pc0[1]), pc0])

    # Ambient thermal source V2 (2.125 V = 74.5 degF) -> R2 (10k) -> TEMP_V bus (x=10)
    graph.add_component(K.V_SOURCE, (0, pc0[1] + 2), params={"dc": "2.125"})
    graph.add_component(K.GND, (0, pc0[1] + 6))
    graph.add_component(K.RESISTOR, (5, pc0[1]), params={"value": "10k"})
    graph.add_wire_path([(0, pc0[1]), (3, pc0[1])])
    graph.add_wire_path([(7, pc0[1]), (10, pc0[1])])
    graph.add_wire_path([(0, pc0[1] + 4), (0, pc0[1] + 6)])

    # Thermal capacitance C1 (100 uF) from TEMP_V bus (x=10) to GND
    graph.add_component(K.CAPACITOR, (10, pc0[1] + 4), 90, params={"value": "100u"})
    graph.add_component(K.GND, (10, pc0[1] + 8))
    graph.add_wire_path([(10, pc0[1]), (10, pc0[1] + 2)])
    graph.add_wire_path([(10, pc0[1] + 6), (10, pc0[1] + 8)])

    # OUT 34 (PB1) -> LED D2 + R3 (330) -> local GND
    graph.add_component(K.LED, (24, pb1[1]), 180)
    graph.add_component(K.RESISTOR, (18, pb1[1]), params={"value": "330"})
    graph.add_component(K.GND, (14, pb1[1]))
    graph.add_wire_path([pb1, (26, pb1[1])])
    graph.add_wire_path([(22, pb1[1]), (20, pb1[1])])
    graph.add_wire_path([(16, pb1[1]), (14, pb1[1])])

    # OUT 35 (PB2) -> LED D3 + R4 (330) -> local GND
    graph.add_component(K.LED, (24, pb2[1]), 180)
    graph.add_component(K.RESISTOR, (18, pb2[1]), params={"value": "330"})
    graph.add_component(K.GND, (14, pb2[1]))
    graph.add_wire_path([pb2, (26, pb2[1])])
    graph.add_wire_path([(22, pb2[1]), (20, pb2[1])])
    graph.add_wire_path([(16, pb2[1]), (14, pb2[1])])

    # P3.0 (PD2) and P3.1 (PD3) pull-down resistors to local GND
    graph.add_component(K.RESISTOR, (44, pd2[1]), params={"value": "10k"})
    graph.add_component(K.GND, (48, pd2[1]))
    graph.add_wire_path([pd2, (42, pd2[1])])
    graph.add_wire_path([(46, pd2[1]), (48, pd2[1])])

    graph.add_component(K.RESISTOR, (44, pd3[1]), params={"value": "10k"})
    graph.add_component(K.GND, (48, pd3[1]))
    graph.add_wire_path([pd3, (42, pd3[1])])
    graph.add_wire_path([(46, pd3[1]), (48, pd3[1])])

    graph.add_probe(pc0, "TEMP_V")
    graph.add_probe(pb0, "HEATER")
    graph.add_probe(pb1, "OUT34")
    graph.add_probe(pb2, "OUT35")
    graph.clear_history()
    return graph
