"""Models of temperature, humidity, pressure, distance and touch sensors, after their datasheets.

A sensor with calibration data computes the raw values that the manufacturer's compensation
formulas turn back into the set temperature, pressure and humidity.
"""

from __future__ import annotations

import struct

from .buses import I2CDevice, OneWireDevice, ReplyDevice, SPIDevice, crc8_maxim


def _invert(function, target: float, top: int, rising: bool = True) -> int:
    """The integer 0..top whose value of a monotonic function is nearest to `target`."""
    low, high = 0, top
    while high - low > 1:
        middle = (low + high) // 2
        if (function(middle) < target) == rising:
            low = middle
        else:
            high = middle
    return min((low, high), key=lambda raw: abs(function(raw) - target))


class BME280(I2CDevice):
    """Bosch BME280 / BMP280 I2C environmental sensor. Filter and standby time are not modelled."""

    DEFAULT_ADDR = 0x76
    T1, T2, T3 = 27504, 26435, -1000                        # calibration of the example in the datasheet
    P = (36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000)
    H1, H2, H3, H4, H5, H6 = 75, 365, 0, 309, 50, 30

    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25,
                 humidity_pct: float = 45.0, chip_id: int = 0x60) -> None:
        self.temp_c = temp_c
        self.pressure_hpa = pressure_hpa
        self.humidity_pct = humidity_pct
        self.chip_id = chip_id
        self._cal88 = struct.pack("<HhhHhhhhhhhhBB", self.T1, self.T2, self.T3, *self.P, 0, self.H1)
        self._cale1 = struct.pack("<hBBBBb", self.H2, self.H3, self.H4 >> 4, self.H4 & 15 | (self.H5 & 15) << 4, self.H5 >> 4, self.H6)
        self._reset()

    def _reset(self) -> None:
        self.ctrl_hum = self.ctrl_meas = self.config = self._osrs_h = 0
        self.ptr = 0xD0
        self.busy_until = -1.0
        self.data = bytes((0x80, 0, 0, 0x80, 0, 0, 0x80, 0))    # nothing measured yet

    # Compensation formulas of the datasheet, section 8.1 ------------------------
    def _t_fine(self, raw: int) -> float:
        x = raw / 16384 - self.T1 / 1024
        y = raw / 131072 - self.T1 / 8192
        return x * self.T2 + y * y * self.T3

    def _pressure(self, raw: int, t_fine: float) -> float:
        p = self.P
        a = t_fine / 2 - 64000
        b = (a * a * p[5] / 32768 + a * p[4] * 2) / 4 + p[3] * 65536
        a = (1 + (p[2] * a * a / 524288 + p[1] * a) / 524288 / 32768) * p[0]
        value = (1048576 - raw - b / 4096) * 6250 / a
        return value + (p[8] * value * value / 2147483648 + value * p[7] / 32768 + p[6]) / 16

    def _humidity(self, raw: int, t_fine: float) -> float:
        h = t_fine - 76800
        h = ((raw - (self.H4 * 64 + self.H5 / 16384 * h))
             * (self.H2 / 65536 * (1 + self.H6 / 67108864 * h * (1 + self.H3 / 67108864 * h))))
        return h * (1 - self.H1 * h / 524288)

    def _measure(self) -> None:
        t = _invert(lambda raw: self._t_fine(raw) / 5120, self.temp_c, 0xFFFFF)
        fine = self._t_fine(t)
        p = _invert(lambda raw: self._pressure(raw, fine), self.pressure_hpa * 100, 0xFFFFF, rising=False)
        h = _invert(lambda raw: self._humidity(raw, fine), self.humidity_pct, 0xFFFF) if self.chip_id == 0x60 else 0
        t = t if self.ctrl_meas >> 5 else 0x80000           # oversampling 0: skipped
        p = p if self.ctrl_meas >> 2 & 7 else 0x80000
        h = h if self._osrs_h & 7 else 0x8000
        self.data = bytes((p >> 12, p >> 4 & 0xFF, p << 4 & 0xFF, t >> 12, t >> 4 & 0xFF, t << 4 & 0xFF, h >> 8, h & 0xFF))

    def _conversion_s(self) -> float:
        samples = [(0, 1, 2, 4, 8, 16, 16, 16)[n] for n in (self.ctrl_meas >> 5, self.ctrl_meas >> 2 & 7, self._osrs_h & 7)]
        return 1e-3 * (1.25 + sum(2.3 * n + 0.575 for n in samples if n))

    def _reg_byte(self, reg: int) -> int:
        if 0x88 <= reg < 0x88 + len(self._cal88):
            return self._cal88[reg - 0x88]
        if 0xE1 <= reg < 0xE1 + len(self._cale1) and self.chip_id == 0x60:
            return self._cale1[reg - 0xE1]
        if 0xF7 <= reg <= 0xFE:
            return self.data[reg - 0xF7]
        busy = 8 if self.now is not None and self.now < self.busy_until else 0
        return {0xD0: self.chip_id, 0xF2: self.ctrl_hum, 0xF3: busy, 0xF4: self.ctrl_meas, 0xF5: self.config}.get(reg, 0)

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        for r, v in zip(data[::2], data[1::2]):
            if r == 0xE0 and v == 0xB6:
                self._reset()
            elif r == 0xF2:
                self.ctrl_hum = v
            elif r == 0xF5:
                self.config = v
            elif r == 0xF4:
                self.ctrl_meas, self._osrs_h = v, self.ctrl_hum
                if v & 3:
                    self.busy_until = (self.now or 0.0) + self._conversion_s()
                if v & 3 in (1, 2):                         # one measurement, then back to sleep
                    self._measure()
                    self.ctrl_meas = v & 0xFC

    def i2c_start_read(self) -> None:
        if self.ctrl_meas & 3 == 3:
            self._measure()

    def i2c_read(self, count: int) -> bytes:
        out = bytes(self._reg_byte((self.ptr + i) & 0xFF) for i in range(count))
        self.ptr = (self.ptr + count) & 0xFF
        return out


