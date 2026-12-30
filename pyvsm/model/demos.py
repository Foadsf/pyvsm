"""Ready-made demo circuits (also used as end-to-end fixtures in the tests).

Layouts are hand-placed on the 20 px grid; every wire endpoint sits exactly on a pin or on another wire."""

from __future__ import annotations

from pathlib import Path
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


def mechatronics_bench() -> CircuitGraph:
    """Interactive Mechatronics Bench: L293D H-Bridge + DC Motor + TMP36 Sensor + DIP Switch + Title Block."""
    c = CircuitGraph()
    c.set_sheet_info(title="Mechatronics H-Bridge & Sensor Bench", author="PyVSM", revision="Rev 1.0", size="A4")
    c.add_component(K.V_SOURCE, (4, 10), params={"dc": "12"})
    c.add_component(K.POWER_RAIL, (12, 4), params={"rail": "VCC5", "voltage": "5", "drive_dc": True})
    c.add_component(K.LOGIC_STATE, (10, 7), params={"high": True, "v_high": "5"})
    c.add_component(K.LOGIC_STATE, (10, 9), params={"high": False, "v_high": "5"})
    c.add_component(K.LOGIC_STATE, (10, 11), params={"high": True, "v_high": "5"})
    c.add_component(K.H_BRIDGE_L293D, (20, 10))
    c.add_component(K.DC_MOTOR, (30, 10), params={"r_arm": "10", "kv": "300"})
    c.add_component(K.TMP36, (16, 20), params={"temp_c": "35"})
    c.add_component(K.VOLTMETER, (26, 20))
    c.add_component(K.GND, (4, 16))
    c.add_component(K.GND, (16, 16))
    c.add_component(K.GND, (13, 24))
    c.add_component(K.GND, (26, 24))
    # HB1 pins: IN1(16,7), IN2(16,9), EN(16,11), GND(16,13), VS(24,7), OUT1(24,9), OUT2(24,11)
    # MOT1: +(28,10), -(32,10) -> rotate 90? No, keep horizontal: (28,10) and (32,10)
    # Actually let's place MOT1 at (30,10) rotated 90 so + is (30,8), - is (30,12)
    c.rotate_component("MOT1", 90)
    c.add_wire_path([(4, 8), (4, 3), (24, 3), (24, 7)])     # 12 V to VS
    c.add_wire_path([(4, 12), (4, 16)])
    c.add_wire_path([(12, 7), (16, 7)])                      # IN1
    c.add_wire_path([(12, 9), (16, 9)])                      # IN2
    c.add_wire_path([(12, 11), (16, 11)])                    # EN
    c.add_wire_path([(16, 13), (16, 16)])                    # HB GND
    c.add_wire_path([(24, 9), (28, 9), (28, 8), (30, 8)])    # OUT1 -> MOT+
    c.add_wire_path([(24, 11), (28, 11), (28, 12), (30, 12)])  # OUT2 -> MOT-
    # TMP36 at (16,20): VCC(13,18), OUT(19,20), GND(13,22); VM1 at (26,20): +(26,18), -(26,22)
    c.add_wire_path([(12, 4), (12, 5), (7, 5), (7, 18), (13, 18)])
    c.add_wire_path([(13, 22), (13, 24)])
    c.add_wire_path([(19, 20), (22, 20), (22, 18), (26, 18)])
    c.add_wire_path([(26, 22), (26, 24)])
    c.add_probe((26, 9), "VOUT1")
    c.add_probe((22, 20), "VTEMP")
    c.add_note("L293D H-Bridge Motor Driver + TMP36 Sensor (click Logic States live!)", (4, 1))
    return _finish(c)


def _oscillator(kind: K, pins: tuple[str, str, str], firmware: str) -> CircuitGraph:
    """A controller charges C1 through R1, measures its voltage and turns at 1 V and 2 V."""
    c = CircuitGraph()
    path = Path(__file__).resolve().parents[1] / "examples" / "source_debug" / firmware
    c.add_component(kind, (24, 14), params={"firmware": str(path)}, ref="U1")
    c.add_component(K.POWER_RAIL, (20, 5), params={"rail": "VDD", "voltage": "3.3", "drive_dc": True})
    c.add_component(K.RESISTOR, (14, 13), params={"value": "10k"})
    c.add_component(K.CAPACITOR, (12, 16), 90, {"value": "10u"})
    c.add_component(K.RESISTOR, (14, 25), params={"value": "220"})
    c.add_component(K.LED, (8, 25), 180)
    c.add_component(K.GND, (12, 20))
    c.add_component(K.GND, (6, 28))
    at = c.components["U1"].world_pins()
    supply, ground = (at[name] for name in (("VDD", "VSS") if kind == K.STM32F407 else ("VCC", "GND")))
    sense, drive, led = (at[name] for name in pins)
    c.add_wire_path([(20, 5), supply])
    c.add_wire_path([ground, (8, ground[1]), (8, 20), (12, 20)])
    c.add_wire_path([drive, (16, 13)])
    c.add_wire_path([sense, (12, 11), (12, 14)])
    c.add_wire_path([(12, 18), (12, 20)])
    c.add_wire_path([led, (18, 21), (18, 25), (16, 25)])
    c.add_wire_path([(12, 25), (10, 25)])
    c.add_wire_path([(6, 25), (6, 28)])
    c.add_probe((16, 11), "VC")
    c.add_probe((18, 13), "DRIVE")
    c.add_note("VSM Debugger > Source: click a line number to pause there, or add a condition on VC", (4, 2))
    return _finish(c)


