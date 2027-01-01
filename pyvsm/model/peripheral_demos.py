"""Demo circuits with peripheral parts on I2C, SPI, 1-Wire and a parallel display."""

from __future__ import annotations

from pathlib import Path

from .circuit import CircuitGraph
from .types import ComponentKind as K, Point

_FIRMWARE = Path(__file__).resolve().parents[1] / "examples" / "peripherals"


class _Sheet:
    """Places parts and joins them with short wires, supply symbols and net names."""

    def __init__(self, volts: str) -> None:
        self.c, self.volts, self.driven = CircuitGraph(), volts, False

    def part(self, kind: K, at: Point, rotation: int = 0, **params) -> dict[str, Point]:
        ref = self.c.add_component(kind, at, rotation, params)
        self.last = ref
        return self.c.components[ref].world_pins()

    def rail(self, at: Point) -> None:
        self.c.add_component(K.POWER_RAIL, at, params={"rail": "VCC", "voltage": self.volts, "drive_dc": not self.driven})
        self.driven = True

    def power(self, pins: dict[str, Point], side: int = -1) -> None:
        """Supply symbols beside the pins VCC and GND."""
        (x, y), (_, z) = pins["VCC"], pins["GND"]
        self.c.add_wire_path([(x, y), (x + 2 * side, y), (x + 2 * side, y - 1)])
        self.rail((x + 2 * side, y - 1))
        self.c.add_wire_path([(x, z), (x + 4 * side, z)])
        self.ground((x + 4 * side, z))

    def ground(self, at: Point) -> None:
        self.c.add_component(K.GND, at)

    def net(self, name: str, pin: Point, reach: int) -> None:
        """A wire of this length from the pin, to the left if negative, with the name of its net."""
        end = (pin[0] + reach, pin[1])
        self.c.add_wire_path([pin, end])
        self.c.add_component(K.NET_LABEL, end, params={"label": name})

    def done(self, note: str, at: Point = (4, 1)) -> CircuitGraph:
        self.c.add_note(note, at)
        self.c.clear_history()
        return self.c


def weather_station() -> CircuitGraph:
    """ATmega328P with a BME280, a DS3231 and an OLED on one I2C bus; the firmware shows time and weather."""
    s = _Sheet("3.3")
    cpu = s.part(K.ATMEGA328P, (14, 22), firmware=str(_FIRMWARE / "weather_station.hex"))
    s.power(cpu)
    scl, sda = 26, 32
    sensor = s.part(K.BME280, (48, 13), temp_c="21.5", humidity="48")
    clock = s.part(K.DS3231, (48, 26), start="now")
    screen = s.part(K.OLED_128X64, (50, 38))
    for x, pin in ((scl, cpu["PC5"]), (sda, cpu["PC4"])):
        s.part(K.RESISTOR, (x, 6), 90, value="4.7k")
        s.rail((x, 4))
        s.c.add_wire_path([pin, (x, pin[1])])
        taps = sorted({pin[1], *(part["SCL" if x == scl else "SDA"][1] for part in (sensor, clock, screen))})
        s.c.add_wire_path([(x, 8), *((x, y) for y in taps)])
    for pins in (sensor, clock, screen):
        s.c.add_wire_path([(scl, pins["SCL"][1]), pins["SCL"]])
        s.c.add_wire_path([(sda, pins["SDA"][1]), pins["SDA"]])
    for pins in (sensor, clock):
        s.power(pins)
    x, y = screen["VCC"]
    s.c.add_wire_path([(x, y), (x - 4, y)])
    s.rail((x - 4, y))
    x, y = screen["GND"]
    s.c.add_wire_path([(x, y), (x - 2, y), (x - 2, y + 1)])
    s.ground((x - 2, y + 1))
    return s.done("Double-click the BME280 while it runs and change the weather. Place a voltage probe on SCL to see the bus.")


