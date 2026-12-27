"""Register-accurate pure-Python behavioral I2C peripheral models.

Covers the five most common embedded VSM I2C peripherals:
- DS1307: Real-Time Clock (BCD seconds..year + 56-byte NVRAM, addr 0x68)
- BME280: Temperature / Pressure / Humidity sensor (chip ID 0x60, addr 0x76/0x77)
- ADS1115: 16-bit 4-channel programmable-gain ADC (addr 0x48..0x4B)
- MCP23017: 16-bit I2C GPIO expander (IODIRA/B, GPIOA/B, OLATA/B, addr 0x20..0x27)
- EEPROM24C256: 32 KB I2C EEPROM with 16-bit memory addressing (addr 0x50..0x57)
"""

from __future__ import annotations


def _to_bcd(v: int) -> int:
    v = max(0, min(99, int(v)))
    return ((v // 10) << 4) | (v % 10)


def _from_bcd(b: int) -> int:
    return ((b >> 4) & 0x0F) * 10 + (b & 0x0F)


class I2CPeripheralDevice:
    """Base protocol for register-accurate behavioral I2C slave devices."""

    def i2c_write(self, data: bytes) -> None:
        raise NotImplementedError

    def i2c_read(self, count: int) -> bytes:
        raise NotImplementedError


class I2CPeripheralBus:
    """Multi-device 7-bit I2C bus connecting MCUs or testbenches to behavioral slave models."""

    def __init__(self) -> None:
        self._devices: dict[int, I2CPeripheralDevice] = {}

    def attach(self, address: int, device: I2CPeripheralDevice) -> None:
        if not 0x08 <= address <= 0x77:
            raise ValueError(f"invalid 7-bit I2C address 0x{address:02X}")
        self._devices[address] = device

    def scan(self) -> list[int]:
        return sorted(self._devices)

    def write(self, address: int, data: bytes) -> bool:
        dev = self._devices.get(address)
        if dev is None:
            return False
        dev.i2c_write(bytes(data))
        return True

    def read(self, address: int, count: int) -> bytes | None:
        dev = self._devices.get(address)
        if dev is None:
            return None
        return dev.i2c_read(count)

    def write_read(self, address: int, tx: bytes, rx_len: int) -> bytes | None:
        if not self.write(address, tx):
            return None
        return self.read(address, rx_len)


class DS1307(I2CPeripheralDevice):
    """Maxim DS1307 Real-Time Clock with BCD timekeeping registers (0x00..0x07) + 56 B RAM."""

    DEFAULT_ADDR = 0x68

    def __init__(self) -> None:
        self.mem = bytearray(64)
        self.ptr = 0
        self.set_datetime(2026, 12, 27, 12, 0, 0, dow=7)

    def set_datetime(self, year: int, month: int, day: int, hour: int, minute: int, second: int, dow: int = 1) -> None:
        self.mem[0] = _to_bcd(second) & 0x7F  # CH=0 oscillator running
        self.mem[1] = _to_bcd(minute)
        self.mem[2] = _to_bcd(hour) & 0x3F    # 24-hour mode
        self.mem[3] = dow & 0x07
        self.mem[4] = _to_bcd(day)
        self.mem[5] = _to_bcd(month)
        self.mem[6] = _to_bcd(year % 100)

    def tick_seconds(self, seconds: int = 1) -> None:
        if self.mem[0] & 0x80:  # oscillator halted
            return
        total = _from_bcd(self.mem[0] & 0x7F) + _from_bcd(self.mem[1]) * 60 + _from_bcd(self.mem[2] & 0x3F) * 3600
        total = (total + int(seconds)) % 86400
        self.mem[2] = _to_bcd(total // 3600) & 0x3F
        self.mem[1] = _to_bcd((total % 3600) // 60)
        self.mem[0] = _to_bcd(total % 60) & 0x7F

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 0x3F
        for b in data[1:]:
            self.mem[self.ptr] = b
            self.ptr = (self.ptr + 1) & 0x3F

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.mem[self.ptr])
            self.ptr = (self.ptr + 1) & 0x3F
        return bytes(out)


class BME280(I2CPeripheralDevice):
    """Bosch BME280 Environmental Sensor (Chip ID 0x60, raw ADC registers 0xF7..0xFE)."""

    DEFAULT_ADDR = 0x76
    CHIP_ID = 0x60

    def __init__(self, temp_c: float = 25.0, pressure_hpa: float = 1013.25, humidity_pct: float = 45.0) -> None:
        self.temp_c = float(temp_c)
        self.pressure_hpa = float(pressure_hpa)
        self.humidity_pct = float(humidity_pct)
        self.ctrl_hum = 0x01
        self.ctrl_meas = 0x27
        self.config = 0x00
        self.ptr = 0xD0

    def _raw_regs(self) -> dict[int, int]:
        # Scale physical values into standard 20-bit/16-bit BME280 data registers
        t_raw = max(0, min(0xFFFFF, int(round((self.temp_c + 40.0) * 5120.0))))
        p_raw = max(0, min(0xFFFFF, int(round(self.pressure_hpa * 256.0))))
        h_raw = max(0, min(0xFFFF, int(round(self.humidity_pct * 512.0))))
        return {
            0xD0: self.CHIP_ID,
            0xF2: self.ctrl_hum,
            0xF3: 0x00,
            0xF4: self.ctrl_meas,
            0xF5: self.config,
            0xF7: (p_raw >> 12) & 0xFF,
            0xF8: (p_raw >> 4) & 0xFF,
            0xF9: (p_raw & 0x0F) << 4,
            0xFA: (t_raw >> 12) & 0xFF,
            0xFB: (t_raw >> 4) & 0xFF,
            0xFC: (t_raw & 0x0F) << 4,
            0xFD: (h_raw >> 8) & 0xFF,
            0xFE: h_raw & 0xFF,
        }

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        if len(data) >= 2:
            reg, val = data[0], data[1]
            if reg == 0xF2:
                self.ctrl_hum = val
            elif reg == 0xF4:
                self.ctrl_meas = val
            elif reg == 0xF5:
                self.config = val
            elif reg == 0xE0 and val == 0xB6:  # soft reset
                self.ctrl_hum = 0
                self.ctrl_meas = 0
                self.config = 0

    def i2c_read(self, count: int) -> bytes:
        regs = self._raw_regs()
        out = bytearray()
        for i in range(count):
            out.append(regs.get((self.ptr + i) & 0xFF, 0x00))
        self.ptr = (self.ptr + count) & 0xFF
        return bytes(out)


class ADS1115(I2CPeripheralDevice):
    """TI ADS1115 16-bit 4-channel I2C ADC with programmable gain amplifier (PGA)."""

    DEFAULT_ADDR = 0x48
    _PGA_FS = {0: 6.144, 1: 4.096, 2: 2.048, 3: 1.024, 4: 0.512, 5: 0.256, 6: 0.256, 7: 0.256}

    def __init__(self) -> None:
        self.ain = [0.0, 0.0, 0.0, 0.0]
        self.config = 0x8583
        self.lo_thresh = 0x8000
        self.hi_thresh = 0x7FFF
        self.ptr = 0x00

    def _conversion_word(self) -> int:
        mux = (self.config >> 12) & 0x07
        pga = (self.config >> 9) & 0x07
        fs = self._PGA_FS[pga]
        if mux == 0:
            v = self.ain[0] - self.ain[1]
        elif mux == 1:
            v = self.ain[0] - self.ain[3]
        elif mux == 2:
            v = self.ain[1] - self.ain[3]
        elif mux == 3:
            v = self.ain[2] - self.ain[3]
        else:
            v = self.ain[mux - 4]
        raw = max(-32768, min(32767, int(round((v / fs) * 32768.0))))
        return raw & 0xFFFF

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 0x03
        if len(data) >= 3:
            word = (data[1] << 8) | data[2]
            if self.ptr == 1:
                self.config = word | 0x8000  # conversion ready immediately
            elif self.ptr == 2:
                self.lo_thresh = word
            elif self.ptr == 3:
                self.hi_thresh = word

    def i2c_read(self, count: int) -> bytes:
        word = {0: self._conversion_word(), 1: self.config, 2: self.lo_thresh, 3: self.hi_thresh}[self.ptr]
        raw = bytes([(word >> 8) & 0xFF, word & 0xFF])
        return (raw * ((count + 1) // 2))[:count]


class MCP23017(I2CPeripheralDevice):
    """Microchip MCP23017 16-bit I2C GPIO Expander (BANK=0 sequential register map)."""

    DEFAULT_ADDR = 0x20

    def __init__(self) -> None:
        self.regs = bytearray(0x16)
        self.regs[0x00] = 0xFF  # IODIRA = all inputs
        self.regs[0x01] = 0xFF  # IODIRB = all inputs
        self.ext_a = 0x00
        self.ext_b = 0x00
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] % len(self.regs)
        for b in data[1:]:
            self.regs[self.ptr] = b
            if self.ptr == 0x12:  # GPIOA write updates OLATA
                self.regs[0x14] = b
            elif self.ptr == 0x13:  # GPIOB write updates OLATB
                self.regs[0x15] = b
            self.ptr = (self.ptr + 1) % len(self.regs)

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            if self.ptr == 0x12:  # GPIOA combines inputs & outputs
                iodir = self.regs[0x00]
                out.append((self.ext_a & iodir) | (self.regs[0x14] & (~iodir & 0xFF)))
            elif self.ptr == 0x13:  # GPIOB
                iodir = self.regs[0x01]
                out.append((self.ext_b & iodir) | (self.regs[0x15] & (~iodir & 0xFF)))
            else:
                out.append(self.regs[self.ptr])
            self.ptr = (self.ptr + 1) % len(self.regs)
        return bytes(out)


class EEPROM24C256(I2CPeripheralDevice):
    """24C256 32 KB I2C EEPROM with 16-bit address pointer and 64-byte page wrap."""

    DEFAULT_ADDR = 0x50

    def __init__(self, size: int = 32768) -> None:
        self.mem = bytearray([0xFF] * size)
        self.size = size
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if len(data) < 2:
            return
        self.ptr = ((data[0] << 8) | data[1]) % self.size
        page_base = self.ptr & ~0x3F
        offset = self.ptr & 0x3F
        for b in data[2:]:
            self.mem[(page_base + offset) % self.size] = b
            offset = (offset + 1) & 0x3F
        self.ptr = (page_base + offset) % self.size

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.mem[self.ptr])
            self.ptr = (self.ptr + 1) % self.size
        return bytes(out)