class BMP280(BME280):
    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25) -> None:
        super().__init__(temp_c=temp_c, pressure_hpa=pressure_hpa, humidity_pct=0.0, chip_id=0x58)


class BMP180(I2CDevice):
    """Bosch BMP180 I2C barometric pressure sensor."""

    DEFAULT_ADDR = 0x77
    AC1, AC2, AC3, AC4, AC5, AC6 = 408, -72, -14383, 32741, 32757, 23153
    B1, B2, MB, MC, MD = 6190, 4, -32768, -8711, 2868

    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25) -> None:
        self.temp_c = temp_c
        self.pressure_hpa = pressure_hpa
        self.ptr = 0xD0
        self.regs = bytearray(256)
        self.regs[0xAA:0xC0] = struct.pack(">3h3H5h", self.AC1, self.AC2, self.AC3, self.AC4, self.AC5, self.AC6,
                                           self.B1, self.B2, self.MB, self.MC, self.MD)
        self.regs[0xD0], self.regs[0xD1], self.regs[0xF6] = 0x55, 0x02, 0x80
        self.done = None
        self._data = b""

    # Integer formulas of the datasheet, section 3.5 -------------------------------
    def _b5(self, ut: int) -> int:
        x1 = (ut - self.AC6) * self.AC5 >> 15
        return x1 + int((self.MC << 11) / (x1 + self.MD)) if x1 + self.MD else 0

    def _pressure(self, up: int, b5: int, oss: int) -> int:
        b6 = b5 - 4000
        x3 = (self.B2 * (b6 * b6 >> 12) >> 11) + (self.AC2 * b6 >> 11)
        b3 = ((self.AC1 * 4 + x3 << oss) + 2) // 4
        x3 = (self.AC3 * b6 >> 13) + (self.B1 * (b6 * b6 >> 12) >> 16) + 2 >> 2
        b4 = self.AC4 * (x3 + 32768) >> 15
        b7 = (up - b3) * (50000 >> oss)
        p = b7 * 2 // b4
        x1 = (p >> 8) * (p >> 8) * 3038 >> 16
        return p + (x1 + (-7357 * p >> 16) + 3791 >> 4)

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        if len(data) >= 2 and data[0] == 0xF4:
            self._start(data[1])
        elif len(data) >= 2 and data[:2] == b"\xE0\xB6":
            self.done = None

    def _start(self, control: int) -> None:
        ut = _invert(lambda raw: (self._b5(raw) + 8) / 160, self.temp_c, 0xFFFF)
        self.regs[0xF4] = control
        if control & 0x1F == 0x0E:
            self._data, wait = struct.pack(">HB", ut, 0), 4.5e-3
        elif control & 0x1F == 0x14:
            oss, b5 = control >> 6, self._b5(ut)
            up = _invert(lambda raw: self._pressure(raw, b5, oss), self.pressure_hpa * 100, (1 << 16 + oss) - 1)
            self._data, wait = (up << 8 - oss).to_bytes(3, "big"), (4.5e-3, 7.5e-3, 13.5e-3, 25.5e-3)[oss]
        else:
            return
        self.done = (self.now or 0.0) + wait

    def i2c_start_read(self) -> None:
        if self.done is not None and (self.now is None or self.now >= self.done):
            self.regs[0xF6:0xF9], self.done = self._data, None
            self.regs[0xF4] &= ~0x20                        # start of conversion: over

    def i2c_read(self, count: int) -> bytes:
        out = bytes(self.regs[(self.ptr + i) & 0xFF] for i in range(count))
        self.ptr = (self.ptr + count) & 0xFF
        return out