def stm32_source_debugging() -> CircuitGraph:
    """STM32F407 with C firmware and its source: line breakpoints, steps, variables and net conditions."""
    return _oscillator(K.STM32F407, ("PA0", "PA1", "PA5"), "stm32_oscillator.elf")


def msp430_source_debugging() -> CircuitGraph:
    """The same circuit with an MSP430G2553."""
    return _oscillator(K.MSP430G2553, ("P1_0", "P1_1", "P1_5"), "msp430_oscillator.elf")


def avr_source_debugging() -> CircuitGraph:
    """The same circuit with an ATmega328P at 5 V; its firmware comes from avr-gcc."""
    c = CircuitGraph()
    path = Path(__file__).resolve().parents[1] / "examples" / "source_debug" / "avr_oscillator.elf"
    c.add_component(K.ATMEGA328P, (24, 18), params={"firmware": str(path)}, ref="U1")
    c.add_component(K.POWER_RAIL, (20, 4), params={"rail": "VCC", "voltage": "5", "drive_dc": True})
    c.add_component(K.RESISTOR, (13, 12), params={"value": "10k"})
    c.add_component(K.CAPACITOR, (10, 16), 90, {"value": "10u"})
    c.add_component(K.RESISTOR, (17, 20), params={"value": "330"})
    c.add_component(K.LED, (12, 22), 90)
    for at in ((17, 9), (10, 20), (12, 25)):
        c.add_component(K.GND, at)
    c.add_wire_path([(20, 4), (20, 6)])
    c.add_wire_path([(20, 8), (17, 8), (17, 9)])
    c.add_wire_path([(20, 12), (15, 12)])
    c.add_wire_path([(11, 12), (10, 12), (10, 14)])
    c.add_wire_path([(10, 18), (10, 20)])
    c.add_wire_path([(20, 20), (19, 20)])
    c.add_wire_path([(15, 20), (12, 20)])
    c.add_wire_path([(12, 24), (12, 25)])
    c.add_wire_path([(20, 26), (18, 26), (18, 28), (6, 28), (6, 12), (10, 12)])
    c.add_probe((8, 12), "VC")
    c.add_probe((15, 12), "DRIVE")
    c.add_note("VSM Debugger > Source: click a line number to pause there, or add a condition on VC", (4, 1))
    return _finish(c)


def stm32_blue_pill() -> CircuitGraph:
    """STM32F103C8: the LED on PC13 blinks, the potentiometer on PA0 is measured and sent to a terminal."""
    c = CircuitGraph()
    path = Path(__file__).resolve().parents[1] / "examples" / "source_debug" / "bluepill.elf"
    c.add_component(K.STM32F103, (30, 22), params={"firmware": str(path), "clock_hz": "72e6"}, ref="U1")
    c.add_component(K.POWER_RAIL, (20, 3), params={"rail": "VDD", "voltage": "3.3", "drive_dc": True})
    at = c.components["U1"].world_pins()
    supply, ground, analog, sends, led = (at[name] for name in ("VDD", "VSS", "PA0", "PA9", "PC13"))
    c.add_wire_path([(20, 3), (20, supply[1]), supply])
    c.add_component(K.GND, (22, 46))
    c.add_wire_path([ground, (22, ground[1]), (22, 46)])
    c.add_component(K.POTENTIOMETER, (10, analog[1]), params={"value": "10k", "alpha": 0.5})
    pot = c.components["POT1"].world_pins()
    c.add_wire_path([(20, 3), (pot["A"][0], 3), pot["A"]])
    c.add_component(K.GND, (pot["B"][0], pot["B"][1] + 3))
    c.add_wire_path([pot["B"], (pot["B"][0], pot["B"][1] + 3)])
    c.add_wire_path([pot["W"], analog])
    c.add_component(K.LED, (44, led[1]), 180)
    c.add_component(K.RESISTOR, (50, led[1]), params={"value": "560"})
    diode, resistor = c.components["LED1"].world_pins(), c.components["R1"].world_pins()
    c.add_wire_path([led, diode["K"]])                      # lit while PC13 is low
    c.add_wire_path([diode["A"], resistor["A"]])
    c.add_wire_path([resistor["B"], (54, led[1]), (54, 3), (20, 3)])
    c.add_component(K.VIRTUAL_TERMINAL, (8, 40), params={"baud": "9600"})
    terminal = c.components["VT1"].world_pins()
    c.add_wire_path([sends, (16, sends[1]), (16, terminal["RX"][1]), terminal["RX"]])
    c.add_probe((13, analog[1]), "PA0")
    c.add_note("Blue Pill: turn the potentiometer during a run; VSM Debugger > Source shows bluepill.c", (4, 0))
    return _finish(c)


