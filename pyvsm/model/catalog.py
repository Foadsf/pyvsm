"""Palette definitions: pin geometry, editable parameters and validation."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .types import LOGIC_ANALYSER_CHANNELS, SEGMENTS, ComponentInstance, ComponentKind as K, Pin, Point
from .units import parse_spice_value


@dataclass(frozen=True)
class ParamSpec:
    name: str
    default: Any
    kind: str            # value | number | unit (0..1) | bool | choice | file
    label: str
    choices: tuple[str, ...] = ()
    positive: bool = False


@dataclass(frozen=True)
class ComponentSpec:
    kind: K
    prefix: str
    title: str
    pins: tuple[Pin, ...]
    params: tuple[ParamSpec, ...] = ()
    category: str = "General"


def _two(a: str, b: str) -> tuple[Pin, ...]:
    return (Pin(a, (-2, 0)), Pin(b, (2, 0)))


def _gate2() -> tuple[Pin, ...]:
    return (Pin("A", (-3, -1)), Pin("B", (-3, 1)), Pin("Y", (3, 0)))


_MCU_LEVELS = ("Z", "0", "5")


def _mcu_params(clock: str) -> tuple[ParamSpec, ...]:
    return (ParamSpec("firmware", "", "file", "Firmware HEX file"),
            ParamSpec("clock_hz", clock, "number", "Clock (Hz)", positive=True))


def _port_pins(supply: tuple[str, str], ports: tuple[tuple[str, int], ...]) -> tuple[Pin, ...]:
    names = [*supply, *(f"{port}{i}" for port, count in ports for i in range(count))]
    rows = (len(names) + 1) // 2
    return tuple(Pin(name, (-4 if index < rows else 4, 2 * (index % rows) - rows + 1))
                 for index, name in enumerate(names))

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
                   Pin("GP0", (3, -1)), Pin("VSS", (3, -3))), _mcu_params("4e6"),
                  category="Microcontrollers"),
    ComponentSpec(K.ATMEGA328P, "U", "ATmega328P",
                  _port_pins(("VCC", "GND"), (("PB", 8), ("PC", 7), ("PD", 8))),
                  _mcu_params("16e6"), category="Microcontrollers"),
    ComponentSpec(K.PIC18F452, "U", "PIC18F452",
                  _port_pins(("VDD", "VSS"), (("RA", 6), ("RB", 8), ("RC", 8),
                                               ("RD", 8), ("RE", 3))), _mcu_params("4e6"),
                  category="Microcontrollers"),
    # Proteus hides VDD/VSS; here they are explicit pins so the schematic supplies the CPU.
    # Port pins on the right in RA0..RB7 order, as in the PROTEUS-d.pdf PIC16F84A symbol.
    ComponentSpec(K.PIC16F84A, "U", "PIC16F84A (gpsim PIC16F84 core)",
                  (Pin("VDD", (-4, -11)), Pin("VSS", (-4, -9)),
                   *(Pin(name, (4, -11 + 2 * index)) for index, name in
                     enumerate([*(f"RA{i}" for i in range(5)), *(f"RB{i}" for i in range(8))]))),
                  _mcu_params("4e6"), category="Microcontrollers"),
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


def default_params(kind: K) -> dict[str, Any]:
    return {p.name: p.default for p in SPECS[kind].params}


def create_component(kind: K, ref: str, grid_pos: Point, rotation_deg: int = 0,
                     params: dict[str, Any] | None = None,
                     mirror_x: bool = False, mirror_y: bool = False) -> ComponentInstance:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", ref):
        raise ValueError("component reference must contain only letters, digits and underscores")
    if rotation_deg % 90:
        raise ValueError("rotation must be a multiple of 90 degrees")
    merged = default_params(kind)
    merged.update(params or {})
    specs = {spec.name: spec for spec in SPECS[kind].params}
    if merged.keys() - specs.keys():
        raise ValueError(f"unknown parameters for {ref}: {sorted(merged.keys() - specs.keys())}")
    merged = {name: validate_param(specs[name], value) for name, value in merged.items()}
    if kind in (K.V_SOURCE, K.I_SOURCE):
        if parse_spice_value(merged["delay"]) < 0:
            raise ValueError("Delay (s): must be >= 0")
        if parse_spice_value(merged["amplitude"]) < 0:
            raise ValueError("SIN amplitude: must be >= 0")
        if merged["waveform"] == "PULSE":
            if sum(parse_spice_value(merged[key]) for key in ("rise", "width", "fall")) > parse_spice_value(merged["period"]):
                raise ValueError("PULSE rise + width + fall must be <= period")
    return ComponentInstance(ref, kind, grid_pos, rotation_deg, merged, bool(mirror_x), bool(mirror_y))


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
        if str(text) not in spec.choices:
            raise ValueError(f"{spec.label}: choose one of {', '.join(spec.choices)}")
        return str(text)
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
    if spec.kind == "file":
        return str(text).strip()
    raise ValueError(f"unknown parameter kind {spec.kind}")
