"""Palette definitions: pin geometry, editable parameters and validation."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any, Callable

from . import logic_parts, mcu_variants, packages, parameters
from .part_numbers import DRIVER_ARRAYS, RELAYS, TABLES, choices
from .parts import PARTS, part_of, parse_hex, parse_pads, parse_time
from .types import LOGIC_ANALYSER_CHANNELS, SEGMENTS, ComponentInstance, ComponentKind as K, Pin, Point
from .units import parse_spice_value, plain_value
from .waves import SOURCES


@dataclass(frozen=True)
class ParamSpec:
    name: str
    default: Any
    kind: str            # value | number | unit (0..1) | bool | choice | file | text | time | hex | pads
    label: str
    choices: tuple[str, ...] = ()
    positive: bool = False
    optional: bool = False      # not in a part unless it was given one


@dataclass(frozen=True)
class ComponentSpec:
    kind: K
    prefix: str
    title: str
    pins: tuple[Pin, ...]
    params: tuple[ParamSpec, ...] = ()
    category: str = "General"
    shape: Callable[[dict], tuple[Pin, ...]] | None = None     # pins that depend on the parameters


def _two(a: str, b: str) -> tuple[Pin, ...]:
    return (Pin(a, (-2, 0)), Pin(b, (2, 0)))


def _gate2() -> tuple[Pin, ...]:
    return (Pin("A", (-3, -1)), Pin("B", (-3, 1)), Pin("Y", (3, 0)))


_MCU_LEVELS = ("Z", "0", "5")


def _mcu_params(clock: str) -> tuple[ParamSpec, ...]:
    return (ParamSpec("firmware", "", "file", "Firmware HEX file"),
            ParamSpec("clock_hz", clock, "number", "Clock (Hz)", positive=True))


def _port_pins(supply: tuple[str, ...], ports: tuple[tuple[str, int], ...], pitch: int = 2) -> tuple[Pin, ...]:
    """`ports`: (name, number of its pins) or (name, their numbers)."""
    names = [*supply, *(f"{port}{i}" for port, bits in ports for i in (range(bits) if isinstance(bits, int) else bits))]
    rows = (len(names) + 1) // 2
    return tuple(Pin(name, (-4 if index < rows else 4, pitch * (index % rows) - pitch * (rows - 1) // 2))
                 for index, name in enumerate(names))


# The chips of each part. Those of one part have the same pins; most differ in their memories only.
CHIPS = {K.ATMEGA328P: ("ATmega8", "ATmega48", "ATmega88", "ATmega168", "ATmega328P"),
         K.ATMEGA1284P: ("ATmega16", "ATmega32", "ATmega164P", "ATmega324P", "ATmega644P", "ATmega1284P"),
         K.ATMEGA2560: ("ATmega640", "ATmega1280", "ATmega2560"),
         K.ATTINY85: ("ATtiny13", "ATtiny25", "ATtiny45", "ATtiny85"),
         K.ATTINY84: ("ATtiny24", "ATtiny44", "ATtiny84"),
         K.ATTINY2313: ("ATtiny4313", "ATtiny2313"),
         K.ATMEGA32U4: ("ATmega32U4",),
         K.AT89S52: ("AT89C51", "AT89C52", "AT89S51", "AT89S52"),
         # The PICs: the last one is the part of older projects.
         K.PIC12F629: ("PIC12F675", "PIC12F683", "PIC12F1840", "PIC12F629"),
         K.PIC16F676: ("PIC16F630", "PIC16F684", "PIC16F1823", "PIC16F1825", "PIC16F676"),
         K.PIC16F628A: ("PIC16F627A", "PIC16F648A", "PIC16F819", "PIC16F88", "PIC16F1847", "PIC16F628A"),
         K.PIC16F690: ("PIC16F690",),
         K.PIC16F876A: ("PIC16F73", "PIC16F76", "PIC16F873A", "PIC16F883", "PIC16F886", "PIC16F876A"),
         K.PIC16F877A: ("PIC16F74", "PIC16F77", "PIC16F874A", "PIC16F884", "PIC16F887", "PIC16F877A"),
         K.PIC18F2550: ("PIC18F242", "PIC18F252", "PIC18F2520", "PIC18F2550"),
         K.PIC18F452: ("PIC18F442", "PIC18F4520", "PIC18F4550", "PIC18F452")}
CHIPS |= mcu_variants.CHIPS


def _chip(kind: K) -> ParamSpec:
    return ParamSpec("chip", CHIPS[kind][-1], "choice", "Chip", CHIPS[kind])


def chip_name(comp) -> str:
    """The chip a microcontroller part stands for."""
    return str(comp.params.get("chip") or (CHIPS[comp.kind][-1] if comp.kind in CHIPS else comp.kind.value))


def chip_part(text: str) -> tuple[K, dict[str, str]] | None:
    """The part and its parameters for a name such as "ATMEGA168PA-PU"."""
    if pic := re.search(r"PIC(1[268])L?F(\d+A?)", text.upper()):
        name = f"PIC{pic[1]}F{pic[2]}"
        for kind, chips in CHIPS.items():
            if name in chips:
                return kind, {"chip": name} if len(chips) > 1 else {}
        return (K.PIC16F84A, {}) if name in ("PIC16F84", "PIC16F84A") else None
    if other := mcu_variants.part_of_name(text):
        return other
    # The number, and the "U4" that makes another chip of it; letters for the package or the voltage may follow.
    found = re.search(r"AT(MEGA|TINY)(\d+)(U\d)?|(?:AT)?(?:89[CS]|80C?)5([12])(?!\d)", text.upper())
    if found and found[4]:
        return K.AT89S52, {"chip": f"AT89{'C' if 'S5' not in found[0] else 'S'}5{found[4]}"}
    for kind, chips in CHIPS.items():
        for chip in chips:
            own = re.match(r"AT(MEGA|TINY)(\d+)(U\d)?", chip.upper())
            if found and own and own.groups() == found.groups()[:3]:
                return kind, {"chip": chip}
    return None


_PIC_CORE = ParamSpec("core", "built-in", "choice", "Core for Run; Capture and Board Link use gpsim", ("built-in", "gpsim"))
_PWM = ParamSpec("pwm", "exact", "choice", "PWM above 2 kHz in Run (average is faster)", ("exact", "average"))

SPECS: dict[K, ComponentSpec] = {s.kind: s for s in (
    ComponentSpec(K.V_SOURCE, "V", "Voltage Source (DC / SIN / PULSE)", (Pin("+", (0, -2)), Pin("-", (0, 2))),
                  (ParamSpec("dc", "5", "number", "DC voltage / operating point (V)"),
                   ParamSpec("waveform", "DC", "choice", "Waveform", ("DC", "SIN", "PULSE")),
                   ParamSpec("offset", "0", "number", "SIN offset (V)"),
                   ParamSpec("amplitude", "1", "number", "SIN amplitude (V)"),
                   ParamSpec("frequency", "1k", "number", "SIN frequency (Hz)", positive=True),
                   ParamSpec("phase", "0", "number", "SIN phase (degrees)"),
                   ParamSpec("delay", "0", "number", "Delay (s)"),
                   ParamSpec("low", "0", "number", "PULSE low (V)"),
                   ParamSpec("high", "5", "number", "PULSE high (V)"),
                   ParamSpec("rise", "1u", "number", "PULSE rise time (s)", positive=True),
                   ParamSpec("fall", "1u", "number", "PULSE fall time (s)", positive=True),
                   ParamSpec("width", "0.5m", "number", "PULSE high width (s)", positive=True),
                   ParamSpec("period", "1m", "number", "PULSE period (s)", positive=True)),
                  category="Sources & Rails"),
    ComponentSpec(K.I_SOURCE, "I", "Current Source (DC / SIN / PULSE)", (Pin("+", (0, -2)), Pin("-", (0, 2))),
                  (ParamSpec("dc", "1m", "number", "DC current (A)"),
                   ParamSpec("waveform", "DC", "choice", "Waveform", ("DC", "SIN", "PULSE")),
                   ParamSpec("offset", "0", "number", "SIN offset (A)"),
                   ParamSpec("amplitude", "1m", "number", "SIN amplitude (A)"),
                   ParamSpec("frequency", "1k", "number", "SIN frequency (Hz)", positive=True),
                   ParamSpec("phase", "0", "number", "SIN phase (degrees)"),
                   ParamSpec("delay", "0", "number", "Delay (s)"),
                   ParamSpec("low", "0", "number", "PULSE low (A)"),
                   ParamSpec("high", "1m", "number", "PULSE high (A)"),
                   ParamSpec("rise", "1u", "number", "PULSE rise time (s)", positive=True),
                   ParamSpec("fall", "1u", "number", "PULSE fall time (s)", positive=True),
                   ParamSpec("width", "0.5m", "number", "PULSE high width (s)", positive=True),
                   ParamSpec("period", "1m", "number", "PULSE period (s)", positive=True)),
                  category="Sources & Rails"),
    ComponentSpec(K.GND, "GND", "Ground", (Pin("G", (0, 0)),), category="Sources & Rails"),
    ComponentSpec(K.NET_LABEL, "NET", "Net Label (named wire connector)", (Pin("P", (0, 0)),),
                  (ParamSpec("label", "NET1", "text", "Net name"),), category="Sources & Rails"),
    ComponentSpec(K.POWER_RAIL, "PWR", "Power Rail (+5V / +3.3V / VCC)", (Pin("P", (0, 0)),),
                  (ParamSpec("rail", "VCC", "text", "Rail name"),
                   ParamSpec("voltage", "5", "number", "Rail voltage (V)"),
                   ParamSpec("drive_dc", True, "bool", "Drive DC supply automatically")),
                  category="Sources & Rails"),
    ComponentSpec(K.RESISTOR, "R", "Resistor", _two("A", "B"),
                  (ParamSpec("value", "1k", "value", "Resistance (ohm)"),), category="Passives"),
    ComponentSpec(K.CAPACITOR, "C", "Capacitor", _two("A", "B"),
                  (ParamSpec("value", "1u", "value", "Capacitance (F)"),), category="Passives"),
    ComponentSpec(K.INDUCTOR, "L", "Inductor", _two("A", "B"),
                  (ParamSpec("value", "1m", "value", "Inductance (H)"),), category="Passives"),
    ComponentSpec(K.DIODE, "D", "Diode 1N4148", _two("A", "K"), category="Semiconductors"),
    ComponentSpec(K.ZENER, "D", "Zener Diode 1N4733A", _two("A", "K"),
                  (ParamSpec("bv", "5.1", "number", "Breakdown voltage (V)", positive=True),),
                  category="Semiconductors"),
    ComponentSpec(K.SCHOTTKY, "D", "Schottky Diode 1N5819", _two("A", "K"), category="Semiconductors"),
    ComponentSpec(K.LED, "LED", "LED", _two("A", "K"), category="Active Indicators"),
    ComponentSpec(K.SWITCH, "SW", "Switch", _two("A", "B"),
                  (ParamSpec("closed", False, "bool", "Closed"),), category="Passives"),
    ComponentSpec(K.PUSHBUTTON, "PB", "Pushbutton (momentary switch)", _two("A", "B"),
                  (ParamSpec("pressed", False, "bool", "Pressed"),), category="Passives"),
    ComponentSpec(K.POTENTIOMETER, "POT", "Potentiometer",
                  (Pin("A", (0, -2)), Pin("W", (2, 0)), Pin("B", (0, 2))),
                  (ParamSpec("value", "10k", "value", "Total resistance (ohm)"),
                   ParamSpec("alpha", 0.5, "unit", "Wiper position B->A (0..1)")), category="Passives"),
    ComponentSpec(K.NPN, "Q", "NPN Transistor 2N2222",
                  (Pin("C", (2, -2)), Pin("B", (-2, 0)), Pin("E", (2, 2))), category="Semiconductors"),
    ComponentSpec(K.PNP, "Q", "PNP Transistor 2N2907",
                  (Pin("C", (2, 2)), Pin("B", (-2, 0)), Pin("E", (2, -2))), category="Semiconductors"),
    ComponentSpec(K.NMOS, "M", "N-Channel MOSFET 2N7000",
                  (Pin("D", (2, -2)), Pin("G", (-2, 0)), Pin("S", (2, 2))), category="Semiconductors"),
    ComponentSpec(K.PMOS, "M", "P-Channel MOSFET BS250",
                  (Pin("D", (2, 2)), Pin("G", (-2, 0)), Pin("S", (2, -2))), category="Semiconductors"),
    ComponentSpec(K.OPAMP, "U", "Op-Amp",
                  (Pin("IN+", (-2, -1)), Pin("IN-", (-2, 1)), Pin("OUT", (2, 0)),
                   Pin("V+", (0, -2)), Pin("V-", (0, 2))), category="Semiconductors"),
    ComponentSpec(K.NE555, "U", "555 timer (external Qucs-S bipolar / CMOS model)",
                  (Pin("GND", (0, 4)), Pin("TRIG", (-4, -2)), Pin("OUT", (4, 0)),
                   Pin("RESET", (-2, -4)), Pin("CTRL", (4, 2)), Pin("THR", (-4, 0)),
                   Pin("DIS", (-4, 2)), Pin("VCC", (0, -4))),
                  (ParamSpec("model_file", "", "file", "555 model / Qucs-S555_timer.lib (optional)"),
                   ParamSpec("model_variant", "TLC555ng", "choice", "555 model (bipolar RESET unqualified)",
                             ("NE555_bipolar", "TLC555ng"))), category="Semiconductors"),
    ComponentSpec(K.LM741, "U", "741 family (Qucs-S UA741 Boyle dynamic model)",
                  (Pin("IN+", (-2, -1)), Pin("IN-", (-2, 1)), Pin("OUT", (2, 0)),
                   Pin("V+", (0, -2)), Pin("V-", (0, 2))),
                  (ParamSpec("model_file", "", "file", "Qucs-S OpAmps.lib (optional)"),),
                  category="Semiconductors"),
    ComponentSpec(K.MCU_PLACEHOLDER, "MCU", "MCU (placeholder)",
                  (Pin("VCC", (-3, -3)), Pin("GND", (-3, -1)), Pin("PA0", (-3, 1)), Pin("PA1", (-3, 3)),
                   Pin("PA2", (3, -3)), Pin("PA3", (3, -1)), Pin("SCL", (3, 1)), Pin("SDA", (3, 3))),
                  tuple(ParamSpec(n, "Z", "choice", f"{n} level (V)", _MCU_LEVELS)
                        for n in ("PA0", "PA1", "PA2", "PA3", "SCL", "SDA")),
                  category="Microcontrollers"),
    ComponentSpec(K.PIC12F629, "U", "PIC12F629",
                  (Pin("VDD", (-3, -3)), Pin("GP5", (-3, -1)), Pin("GP4", (-3, 1)),
                   Pin("GP3", (-3, 3)), Pin("GP2", (3, 3)), Pin("GP1", (3, 1)),
                   Pin("GP0", (3, -1)), Pin("VSS", (3, -3))), (*_mcu_params("4e6"), _chip(K.PIC12F629)),
                  category="Microcontrollers"),
    ComponentSpec(K.ATMEGA328P, "U", "ATmega328P",
                  _port_pins(("VCC", "GND"), (("PB", 8), ("PC", 7), ("PD", 8))),
                  (*_mcu_params("16e6"), _chip(K.ATMEGA328P),
                   ParamSpec("core", "built-in", "choice", "Core for Run; Capture uses simavr if it is installed", ("built-in", "simavr")),
                   _PWM),
                  category="Microcontrollers"),
    ComponentSpec(K.ATMEGA1284P, "U", "ATmega16 / 32 / 164P / 324P / 644P / 1284P (built-in core)",
                  _port_pins(("VCC", "GND", "RESET"), (("PA", 8), ("PB", 8), ("PC", 8), ("PD", 8))),
                  (*_mcu_params("16e6"), _chip(K.ATMEGA1284P), _PWM), category="Microcontrollers"),
    ComponentSpec(K.ATMEGA2560, "U", "ATmega640 / 1280 / 2560, as in the Arduino Mega (built-in core)",
                  _port_pins(("VCC", "GND", "RESET"), tuple((f"P{port}", 6 if port == "G" else 8) for port in "ABCDEFGHJKL"), 1),
                  (*_mcu_params("16e6"), _chip(K.ATMEGA2560), _PWM), category="Microcontrollers"),
    ComponentSpec(K.ATTINY85, "U", "ATtiny13 / 25 / 45 / 85, 8 pins (built-in core)",
                  _port_pins(("VCC", "GND"), (("PB", 6),)),
                  (*_mcu_params("8e6"), _chip(K.ATTINY85), _PWM), category="Microcontrollers"),
    ComponentSpec(K.ATTINY84, "U", "ATtiny24 / 44 / 84, 14 pins (built-in core)",
                  _port_pins(("VCC", "GND"), (("PA", 8), ("PB", 4))),
                  (*_mcu_params("8e6"), _chip(K.ATTINY84), _PWM), category="Microcontrollers"),
    ComponentSpec(K.ATTINY2313, "U", "ATtiny2313 / 4313, 20 pins (built-in core)",
                  _port_pins(("VCC", "GND"), (("PA", 3), ("PB", 8), ("PD", 7))),
                  (*_mcu_params("8e6"), _chip(K.ATTINY2313), _PWM), category="Microcontrollers"),
    ComponentSpec(K.ATMEGA32U4, "U", "ATmega32U4 without its USB, as in the Arduino Leonardo (built-in core)",
                  _port_pins(("VCC", "GND", "RESET"), (("PB", 8), ("PC", (6, 7)), ("PD", 8), ("PE", (2, 6)), ("PF", (0, 1, 4, 5, 6, 7)))),
                  (*_mcu_params("16e6"), _chip(K.ATMEGA32U4), _PWM), category="Microcontrollers"),
    ComponentSpec(K.PIC18F452, "U", "PIC18F452",
                  _port_pins(("VDD", "VSS"), (("RA", 6), ("RB", 8), ("RC", 8),
                                               ("RD", 8), ("RE", 3))), (*_mcu_params("4e6"), _chip(K.PIC18F452), _PIC_CORE),
                  category="Microcontrollers"),
    # Proteus hides VDD/VSS; here they are explicit pins so the schematic supplies the CPU.
    # Port pins on the right in RA0..RB7 order, as in the PROTEUS-d.pdf PIC16F84A symbol.
    ComponentSpec(K.PIC16F84A, "U", "PIC16F84A",
                  (Pin("VDD", (-4, -11)), Pin("VSS", (-4, -9)),
                   *(Pin(name, (4, -11 + 2 * index)) for index, name in
                     enumerate([*(f"RA{i}" for i in range(5)), *(f"RB{i}" for i in range(8))]))),
                  (*_mcu_params("4e6"), _PIC_CORE), category="Microcontrollers"),
    ComponentSpec(K.PIC16F628A, "U", "PIC16F627A / 628A / 648A / 819 / 88 / 1847, 18 pins (built-in core)",
                  _port_pins(("VDD", "VSS"), (("RA", 8), ("RB", 8))),
                  (*_mcu_params("4e6"), _chip(K.PIC16F628A)), category="Microcontrollers"),
    ComponentSpec(K.PIC16F676, "U", "PIC16F630 / 676 / 684 / 1823 / 1825, 14 pins (built-in core)",
                  _port_pins(("VDD", "VSS"), (("RA", 6), ("RC", 6))),
                  (*_mcu_params("4e6"), _chip(K.PIC16F676)), category="Microcontrollers"),
    ComponentSpec(K.PIC16F690, "U", "PIC16F690, 20 pins (built-in core)",
                  _port_pins(("VDD", "VSS"), (("RA", 6), ("RB", (4, 5, 6, 7)), ("RC", 8))),
                  (*_mcu_params("4e6"), _chip(K.PIC16F690)), category="Microcontrollers"),
    ComponentSpec(K.PIC16F876A, "U", "PIC16F73 / 76 / 873A / 876A / 883 / 886, 28 pins (built-in core)",
                  _port_pins(("VDD", "VSS", "MCLR"), (("RA", 8), ("RB", 8), ("RC", 8))),
                  (*_mcu_params("4e6"), _chip(K.PIC16F876A)), category="Microcontrollers"),
    ComponentSpec(K.PIC16F877A, "U", "PIC16F74 / 77 / 874A / 877A / 884 / 887, 40 pins (built-in core)",
                  _port_pins(("VDD", "VSS", "MCLR"), (("RA", 8), ("RB", 8), ("RC", 8), ("RD", 8), ("RE", 3))),
                  (*_mcu_params("4e6"), _chip(K.PIC16F877A)), category="Microcontrollers"),
    ComponentSpec(K.PIC18F2550, "U", "PIC18F242 / 252 / 2520 / 2550, 28 pins (built-in core)",
                  _port_pins(("VDD", "VSS", "MCLR"), (("RA", 7), ("RB", 8), ("RC", 8))),
                  (*_mcu_params("4e6"), _chip(K.PIC18F2550)), category="Microcontrollers"),
    # Virtual instrument: four high-impedance inputs measured against ground.
    ComponentSpec(K.OSCILLOSCOPE, "OSC", "Oscilloscope (virtual instrument, 4 channels)",
                  tuple(Pin(name, (-4, -3 + 2 * index)) for index, name in enumerate("ABCD")),
                  category="Virtual Instruments"),
    # Virtual instrument: eight high-impedance digital inputs measured against ground.
    ComponentSpec(K.LOGIC_ANALYSER, "LA", "Logic Analyser (virtual instrument, 8 channels)",
                  tuple(Pin(name, (-4, -7 + 2 * index)) for index, name in enumerate(LOGIC_ANALYSER_CHANNELS)),
                  (ParamSpec("threshold", "2.5", "number", "Logic threshold (V)", positive=True),),
                  category="Virtual Instruments"),
    # Virtual instrument: UART serial terminal (RX/TX)
    ComponentSpec(K.VIRTUAL_TERMINAL, "VT", "Virtual Terminal (UART serial console)",
                  (Pin("RX", (-4, -1)), Pin("TX", (-4, 1))),
                  (ParamSpec("baud", "9600", "number", "Baud rate (bps)", positive=True),),
                  category="Virtual Instruments"),
    # Digital 4-bit pattern generator (PWL waveforms)
    ComponentSpec(K.PATTERN_GEN, "PG", "Digital Pattern Generator (4-bit)",
                  tuple(Pin(f"D{i}", (4, -3 + 2 * i)) for i in range(4)),
                  (ParamSpec("frequency", "1k", "number", "Step rate (Hz)", positive=True),
                   ParamSpec("high", "5", "number", "High level (V)", positive=True),
                   ParamSpec("pattern", "0,1,2,3,5,A,F", "text", "Hex step pattern (comma-separated)")),
                  category="Sources & Rails"),
    # Virtual Function / Signal Generator (Sine, Square, Triangle, Sawtooth, Exp, SFFM)
    ComponentSpec(K.SIGNAL_GEN, "SG", "Signal Generator (Sine / Square / Tri / Saw / Exp / FM)",
                  (Pin("+", (4, -1)), Pin("-", (4, 1))),
                  (ParamSpec("waveform", "SINE", "choice", "Waveform",
                             ("SINE", "SQUARE", "TRIANGLE", "SAWTOOTH", "EXP", "SFFM")),
                   ParamSpec("amplitude", "5", "number", "Peak amplitude (V)", positive=True),
                   ParamSpec("offset", "0", "number", "DC offset (V)"),
                   ParamSpec("frequency", "1k", "number", "Frequency (Hz)", positive=True),
                   ParamSpec("duty", "50", "number", "Duty cycle (%)", positive=True),
                   ParamSpec("damping", "0", "number", "Damping factor (1/s)"),
                   ParamSpec("mod_freq", "100", "number", "FM signal frequency (Hz)", positive=True),
                   ParamSpec("mod_index", "2", "number", "FM modulation index")),
                  category="Virtual Instruments"),
    ComponentSpec(K.WAVE_SOURCE, "WS", "Recorded Signal or Noise (WAV / CSV / random)", (Pin("+", (0, -2)), Pin("-", (0, 2))),
                  (ParamSpec("source", "NOISE", "choice", "Signal from", SOURCES),
                   ParamSpec("file", "", "file", "WAV or CSV file (time, value)"),
                   ParamSpec("amplitude", "1", "number", "Amplitude: RMS of noise, peak of audio, factor for CSV (V)"),
                   ParamSpec("offset", "0", "number", "DC offset (V)"),
                   ParamSpec("rate", "8k", "number", "Values per second (noise, audio)", positive=True),
                   ParamSpec("start", "0", "number", "Begin in the file (s)"),
                   ParamSpec("length", "1", "number", "Length used of the file (s)", positive=True),
                   ParamSpec("repeat", True, "bool", "Repeat"),
                   ParamSpec("seed", "1", "number", "Start value of the noise")),
                  category="Sources & Rails"),
    # Virtual Counter / Timer / Frequency Meter
    ComponentSpec(K.COUNTER_TIMER, "CT", "Counter Timer / Frequency Meter",
                  (Pin("IN", (-4, 0)),),
                  (ParamSpec("threshold", "2.5", "number", "Trigger threshold (V)"),),
                  category="Virtual Instruments"),
    # Dedicated I2C & SPI Protocol Debugger instruments
    ComponentSpec(K.I2C_DEBUGGER, "I2C", "I2C Protocol Debugger (SCL / SDA)",
                  (Pin("SCL", (-4, -1)), Pin("SDA", (-4, 1))),
                  (ParamSpec("threshold", "2.5", "number", "Logic threshold (V)", positive=True),),
                  category="Virtual Instruments"),
    ComponentSpec(K.SPI_DEBUGGER, "SPI", "SPI Protocol Debugger (SCK / MOSI / MISO / CS)",
                  (Pin("SCK", (-4, -3)), Pin("MOSI", (-4, -1)), Pin("MISO", (-4, 1)), Pin("CS", (-4, 3))),
                  (ParamSpec("threshold", "2.5", "number", "Logic threshold (V)", positive=True),
                   ParamSpec("mode", "0", "choice", "SPI Mode (CPOL/CPHA)", ("0", "1", "2", "3"))),
                  category="Virtual Instruments"),
    # Electromechanical & active components
    ComponentSpec(K.RELAY_SPDT, "RL", "Electromechanical SPDT Relay",
                  (Pin("COIL+", (-4, -2)), Pin("COIL-", (-4, 2)),
                   Pin("COM", (4, 0)), Pin("NO", (4, -2)), Pin("NC", (4, 2))),
                  (ParamSpec("r_coil", "100", "value", "Coil resistance (ohm)"),
                   ParamSpec("v_pull", "3.5", "number", "Pull-in voltage (V)", positive=True)),
                  category="Electromechanical"),
    ComponentSpec(K.DC_MOTOR, "MOT", "DC Motor (animated rotor + RPM)",
                  _two("+", "-"),
                  (ParamSpec("r_arm", "10", "value", "Armature resistance (ohm)"),
                   ParamSpec("l_arm", "2m", "value", "Armature inductance (H)"),
                   ParamSpec("kv", "300", "number", "Speed constant (RPM/V)", positive=True),
                   ParamSpec("tau_mech", "0.1", "number", "Mechanical time constant (s)", positive=True)),
                  category="Electromechanical"),
    ComponentSpec(K.BUZZER, "BZ", "Piezo Buzzer / Speaker",
                  _two("+", "-"),
                  (ParamSpec("r_load", "32", "value", "Impedance (ohm)"),
                   ParamSpec("v_thresh", "1.5", "number", "Active threshold (V)", positive=True)),
                  category="Electromechanical"),
    ComponentSpec(K.OPTOCOUPLER, "OK", "Optocoupler (4N25-class)",
                  (Pin("A", (-4, -2)), Pin("K", (-4, 2)), Pin("C", (4, -2)), Pin("E", (4, 2))),
                  (ParamSpec("ctr", "0.5", "number", "Current Transfer Ratio (CTR)", positive=True),),
                  category="Semiconductors"),
    ComponentSpec(K.TRANSFORMER, "T", "Coupled Transformer (2-winding)",
                  (Pin("P1", (-4, -2)), Pin("P2", (-4, 2)), Pin("S1", (4, -2)), Pin("S2", (4, 2))),
                  (ParamSpec("l_pri", "10m", "value", "Primary inductance (H)"),
                   ParamSpec("ratio", "0.5", "number", "Turns ratio (Ns/Np)", positive=True),
                   ParamSpec("coupling", "0.995", "unit", "Coupling factor k (0..1)")),
                  category="Passives"),
    ComponentSpec(K.REGULATOR_7805, "VR", "Linear Voltage Regulator (7805-class)",
                  (Pin("IN", (-4, 0)), Pin("GND", (0, 3)), Pin("OUT", (4, 0))),
                  (ParamSpec("v_out", "5.0", "number", "Regulated output voltage (V)", positive=True),
                   ParamSpec("v_drop", "1.8", "number", "Dropout voltage (V)", positive=True)),
                  category="Semiconductors"),
    ComponentSpec(K.LED_BARGRAPH, "BG", "LED Bargraph / VU Meter (4-segment)",
                  (Pin("IN0", (-4, -3)), Pin("IN1", (-4, -1)), Pin("IN2", (-4, 1)),
                   Pin("IN3", (-4, 3)), Pin("COM", (0, 5))),
                  category="Active Indicators"),
    ComponentSpec(K.LCD_16X2, "LCD", "16x2 Character LCD (UART / Serial Display)",
                  (Pin("RX", (-6, -2)), Pin("VCC", (-6, 0)), Pin("GND", (-6, 2))),
                  (ParamSpec("baud", "9600", "number", "Serial baud rate (bps)", positive=True),
                   ParamSpec("text", "PyVSM 16x2 LCD  |Ready", "text", "Default banner (line1|line2)")),
                  category="Active Indicators"),
    # Sensors, actuators, interactive input matrices & custom SPICE subcircuits
    ComponentSpec(K.TMP36, "SENS", "TMP36 Temperature Sensor (-40..125 C)",
                  (Pin("VCC", (-3, -2)), Pin("OUT", (3, 0)), Pin("GND", (-3, 2))),
                  (ParamSpec("temp_c", "25", "number", "Temperature (C)"),),
                  category="Sensors"),
    ComponentSpec(K.LDR, "LDR", "LDR Light Sensor (lux-dependent)",
                  _two("A", "B"),
                  (ParamSpec("lux", "100", "number", "Illumination (lux)", positive=True),),
                  category="Sensors"),
    ComponentSpec(K.SERVO_MOTOR, "SRV", "RC Servo Motor (0..180 deg PWM)",
                  (Pin("PWM", (-4, -2)), Pin("VCC", (-4, 0)), Pin("GND", (-4, 2))),
                  (ParamSpec("angle_deg", "90", "number", "Initial angle (deg)"),),
                  category="Electromechanical"),
    ComponentSpec(K.STEPPER_MOTOR, "STP", "4-Phase Stepper Motor (animated rotor)",
                  (Pin("A+", (-4, -3)), Pin("A-", (-4, -1)), Pin("B+", (-4, 1)),
                   Pin("B-", (-4, 3)), Pin("COM", (0, 5))),
                  (ParamSpec("r_coil", "20", "value", "Coil resistance (ohm)"),
                   ParamSpec("l_coil", "5m", "value", "Coil inductance (H)")),
                  category="Electromechanical"),
    ComponentSpec(K.KEYPAD_4X4, "KP", "4x4 Matrix Keypad (press the keys live)",
                  (Pin("R0", (-6, -3)), Pin("R1", (-6, -1)), Pin("R2", (-6, 1)), Pin("R3", (-6, 3)),
                   Pin("C0", (-3, 6)), Pin("C1", (-1, 6)), Pin("C2", (1, 6)), Pin("C3", (3, 6))),
                  (ParamSpec("pressed_key", "NONE", "choice", "Active key",
                             ("NONE", "1", "2", "3", "A", "4", "5", "6", "B",
                              "7", "8", "9", "C", "*", "0", "#", "D")),),
                  category="Active Indicators"),
    ComponentSpec(K.DIP_SWITCH_4, "DIP", "4-Channel DIP Switch (click toggles live)",
                  (Pin("A0", (-4, -3)), Pin("B0", (4, -3)),
                   Pin("A1", (-4, -1)), Pin("B1", (4, -1)),
                   Pin("A2", (-4, 1)), Pin("B2", (4, 1)),
                   Pin("A3", (-4, 3)), Pin("B3", (4, 3))),
                  (ParamSpec("s0", False, "bool", "Switch 1 closed"),
                   ParamSpec("s1", False, "bool", "Switch 2 closed"),
                   ParamSpec("s2", False, "bool", "Switch 3 closed"),
                   ParamSpec("s3", False, "bool", "Switch 4 closed")),
                  category="Passives"),
    ComponentSpec(K.H_BRIDGE_L293D, "HB", "L293D-class H-Bridge Motor Driver",
                  (Pin("IN1", (-4, -3)), Pin("IN2", (-4, -1)), Pin("EN", (-4, 1)), Pin("GND", (-4, 3)),
                   Pin("VS", (4, -3)), Pin("OUT1", (4, -1)), Pin("OUT2", (4, 1))),
                  (ParamSpec("v_thresh", "2.0", "number", "Logic threshold (V)", positive=True),),
                  category="Semiconductors"),
    ComponentSpec(K.SPICE_SUBCKT, "X", "Custom SPICE Subcircuit (.subckt / .lib)",
                  (Pin("P1", (-4, -2)), Pin("P2", (-4, 2)), Pin("P3", (4, -2)), Pin("P4", (4, 2))),
                  (ParamSpec("subckt_name", "MY_SUBCKT", "text", "Subcircuit name"),
                   ParamSpec("lib_file", "", "file", "External .lib/.cir file (optional)"),
                   ParamSpec("definition", ".subckt MY_SUBCKT 1 2 3 4\nR1 1 3 1k\nR2 2 4 1k\n.ends MY_SUBCKT",
                             "text", "Inline SPICE .subckt (used if no file)")),
                  category="Semiconductors"),
    # Self-contained pure-Python MCUs (zero external emulator required)
    ComponentSpec(K.AT89S52, "U", "AT89C51 / C52 / S51 / S52, all pins (built-in MCS-51 core)",
                  (*(Pin(name, (-4, 2 * i - 18)) for i, name in enumerate(["VCC", "GND", "RST", *(f"P1_{i}" for i in range(8)),
                                                                           *(f"P3_{i}" for i in range(8))])),
                   *(Pin(name, (4, 2 * i - 12)) for i, name in enumerate([*(f"P0_{i}" for i in range(8)), *(f"P2_{i}" for i in range(8))]))),
                  (ParamSpec("firmware", "", "file", "Intel HEX firmware file"),
                   ParamSpec("clock_hz", "12e6", "number", "Clock (Hz)", positive=True), _chip(K.AT89S52)),
                  category="Microcontrollers"),
    ComponentSpec(K.AT89C51, "U", "AT89C51, small symbol (built-in MCS-51 core)",
                  (Pin("VCC", (-4, -7)), Pin("GND", (-4, -5)),
                   *(Pin(f"P1_{i}", (-4, -3 + 2 * i)) for i in range(6)),
                   *(Pin(f"P3_{i}", (4, -7 + 2 * i)) for i in range(8))),
                  (ParamSpec("firmware", "", "file", "Intel HEX firmware file"),
                   ParamSpec("clock_hz", "12e6", "number", "Clock (Hz)", positive=True),
                   ParamSpec("p1_latch", "255", "number", "Initial P1 latch (0..255)")),
                  category="Microcontrollers"),
    ComponentSpec(K.PYBOARD, "PY", "MicroPython MCU (live Python-on-Chip)",
                  (Pin("VCC", (-4, -5)), Pin("GND", (-4, -3)),
                   Pin("ADC0", (-4, -1)), Pin("ADC1", (-4, 1)), Pin("RX", (-4, 3)), Pin("TX", (-4, 5)),
                   *(Pin(f"D{i}", (4, -5 + 2 * i)) for i in range(6))),
                  (ParamSpec("v_high", "3.3", "number", "Logic high voltage (V)", positive=True),
                   ParamSpec("script", "pins['D0'] = 1; pins['D1'] = 0", "text", "Controller Python code"),
                   ParamSpec("pins_mask", "auto", "text", "Active D0..D5 bitmask (auto)")),
                  category="Microcontrollers"),
    ComponentSpec(K.STM32F407, "U", "STM32F407VG (Cortex-M4F core, built in)",
                  (Pin("VDD", (-4, -7)), Pin("VSS", (-4, -5)),
                   *(Pin(f"PA{i}", (-4, -3 + 2 * i)) for i in range(8)),
                   *(Pin(f"PB{i}", (4, -7 + 2 * i)) for i in range(6)),
                   Pin("TX", (4, 5)), Pin("RX", (4, 7)), Pin("PB6", (4, 9)), Pin("PB7", (4, 11))),
                  (ParamSpec("firmware", "", "file", "ARM ELF, HEX or BIN firmware"),
                   ParamSpec("clock_hz", "16e6", "number", "SYSCLK (Hz) set by the firmware; 16 MHz after reset", positive=True),
                   ParamSpec("pa_odr", "0", "number", "Initial GPIOA ODR (0..255)")),
                  category="Microcontrollers"),
    ComponentSpec(K.MSP430G2553, "U", "MSP430G2553 (built-in core)",
                  (Pin("VCC", (-4, -7)), Pin("GND", (-4, -5)),
                   *(Pin(f"P1_{i}", (-4, -3 + 2 * i)) for i in range(8)),
                   *(Pin(f"P2_{i}", (4, -7 + 2 * i)) for i in range(6)),
                   Pin("TXD", (4, 5)), Pin("RXD", (4, 7))),
                  (ParamSpec("firmware", "", "file", "MSP430 ELF, HEX or TI-TXT firmware"),
                   ParamSpec("clock_hz", "1e6", "number", "MCLK (Hz); about 1 MHz after reset", positive=True),
                   ParamSpec("p1_out", "0", "number", "Initial P1OUT (0..255)")),
                  category="Microcontrollers"),
    *mcu_variants.specs(ComponentSpec, ParamSpec),
    ComponentSpec(K.OLED_128X64, "OLED", "SSD1306 128x64 I2C Graphical OLED Display",
                  (Pin("SCL", (-6, -3)), Pin("SDA", (-6, -1)), Pin("VCC", (-6, 1)), Pin("GND", (-6, 3))),
                  (ParamSpec("address", "0x3C", "choice", "I2C address", ("0x3C", "0x3D")),
                   ParamSpec("banner", "PyVSM OLED|128x64 Ready", "text", "Text on the drawing while no simulation runs (line1|line2)")),
                  category="Active Indicators"),
    ComponentSpec(K.CAN_TRANSCEIVER, "CAN", "CAN 2.0A/B & FD Bus Transceiver",
                  (Pin("TXD", (-4, -2)), Pin("RXD", (-4, 2)), Pin("CANH", (4, -2)), Pin("CANL", (4, 2))),
                  (ParamSpec("baudrate", "500000", "number", "CAN baudrate (bps)", positive=True),
                   ParamSpec("node_id", "0x100", "text", "Default CAN Arb ID (hex)")),
                  category="Virtual Instruments"),
    # Active schematic meters
    ComponentSpec(K.VOLTMETER, "VM", "DC Voltmeter (active meter)",
                  (Pin("+", (0, -2)), Pin("-", (0, 2))), category="Virtual Instruments"),
    ComponentSpec(K.AMMETER, "AM", "DC Ammeter (active meter)",
                  (Pin("+", (-2, 0)), Pin("-", (2, 0))), category="Virtual Instruments"),
    ComponentSpec(K.WATTMETER, "WM", "DC Wattmeter (active power meter)",
                  (Pin("V+", (-2, -2)), Pin("V-", (-2, 2)), Pin("I+", (2, -2)), Pin("I-", (2, 2))),
                  category="Virtual Instruments"),
    # Interactive digital source & probe
    ComponentSpec(K.LOGIC_STATE, "LS", "Logic State (interactive 0/1 input)",
                  (Pin("OUT", (2, 0)),),
                  (ParamSpec("high", False, "bool", "Logic high (1)"),
                   ParamSpec("v_high", "5", "number", "High level (V)", positive=True)),
                  category="Active Indicators"),
    ComponentSpec(K.LOGIC_PROBE, "LP", "Logic Probe (0/1 digital indicator)",
                  (Pin("IN", (-2, 0)),),
                  (ParamSpec("threshold", "2.5", "number", "Logic threshold (V)", positive=True),),
                  category="Active Indicators"),
    # Proteus DCLOCK generator: a 0 V / high square wave on one terminal, referenced to ground.
    ComponentSpec(K.DCLOCK, "CLK", "Digital clock generator (DCLOCK)", (Pin("OUT", (2, 0)),),
                  (ParamSpec("frequency", "10", "number", "Frequency (Hz)", positive=True),
                   ParamSpec("high", "5", "number", "High level (V)", positive=True)),
                  category="Sources & Rails"),
    # Gate-level XSPICE digital logic primitives
    ComponentSpec(K.AND2, "U", "2-Input AND Gate (XSPICE)", _gate2(), category="Digital Logic"),
    ComponentSpec(K.OR2, "U", "2-Input OR Gate (XSPICE)", _gate2(), category="Digital Logic"),
    ComponentSpec(K.NAND2, "U", "2-Input NAND Gate (XSPICE)", _gate2(), category="Digital Logic"),
    ComponentSpec(K.NOR2, "U", "2-Input NOR Gate (XSPICE)", _gate2(), category="Digital Logic"),
    ComponentSpec(K.XOR2, "U", "2-Input XOR Gate (XSPICE)", _gate2(), category="Digital Logic"),
    ComponentSpec(K.NOT1, "U", "Inverter / NOT Gate (XSPICE)",
                  (Pin("A", (-3, 0)), Pin("Y", (3, 0))), category="Digital Logic"),
    ComponentSpec(K.DFF, "U", "D Flip-Flop with Reset (XSPICE)",
                  (Pin("D", (-4, -2)), Pin("CLK", (-4, 0)), Pin("RST", (-4, 2)),
                   Pin("Q", (4, -2)), Pin("QN", (4, 2))), category="Digital Logic"),
    # One section of the dual 4518 (Proteus shows U1:A and U1:B); hidden 5 V supply.
    ComponentSpec(K.CD4518, "U", "4518 BCD up-counter, one section (XSPICE gates)",
                  (Pin("CLK", (-4, -3)), Pin("E", (-4, -1)), Pin("MR", (-4, 3)),
                   *(Pin(f"Q{i}", (4, -3 + 2 * i)) for i in range(4))), category="Digital Logic"),
    ComponentSpec(K.SN7448, "U", "7448 BCD to 7-segment decoder (XSPICE gates)",
                  (*(Pin(name, (-4, -6 + 2 * i)) for i, name in enumerate(("A", "B", "C", "D", "BI/RBO", "RBI", "LT"))),
                   *(Pin(f"Q{s}", (4, -6 + 2 * i)) for i, s in enumerate(SEGMENTS))),
                  category="Digital Logic"),
    ComponentSpec(K.SEVEN_SEG, "DS", "7-segment display, common cathode",
                  (*(Pin(s, (-4, -6 + 2 * i)) for i, s in enumerate(SEGMENTS)), Pin("COM", (0, 9))),
                  category="Active Indicators"),
)}


def _spec(kind: K) -> ComponentSpec:
    part = part_of(kind)
    params = [ParamSpec(name, default, form, label, *more) for name, default, form, label, *more in part.params]
    return ComponentSpec(kind, part.prefix, part.title, part.pins(), tuple(params), part.category)


SPECS.update({kind: _spec(kind) for kind in PARTS})
SPECS[K.SHEET_SYMBOL] = ComponentSpec(K.SHEET_SYMBOL, "SUB", "Subcircuit sheet", (), (
    ParamSpec("circuit", "CIRCUIT", "text", "Circuit name"), ParamSpec("ports", "none", "text", "Ports (name:in|out|bidir:L|R|T|B:offset;...)"),
    ParamSpec("width", "12", "number", "Width", positive=True), ParamSpec("height", "10", "number", "Height", positive=True),
    ParamSpec("values", "none", "text", "Values of this instance (name=value;...)", optional=True)), "Sheets")


def _logic_pins(params: dict) -> tuple[Pin, ...]:
    left, right = logic_parts.layout(params.get("device", "74HC00"))
    top = 1 - max(len(left), len(right))
    return (*(Pin(name, (-4, top + 2 * i)) for i, name in enumerate(left)),
            *(Pin(name, (4, top + 2 * i)) for i, name in enumerate(right)))


SPECS[K.LOGIC_IC] = ComponentSpec(
    K.LOGIC_IC, "U", "74 / 4000 series logic IC", _logic_pins({}),
    (ParamSpec("device", "74HC00", "choice", "Part", tuple(sorted(logic_parts.DEVICES))),
     ParamSpec("vcc", "5", "number", "Supply voltage (V); the supply pins are hidden", positive=True)),
    "Digital Logic", _logic_pins)


def _part(kind: K, label: str = "Part") -> ParamSpec:
    every = choices(kind.value)
    return ParamSpec("part", TABLES[kind.value][1] or every[0], "choice", label, every)


def _named(*names: str, rows: tuple = ()) -> tuple[Pin, ...]:
    """Pins given as "name x y"."""
    return tuple(Pin(name, (int(x), int(y))) for name, x, y in (text.split() for text in names))


def _relay_pins(params: dict) -> tuple[Pin, ...]:
    contacts = RELAYS[params.get("part", "SRD-05VDC")]["contacts"]
    pins = ["COIL+ -4 -2", "COIL- -4 2"]
    if contacts == "DPDT":
        pins += ["NO1 4 -4", "COM1 4 -3", "NC1 4 -2", "NO2 4 2", "COM2 4 3", "NC2 4 4"]
    else:
        pins += ["COM 4 0", *([] if contacts == "SPST-NC" else ["NO 4 -2"]), *([] if contacts == "SPST-NO" else ["NC 4 2"])]
    return _named(*pins)


def _driver_pins(params: dict) -> tuple[Pin, ...]:
    count = int(DRIVER_ARRAYS[params.get("part", "ULN2003A")]["channels"])
    return _named(*[f"IN{n + 1} -4 {2 * n - count}" for n in range(count)], f"GND -4 {count}",
                  *[f"OUT{n + 1} 4 {2 * n - count}" for n in range(count)], f"COM 4 {count}")


_OPAMP_PINS = _named("IN+ -2 -1", "IN- -2 1", "OUT 2 0", "V+ 0 -2", "V- 0 2")
_TWO = _two("A", "B")
# kind: (reference letter, title, pins, further parameters, category)
_LIBRARY = {
    K.NJFET: ("J", "N-channel JFET", _named("D 2 -2", "G -2 0", "S 2 2"), (), "Semiconductors"),
    K.PJFET: ("J", "P-channel JFET", _named("D 2 2", "G -2 0", "S 2 -2"), (), "Semiconductors"),
    K.IGBT: ("Q", "IGBT", _named("C 2 -2", "G -2 0", "E 2 2"), (), "Semiconductors"),
    K.SCR: ("Q", "Thyristor (SCR)", _named("A -2 0", "K 2 0", "G 2 2"), (), "Semiconductors"),
    K.TRIAC: ("Q", "Triac", _named("MT2 -2 0", "MT1 2 0", "G 2 2"), (), "Semiconductors"),
    K.DIAC: ("D", "Diac", _TWO, (), "Semiconductors"),
    K.BRIDGE: ("BR", "Bridge rectifier", _named("AC1 0 -3", "AC2 0 3", "+ 3 0", "- -3 0"), (), "Semiconductors"),
    K.REGULATOR: ("U", "Voltage regulator (78xx, 79xx, LM317, LDO)", _named("IN -4 0", "COM 0 3", "OUT 4 0"), (), "Analog ICs"),
    K.SHUNT_REF: ("U", "Shunt regulator (TL431)", _named("K 0 -2", "REF -2 0", "A 0 2"), (), "Analog ICs"),
    K.COMPARATOR: ("U", "Comparator", _OPAMP_PINS, (), "Analog ICs"),
    K.INAMP: ("U", "Instrumentation amplifier", _named("IN- -4 -3", "RG1 -4 -1", "RG2 -4 1", "IN+ -4 3", "OUT 4 0", "REF 2 3",
                                                       "V+ 0 -3", "V- 0 3"), (), "Analog ICs"),
    K.MULTIPLIER: ("U", "Analog multiplier", _named("X1 -4 -4", "X2 -4 -2", "Y1 -4 0", "Y2 -4 2", "Z -4 4", "W 4 0",
                                                    "V+ 4 -4", "V- 4 4"), (), "Analog ICs"),
    K.TIMER555: ("U", "555 timer (built-in model)", _named("GND 0 4", "TRIG -4 -2", "OUT 4 0", "RESET -2 -4", "CTRL 4 2",
                                                           "THR -4 0", "DIS -4 2", "VCC 0 -4"), (), "Analog ICs"),
    K.RELAY: ("RL", "Relay", _relay_pins({}), (), "Electromechanical"),
    K.LAMP: ("LA", "Filament lamp", _TWO, (), "Active Indicators"),
    K.FUSE: ("F", "Fuse", _TWO, (), "Passives"),
    K.VARISTOR: ("RV", "Varistor", _TWO, (), "Passives"),
    K.NTC: ("RT", "NTC thermistor", _TWO, (ParamSpec("temp_c", "25", "number", "Temperature (C)"),), "Sensors"),
    K.PTC: ("RT", "PTC thermistor / Pt100", _TWO, (ParamSpec("temp_c", "25", "number", "Temperature (C)"),), "Sensors"),
    K.CRYSTAL: ("Y", "Quartz crystal", _TWO, (), "Passives"),
    K.TLINE: ("TL", "Transmission line (lossless)", _named("A+ -3 -1", "A- -3 1", "B+ 3 -1", "B- 3 1"),
              (ParamSpec("z0", "50", "number", "Impedance (ohm)", positive=True),
               ParamSpec("delay", "10n", "number", "Delay (s)", positive=True)), "Passives"),
    K.DRIVER_ARRAY: ("U", "Darlington driver array (ULN2003, ULN2803)", _driver_pins({}), (), "Electromechanical"),
    K.LM35: ("U", "LM35 temperature sensor, 10 mV per degree", _named("VCC -4 -2", "OUT 4 0", "GND -4 2"),
             (ParamSpec("temp_c", "25", "number", "Temperature (C)"),), "Sensors"),
    K.SEVEN_SEG_CA: ("DS", "7-segment display, common anode", SPECS[K.SEVEN_SEG].pins, (), "Active Indicators"),
}
for _kind, (_prefix, _title, _pins, _more, _category) in _LIBRARY.items():
    _params = ((_part(_kind),) if _kind.value in TABLES else ()) + _more
    SPECS[_kind] = ComponentSpec(_kind, _prefix, _title, _pins, _params, _category,
                                 {K.RELAY: _relay_pins, K.DRIVER_ARRAY: _driver_pins}.get(_kind))
# Kinds that had one fixed model now offer part numbers; the first choice is that model.
for _name in TABLES:
    _kind = K(_name)
    if _kind not in _LIBRARY:
        SPECS[_kind] = replace(SPECS[_kind], params=(_part(_kind, "Colour" if _kind == K.LED else "Part"), *SPECS[_kind].params))


# The units of a package name the nets that their hidden supply pins join (`packages.py`).
_SUPPLY = (ParamSpec("vcc_net", "", "text", "Net of the positive supply pin", optional=True),
           ParamSpec("gnd_net", "", "text", "Net of the negative supply pin", optional=True),
           ParamSpec("show_supply", False, "bool", "Show the supply pins on the sheet", optional=True))
for _kind in packages.KINDS:
    SPECS[_kind] = replace(SPECS[_kind], params=(*SPECS[_kind].params, *_SUPPLY))


def pins_of(kind: K, params: dict[str, Any] | None = None) -> tuple[Pin, ...]:
    """The pins of a part that would be made with these parameters, see `create_component`."""
    if params and params.get("@device"):
        from . import user_devices
        return user_devices.pins_of(params["@device"])
    if params and params.get("@unit"):                  # one unit of a package (`packages.py`)
        return packages.unit_pins(kind, {**default_params(kind), **params}, params["@unit"])
    spec = SPECS[kind]
    return spec.pins if spec.shape is None else spec.shape(params or {})


def upgrade_params(kind: K, params: dict[str, Any]) -> dict[str, Any]:
    """Values of a saved project that an earlier version accepted. The address of the OLED was free text."""
    if kind == K.OLED_128X64 and "address" in params:
        try:
            number = int(str(params["address"]).strip(), 16)
        except ValueError:
            number = 0x3C
        other = number in (0x3D, 0x7A, 0x61)                # as 7 bits, as 8 bits, or written in decimal
        params = {**params, "address": "0x3D" if other else "0x3C"}
    return params


def shown_specs(comp: ComponentInstance) -> list[ParamSpec]:
    """The parameters that the properties of a part list: the optional ones only where they mean something."""
    unit = ":" in comp.ref
    return [s for s in SPECS[comp.kind].params if not s.optional or unit and s.name in packages.SUPPLY_PARAMS]


def shown_value(comp: ComponentInstance, spec: ParamSpec) -> Any:
    """The value of a parameter as the part uses it; the supply nets of a unit have a default of their own."""
    if spec.name in ("vcc_net", "gnd_net") and ":" in comp.ref:
        return packages.supply_nets(comp)[spec.name == "gnd_net"]
    return comp.params.get(spec.name, spec.default)


def default_params(kind: K) -> dict[str, Any]:
    return {p.name: p.default for p in SPECS[kind].params if not p.optional}


def create_component(kind: K, ref: str, grid_pos: Point, rotation_deg: int = 0,
                     params: dict[str, Any] | None = None,
                     mirror_x: bool = False, mirror_y: bool = False, device: str = "") -> ComponentInstance:
    params = dict(params or {})
    device = params.pop("@device", "") or device         # how a placement says that the part is a drawn device
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(:[A-H])?", ref):
        raise ValueError("component reference must contain only letters, digits and underscores, and the letter of a unit")
    if rotation_deg % 90:
        raise ValueError("rotation must be a multiple of 90 degrees")
    merged = default_params(kind)
    if device:
        from . import user_devices
        if user_devices.kind_of(user_devices.definition(device)) != kind:
            raise ValueError(f"{ref}: the device does not fit a {kind.value}")
        merged.update(user_devices.default_params(device))
    merged.update(params)
    specs = {spec.name: spec for spec in SPECS[kind].params}
    if merged.keys() - specs.keys():
        raise ValueError(f"unknown parameters for {ref}: {sorted(merged.keys() - specs.keys())}")
    merged = {name: validate_param(specs[name], value) for name, value in merged.items()}
    check_together(kind, merged)
    check_unit(ref, kind, merged, device)
    return ComponentInstance(ref, kind, grid_pos, rotation_deg, merged, bool(mirror_x), bool(mirror_y), device)


def check_unit(ref: str, kind: K, merged: dict[str, Any], device: str = "") -> None:
    letter = packages.split(ref)[1]
    if not letter:
        return
    count = 0 if device else packages.unit_count(kind, merged)
    if not count:
        raise ValueError(f"{ref}: {packages.part_name(kind, merged)} has no separate units")
    if packages.LETTERS.index(letter) >= count:
        raise ValueError(f"{ref}: {packages.part_name(kind, merged)} has the units A to {packages.LETTERS[count - 1]}")


def check_together(kind: K, merged: dict[str, Any]) -> None:
    """What the values of a part must fulfil together. A project with a part that does not cannot be opened."""
    if any(map(parameters.uses, merged.values())):
        if kind not in parameters.KINDS:
            raise ValueError("a value of this part cannot name a parameter of the sheet")
        return                      # checked when each instance has its values
    if kind == K.LOGIC_IC:
        logic_parts.check_supply(merged["device"], parse_spice_value(merged["vcc"]))
    if kind in (K.V_SOURCE, K.I_SOURCE):
        if parse_spice_value(merged["delay"]) < 0:
            raise ValueError("Delay (s): must be >= 0")
        if parse_spice_value(merged["amplitude"]) < 0:
            raise ValueError("SIN amplitude: must be >= 0")
        if merged["waveform"] == "PULSE":
            if sum(parse_spice_value(merged[key]) for key in ("rise", "width", "fall")) > parse_spice_value(merged["period"]):
                raise ValueError("PULSE rise + width + fall must be <= period")


def validate_param(spec: ParamSpec, text: Any) -> Any:
    """Return the cleaned value or raise ValueError with a user-facing message."""
    if spec.kind == "bool":
        if isinstance(text, bool):
            return text
        value = str(text).strip().lower()
        if value not in ("1", "true", "yes", "on", "closed", "0", "false", "no", "off", "open"):
            raise ValueError(f"{spec.label}: must be a boolean")
        return value in ("1", "true", "yes", "on", "closed")
    if spec.kind == "choice":
        found = next((choice for choice in spec.choices if choice.lower() == str(text).strip().lower()), None)
        if found is None:
            raise ValueError(f"{spec.label}: choose one of {', '.join(spec.choices)}")
        return found
    if spec.kind in ("value", "number"):
        if parameters.uses(text):
            return text.strip()
        text = plain_value(text)
    if spec.kind == "value":
        if parse_spice_value(text) <= 0:
            raise ValueError(f"{spec.label}: must be > 0")
        return str(text).strip()
    if spec.kind == "unit":
        v = float(text)
        if not 0.0 <= v <= 1.0:
            raise ValueError(f"{spec.label}: must be between 0 and 1")
        return v
    if spec.kind == "number":
        value = parse_spice_value(text)
        if spec.positive and value <= 0:
            raise ValueError(f"{spec.label}: must be > 0")
        return str(text).strip()
    if spec.kind == "text":
        cleaned = str(text).strip()
        if not cleaned:
            raise ValueError(f"{spec.label}: cannot be empty")
        return cleaned
    if spec.kind in ("time", "hex", "pads"):
        cleaned = str(text).strip()
        try:
            {"time": parse_time, "hex": parse_hex, "pads": parse_pads}[spec.kind](cleaned)
        except ValueError as exc:
            raise ValueError(f"{spec.label}: {exc}") from None
        return cleaned or "none"
    if spec.kind == "file":
        return str(text).strip()
    raise ValueError(f"unknown parameter kind {spec.kind}")
