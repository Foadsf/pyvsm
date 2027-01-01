"""Pure data types of the schematic model. No Qt, no engine imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
from typing import Any

Point = tuple[int, int]


class ComponentKind(str, Enum):
    V_SOURCE = "V_SOURCE"
    I_SOURCE = "I_SOURCE"
    GND = "GND"
    NET_LABEL = "NET_LABEL"
    POWER_RAIL = "POWER_RAIL"
    RESISTOR = "RESISTOR"
    CAPACITOR = "CAPACITOR"
    INDUCTOR = "INDUCTOR"
    DIODE = "DIODE"
    ZENER = "ZENER"
    SCHOTTKY = "SCHOTTKY"
    LED = "LED"
    SWITCH = "SWITCH"
    PUSHBUTTON = "PUSHBUTTON"
    POTENTIOMETER = "POTENTIOMETER"
    NPN = "NPN"
    PNP = "PNP"
    NMOS = "NMOS"
    PMOS = "PMOS"
    OPAMP = "OPAMP"
    NE555 = "NE555"
    LM741 = "LM741"
    MCU_PLACEHOLDER = "MCU_PLACEHOLDER"
    PIC12F629 = "PIC12F629"
    ATMEGA328P = "ATMEGA328P"
    PIC18F452 = "PIC18F452"
    PIC16F84A = "PIC16F84A"
    PIC16F628A = "PIC16F628A"               # 18 pins with RA0 to RA7; the parameter "chip" says which one, as for the next five
    PIC16F676 = "PIC16F676"                 # 14 pins
    PIC16F690 = "PIC16F690"                 # 20 pins
    PIC16F876A = "PIC16F876A"               # 28 pins
    PIC16F877A = "PIC16F877A"               # 40 pins
    PIC18F2550 = "PIC18F2550"               # 28 pins
    OSCILLOSCOPE = "OSCILLOSCOPE"
    LOGIC_ANALYSER = "LOGIC_ANALYSER"
    VIRTUAL_TERMINAL = "VIRTUAL_TERMINAL"
    PATTERN_GEN = "PATTERN_GEN"
    SIGNAL_GEN = "SIGNAL_GEN"
    WAVE_SOURCE = "WAVE_SOURCE"
    COUNTER_TIMER = "COUNTER_TIMER"
    I2C_DEBUGGER = "I2C_DEBUGGER"
    SPI_DEBUGGER = "SPI_DEBUGGER"
    VOLTMETER = "VOLTMETER"
    AMMETER = "AMMETER"
    WATTMETER = "WATTMETER"
    LOGIC_STATE = "LOGIC_STATE"
    LOGIC_PROBE = "LOGIC_PROBE"
    DCLOCK = "DCLOCK"
    RELAY_SPDT = "RELAY_SPDT"
    DC_MOTOR = "DC_MOTOR"
    BUZZER = "BUZZER"
    OPTOCOUPLER = "OPTOCOUPLER"
    TRANSFORMER = "TRANSFORMER"
    REGULATOR_7805 = "REGULATOR_7805"
    LED_BARGRAPH = "LED_BARGRAPH"
    LCD_16X2 = "LCD_16X2"
    TMP36 = "TMP36"
    LDR = "LDR"
    SERVO_MOTOR = "SERVO_MOTOR"
    STEPPER_MOTOR = "STEPPER_MOTOR"
    KEYPAD_4X4 = "KEYPAD_4X4"
    DIP_SWITCH_4 = "DIP_SWITCH_4"
    H_BRIDGE_L293D = "H_BRIDGE_L293D"
    SPICE_SUBCKT = "SPICE_SUBCKT"
    AT89C51 = "AT89C51"
    PYBOARD = "PYBOARD"
    STM32F407 = "STM32F407"
    MSP430G2553 = "MSP430G2553"
    STM32F103 = "STM32F103"                 # the parameter "chip" says which one, as for the next three
    STM32F4 = "STM32F4"
    MSP430G2 = "MSP430G2"
    AT89C2051 = "AT89C2051"
    ATMEGA1284P = "ATMEGA1284P"
    AT89S52 = "AT89S52"
    ATMEGA2560 = "ATMEGA2560"
    ATTINY85 = "ATTINY85"                   # 8 pins: ATtiny13, 25, 45, 85
    ATTINY84 = "ATTINY84"                   # 14 pins: ATtiny24, 44, 84
    ATTINY2313 = "ATTINY2313"               # 20 pins: ATtiny2313, 4313
    ATMEGA32U4 = "ATMEGA32U4"
    OLED_128X64 = "OLED_128X64"
    CAN_TRANSCEIVER = "CAN_TRANSCEIVER"
    AND2 = "AND2"
    OR2 = "OR2"
    NAND2 = "NAND2"
    NOR2 = "NOR2"
    XOR2 = "XOR2"
    NOT1 = "NOT1"
    DFF = "DFF"
    CD4518 = "CD4518"
    SN7448 = "SN7448"
    SEVEN_SEG = "SEVEN_SEG"
    # Parts with a behavioural model (`parts.py`)
    ADS1115 = "ADS1115"
    ADS1015 = "ADS1015"
    MCP3008 = "MCP3008"
    MCP3208 = "MCP3208"
    HX711 = "HX711"
    MCP4725 = "MCP4725"
    MCP4728 = "MCP4728"
    MCP4922 = "MCP4922"
    AD9833 = "AD9833"
    AD5241 = "AD5241"
    MCP41010 = "MCP41010"
    INA219 = "INA219"
    INA260 = "INA260"
    PAC1921 = "PAC1921"
    BME280 = "BME280"
    BMP280 = "BMP280"
    BMP180 = "BMP180"
    LM75 = "LM75"
    MCP9808 = "MCP9808"
    DS18B20 = "DS18B20"
    DHT22 = "DHT22"
    SHT31 = "SHT31"
    MAX31855 = "MAX31855"
    HC_SR04 = "HC_SR04"
    CAP1188 = "CAP1188"
    DS1307 = "DS1307"
    DS3231 = "DS3231"
    PCF8563 = "PCF8563"
    EEPROM_24C256 = "EEPROM_24C256"
    W25Q32 = "W25Q32"
    SD_CARD = "SD_CARD"
    MCP23017 = "MCP23017"
    PCF8574 = "PCF8574"
    PCA9685 = "PCA9685"
    MAX7219 = "MAX7219"
    TM1637 = "TM1637"
    HD44780 = "HD44780"
    GPS = "GPS"
    RFID = "RFID"
    DMX512 = "DMX512"
    MCP2515 = "MCP2515"
    KS0108 = "KS0108"
    PCD8544 = "PCD8544"
    ST7735 = "ST7735"
    ILI9341 = "ILI9341"
    WS2812 = "WS2812"
    MCP23S17 = "MCP23S17"
    MCP23008 = "MCP23008"
    PCF8575 = "PCF8575"
    EEPROM_25LC = "EEPROM_25LC"
    SRAM_23LC1024 = "SRAM_23LC1024"
    DS1302 = "DS1302"
    PCF8591 = "PCF8591"
    TMP102 = "TMP102"
    BH1750 = "BH1750"
    MPU6050 = "MPU6050"
    ROTARY_ENCODER = "ROTARY_ENCODER"
    PIR_SENSOR = "PIR_SENSOR"
    JOYSTICK = "JOYSTICK"
    SHEET_SYMBOL = "SHEET_SYMBOL"      # a child sheet (`hierarchy.py`)
    LOGIC_IC = "LOGIC_IC"                   # a 74 or 4000 series package, chosen by the parameter "device"
    # Analog parts chosen by part number (`part_numbers.py`, `netlist/analog_library.py`)
    NJFET = "NJFET"
    PJFET = "PJFET"
    IGBT = "IGBT"
    SCR = "SCR"
    TRIAC = "TRIAC"
    DIAC = "DIAC"
    BRIDGE = "BRIDGE"
    REGULATOR = "REGULATOR"
    SHUNT_REF = "SHUNT_REF"
    COMPARATOR = "COMPARATOR"
    INAMP = "INAMP"
    MULTIPLIER = "MULTIPLIER"
    TIMER555 = "TIMER555"
    RELAY = "RELAY"
    LAMP = "LAMP"
    FUSE = "FUSE"
    VARISTOR = "VARISTOR"
    NTC = "NTC"
    PTC = "PTC"
    CRYSTAL = "CRYSTAL"
    TLINE = "TLINE"
    SEVEN_SEG_CA = "SEVEN_SEG_CA"
    DRIVER_ARRAY = "DRIVER_ARRAY"
    LM35 = "LM35"


# XSPICE gate-level logic parts (pyvsm/netlist/logic_models.py).
GATE_KINDS = frozenset((ComponentKind.AND2, ComponentKind.OR2, ComponentKind.NAND2,
                        ComponentKind.NOR2, ComponentKind.XOR2, ComponentKind.NOT1,
                        ComponentKind.DFF))
LOGIC_KINDS = frozenset((ComponentKind.CD4518, ComponentKind.SN7448)) | GATE_KINDS
SEGMENTS = "ABCDEFG"
LOGIC_ANALYSER_CHANNELS = tuple(f"D{i}" for i in range(8))


MCU_KINDS = frozenset((ComponentKind.PIC12F629, ComponentKind.ATMEGA328P,
                       ComponentKind.PIC18F452, ComponentKind.PIC16F84A))
# Controllers that only the live simulation runs; to a SPICE deck they are pins after a reset.
BUILT_IN_MCUS = frozenset((ComponentKind.AT89C51, ComponentKind.STM32F407, ComponentKind.MSP430G2553, ComponentKind.PYBOARD,
                           ComponentKind.ATMEGA1284P, ComponentKind.ATMEGA2560, ComponentKind.ATTINY85, ComponentKind.ATTINY84,
                           ComponentKind.ATTINY2313, ComponentKind.ATMEGA32U4, ComponentKind.AT89S52,
                           ComponentKind.STM32F103, ComponentKind.STM32F4, ComponentKind.MSP430G2, ComponentKind.AT89C2051,
                           ComponentKind.PIC16F628A, ComponentKind.PIC16F676, ComponentKind.PIC16F690,
                           ComponentKind.PIC16F876A, ComponentKind.PIC16F877A, ComponentKind.PIC18F2550))
# The PIC parts, all on the built-in core (those of PIC16F84A and PIC18F452 can also use gpsim).
PIC_KINDS = frozenset((ComponentKind.PIC12F629, ComponentKind.PIC16F84A, ComponentKind.PIC18F452, ComponentKind.PIC16F628A,
                       ComponentKind.PIC16F676, ComponentKind.PIC16F690, ComponentKind.PIC16F876A, ComponentKind.PIC16F877A,
                       ComponentKind.PIC18F2550))
# The AVR parts, all on the built-in core (the ATmega328P part can also use libsimavr).
MCS51_KINDS = frozenset((ComponentKind.AT89C51, ComponentKind.AT89S52, ComponentKind.AT89C2051))
AVR_KINDS = frozenset((ComponentKind.ATMEGA328P, ComponentKind.ATMEGA1284P, ComponentKind.ATMEGA2560, ComponentKind.ATTINY85,
                       ComponentKind.ATTINY84, ComponentKind.ATTINY2313, ComponentKind.ATMEGA32U4))


def rotate_point(p: Point, rotation_deg: int) -> Point:
    """Rotate a grid offset clockwise (screen, y down) by a multiple of 90 degrees.

    One quarter turn maps (dx, dy) -> (-dy, dx); integer-only so pins never drift off-grid.
    """
    if rotation_deg % 90:
        raise ValueError("rotation must be a multiple of 90 degrees")
    x, y = p
    for _ in range((rotation_deg // 90) % 4):
        x, y = -y, x
    return (x, y)


@dataclass(frozen=True)
class Pin:
    name: str
    rel: Point  # grid offset from the component origin at rotation 0


@dataclass
class ComponentInstance:
    ref: str
    kind: ComponentKind
    grid_pos: Point
    rotation_deg: int = 0
    params: dict[str, Any] = field(default_factory=dict)
    mirror_x: bool = False
    mirror_y: bool = False
    device: str = ""          # key of a drawn device (`user_devices.py`); its symbol and pins replace those of the kind
    simulated: bool = True    # False: drawn, but the simulation leaves it out
    listed: bool = True       # False: not in the parts list

    @property
    def pins(self) -> tuple[Pin, ...]:
        if self.device:
            from .user_devices import pins_of

            return pins_of(self.device)
        from .catalog import SPECS  # lazy: catalog imports this module

        if self.kind is ComponentKind.SHEET_SYMBOL:         # its pins are its ports
            from .hierarchy import port_pins
            return port_pins(self.params)
        if ":" in self.ref:                                 # one unit of a package
            from .packages import split, unit_pins
            return unit_pins(self.kind, self.params, split(self.ref)[1])
        spec = SPECS[self.kind]
        return spec.pins if spec.shape is None else spec.shape(self.params)

    def pin_world(self, pin_name: str) -> Point:
        for pin in self.pins:
            if pin.name == pin_name:
                rx = -pin.rel[0] if self.mirror_x else pin.rel[0]
                ry = -pin.rel[1] if self.mirror_y else pin.rel[1]
                dx, dy = rotate_point((rx, ry), self.rotation_deg)
                return (self.grid_pos[0] + dx, self.grid_pos[1] + dy)
        raise KeyError(f"{self.ref} has no pin {pin_name!r}")

    def world_pins(self) -> dict[str, Point]:
        return {p.name: self.pin_world(p.name) for p in self.pins}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ref": self.ref,
            "kind": self.kind.value,
            "grid_pos": list(self.grid_pos),
            "rotation_deg": self.rotation_deg,
            "params": dict(self.params),
        }
        if self.mirror_x:
            out["mirror_x"] = True
        if self.mirror_y:
            out["mirror_y"] = True
        if self.device:
            out["device"] = self.device
        if not self.simulated:
            out["simulated"] = False
        if not self.listed:
            out["listed"] = False
        return out

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "ComponentInstance":
        from .catalog import create_component, upgrade_params
        made = create_component(
            ref=d["ref"],
            kind=ComponentKind(d["kind"]),
            grid_pos=(int(d["grid_pos"][0]), int(d["grid_pos"][1])),
            rotation_deg=int(d.get("rotation_deg", 0)),
            params=upgrade_params(ComponentKind(d["kind"]), dict(d.get("params", {}))),
            mirror_x=bool(d.get("mirror_x", False)),
            mirror_y=bool(d.get("mirror_y", False)),
            device=str(d.get("device", "")),
        )
        made.simulated, made.listed = d.get("simulated", True) is not False, d.get("listed", True) is not False
        return made


@dataclass
class WireSegment:
    wire_id: str
    start: Point
    end: Point

    def to_dict(self) -> dict[str, Any]:
        return {"wire_id": self.wire_id, "start": list(self.start), "end": list(self.end)}

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "WireSegment":
        return WireSegment(d["wire_id"], (int(d["start"][0]), int(d["start"][1])),
                           (int(d["end"][0]), int(d["end"][1])))


PROBE_CONDITIONS = ("above", "below", "rising", "falling", "edge")


@dataclass
class VoltageProbe:
    probe_id: str
    label: str
    grid_pos: Point
    reference: Point | None = None
    pause: str = ""             # pause the run when the voltage is so: a kind of `NetCondition`
    level: float = 2.5          # volts; for edges the logic supply
    arm: float = 0.0            # seconds before which nothing pauses the run
    load: float = 0.0           # ohms to ground, 0: none

    def to_dict(self) -> dict[str, Any]:
        data = {"probe_id": self.probe_id, "label": self.label, "grid_pos": list(self.grid_pos)}
        data |= {name: value for name in ("pause", "level", "arm", "load") if (value := getattr(self, name)) != getattr(VoltageProbe, name)}
        if self.reference is not None:
            data["reference"] = list(self.reference)
        return data

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "VoltageProbe":
        reference = tuple(map(int, d["reference"])) if d.get("reference") is not None else None
        probe = VoltageProbe(d["probe_id"], d["label"], (int(d["grid_pos"][0]), int(d["grid_pos"][1])), reference,
                             str(d.get("pause", "")), *(float(d.get(name, getattr(VoltageProbe, name))) for name in ("level", "arm", "load")))
        probe.check()
        return probe

    def check(self) -> None:
        if self.pause not in ("", *PROBE_CONDITIONS):
            raise ValueError(f"{self.label}: unknown condition {self.pause}")
        if not all(math.isfinite(value) for value in (self.level, self.arm, self.load)) or self.arm < 0 or self.load < 0:
            raise ValueError(f"{self.label}: level, start and load must be numbers, the last two not negative")


@dataclass
class TextNote:
    note_id: str
    text: str
    grid_pos: Point
    font_size: int = 10
    color: str = "#243b9b"

    def to_dict(self) -> dict[str, Any]:
        return {
            "note_id": self.note_id,
            "text": self.text,
            "grid_pos": list(self.grid_pos),
            "font_size": self.font_size,
            "color": self.color,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> "TextNote":
        return TextNote(
            d["note_id"],
            str(d.get("text", "")),
            (int(d["grid_pos"][0]), int(d["grid_pos"][1])),
            int(d.get("font_size", 10)),
            str(d.get("color", "#243b9b")),
        )
