"""The peripheral parts with a behavioural model: pins, parameters and supply range.

Their behaviour is in `pyvsm.catalog` (what is inside) and `pyvsm.live.devices` (how it is wired).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .types import ComponentKind as K, Pin


@dataclass(frozen=True)
class Part:
    name: str                                   # as printed on the symbol
    title: str
    left: str                                   # pin names from top to bottom
    right: str = ""
    params: tuple = ()                          # (name, default, kind, label, choices)
    volts: tuple[float, float] = (2.7, 5.5)     # supply range
    load: float = 10e3                          # resistance that stands for the supply current
    category: str = "Data Converters"
    prefix: str = "U"
    screen: str = ""                            # draws its contents: oled, text, digits, bars, pixels, leds
    below: str = ""                             # pin names along the lower edge
    glass: tuple[int, int, str] | None = None   # of a display with pixels: size on the sheet, colour while it is dark
    reach: int = 0                              # distance of the pins on the right, if the symbol is wide

    def pins(self) -> tuple[Pin, ...]:
        if self.below:
            names = self.below.split()
            return tuple(Pin(name, (2 * i - len(names) + 1, 6)) for i, name in enumerate(names))
        left, right = self.left.split(), self.right.split()
        top = 1 - max(len(left), len(right))
        x = 6 if self.screen else 4
        return (*(Pin(name, (-x, top + 2 * i)) for i, name in enumerate(left)),
                *(Pin(name, (self.reach or x, top + 2 * i)) for i, name in enumerate(right)))


def _address(default: int, first: int, last: int) -> tuple:
    return ("address", f"0x{default:02X}", "choice", "I2C address", tuple(f"0x{a:02X}" for a in range(first, last + 1)))


def _number(name: str, default: str, label: str, positive: bool = False) -> tuple:
    return (name, default, "number", label, (), positive)


# 24Cxx: bytes, bytes of a page, address bytes
EEPROM_SIZES = {"24C01": (128, 8, 1), "24C02": (256, 8, 1), "24C04": (512, 16, 1), "24C08": (1024, 16, 1), "24C16": (2048, 16, 1),
                "24C32": (4096, 32, 2), "24C64": (8192, 32, 2), "24C128": (16384, 64, 2), "24C256": (32768, 64, 2),
                "24C512": (65536, 128, 2)}
SPI_EEPROMS = ("25LC010", "25LC020", "25LC040", "25LC080", "25LC160", "25LC320", "25LC640", "25LC128", "25LC256", "25LC512", "25LC1024")
_TEMP = _number("temp_c", "25", "Temperature (C)")
_HUMIDITY = _number("humidity", "50", "Relative humidity (%)")
_PRESSURE = _number("pressure_hpa", "1013.25", "Pressure (hPa)", True)
_IMAGE = ("image", "", "file", "Initial contents (binary file, optional; only read)")
_START = ("start", "2026-01-01 00:00:00", "time", "Time at the start (YYYY-MM-DD hh:mm:ss, or now)")
_BAUD = _number("baud", "9600", "Baud rate (bps)", True)
_R_AB = ("r_ab", "10k", "value", "End-to-end resistance (ohm)")
_I2C, _BUS = "VCC GND SCL SDA", "Clocks, Memory & I/O"
_SENSOR, _DISPLAY, _COMMS = "Sensors", "Active Indicators", "Communication"

PARTS: dict[K, Part] = {
    # Converters
    K.ADS1115: Part("ADS1115", "ADS1115 16-bit 4-channel ADC (I2C)", _I2C, "A0 A1 A2 A3", (_address(0x48, 0x48, 0x4B),), (2.0, 5.5), 33e3),
    K.ADS1015: Part("ADS1015", "ADS1015 12-bit 4-channel ADC (I2C)", _I2C, "A0 A1 A2 A3", (_address(0x48, 0x48, 0x4B),), (2.0, 5.5), 33e3),
    K.MCP3008: Part("MCP3008", "MCP3008 10-bit 8-channel ADC (SPI)", "VCC VREF GND CLK DOUT DIN CS", "CH0 CH1 CH2 CH3 CH4 CH5 CH6 CH7"),
    K.MCP3208: Part("MCP3208", "MCP3208 12-bit 8-channel ADC (SPI)", "VCC VREF GND CLK DOUT DIN CS", "CH0 CH1 CH2 CH3 CH4 CH5 CH6 CH7"),
    K.HX711: Part("HX711", "HX711 24-bit load-cell ADC", "VCC GND DT SCK", "A+ A- B+ B-",
                  (("rate", "10", "choice", "Conversions per second (RATE pin)", ("10", "80")),), (2.6, 5.5), 3300),
    K.MCP4725: Part("MCP4725", "MCP4725 12-bit DAC (I2C)", _I2C, "VOUT", (_address(0x60, 0x60, 0x67),), (2.7, 5.5), 24e3),
    K.MCP4728: Part("MCP4728", "MCP4728 12-bit 4-channel DAC (I2C)", _I2C, "VOUTA VOUTB VOUTC VOUTD", (_address(0x60, 0x60, 0x67),), (2.7, 5.5)),
    K.MCP4922: Part("MCP4922", "MCP4922 12-bit 2-channel DAC (SPI)", "VCC GND CS SCK SDI LDAC", "VREF VOUTA VOUTB"),
    K.AD9833: Part("AD9833", "AD9833 waveform generator, DDS (SPI)", "VCC GND FSYNC SCLK SDATA", "VOUT",
                   (_number("mclk_hz", "25e6", "Master clock (Hz)", True),), (2.3, 5.5), 1000),
    K.AD5241: Part("AD5241", "AD5241 256-step digital potentiometer (I2C)", _I2C, "A W B", (_address(0x2C, 0x2C, 0x2F), _R_AB), (2.7, 5.5), 100e3),
    K.MCP41010: Part("MCP41010", "MCP41010 256-step digital potentiometer (SPI)", "VCC GND CS SCK SI", "A W B", (_R_AB,), (2.7, 5.5), 100e3),
    K.INA219: Part("INA219", "INA219 current and power monitor (I2C, external shunt)", _I2C, "IN+ IN-", (_address(0x40, 0x40, 0x4F),), (3.0, 5.5), 5e3),
    K.INA260: Part("INA260", "INA260 current and power monitor (I2C, 2 mOhm inside)", _I2C, "IN+ IN-", (_address(0x40, 0x40, 0x4F),), (2.7, 5.5)),
    K.PAC1921: Part("PAC1921", "PAC1921 power monitor (I2C, external shunt)", _I2C, "SENSE+ SENSE-", (_address(0x4C, 0x48, 0x4F),), (3.0, 5.5)),
    # Sensors
    K.BME280: Part("BME280", "BME280 temperature, humidity and pressure sensor (I2C)", _I2C, "",
                   (_address(0x76, 0x76, 0x77), _TEMP, _HUMIDITY, _PRESSURE), (1.7, 3.6), category=_SENSOR),
    K.BMP280: Part("BMP280", "BMP280 temperature and pressure sensor (I2C)", _I2C, "", (_address(0x76, 0x76, 0x77), _TEMP, _PRESSURE), (1.7, 3.6), category=_SENSOR),
    K.BMP180: Part("BMP180", "BMP180 temperature and pressure sensor (I2C)", _I2C, "", (_TEMP, _PRESSURE), (1.8, 3.6), category=_SENSOR),
    K.LM75: Part("LM75", "LM75 temperature sensor and thermostat (I2C)", _I2C, "OS", (_address(0x48, 0x48, 0x4F), _TEMP), (2.8, 5.5), category=_SENSOR),
    K.MCP9808: Part("MCP9808", "MCP9808 temperature sensor (I2C)", _I2C, "", (_address(0x18, 0x18, 0x1F), _TEMP), (2.7, 5.5), category=_SENSOR),
    K.DS18B20: Part("DS18B20", "DS18B20 temperature sensor (1-Wire)", "VCC DQ GND", "",
                    (_TEMP, ("serial", "010203040506", "hex", "Serial number (12 hex digits)")), (3.0, 5.5), category=_SENSOR),
    K.DHT22: Part("DHT", "DHT22 / DHT11 humidity and temperature sensor", "VCC DATA GND", "",
                  (("model", "DHT22", "choice", "Type", ("DHT22", "DHT11")), _TEMP, _HUMIDITY), (3.0, 5.5), category=_SENSOR),
    K.SHT31: Part("SHT31", "SHT31 humidity and temperature sensor (I2C)", _I2C, "", (_address(0x44, 0x44, 0x45), _TEMP, _HUMIDITY), (2.15, 5.5), category=_SENSOR),
    K.MAX31855: Part("MAX31855", "MAX31855 K-type thermocouple converter (SPI)", "VCC GND SCK SO CS", "",
                     (_number("thermocouple_c", "150", "Temperature at the thermocouple (C)"), _number("internal_c", "25", "Temperature of the chip (C)"),
                      ("fault", "none", "choice", "Fault", ("none", "open", "short to GND", "short to VCC"))), (3.0, 3.6), 3600, category=_SENSOR),
    K.HC_SR04: Part("HC-SR04", "HC-SR04 / SRF04 ultrasonic distance sensor", "VCC TRIG ECHO GND", "",
                    (_number("distance_cm", "100", "Distance (cm)", True),), (4.5, 5.5), 2500, category=_SENSOR),
    K.CAP1188: Part("CAP1188", "CAP1188 8-channel touch sensor (I2C)", _I2C, "ALERT",
                    (_address(0x29, 0x28, 0x2D), ("touched", "none", "pads", "Touched pads (such as 1,3; or none)")), (3.0, 3.6), category=_SENSOR),
    # Clocks, memory, I/O
    K.DS1307: Part("DS1307", "DS1307 real-time clock (I2C)", _I2C, "SQW", (_START,), (4.5, 5.5), 4e3, category=_BUS),
    K.DS3231: Part("DS3231", "DS3231 real-time clock with thermometer (I2C)", _I2C, "SQW", (_START, _TEMP), (2.3, 5.5), 20e3, category=_BUS),
    K.PCF8563: Part("PCF8563", "PCF8563 real-time clock (I2C)", _I2C, "", (_START,), (1.8, 5.5), 100e3, category=_BUS),
    K.EEPROM_24C256: Part("24C256", "24Cxx EEPROM (I2C)", _I2C, "WP",
                          (("chip", "24C256", "choice", "Chip", tuple(EEPROM_SIZES)), _address(0x50, 0x50, 0x57), _IMAGE), (1.8, 5.5), category=_BUS),
    K.W25Q32: Part("W25Q32", "W25Q32 4 MB flash memory (SPI)", "VCC GND CS CLK DI DO", "", (_IMAGE,), (2.7, 3.6), 3300, category=_BUS),
    K.SD_CARD: Part("SD CARD", "SD card (SPI mode)", "VCC GND CS CLK DI DO", "",
                    (("image", "", "file", "Card image (optional; only read). Without one: empty FAT16, 32 MB"),), (2.7, 3.6), 3300, category=_BUS),
    K.MCP23017: Part("MCP23017", "MCP23017 16-bit I/O expander (I2C)", "VCC GND SCL SDA INTA INTB " + " ".join(f"GPB{i}" for i in range(8)),
                     " ".join(f"GPA{i}" for i in range(8)), (_address(0x20, 0x20, 0x27),), (1.8, 5.5), category=_BUS),
    K.PCF8574: Part("PCF8574", "PCF8574 8-bit I/O expander (I2C)", "VCC GND SCL SDA INT", " ".join(f"P{i}" for i in range(8)),
                    (("address", "0x27", "choice", "I2C address (0x38 and up: PCF8574A)",
                      tuple(f"0x{a:02X}" for a in (*range(0x20, 0x28), *range(0x38, 0x40)))),), (2.5, 6.0), category=_BUS),
    K.PCA9685: Part("PCA9685", "PCA9685 16-channel PWM and servo driver (I2C)", "VCC GND SCL SDA OE " + " ".join(f"LED{i}" for i in range(8, 16)),
                    " ".join(f"LED{i}" for i in range(8)), (_address(0x40, 0x40, 0x7F),), (2.3, 5.5), category=_BUS),
    # Displays
    K.MAX7219: Part("MAX7219", "MAX7219 LED display, 8 digits or 8x8 matrix (SPI)", "VCC GND DIN CS CLK DOUT", "",
                    (("display", "digits", "choice", "Connected LEDs", ("digits", "matrix")),), (4.0, 5.5), 500, _DISPLAY, "DISP", "digits"),
    K.TM1637: Part("TM1637", "TM1637 seven-segment display", "VCC GND CLK DIO", "",
                   (("digits", "4", "choice", "Number of digits", ("4", "6")),), (3.3, 5.5), 1000, _DISPLAY, "DISP", "digits"),
    K.HD44780: Part("HD44780", "Character LCD HD44780 / LM016L (4 or 8 data lines)", "", "",
                    (("size", "16x2", "choice", "Columns x rows", ("16x1", "16x2", "20x2", "20x4", "40x2")),), (2.7, 5.5), 3000, _DISPLAY, "LCD", "text",
                    "GND VCC RS RW E D0 D1 D2 D3 D4 D5 D6 D7"),
    # Communication
    K.GPS: Part("GPS", "GPS receiver (NMEA 0183 over a serial line)", "VCC GND TXD", "",
                (_number("latitude", "52.2215", "Latitude (degrees, north positive)"), _number("longitude", "6.8937", "Longitude (degrees, east positive)"),
                 _number("altitude", "42", "Altitude (m)"), _number("speed", "0", "Speed (knots)"), _number("course", "0", "Course (degrees)"),
                 _number("satellites", "8", "Satellites; 0: no fix"), _BAUD, _START), (3.0, 5.5), 150, _COMMS),
    K.RFID: Part("RFID", "RFID reader 125 kHz (serial line)", "VCC GND TXD", "",
                 (("tag", "none", "hex", "Number of the tag in range (10 hex digits, or none)"), _BAUD), (4.5, 5.5), 100, _COMMS),
    K.DMX512: Part("DMX512", "DMX512 receiver, 8 channels shown (logic level input)", "VCC GND RXD", "",
                   (_number("first", "1", "First channel shown (1..505)", True),), (3.0, 5.5), 1000, _COMMS, "DMX", "bars"),
    K.MCP2515: Part("MCP2515", "MCP2515 CAN controller with transceiver (SPI)", "VCC GND CS SCK SI SO INT", "CANH CANL",
                    (("osc_hz", "16e6", "number", "Crystal (Hz)", (), True),), (2.7, 5.5), 500, _COMMS),
    # Graphic displays
    K.KS0108: Part("KS0108", "KS0108 128x64 graphic LCD (parallel)", "VCC GND RS RW E CS1 CS2 RST", "D0 D1 D2 D3 D4 D5 D6 D7",
                   (("select", "high", "choice", "CS1 and CS2 are active", ("high", "low")),), (4.5, 5.5), 1000, _DISPLAY, "LCD", "pixels",
                   glass=(192, 96, "#5f7a33"), reach=10),
    K.PCD8544: Part("PCD8544", "PCD8544 84x48 LCD, Nokia 5110 (SPI)", "VCC GND RST CE DC DIN CLK", "", (), (2.7, 3.6), 10e3, _DISPLAY, "LCD", "pixels",
                    glass=(189, 108, "#8b998b")),
    K.ST7735: Part("ST7735", "ST7735 128x160 colour TFT display (SPI)", "VCC GND CS RST DC SDA SCK", "",
                   (("offset", "0,0", "choice", "First column and line of the glass in the memory", ("0,0", "2,1")),), (2.7, 5.5), 100, _DISPLAY, "TFT", "pixels",
                   glass=(192, 240, "#0a0a0c")),
    K.ILI9341: Part("ILI9341", "ILI9341 240x320 colour TFT display (SPI)", "VCC GND CS RST DC SDI SCK SDO", "", (), (2.7, 5.5), 60, _DISPLAY, "TFT", "pixels",
                    glass=(240, 320, "#0a0a0c")),
    K.WS2812: Part("WS2812B", "WS2812B addressable RGB LEDs (NeoPixel), strip or matrix", "VCC GND DIN", "DOUT",
                   (_number("count", "8", "Number of LEDs (1..256)", True), _number("columns", "8", "LEDs in a row of the drawing", True)),
                   (3.5, 5.5), 1000, _DISPLAY, "LED", "leds", reach=9),
    # More memories, clocks and I/O
    K.MCP23S17: Part("MCP23S17", "MCP23S17 16-bit I/O expander (SPI)", "VCC GND CS SCK SI SO INTA INTB " + " ".join(f"GPB{i}" for i in range(8)),
                     " ".join(f"GPA{i}" for i in range(8)), (("hardware_address", "0", "choice", "Address pins A2..A0", tuple("01234567")),),
                     (1.8, 5.5), category=_BUS),
    K.MCP23008: Part("MCP23008", "MCP23008 8-bit I/O expander (I2C)", "VCC GND SCL SDA INT", " ".join(f"GP{i}" for i in range(8)),
                     (_address(0x20, 0x20, 0x27),), (1.8, 5.5), category=_BUS),
    K.PCF8575: Part("PCF8575", "PCF8575 16-bit I/O expander (I2C)", "VCC GND SCL SDA INT " + " ".join(f"P1{i}" for i in range(8)),
                    " ".join(f"P0{i}" for i in range(8)), (_address(0x20, 0x20, 0x27),), (2.5, 5.5), category=_BUS),
    K.EEPROM_25LC: Part("25LC256", "25LCxx EEPROM (SPI)", "VCC GND CS SCK SI SO", "", (("chip", "25LC256", "choice", "Chip", SPI_EEPROMS), _IMAGE),
                        (2.5, 5.5), category=_BUS),
    K.SRAM_23LC1024: Part("23LC1024", "23LC1024 128 KB RAM (SPI)", "VCC GND CS SCK SI SO", "", (), (2.5, 5.5), category=_BUS),
    K.DS1302: Part("DS1302", "DS1302 real-time clock (three wires)", "VCC GND CE SCLK IO", "", (_START,), (2.0, 5.5), 50e3, category=_BUS),
    K.PCF8591: Part("PCF8591", "PCF8591 8-bit 4-channel ADC and DAC (I2C)", _I2C + " VREF AGND", "AIN0 AIN1 AIN2 AIN3 AOUT",
                    (_address(0x48, 0x48, 0x4F),), (2.5, 6.0)),
    # More sensors and controls
    K.TMP102: Part("TMP102", "TMP102 temperature sensor (I2C)", _I2C, "ALERT", (_address(0x48, 0x48, 0x4B), _TEMP), (1.4, 3.6), 300e3, category=_SENSOR),
    K.BH1750: Part("BH1750", "BH1750 light sensor (I2C)", _I2C, "", (_address(0x23, 0x23, 0x23)[:4] + (("0x23", "0x5C"),), _number("lux", "100", "Light (lux)")),
                   (2.4, 3.6), 25e3, category=_SENSOR),
    K.MPU6050: Part("MPU6050", "MPU-6050 accelerometer and gyroscope (I2C)", _I2C, "INT",
                    (_address(0x68, 0x68, 0x69), _number("ax", "0", "Acceleration X (g)"), _number("ay", "0", "Acceleration Y (g)"),
                     _number("az", "1", "Acceleration Z (g)"), _number("gx", "0", "Rotation X (degrees/s)"), _number("gy", "0", "Rotation Y (degrees/s)"),
                     _number("gz", "0", "Rotation Z (degrees/s)"), _TEMP), (2.3, 3.5), 900, category=_SENSOR),
    K.PIR_SENSOR: Part("HC-SR501", "HC-SR501 motion sensor (PIR)", "VCC OUT GND", "",
                       (("motion", False, "bool", "Something moves"), _number("hold_s", "2.5", "Output stays on for (s)", True)), (4.5, 20.0), 100e3, category=_SENSOR),
    K.ROTARY_ENCODER: Part("ENCODER", "Rotary encoder with push button (KY-040)", "CLK DT SW VCC GND", "",
                           (_number("position", "0", "Position (detents, clockwise positive)"), ("pressed", False, "bool", "Pressed"),
                            _number("speed", "20", "Speed of turning (detents/s)", True)), (2.0, 5.5), 100e3, category="Passives", prefix="RE"),
    K.JOYSTICK: Part("JOYSTICK", "Joystick, two axes and push button (KY-023)", "GND VCC VRX VRY SW", "",
                     (_number("x", "0", "X (-100..100 %)"), _number("y", "0", "Y (-100..100 %)"), ("pressed", False, "bool", "Pressed")),
                     (2.0, 5.5), 5e3, category="Passives", prefix="JS"),
}
# The graphic OLED existed as a drawing before it had a model; it keeps its place in the catalog.
OLED = Part("SSD1306", "SSD1306 128x64 graphic OLED display (I2C)", "SCL SDA VCC GND", "", (_address(0x3C, 0x3C, 0x3D),), (3.0, 5.5), 250, _DISPLAY, "OLED", "oled")

DEVICE_KINDS = frozenset(PARTS) | {K.OLED_128X64}


def part_of(kind: K) -> Part:
    return OLED if kind == K.OLED_128X64 else PARTS[kind]


# Parameters with a form of their own; each raises ValueError with a text for the user.
def parse_time(text) -> datetime:
    if str(text).strip().lower() == "now":
        return datetime.now().replace(microsecond=0)
    try:
        when = datetime.fromisoformat(str(text).strip())
    except ValueError:
        raise ValueError("write the time as 2026-01-31 12:00:00, or now") from None
    if not 2000 <= when.year <= 2099:
        raise ValueError("the clocks count from 2000 to 2099")
    return when.replace(tzinfo=None, microsecond=0)


def parse_hex(text) -> bytes:
    """Empty for "none"."""
    if str(text).strip().lower() == "none":
        return b""
    try:
        return bytes.fromhex(str(text))
    except ValueError:
        raise ValueError("write pairs of hex digits, or none") from None


def parse_pads(text) -> int:
    """A bit mask of the pads 1..8."""
    mask = 0
    for word in str(text).lower().replace(",", " ").split():
        if word != "none":
            if word not in tuple("12345678"):
                raise ValueError("write pad numbers from 1 to 8 with commas, or none")
            mask |= 1 << int(word) - 1
    return mask
