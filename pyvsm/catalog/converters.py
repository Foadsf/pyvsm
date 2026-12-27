"""Clean-room ADC, DAC, DDS, Digital Potentiometer, and Current/Power Monitor IC models."""

from __future__ import annotations

from .buses import I2CDevice, SPIDevice


class ADS1115(I2CDevice):
    """TI ADS1115 16-bit 4-channel I2C ADC with programmable gain amplifier."""

    DEFAULT_ADDR = 0x48
    _PGA_FS = {0: 6.144, 1: 4.096, 2: 2.048, 3: 1.024, 4: 0.512, 5: 0.256, 6: 0.256, 7: 0.256}

    def __init__(self, bits: int = 16) -> None:
        self.bits = bits
        self.ain = [0.0, 0.0, 0.0, 0.0]
        self.config = 0x8583
        self.lo_thresh = 0x8000
        self.hi_thresh = 0x7FFF
        self.ptr = 0

    def _conv(self) -> int:
        mux = (self.config >> 12) & 7
        fs = self._PGA_FS[(self.config >> 9) & 7]
        v = {0: self.ain[0] - self.ain[1], 1: self.ain[0] - self.ain[3],
             2: self.ain[1] - self.ain[3], 3: self.ain[2] - self.ain[3]}.get(mux, self.ain[max(0, mux - 4)])
        raw = max(-32768, min(32767, int(round((v / fs) * 32768.0))))
        if self.bits == 12:
            raw &= ~0x000F
        return raw & 0xFFFF

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 3
        if len(data) >= 3:
            w = (data[1] << 8) | data[2]
            if self.ptr == 1:
                self.config = w | 0x8000
            elif self.ptr == 2:
                self.lo_thresh = w
            elif self.ptr == 3:
                self.hi_thresh = w

    def i2c_read(self, count: int) -> bytes:
        w = {0: self._conv(), 1: self.config, 2: self.lo_thresh, 3: self.hi_thresh}[self.ptr]
        raw = bytes([(w >> 8) & 0xFF, w & 0xFF])
        return (raw * ((count + 1) // 2))[:count]


class ADS1015(ADS1115):
    def __init__(self) -> None:
        super().__init__(bits=12)


class MCP3008(SPIDevice):
    """Microchip MCP3008 (10-bit) / MCP3208 (12-bit) 8-channel SPI ADC."""

    def __init__(self, bits: int = 10, vref: float = 5.0) -> None:
        self.bits = bits
        self.vref = float(vref)
        self.ch = [0.0] * 8

    def spi_transfer(self, tx: bytes) -> bytes:
        if len(tx) < 3:
            return bytes(len(tx))
        if self.bits == 10:
            single = bool(tx[1] & 0x80)
            ch = (tx[1] >> 4) & 7
            v = self.ch[ch] if single else (self.ch[ch] - self.ch[ch ^ 1])
            code = max(0, min(1023, int(round((v / self.vref) * 1023.0))))
            return bytes([0x00, (code >> 8) & 0x03, code & 0xFF])
        single = bool(tx[0] & 0x02)
        ch = ((tx[0] & 0x01) << 2) | ((tx[1] >> 6) & 0x03)
        v = self.ch[ch] if single else (self.ch[ch] - self.ch[ch ^ 1])
        code = max(0, min(4095, int(round((v / self.vref) * 4095.0))))
        return bytes([0x00, (code >> 8) & 0x0F, code & 0xFF])


class MCP3208(MCP3008):
    def __init__(self, vref: float = 5.0) -> None:
        super().__init__(bits=12, vref=vref)


class HX711:
    """Avia HX711 24-bit bridge/load-cell ADC with selectable gain (128/64/32)."""

    def __init__(self, avdd: float = 5.0) -> None:
        self.avdd = avdd
        self.diff_a_v = 0.0
        self.diff_b_v = 0.0
        self.gain = 128

    def read_raw(self, next_pulses: int = 25) -> int:
        v = self.diff_b_v if self.gain == 32 else self.diff_a_v
        fs = 0.5 * self.avdd / self.gain
        val = max(-8388608, min(8388607, int(round((v / fs) * 8388608.0))))
        self.gain = {25: 128, 26: 32, 27: 64}.get(next_pulses, 128)
        return val


class MCP4725(I2CDevice):
    """Microchip MCP4725 12-bit I2C DAC with EEPROM persistence."""

    DEFAULT_ADDR = 0x60

    def __init__(self, vdd: float = 5.0) -> None:
        self.vdd = vdd
        self.dac_code = 0
        self.eeprom_code = 0

    @property
    def vout(self) -> float:
        return self.vdd * self.dac_code / 4096.0

    def i2c_write(self, data: bytes) -> None:
        if len(data) == 2 and (data[0] & 0xC0) == 0x00:  # fast mode
            self.dac_code = ((data[0] & 0x0F) << 8) | data[1]
        elif len(data) >= 3:
            cmd = (data[0] >> 5) & 7
            code = (data[1] << 4) | (data[2] >> 4)
            if cmd in (2, 3):
                self.dac_code = code
            if cmd == 3:
                self.eeprom_code = code

    def i2c_read(self, count: int) -> bytes:
        buf = bytes([
            0x80,
            (self.dac_code >> 4) & 0xFF,
            (self.dac_code & 0x0F) << 4,
            (self.eeprom_code >> 8) & 0x0F,
            self.eeprom_code & 0xFF,
        ])
        return buf[:count]


class MCP4728(I2CDevice):
    """Microchip MCP4728 Quad 12-bit I2C DAC."""

    DEFAULT_ADDR = 0x60

    def __init__(self, vref: float = 4.096) -> None:
        self.vref = vref
        self.codes = [0, 0, 0, 0]

    def vout(self, ch: int) -> float:
        return self.vref * self.codes[ch & 3] / 4096.0

    def i2c_write(self, data: bytes) -> None:
        if len(data) >= 3:
            ch = (data[0] >> 1) & 3
            self.codes[ch] = ((data[1] & 0x0F) << 8) | data[2]

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for c in self.codes:
            out.extend([0x80, (c >> 8) & 0x0F, c & 0xFF])
        return bytes(out[:count])


class MCP4922(SPIDevice):
    """Microchip MCP4922 Dual 12-bit SPI DAC."""

    def __init__(self, vref: float = 4.096) -> None:
        self.vref = vref
        self.codes = [0, 0]
        self.gain = [1, 1]

    def vout(self, ch: int) -> float:
        return min(self.vref * 2, self.vref * self.gain[ch & 1] * self.codes[ch & 1] / 4096.0)

    def spi_transfer(self, tx: bytes) -> bytes:
        if len(tx) >= 2:
            w = (tx[0] << 8) | tx[1]
            ch = (w >> 15) & 1
            self.gain[ch] = 1 if ((w >> 13) & 1) else 2
            if (w >> 12) & 1:  # SHDN active
                self.codes[ch] = w & 0x0FFF
        return bytes(len(tx))


class AD9833(SPIDevice):
    """Analog Devices AD9833 SPI Direct Digital Synthesis (DDS) waveform generator."""

    def __init__(self, mclk_hz: float = 25e6) -> None:
        self.mclk_hz = mclk_hz
        self.ctrl = 0x0100
        self.freq0 = 0
        self.freq1 = 0
        self.phase0 = 0
        self._freq0_lo = True

    @property
    def output_frequency_hz(self) -> float:
        reg = self.freq1 if (self.ctrl & 0x0800) else self.freq0
        return (reg * self.mclk_hz) / (1 << 28)

    @property
    def waveform(self) -> str:
        if self.ctrl & 0x0020:  # OPBITEN
            return "SQUARE"
        return "TRIANGLE" if (self.ctrl & 0x0002) else "SINE"

    def spi_transfer(self, tx: bytes) -> bytes:
        for i in range(0, len(tx) - 1, 2):
            w = (tx[i] << 8) | tx[i + 1]
            sel = (w >> 14) & 3
            if sel == 0:
                self.ctrl = w
                self._freq0_lo = True
            elif sel == 1:
                if self.ctrl & 0x2000:  # B28 28-bit load
                    if self._freq0_lo:
                        self.freq0 = (self.freq0 & ~0x3FFF) | (w & 0x3FFF)
                        self._freq0_lo = False
                    else:
                        self.freq0 = (self.freq0 & 0x3FFF) | ((w & 0x3FFF) << 14)
                        self._freq0_lo = True
                else:
                    self.freq0 = (self.freq0 & ~0x3FFF) | (w & 0x3FFF)
            elif sel == 2:
                self.freq1 = (self.freq1 & ~0x3FFF) | (w & 0x3FFF)
            elif sel == 3:
                self.phase0 = w & 0x0FFF
        return bytes(len(tx))


class AD5241(I2CDevice):
    """Analog Devices AD5241/AD5242 256-tap I2C Digital Potentiometer."""

    DEFAULT_ADDR = 0x2C

    def __init__(self, r_ab: float = 10000.0) -> None:
        self.r_ab = r_ab
        self.wiper = 128

    @property
    def r_wb(self) -> float:
        return self.r_ab * (self.wiper / 256.0) + 60.0

    def i2c_write(self, data: bytes) -> None:
        if len(data) >= 2:
            self.wiper = data[1] & 0xFF

    def i2c_read(self, count: int) -> bytes:
        return bytes([self.wiper] * count)


class MCP41010(SPIDevice):
    """Microchip MCP41010 256-tap SPI Digital Potentiometer."""

    def __init__(self, r_ab: float = 10000.0) -> None:
        self.r_ab = r_ab
        self.wiper = 128

    @property
    def r_wb(self) -> float:
        return self.r_ab * (self.wiper / 256.0) + 52.0

    def spi_transfer(self, tx: bytes) -> bytes:
        if len(tx) >= 2 and (tx[0] & 0x30) == 0x10:
            self.wiper = tx[1] & 0xFF
        return bytes(len(tx))


class INA219(I2CDevice):
    """TI INA219 / INA260 I2C high-side current & bus power monitor."""

    DEFAULT_ADDR = 0x40

    def __init__(self, r_shunt: float = 0.1) -> None:
        self.r_shunt = r_shunt
        self.shunt_v = 0.0
        self.bus_v = 0.0
        self.config = 0x399F
        self.calibration = 4096
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 0xFF
        if len(data) >= 3:
            w = (data[1] << 8) | data[2]
            if self.ptr == 0:
                self.config = w
            elif self.ptr == 5:
                self.calibration = w

    def i2c_read(self, count: int) -> bytes:
        shunt_raw = int(round(self.shunt_v / 10e-6)) & 0xFFFF
        bus_raw = (max(0, int(round(self.bus_v / 4e-3))) << 3) & 0xFFFF
        curr_raw = int(round((self.shunt_v / self.r_shunt) / 1e-4)) & 0xFFFF
        pwr_raw = int(round(((self.shunt_v / self.r_shunt) * self.bus_v) / 2e-3)) & 0xFFFF
        w = {0: self.config, 1: shunt_raw, 2: bus_raw, 3: pwr_raw, 4: curr_raw, 5: self.calibration}.get(self.ptr, 0)
        return bytes([(w >> 8) & 0xFF, w & 0xFF])[:count]


class INA260(INA219):
    """TI INA260 integrated 2 mOhm precision current/voltage/power monitor (Die ID 0x2270)."""

    def i2c_read(self, count: int) -> bytes:
        if self.ptr == 0xFE:
            return b"TI"[:count]
        if self.ptr == 0xFF:
            return bytes([0x22, 0x70])[:count]
        return super().i2c_read(count)


class PAC1921(I2CDevice):
    """Microchip PAC1921 high-side power/current monitor (Product ID 0x5B)."""

    DEFAULT_ADDR = 0x4C

    def __init__(self) -> None:
        self.vbus = 5.0
        self.vsense = 0.02
        self.ptr = 0xFD

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0]

    def i2c_read(self, count: int) -> bytes:
        if self.ptr == 0xFD:
            return bytes([0x5B])[:count]
        if self.ptr == 0x10:
            code = max(0, min(1023, int(round((self.vbus / 32.0) * 1023.0))))
            return bytes([code >> 2, (code & 3) << 6])[:count]
        return bytes(count)
