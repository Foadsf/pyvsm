"""Ready-made demo circuits (also used as end-to-end fixtures in the tests).

Layouts are hand-placed on the 20 px grid; every wire endpoint sits exactly on a pin or on another wire."""

from __future__ import annotations

from typing import Callable

from .circuit import CircuitGraph
from .types import ComponentKind as K, Point


def _finish(c: CircuitGraph) -> CircuitGraph:
    c.clear_history()
    return c


def voltage_divider() -> CircuitGraph:
    """V1 5V -> R1 1k -> R2 1k -> GND. Mid node = 2.5 V."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 9), params={"dc": "5"})
    c.add_component(K.RESISTOR, (12, 6), 90)
    c.add_component(K.RESISTOR, (12, 12), 90)
    c.add_component(K.GND, (12, 16))
    c.add_wire_path([(4, 7), (4, 4), (12, 4)])
    c.add_wire_path([(12, 8), (12, 10)])
    c.add_wire_path([(12, 14), (12, 16)])
    c.add_wire_path([(4, 11), (4, 16), (12, 16)])
    c.add_probe((12, 9), "MID")
    c.add_probe((8, 4), "VIN")
    return _finish(c)


def rc_switch() -> CircuitGraph:
    """V1 -> SW1 -> R1 10k -> C1 10u -> GND (tau = 100 ms). Close the switch to charge."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 9), params={"dc": "5"})
    c.add_component(K.SWITCH, (10, 4), params={"closed": False})
    c.add_component(K.RESISTOR, (16, 4), params={"value": "10k"})
    c.add_component(K.CAPACITOR, (18, 8), 90, {"value": "10u"})
    c.add_component(K.GND, (18, 12))
    c.add_wire_path([(4, 7), (4, 4), (8, 4)])
    c.add_wire_path([(12, 4), (14, 4)])
    c.add_wire_path([(18, 4), (18, 6)])
    c.add_wire_path([(18, 10), (18, 12)])
    c.add_wire_path([(4, 11), (4, 12), (18, 12)])
    c.add_probe((18, 5), "VC")
    c.add_probe((6, 4), "VIN")
    return _finish(c)


def pot_led() -> CircuitGraph:
    """5 V -> POT1 10k (wiper) -> R1 330 -> LED1 -> GND. Drag the pot to dim the LED."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 9), params={"dc": "5"})
    c.add_component(K.POTENTIOMETER, (12, 9), params={"value": "10k", "alpha": 0.5})
    c.add_component(K.RESISTOR, (18, 9), params={"value": "330"})
    c.add_component(K.LED, (24, 9))
    c.add_component(K.GND, (12, 13))
    c.add_component(K.GND, (26, 13))
    c.add_wire_path([(4, 7), (4, 5), (12, 5), (12, 7)])
    c.add_wire_path([(14, 9), (16, 9)])
    c.add_wire_path([(20, 9), (22, 9)])
    c.add_wire_path([(26, 9), (26, 13)])
    c.add_wire_path([(12, 11), (12, 13)])
    c.add_wire_path([(4, 11), (4, 13), (12, 13)])
    c.add_probe((15, 9), "WIPER")
    return _finish(c)


def opamp_amplifier() -> CircuitGraph:
    """Non-inverting amplifier, gain 1 + Rf/Rg = 2, single 12 V supply, Vin = 1 V -> Vout = 2 V."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 10), params={"dc": "1"})
    c.add_component(K.V_SOURCE, (22, 6), params={"dc": "12"})
    c.add_component(K.OPAMP, (16, 10))
    c.add_component(K.RESISTOR, (10, 15), 90, {"value": "10k"})   # Rg
    c.add_component(K.RESISTOR, (16, 14), params={"value": "10k"})  # Rf
    c.add_component(K.GND, (10, 19))
    c.add_wire_path([(4, 8), (14, 8), (14, 9)])
    c.add_wire_path([(14, 11), (10, 11), (10, 13)])
    c.add_wire_path([(12, 11), (12, 14), (14, 14)])
    c.add_wire_path([(18, 14), (18, 10)])
    c.add_wire_path([(16, 8), (16, 4), (22, 4)])
    c.add_wire_path([(10, 17), (10, 19)])
    c.add_wire_path([(4, 12), (4, 19), (10, 19)])
    c.add_wire_path([(16, 12), (20, 12), (20, 19), (10, 19)])
    c.add_wire_path([(22, 8), (22, 19), (20, 19)])
    c.add_probe((8, 8), "VIN")
    c.add_probe((18, 13), "VOUT")  # NOT (18,12): the V- wire crosses there and a probe would short them
    return _finish(c)


DEMOS: dict[str, Callable[[], CircuitGraph]] = {
    "Voltage Divider": voltage_divider,
    "RC Filter + Switch": rc_switch,
    "Potentiometer + LED Dimmer": pot_led,
    "Op-Amp Amplifier": opamp_amplifier,
}

__all__ = ["DEMOS", "voltage_divider", "rc_switch", "pot_led", "opamp_amplifier", "Point"]
