"""Clean-room Environmental, Thermal, Thermocouple, Ultrasonic, and Capacitive Touch Sensors."""

from __future__ import annotations

import struct

from .buses import I2CDevice, OneWireDevice, SPIDevice, crc8_maxim


class BME280(I2CDevice):
    """Bosch BME280/BMP280 I2C environmental sensor with calibration ROM (dig_T/P/H) and raw registers."""

    DEFAULT_ADDR = 0x76

    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25,
                 humidity_pct: float = 45.0, chip_id: int = 0x60) -> None:
        self.temp_c = temp_c
        self.pressure_hpa = pressure_hpa
        self.humidity_pct = humidity_pct
        self.chip_id = chip_id
        self.ctrl_hum = 0x01
        self.ctrl_meas = 0x27
        self.config = 0x00
        self.ptr = 0xD0
        # Standard Bosch datasheet example calibration coefficients (0x88..0xA1 & 0xE1..0xE7)
        self._cal88 = struct.pack(
            "<HhhHhhhhhhhhBB",
            27504, 26435, -1000,
            36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000,
            0, 75,
        )
        self._cale1 = struct.pack("<hBbbbB", 365, 0, 0, 0, 0, 30)

    def _reg_byte(self, reg: int) -> int:
        if 0x88 <= reg < 0x88 + len(self._cal88):
            return self._cal88[reg - 0x88]
        if 0xE1 <= reg < 0xE1 + len(self._cale1):
            return self._cale1[reg - 0xE1]
        t_raw = max(0, min(0xFFFFF, int(round((self.temp_c + 40.0) * 5120.0))))
        p_raw = max(0, min(0xFFFFF, int(round(self.pressure_hpa * 256.0))))
        h_raw = max(0, min(0xFFFF, int(round(self.humidity_pct * 512.0))))
        return {
            0xD0: self.chip_id, 0xF2: self.ctrl_hum, 0xF3: 0x00, 0xF4: self.ctrl_meas, 0xF5: self.config,
            0xF7: (p_raw >> 12) & 0xFF, 0xF8: (p_raw >> 4) & 0xFF, 0xF9: (p_raw & 0xF) << 4,
            0xFA: (t_raw >> 12) & 0xFF, 0xFB: (t_raw >> 4) & 0xFF, 0xFC: (t_raw & 0xF) << 4,
            0xFD: (h_raw >> 8) & 0xFF, 0xFE: h_raw & 0xFF,
        }.get(reg, 0x00)

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        if len(data) >= 2:
            r, v = data[0], data[1]
            if r == 0xF2:
                self.ctrl_hum = v
            elif r == 0xF4:
                self.ctrl_meas = v
            elif r == 0xF5:
                self.config = v

    def i2c_read(self, count: int) -> bytes:
        out = bytes(self._reg_byte((self.ptr + i) & 0xFF) for i in range(count))
        self.ptr = (self.ptr + count) & 0xFF
        return out


class BMP280(BME280):
    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25) -> None:
        super().__init__(temp_c=temp_c, pressure_hpa=pressure_hpa, humidity_pct=0.0, chip_id=0x58)


class BMP180(I2CDevice):
    """Bosch BMP180 I2C barometric pressure sensor (Chip ID 0x55)."""

    DEFAULT_ADDR = 0x77

    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25) -> None:
        self.temp_c = temp_c
        self.pressure_hpa = pressure_hpa
        self.ptr = 0xD0

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0]

    def i2c_read(self, count: int) -> bytes:
        if self.ptr == 0xD0:
            return bytes([0x55])[:count]
        raw = int(round(self.temp_c * 100.0)) & 0xFFFF
        return bytes([(raw >> 8) & 0xFF, raw & 0xFF])[:count]


class LM75(I2CDevice):
    """LM75A / LM75B I2C digital temperature sensor (0.125 C LSB, 11-bit)."""

    DEFAULT_ADDR = 0x48

    def __init__(self, temp_c: float = 25.0) -> None:
        self.temp_c = temp_c
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0] & 3

    def i2c_read(self, count: int) -> bytes:
        raw = (int(round(self.temp_c / 0.125)) << 5) & 0xFFFF
        return bytes([(raw >> 8) & 0xFF, raw & 0xFF])[:count]


class MCP9808(I2CDevice):
    """Microchip MCP9808 +/-0.25 C I2C temperature sensor (Mfg ID 0x0054, Dev ID 0x0400)."""

    DEFAULT_ADDR = 0x18

    def __init__(self, temp_c: float = 25.0) -> None:
        self.temp_c = temp_c
        self.ptr = 0x05

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0] & 0x0F

    def i2c_read(self, count: int) -> bytes:
        if self.ptr == 0x06:
            return bytes([0x00, 0x54])[:count]
        if self.ptr == 0x07:
            return bytes([0x04, 0x00])[:count]
        raw = int(round(self.temp_c * 16.0)) & 0x1FFF
        return bytes([(raw >> 8) & 0xFF, raw & 0xFF])[:count]