def _dac4(taken) -> CircuitGraph:
    """Four bus members through resistors that halve from bit to bit: OUT is the number on the bus divided by 3."""
    c = CircuitGraph()
    c.child, c.reserved_refs = True, set(taken)
    c.add_bus_path([(0, -2), (0, 14)])
    c.add_component(K.NET_LABEL, (0, -2), params={"label": "D[0..3]"})
    for bit, value in enumerate(("160k", "80k", "40k", "20k")):
        y = 1 + 4 * bit
        c.add_component(K.RESISTOR, (10, y), params={"value": value})
        c.add_wire_path([(8, y), (1, y), (0, y - 1)])
        c.add_component(K.NET_LABEL, (3, y), params={"label": f"D{bit}"})
        c.add_wire_path([(12, y), (16, y)])
    c.add_wire_path([(16, 1), (16, 13)])
    c.add_wire_path([(16, 5), (22, 5)])
    c.add_component(K.NET_LABEL, (22, 5), params={"label": "OUT"})
    c.add_note("Child sheet of DACA and DACB. Ctrl+PgUp goes back.", (0, 16))
    return _finish(c)


def bus_and_subsheets() -> list:
    """Two 4-bit converters from one child circuit, each fed by its own bus. Returns the sheets of the project."""
    c = CircuitGraph()
    for bank, (letter, number, top) in enumerate((("A", 5, 0), ("B", 12, 22))):
        ref = f"DAC{letter}"
        for bit in range(4):
            y = top + 1 + 4 * bit
            c.add_component(K.LOGIC_STATE, (0, y), params={"high": bool(number >> bit & 1)})
            c.add_wire_path([(2, y), (11, y), (12, y + 1)])
            c.add_component(K.NET_LABEL, (5, y), params={"label": f"{letter}{bit}"})
        c.add_bus_path([(12, top), (12, top + 16)])
        c.add_bus_path([(12, top + 8), (20, top + 8)])
        c.add_component(K.NET_LABEL, (12, top), params={"label": f"{letter}[0..3]"})
        c.add_component(K.SHEET_SYMBOL, (20, top + 4), ref=ref, params={
            "circuit": "DAC4", "ports": "D[0..3]:in:L:4;OUT:out:R:4", "width": "14", "height": "8"})
        c.add_wire_path([(34, top + 8), (42, top + 8)])
        c.add_probe((40, top + 8), f"V{letter}")
        load = c.add_component(K.RESISTOR, (42, top + 10), 90, {"value": "10Meg"})
        c.add_component(K.GND, c.components[load].pin_world("B"))
    c.add_note("Click the logic states during a run (keys 1 to 8). Double-click a sheet symbol to look inside.", (0, -5))
    return [("ROOT SHEET 1", _finish(c).to_dict()), ("DAC4", _dac4(c.components).to_dict())]


DEMOS: dict[str, Callable[[], CircuitGraph]] = {
    "Voltage Divider": voltage_divider,
    "RC Filter + Switch": rc_switch,
    "Potentiometer + LED Dimmer": pot_led,
    "Op-Amp Amplifier": opamp_amplifier,
    "Electromechanical Bench (7805 + Relay + Motor)": electromechanical_bench,
    "Mechatronics Bench (L293D H-Bridge + Motor + TMP36)": mechatronics_bench,
}

INSTRUMENT_DEMOS: dict[str, Callable[[], CircuitGraph]] = {
    "Signal Gen + RC Filter + Scope & Counter": siggen_filter_bench,
}

FIRMWARE_DEMOS: dict[str, Callable[[], CircuitGraph]] = {
    "STM32 Source Debugging (RC oscillator)": stm32_source_debugging,
    "MSP430 Source Debugging (RC oscillator)": msp430_source_debugging,
    "ATmega328P Source Debugging (RC oscillator)": avr_source_debugging,
    "STM32F103 Blue Pill (LED, ADC, UART)": stm32_blue_pill,
}