class LM75(ReplyDevice):
    """LM75A / LM75B I2C digital temperature sensor (0.125 C steps) with its thermostat output."""

    DEFAULT_ADDR = 0x48

    def __init__(self, temp_c: float = 25.0) -> None:
        self.temp_c = temp_c
        self.ptr = 0
        self.config = 0
        self.limits = {2: 0x4B00, 3: 0x5000}                # 75 C and 80 C
        self.alarm = False

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 3
        if self.ptr == 1 and len(data) >= 2:
            self.config = data[1] & 0x1F
        elif self.ptr >= 2 and len(data) >= 3:
            self.limits[self.ptr] = data[1] << 8 | data[2] & 0x80
        self.compare()

    def compare(self) -> bool:
        """State of the thermostat in comparator mode, with hysteresis. The fault queue is not modelled."""
        low, high = (struct.unpack(">h", self.limits[n].to_bytes(2, "big"))[0] / 256 for n in (2, 3))
        if self.temp_c >= high:
            self.alarm = True
        elif self.temp_c < low:
            self.alarm = False
        return self.alarm

    def reply(self) -> bytes:
        if self.ptr == 1:
            return bytes([self.config])
        raw = round(max(-55, min(125, self.temp_c)) / 0.125) << 5 & 0xFFFF
        return self.limits.get(self.ptr, raw).to_bytes(2, "big")


class MCP9808(ReplyDevice):
    """Microchip MCP9808 I2C temperature sensor. The alert output is not modelled."""

    DEFAULT_ADDR = 0x18

    def __init__(self, temp_c: float = 25.0) -> None:
        self.temp_c = temp_c
        self.ptr = 0x05
        self.regs = {1: 0, 2: 0, 3: 0, 4: 0, 6: 0x0054, 7: 0x0400, 8: 3}

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 0x0F
        if self.ptr == 8 and len(data) >= 2:
            self.regs[8] = data[1] & 3
        elif 1 <= self.ptr <= 4 and len(data) >= 3:
            self.regs[self.ptr] = data[1] << 8 | data[2]

    def reply(self) -> bytes:
        if self.ptr == 8:
            return bytes([self.regs[8]])
        if self.ptr != 5:
            return self.regs.get(self.ptr, 0).to_bytes(2, "big")
        step = 8 >> self.regs[8]                            # resolution in 1/16 C
        raw = round(max(-40, min(125, self.temp_c)) * 16 / step) * step & 0x1FFF
        signed = lambda word: (word & 0x1FFF ^ 0x1000) - 0x1000
        above = signed(raw) >= signed(self.regs[4]), signed(raw) > signed(self.regs[2]), signed(raw) < signed(self.regs[3])
        return (raw | above[0] << 15 | above[1] << 14 | above[2] << 13).to_bytes(2, "big")


