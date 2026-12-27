"""Unified clean-room behavioral IC, bus, sensor, display, and storage catalog."""

from .buses import (CANBus, CANFrame, I2CBus, I2CDevice, LINBus, LINFrame, OneWireBus,
                    OneWireDevice, SPIBus, SPIDevice, crc8_maxim, lin_checksum)
from .clocks_gpio_displays import (DS1307, DS3231, HD44780, MAX7219, MCP23017, PCA9685, PCF8563,
                                   PCF8574, SSD1306, TM1637)
from .converters import (AD5241, AD9833, ADS1015, ADS1115, HX711, INA219, INA260, MCP3008, MCP3208,
                         MCP41010, MCP4725, MCP4728, MCP4922, PAC1921)
from .sensors import (BME280, BMP180, BMP280, CAP1188, DHT22, DS18B20, LM75, MAX31855, MCP9808,
                      SHT31, SRF04)
from .storage_comms import (DMX512Universe, EEPROM24C256, MCP2515, RFIDReader, SDCardMMC,
                            SPIFlashW25Q, VirtualGPS)

CATALOG_REGISTRY = {
    # Converters, DDS, Digipots, Power Monitors
    "ADS1115": ADS1115, "ADS1015": ADS1015, "MCP3008": MCP3008, "MCP3208": MCP3208,
    "HX711": HX711, "MCP4725": MCP4725, "MCP4728": MCP4728, "MCP4922": MCP4922,
    "AD9833": AD9833, "AD5241": AD5241, "AD5242": AD5241, "MCP41010": MCP41010,
    "INA219": INA219, "INA260": INA260, "PAC1921": PAC1921,
    # Environmental, Thermal, Range & Touch Sensors
    "BME280": BME280, "BMP280": BMP280, "BMP180": BMP180, "LM75": LM75, "LM75A": LM75,
    "MCP9808": MCP9808, "DS18B20": DS18B20, "DS1820": DS18B20, "DHT22": DHT22, "DHT11": DHT22,
    "SHT31": SHT31, "SHT21": SHT31, "MAX31855": MAX31855, "SRF04": SRF04, "HCSR04": SRF04,
    "CAP1188": CAP1188,
    # Clocks, GPIO Expanders, PWM & Display Controllers
    "DS1307": DS1307, "DS3231": DS3231, "DS3232": DS3231, "PCF8563": PCF8563,
    "MCP23017": MCP23017, "PCF8574": PCF8574, "PCA9685": PCA9685, "MAX7219": MAX7219,
    "TM1637": TM1637, "HD44780": HD44780, "LM016L": HD44780, "SSD1306": SSD1306,
    # Storage & Comms
    "24C256": EEPROM24C256, "EEPROM24C256": EEPROM24C256, "W25Q32": SPIFlashW25Q,
    "SDCARD": SDCardMMC, "MMC": SDCardMMC, "VGPS": VirtualGPS, "GPS": VirtualGPS,
    "RFID": RFIDReader, "DMX512": DMX512Universe, "MCP2515": MCP2515,
}

__all__ = [
    "CATALOG_REGISTRY", "I2CBus", "I2CDevice", "SPIBus", "SPIDevice", "OneWireBus", "OneWireDevice",
    "CANBus", "CANFrame", "LINBus", "LINFrame", "crc8_maxim", "lin_checksum",
    "ADS1115", "ADS1015", "MCP3008", "MCP3208", "HX711", "MCP4725", "MCP4728", "MCP4922",
    "AD9833", "AD5241", "MCP41010", "INA219", "INA260", "PAC1921",
    "BME280", "BMP280", "BMP180", "LM75", "MCP9808", "DS18B20", "DHT22", "SHT31", "MAX31855",
    "SRF04", "CAP1188", "DS1307", "DS3231", "PCF8563", "MCP23017", "PCF8574", "PCA9685",
    "MAX7219", "TM1637", "HD44780", "SSD1306", "EEPROM24C256", "SPIFlashW25Q", "SDCardMMC",
    "VirtualGPS", "RFIDReader", "DMX512Universe", "MCP2515",
]