# Samples of more than one sheet: name -> sheets.
def _filter_circuit() -> CircuitGraph:
    """A first-order low pass whose resistor and capacitor each instance can set."""
    c = CircuitGraph()
    c.child = True
    c.set_parameters({"R": "1k", "C": "100n"})
    c.add_component(K.NET_LABEL, (0, 0), params={"label": "IN"})
    c.add_component(K.RESISTOR, (6, 0), params={"value": "{R}"}, ref="R1")
    c.add_component(K.CAPACITOR, (10, 4), 90, params={"value": "{C}"}, ref="C1")
    c.add_component(K.GND, (10, 8))
    c.add_component(K.NET_LABEL, (14, 0), params={"label": "OUT"})
    for a, b in (((0, 0), (4, 0)), ((8, 0), (10, 0)), ((10, 0), (10, 2)), ((10, 0), (14, 0)), ((10, 6), (10, 8))):
        c.add_wire(a, b)
    return _finish(c)


def units_and_sheet_values() -> list:
    """A quad NAND and a dual op-amp drawn unit by unit, and one filter circuit used twice with other values."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (-9, 10), params={"waveform": "PULSE", "low": "0", "high": "5", "width": "0.5m",
                                                  "period": "1m"}, ref="V1")
    c.add_component(K.GND, (-9, 14), ref="GND2")          # the child sheet has GND1
    c.add_component(K.POWER_RAIL, (-6, 24), params={"rail": "VCC", "voltage": "5"})
    c.add_component(K.LOGIC_STATE, (6, 23), params={"high": True}, ref="LS1")
    for ref, at in (("U1:A", (4, 8)), ("U1:B", (16, 8)), ("U1:C", (16, 22)), ("U1:D", (28, 22))):
        c.add_component(K.LOGIC_IC, at, params={"device": "74HC00"}, ref=ref)
    for ref, at in (("U2:A", (50, 8)), ("U2:B", (58, 22))):
        c.add_component(K.OPAMP, at, params={"part": "LM358"}, ref=ref)
    symbol = {"circuit": "FILTER", "ports": "IN:in:L:4;OUT:out:R:4", "width": "12", "height": "8"}
    c.add_component(K.SHEET_SYMBOL, (26, 4), params=symbol, ref="FAST")
    c.add_component(K.SHEET_SYMBOL, (36, 18), params={**symbol, "values": "R=10k"}, ref="SLOW")
    paths = (
        [(-9, 8), (-2, 8)], [(-2, 8), (-2, 7), (1, 7)], [(-2, 8), (-2, 9), (1, 9)], [(-9, 12), (-9, 14)],
        [(7, 8), (10, 8)], [(10, 8), (10, 7), (13, 7)], [(10, 8), (10, 9), (13, 9)],
        [(19, 8), (22, 8)], [(22, 8), (26, 8)], [(22, 8), (22, 16), (11, 16), (11, 21), (13, 21)], [(8, 23), (13, 23)],
        [(19, 22), (22, 22)], [(22, 22), (22, 21), (25, 21)], [(22, 22), (22, 23), (25, 23)], [(31, 22), (36, 22)],
        [(38, 8), (44, 8), (44, 7), (48, 7)], [(52, 8), (54, 8), (54, 12), (46, 12), (46, 9), (48, 9)],
        [(48, 22), (52, 22), (52, 21), (56, 21)], [(60, 22), (62, 22), (62, 26), (54, 26), (54, 23), (56, 23)],
        [(54, 8), (60, 8)], [(62, 22), (66, 22)],
    )
    for path in paths:
        c.add_wire_path(path)
    for label, at in (("SQ", (22, 8)), ("OUT1", (60, 8)), ("OUT2", (66, 22))):
        c.add_probe(at, label)
    c.add_note("U1:A to U1:D are one 74HC00, U2:A and U2:B one LM358; their hidden supply pins join VCC and GND.\n"
               "FAST and SLOW are one circuit, FILTER, with its own resistor in SLOW.", (-6, 29))
    c.set_simulation(duration_s=0.005, max_step_s=2e-6)
    return [("ROOT SHEET 1", _finish(c).to_dict()), ("FILTER", _filter_circuit().to_dict())]


SHEET_DEMOS = {"Buses and two subcircuits": bus_and_subsheets, "Units and sheet values": units_and_sheet_values}

__all__ = ["stm32_blue_pill", "units_and_sheet_values", "SHEET_DEMOS", "DEMOS", "FIRMWARE_DEMOS", "INSTRUMENT_DEMOS", "voltage_divider", "rc_switch", "pot_led", "opamp_amplifier",
           "siggen_filter_bench", "electromechanical_bench", "mechatronics_bench", "stm32_source_debugging",
           "msp430_source_debugging", "avr_source_debugging", "Point"]