class DS18B20(OneWireDevice):
    """Maxim DS18B20 1-Wire digital thermometer (9 to 12 bits)."""

    def __init__(self, temp_c: float = 25.0, serial: bytes = b"\x01\x02\x03\x04\x05\x06") -> None:
        self.temp_c = temp_c
        rom7 = b"\x28" + serial[:6].ljust(6, b"\x00")
        self.rom_id = rom7 + bytes([crc8_maxim(rom7)])
        self._latched_temp = 85.0                           # until the first conversion
        self.th, self.tl, self.cfg = 75, 70, 0x7F           # 12 bits
        self.eeprom = (self.th, self.tl, self.cfg)

    @property
    def conversion_s(self) -> float:
        return 0.75 / (8 >> (self.cfg >> 5 & 3))

    def scratchpad(self) -> bytes:
        step = 8 >> (self.cfg >> 5 & 3)
        raw = int(self._latched_temp * 16 // step) * step & 0xFFFF
        pad = bytes((raw & 0xFF, raw >> 8, self.th, self.tl, self.cfg, 0xFF, 0x0C, 0x10))
        return pad + bytes([crc8_maxim(pad)])

    def ow_command(self, cmd: int, payload: bytes = b"") -> bytes:
        if cmd == 0x44:                                     # convert
            self._latched_temp = max(-55.0, min(125.0, self.temp_c))
        elif cmd == 0xBE:
            return self.scratchpad()
        elif cmd == 0x4E and len(payload) >= 3:             # write scratchpad
            self.th, self.tl, self.cfg = payload[0], payload[1], payload[2] & 0x60 | 0x1F
        elif cmd == 0x48:
            self.eeprom = (self.th, self.tl, self.cfg)
        elif cmd == 0xB8:
            self.th, self.tl, self.cfg = self.eeprom
        elif cmd == 0xB4:
            return b"\xFF"                                  # externally powered
        return b""

    @property
    def alarm(self) -> bool:
        signed = lambda byte: byte - 256 if byte & 0x80 else byte
        return not signed(self.tl) < int(self._latched_temp // 1) < signed(self.th)


class DHT22:
    """DHT11 / DHT22 single-wire humidity & temperature sensor (40-bit frame with a checksum)."""

    def __init__(self, temp_c: float = 25.0, humidity_pct: float = 50.0, dht11: bool = False) -> None:
        self.temp_c = temp_c
        self.humidity_pct = humidity_pct
        self.dht11 = dht11

    def read_frame(self) -> bytes:
        if self.dht11:                                      # whole percent, tenths of a degree, 0..50 C
            tenths = round(max(0.0, min(50.0, self.temp_c)) * 10)
            data = bytes((round(max(0.0, min(100.0, self.humidity_pct))), 0, tenths // 10, tenths % 10))
        else:
            rh = max(0, min(1000, round(self.humidity_pct * 10.0)))
            data = struct.pack(">HH", rh, min(1250, round(abs(self.temp_c) * 10.0)) | (0x8000 if self.temp_c < 0 else 0))
        return data + bytes([sum(data) & 0xFF])


class SHT31(ReplyDevice):
    """Sensirion SHT31 I2C temperature & humidity sensor. The heater and the alert output are not modelled."""

    DEFAULT_ADDR = 0x44
    _SINGLE = {0x2C06: 0, 0x2C0D: 0, 0x2C10: 0, 0x2400: 15.5e-3, 0x240B: 6.5e-3, 0x2416: 4.5e-3}    # 2Cxx holds the clock

    def __init__(self, temp_c: float = 25.0, humidity_pct: float = 50.0) -> None:
        self.temp_c = temp_c
        self.humidity_pct = humidity_pct
        self.ready_at: float | None = None
        self.periodic = False
        self.status = 0x8010

    @staticmethod
    def _crc8_sht(data: bytes) -> int:
        crc = 0xFF
        for b in data:
            crc ^= b
            for _ in range(8):
                crc = ((crc << 1) ^ 0x31) & 0xFF if (crc & 0x80) else ((crc << 1) & 0xFF)
        return crc

    def _packed(self, *words: int) -> bytes:
        return b"".join(w.to_bytes(2, "big") + bytes([self._crc8_sht(w.to_bytes(2, "big"))]) for w in words)

    def i2c_write(self, data: bytes) -> None:
        if len(data) < 2:
            return
        command, now = data[0] << 8 | data[1], self.now or 0.0
        self._answer = "measurement"
        if command in self._SINGLE:
            self.ready_at = now + self._SINGLE[command]
        elif data[0] in (0x20, 0x21, 0x22, 0x23, 0x27):
            self.periodic, self.ready_at = True, now + 15.5e-3
        elif command == 0x3093:
            self.periodic = False
        elif command == 0x30A2:
            self.periodic, self.ready_at, self.status = False, None, 0x8010
        elif command == 0x3041:
            self.status = 0
        elif command == 0xF32D:
            self._answer = "status"

    _answer = "measurement"

    def i2c_ready(self, reading: bool = False) -> bool:
        """Without a finished measurement the sensor does not acknowledge a read."""
        return not reading or self._answer == "status" or self.now is None or self.ready_at is not None and self.now >= self.ready_at

    def reply(self) -> bytes:
        if self._answer == "status":
            return self._packed(self.status)
        if not self.periodic:
            self.ready_at = None
        t = max(0, min(65535, round((self.temp_c + 45.0) / 175.0 * 65535)))
        h = max(0, min(65535, round(self.humidity_pct / 100.0 * 65535)))
        return self._packed(t, h)


class MAX31855(SPIDevice):
    """Maxim MAX31855 SPI cold-junction compensated K-type thermocouple converter (32-bit)."""

    def __init__(self, thermocouple_c: float = 150.0, internal_c: float = 25.0, fault: int = 0) -> None:
        self.thermocouple_c = thermocouple_c
        self.internal_c = internal_c
        self.fault = fault & 0x07

    def begin(self) -> None:
        super().begin()
        tc = round(max(-270, min(1800, self.thermocouple_c)) / 0.25) & 0x3FFF
        cj = round(max(-55, min(125, self.internal_c)) / 0.0625) & 0x0FFF
        self._answer = list(struct.pack(">I", tc << 18 | (1 if self.fault else 0) << 16 | cj << 4 | self.fault))

    def next_byte(self) -> int:
        return self._answer.pop(0) if self._answer else 0


class SRF04:
    """HC-SR04 / SRF04 ultrasonic rangefinder (echo pulse width = 2 * distance / speed_of_sound)."""

    def __init__(self, distance_cm: float = 100.0, speed_of_sound_m_s: float = 343.0) -> None:
        self.distance_cm = distance_cm
        self.speed_of_sound_m_s = speed_of_sound_m_s

    def trigger_echo_pulse_s(self) -> float:
        return (2.0 * (self.distance_cm / 100.0)) / self.speed_of_sound_m_s


class CAP1188(I2CDevice):
    """Microchip CAP1188 8-channel capacitive touch sensor."""

    DEFAULT_ADDR = 0x29

    def __init__(self) -> None:
        self.touched_mask = 0x00
        self.ptr = 0x03
        self.regs = bytearray(256)
        self.regs[0x1F], self.regs[0x20], self.regs[0x21], self.regs[0x27] = 0x2F, 0x20, 0xFF, 0xFF
        self.regs[0xFD:0x100] = b"\x50\x5D\x83"
        self._status = 0

    def update(self) -> bool:
        """Latch touches that began; returns whether the alert is active."""
        touched = self.touched_mask & self.regs[0x21]
        if touched & ~self._status & self.regs[0x27]:
            self.regs[0] |= 1
        self._status |= touched                             # stays until the interrupt is cleared
        return bool(self.regs[0] & 1)

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        for value in data[1:]:
            if self.ptr == 0 and not value & 1:
                self._status = self.touched_mask & self.regs[0x21]
            if self.ptr < 0xFD and self.ptr != 3:
                self.regs[self.ptr] = value
            self.ptr = self.ptr + 1 & 0xFF

    def i2c_read(self, count: int) -> bytes:
        self.update()
        self.regs[3] = self._status
        out = bytes(self.regs[self.ptr + i & 0xFF] for i in range(count))
        self.ptr = self.ptr + count & 0xFF
        return out
