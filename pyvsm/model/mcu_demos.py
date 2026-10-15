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