class DS18B20(OneWireDevice):
    """Maxim DS18B20 1-Wire digital thermometer (12-bit 0.0625 C/LSB + 9-byte scratchpad CRC-8)."""

    def __init__(self, temp_c: float = 25.0, serial: bytes = b"\x01\x02\x03\x04\x05\x06") -> None:
        self.temp_c = temp_c
        rom7 = b"\x28" + serial[:6].ljust(6, b"\x00")
        self.rom_id = rom7 + bytes([crc8_maxim(rom7)])
        self._latched_temp = temp_c
        self.th = 75
        self.tl = 0
        self.cfg = 0x7F  # 12-bit

    def ow_command(self, cmd: int, payload: bytes = b"") -> bytes:
        if cmd == 0x44:  # Convert T
            self._latched_temp = self.temp_c
            return b""
        if cmd == 0xBE:  # Read Scratchpad (9 bytes with CRC-8)
            raw = int(round(self._latched_temp * 16.0)) & 0xFFFF
            pad8 = bytes([raw & 0xFF, (raw >> 8) & 0xFF, self.th & 0xFF, self.tl & 0xFF,
                          self.cfg, 0xFF, 0x0C, 0x10])
            return pad8 + bytes([crc8_maxim(pad8)])
        return b""


class DHT22:
    """DHT11 / DHT22 single-wire humidity & temperature sensor (40-bit frame + 8-bit checksum)."""

    def __init__(self, temp_c: float = 25.0, humidity_pct: float = 50.0) -> None:
        self.temp_c = temp_c
        self.humidity_pct = humidity_pct

    def read_frame(self) -> bytes:
        rh = max(0, min(1000, int(round(self.humidity_pct * 10.0))))
        neg = self.temp_c < 0
        t = min(32767, int(round(abs(self.temp_c) * 10.0))) | (0x8000 if neg else 0)
        b0, b1 = (rh >> 8) & 0xFF, rh & 0xFF
        b2, b3 = (t >> 8) & 0xFF, t & 0xFF
        return bytes([b0, b1, b2, b3, (b0 + b1 + b2 + b3) & 0xFF])


class SHT31(I2CDevice):
    """Sensirion SHT31/SHT3x I2C temperature & humidity sensor with CRC-8."""

    DEFAULT_ADDR = 0x44

    def __init__(self, temp_c: float = 25.0, humidity_pct: float = 50.0) -> None:
        self.temp_c = temp_c
        self.humidity_pct = humidity_pct

    @staticmethod
    def _crc8_sht(data: bytes) -> int:
        crc = 0xFF
        for b in data:
            crc ^= b
            for _ in range(8):
                crc = ((crc << 1) ^ 0x31) & 0xFF if (crc & 0x80) else ((crc << 1) & 0xFF)
        return crc

    def i2c_write(self, data: bytes) -> None:
        pass

    def i2c_read(self, count: int) -> bytes:
        tr = max(0, min(65535, int(round(((self.temp_c + 45.0) / 175.0) * 65535.0))))
        hr = max(0, min(65535, int(round((self.humidity_pct / 100.0) * 65535.0))))
        tb = bytes([(tr >> 8) & 0xFF, tr & 0xFF])
        hb = bytes([(hr >> 8) & 0xFF, hr & 0xFF])
        return (tb + bytes([self._crc8_sht(tb)]) + hb + bytes([self._crc8_sht(hb)]))[:count]


class MAX31855(SPIDevice):
    """Maxim MAX31855 SPI cold-junction compensated K-type thermocouple converter (32-bit)."""

    def __init__(self, thermocouple_c: float = 150.0, internal_c: float = 25.0, fault: int = 0) -> None:
        self.thermocouple_c = thermocouple_c
        self.internal_c = internal_c
        self.fault = fault & 0x07

    def spi_transfer(self, tx: bytes) -> bytes:
        tc = int(round(self.thermocouple_c / 0.25)) & 0x3FFF
        cj = int(round(self.internal_c / 0.0625)) & 0x0FFF
        word = (tc << 18) | ((1 if self.fault else 0) << 16) | (cj << 4) | self.fault
        return struct.pack(">I", word)[:len(tx)]


class SRF04:
    """HC-SR04 / SRF04 ultrasonic rangefinder (echo pulse width = 2 * distance / speed_of_sound)."""

    def __init__(self, distance_cm: float = 100.0, speed_of_sound_m_s: float = 343.0) -> None:
        self.distance_cm = distance_cm
        self.speed_of_sound_m_s = speed_of_sound_m_s

    def trigger_echo_pulse_s(self) -> float:
        return (2.0 * (self.distance_cm / 100.0)) / self.speed_of_sound_m_s


class CAP1188(I2CDevice):
    """Microchip CAP1188 8-channel capacitive touch sensor (Product ID 0x50)."""

    DEFAULT_ADDR = 0x29

    def __init__(self) -> None:
        self.touched_mask = 0x00
        self.ptr = 0x03

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0]

    def i2c_read(self, count: int) -> bytes:
        val = {0x03: self.touched_mask & 0xFF, 0xFD: 0x50, 0xFE: 0x5D}.get(self.ptr, 0)
        return bytes([val])[:count]