def signal_generator() -> CircuitGraph:
    """Potentiometer, MCP3008, AD9833 and MAX7219 on SPI: turn the potentiometer to change the frequency."""
    s = _Sheet("5")
    cpu = s.part(K.ATMEGA328P, (16, 20), firmware=str(_FIRMWARE / "signal_generator.hex"))
    s.power(cpu)
    for pin, name in (("PB3", "MOSI"), ("PB4", "MISO"), ("PB5", "SCK")):
        s.net(name, cpu[pin], -4)
    for pin, name in (("PD5", "CS_ADC"), ("PD6", "CS_DDS"), ("PD7", "CS_LED")):
        s.net(name, cpu[pin], 2)
    adc = s.part(K.MCP3008, (44, 14))
    s.power(adc)
    s.c.add_wire_path([adc["VREF"], (adc["VREF"][0] - 2, adc["VREF"][1]), (adc["VCC"][0] - 2, adc["VCC"][1])])
    for pin, name in (("CLK", "SCK"), ("DOUT", "MISO"), ("DIN", "MOSI"), ("CS", "CS_ADC")):
        s.net(name, adc[pin], -4)
    knob = s.part(K.POTENTIOMETER, (56, 11), value="10k", alpha=0.45)
    s.rail(knob["A"])
    s.ground(knob["B"])
    x, y = adc["CH0"]
    wiper = knob["W"]
    s.c.add_wire_path([(x, y), (x + 2, y), (x + 2, 15), (wiper[0], 15), wiper] if wiper[0] > 56 else [(x, y), wiper])
    dds = s.part(K.AD9833, (44, 34))
    s.power(dds)
    for pin, name in (("FSYNC", "CS_DDS"), ("SCLK", "SCK"), ("SDATA", "MOSI")):
        s.net(name, dds[pin], -4)
    x, y = dds["VOUT"]
    s.c.add_wire_path([(x, y), (x + 6, y)])
    s.part(K.RESISTOR, (x + 6, y + 2), 90, value="10k")
    s.ground((x + 6, y + 4))
    s.c.add_probe((x + 3, y), "OUT")
    led = s.part(K.MAX7219, (70, 34))
    s.power(led)
    for pin, name in (("DIN", "MOSI"), ("CS", "CS_LED"), ("CLK", "SCK")):
        s.net(name, led[pin], -3)
    return s.done("Run, then turn the potentiometer: the AD9833 follows, and the MAX7219 shows the frequency in Hz.")


def lcd_thermometer() -> CircuitGraph:
    """DS18B20 and HC-SR04 with a character display on four data lines."""
    s = _Sheet("5")
    cpu = s.part(K.ATMEGA328P, (16, 32), firmware=str(_FIRMWARE / "thermometer.hex"))
    s.power(cpu)
    for pin, name in (("PB0", "RS"), ("PB1", "RW"), ("PB2", "E"), ("PC0", "D4"), ("PC1", "D5"), ("PC2", "D6")):
        s.net(name, cpu[pin], -4)
    for pin, name in (("PC3", "D7"), ("PD5", "TRIG"), ("PD6", "ECHO")):
        s.net(name, cpu[pin], 3)
    lcd = s.part(K.HD44780, (46, 8))
    x, y = lcd["GND"]
    s.ground((x, y + 1))
    s.c.add_wire_path([(x, y), (x, y + 1)])
    x, y = lcd["VCC"]
    s.c.add_wire_path([(x, y), (x, y + 4), (x - 4, y + 4), (x - 4, y + 3)])
    s.rail((x - 4, y + 3))
    for n, name in enumerate(("RS", "RW", "E", "D4", "D5", "D6", "D7")):
        x, y = lcd[name]
        s.c.add_wire_path([(x, y), (x, y + 2 + 2 * (n % 2))])
        s.c.add_component(K.NET_LABEL, (x, y + 2 + 2 * (n % 2)), params={"label": name})
    probe = s.part(K.DS18B20, (44, 28), temp_c="36.6")
    s.power(probe)
    x, y = cpu["PD2"]
    s.c.add_wire_path([(x, y), (30, y), (30, probe["DQ"][1]), probe["DQ"]])
    s.part(K.RESISTOR, (30, 24), 90, value="4.7k")
    s.rail((30, 22))
    s.c.add_wire_path([(30, 26), (30, probe["DQ"][1])])
    sonar = s.part(K.HC_SR04, (62, 30), distance_cm="42")
    s.power(sonar)
    s.net("TRIG", sonar["TRIG"], -3)
    s.net("ECHO", sonar["ECHO"], -3)
    return s.done("Double-click the DS18B20 or the HC-SR04 while it runs and change the temperature or the distance.")


def colour_mixer() -> CircuitGraph:
    """Rotary encoder, ST7735 colour display and a strip of WS2812B LEDs."""
    s = _Sheet("5")
    cpu = s.part(K.ATMEGA328P, (16, 22), firmware=str(_FIRMWARE / "colour_mixer.hex"))
    s.power(cpu)
    for pin, name in (("PB0", "RST"), ("PB1", "DC"), ("PB2", "CS"), ("PB3", "MOSI"), ("PB5", "SCK")):
        s.net(name, cpu[pin], -4)
    for pin, name in (("PD2", "CLK"), ("PD3", "DT"), ("PD4", "SW"), ("PD6", "LEDS")):
        s.net(name, cpu[pin], 3)
    screen = s.part(K.ST7735, (46, 14))
    s.power(screen)
    for pin, name in (("CS", "CS"), ("RST", "RST"), ("DC", "DC"), ("SDA", "MOSI"), ("SCK", "SCK")):
        s.net(name, screen[pin], -3)
    knob = s.part(K.ROTARY_ENCODER, (46, 34))
    s.power(knob)
    for name in ("CLK", "DT", "SW"):
        s.net(name, knob[name], -3)
    strip = s.part(K.WS2812, (64, 34), count="16")
    s.power(strip)
    s.net("LEDS", strip["DIN"], -3)
    return s.done("Run, then turn the mouse wheel over the encoder: display and LEDs take the colour. A click on it makes a rainbow.")


