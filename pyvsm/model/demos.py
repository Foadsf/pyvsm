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


def siggen_filter_bench() -> CircuitGraph:
    """Signal Generator (1 kHz) -> RC low-pass filter -> Oscilloscope + Counter/Timer."""
    c = CircuitGraph()
    c.add_component(K.SIGNAL_GEN, (6, 8), params={"waveform": "SINE", "amplitude": "5", "frequency": "1k"})
    c.add_component(K.RESISTOR, (16, 7), params={"value": "1k"})
    c.add_component(K.CAPACITOR, (22, 11), 90, {"value": "100n"})
    c.add_component(K.OSCILLOSCOPE, (32, 10))
    c.add_component(K.COUNTER_TIMER, (32, 20), params={"threshold": "0"})
    c.add_component(K.GND, (10, 15))
    c.add_component(K.GND, (22, 15))
    # SG1.+ at (10, 7), SG1.- at (10, 9); R1.A at (14, 7), R1.B at (18, 7)
    # C1.A at (22, 9), C1.B at (22, 13); OSC1.A at (28, 7), OSC1.B at (28, 9); CT1.IN at (28, 20)
    c.add_wire_path([(10, 7), (14, 7)])
    c.add_wire_path([(10, 9), (10, 15)])
    c.add_wire_path([(12, 7), (12, 4), (26, 4), (26, 7), (28, 7)])  # Scope A = input
    c.add_wire_path([(18, 7), (22, 7), (22, 9)])
    c.add_wire_path([(22, 9), (28, 9)])                             # Scope B = filtered output
    c.add_wire_path([(24, 9), (24, 20), (28, 20)])                  # Counter/Timer = output
    c.add_wire_path([(22, 13), (22, 15)])
    c.add_probe((12, 7), "VIN")
    c.add_probe((24, 9), "VOUT")
    c.set_simulation(duration_s=0.005, max_step_s=2e-5)
    return _finish(c)


def electromechanical_bench() -> CircuitGraph:
    """12 V -> 7805 Regulator -> Switch -> SPDT Relay -> DC Motor + Buzzer + Voltmeter."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 10), params={"dc": "12"})
    c.add_component(K.REGULATOR_7805, (14, 8), params={"v_out": "5.0"})
    c.add_component(K.SWITCH, (24, 8), params={"closed": True})
    c.add_component(K.RELAY_SPDT, (34, 10), params={"r_coil": "100", "v_pull": "3.5"})
    c.add_component(K.DC_MOTOR, (46, 8), params={"r_arm": "10", "kv": "300"})
    c.add_component(K.BUZZER, (46, 12), params={"r_load": "32", "v_thresh": "1.5"})
    c.add_component(K.VOLTMETER, (20, 14))
    c.add_component(K.GND, (4, 16))
    c.add_component(K.GND, (14, 16))
    c.add_component(K.GND, (30, 16))
    c.add_component(K.GND, (48, 16))
    # V1.+ (4,8), V1.- (4,12); VR1.IN (10,8), VR1.GND (14,11), VR1.OUT (18,8)
    # SW1.A (22,8), SW1.B (26,8); RL1.COIL+ (30,8), RL1.COIL- (30,12), RL1.COM (38,10), RL1.NO (38,8), RL1.NC (38,12)
    # MOT1.+ (44,8), MOT1.- (48,8); BZ1.+ (44,12), BZ1.- (48,12); VM1.+ (20,12), VM1.- (20,16)
    c.add_wire_path([(4, 8), (10, 8)])
    c.add_wire_path([(4, 12), (4, 16)])
    c.add_wire_path([(14, 11), (14, 16)])
    c.add_wire_path([(18, 8), (22, 8)])
    c.add_wire_path([(20, 8), (20, 12)])
    c.add_wire_path([(20, 16), (14, 16)])
    c.add_wire_path([(26, 8), (30, 8)])
    c.add_wire_path([(30, 12), (30, 16)])
    c.add_wire_path([(18, 8), (18, 4), (40, 4), (40, 10), (38, 10)])  # 5 V to relay COM
    c.add_wire_path([(38, 8), (44, 8)])                               # relay NO to motor+
    c.add_wire_path([(38, 12), (44, 12)])                             # relay NC to buzzer+
    c.add_wire_path([(48, 8), (48, 16)])                              # motor- & buzzer- to GND
    c.add_probe((20, 8), "V5")
    c.add_probe((42, 8), "VMOT")
    return _finish(c)


DEMOS: dict[str, Callable[[], CircuitGraph]] = {
    "Voltage Divider": voltage_divider,
    "RC Filter + Switch": rc_switch,
    "Potentiometer + LED Dimmer": pot_led,
    "Op-Amp Amplifier": opamp_amplifier,
    "Electromechanical Bench (7805 + Relay + Motor)": electromechanical_bench,
}

INSTRUMENT_DEMOS: dict[str, Callable[[], CircuitGraph]] = {
    "Signal Gen + RC Filter + Scope & Counter": siggen_filter_bench,
}

__all__ = ["DEMOS", "INSTRUMENT_DEMOS", "voltage_divider", "rc_switch", "pot_led", "opamp_amplifier",
           "siggen_filter_bench", "electromechanical_bench", "Point"]