def tiny85_fade() -> CircuitGraph:
    """ATtiny85: a PWM fades an LED, a potentiometer on the ADC sets the speed."""
    s = _Sheet("5")
    cpu = s.part(K.ATTINY85, (20, 18), pwm="average", firmware=str(_FIRMWARE / "tiny85_fade.hex"))
    s.power(cpu)
    s.net("LED", cpu["PB0"], -4)
    s.net("KNOB", cpu["PB3"], 4)
    resistor = s.part(K.RESISTOR, (40, 14), value="330")
    s.net("LED", resistor["A"], -2)
    lamp = s.part(K.LED, (48, 14))
    s.c.add_wire_path([resistor["B"], lamp["A"]])
    s.ground(lamp["K"])
    knob = s.part(K.POTENTIOMETER, (44, 26), value="10k", alpha=0.3)
    s.rail(knob["A"])
    s.ground(knob["B"])
    s.net("KNOB", knob["W"], 2)
    return s.done("Run, then turn the potentiometer: the LED fades faster or slower.")


def mega8_voltmeter() -> CircuitGraph:
    """ATmega8: the voltage of a potentiometer on the ADC, to a terminal and to the brightness of an LED."""
    s = _Sheet("5")
    cpu = s.part(K.ATMEGA328P, (16, 24), chip="ATmega8", pwm="average", firmware=str(_FIRMWARE / "mega8_voltmeter.hex"))
    s.power(cpu)
    s.net("KNOB", cpu["PC0"], -4)
    s.net("LED", cpu["PB1"], -4)
    s.net("TXD", cpu["PD1"], 3)
    resistor = s.part(K.RESISTOR, (42, 12), value="330")
    s.net("LED", resistor["A"], -2)
    lamp = s.part(K.LED, (50, 12))
    s.c.add_wire_path([resistor["B"], lamp["A"]])
    s.ground(lamp["K"])
    knob = s.part(K.POTENTIOMETER, (44, 24), value="10k", alpha=0.66)
    s.rail(knob["A"])
    s.ground(knob["B"])
    s.net("KNOB", knob["W"], 2)
    terminal = s.part(K.VIRTUAL_TERMINAL, (46, 36))
    s.net("TXD", terminal["RX"], -3)
    return s.done("Run, open the Virtual Terminal and turn the potentiometer.")


def u4_fade() -> CircuitGraph:
    """ATmega32U4 without its USB: Timer3 fades an LED, USART1 reports."""
    s = _Sheet("5")
    cpu = s.part(K.ATMEGA32U4, (18, 24), firmware=str(_FIRMWARE / "u4_fade.hex"))
    s.power(cpu)
    s.net("LED", cpu["PC6"], -4)
    s.net("TXD", cpu["PD3"], 3)
    resistor = s.part(K.RESISTOR, (42, 16), value="330")
    s.net("LED", resistor["A"], -2)
    lamp = s.part(K.LED, (50, 16))
    s.c.add_wire_path([resistor["B"], lamp["A"]])
    s.ground(lamp["K"])
    terminal = s.part(K.VIRTUAL_TERMINAL, (46, 30))
    s.net("TXD", terminal["RX"], -3)
    return s.done("Run and open the Virtual Terminal. The USB of the chip is not simulated: the text goes to TXD1.")


PERIPHERAL_DEMOS = {
    "ATmega328P Weather Station (I2C: BME280, DS3231, OLED)": weather_station,
    "ATmega328P Signal Generator (SPI: MCP3008, AD9833, MAX7219)": signal_generator,
    "ATmega328P LCD Thermometer (HD44780, DS18B20, HC-SR04)": lcd_thermometer,
    "ATmega328P Colour Mixer (ST7735 TFT, WS2812B, encoder)": colour_mixer,
    "ATtiny85 LED Fade (PWM, ADC)": tiny85_fade,
    "ATmega8 Voltmeter (ADC, USART, PWM)": mega8_voltmeter,
    "ATmega32U4 Fade (Timer3, USART1)": u4_fade,
}

__all__ = ["PERIPHERAL_DEMOS", "colour_mixer", "lcd_thermometer", "mega8_voltmeter", "signal_generator", "tiny85_fade", "u4_fade", "weather_station"]