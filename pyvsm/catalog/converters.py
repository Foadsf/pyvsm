"""Models of ADCs, DACs, a waveform generator, digital potentiometers and power monitors, after their datasheets."""

from __future__ import annotations

from .buses import I2CDevice, ReplyDevice, SPIDevice


def _word(value: float) -> int:
    """A rounded value as a signed 16-bit register."""
    return max(-32768, min(32767, round(value))) & 0xFFFF


def _bytes(word: int) -> bytes:
    return bytes((word >> 8 & 0xFF, word & 0xFF))


def _signed(word: int) -> int:
    return word - 0x10000 if word & 0x8000 else word


class ADS1115(ReplyDevice):
    """TI ADS1115 16-bit 4-channel I2C ADC with programmable gain amplifier. The ALERT pin is not modelled."""

    DEFAULT_ADDR = 0x48
    _PGA_FS = {0: 6.144, 1: 4.096, 2: 2.048, 3: 1.024, 4: 0.512, 5: 0.256, 6: 0.256, 7: 0.256}
    _RATES = (8, 16, 32, 64, 128, 250, 475, 860)

    def __init__(self, bits: int = 16) -> None:
        self.bits = bits
        self.ain = [0.0, 0.0, 0.0, 0.0]
        self.config = 0x8583
        self.lo_thresh = 0x8000
        self.hi_thresh = 0x7FFF
        self.ptr = 0
        self.result = 0
        self.done = None            # end of a single conversion that is running

    def _conv(self) -> int:
        mux = (self.config >> 12) & 7
        fs = self._PGA_FS[(self.config >> 9) & 7]
        v = {0: self.ain[0] - self.ain[1], 1: self.ain[0] - self.ain[3],
             2: self.ain[1] - self.ain[3], 3: self.ain[2] - self.ain[3]}.get(mux, self.ain[max(0, mux - 4)])
        raw = max(-32768, min(32767, int(round((v / fs) * 32768.0))))
        if self.bits == 12:
            raw &= ~0x000F
        return raw & 0xFFFF

    def _finish(self) -> None:
        if not self.config & 0x100:                         # continuous
            self.result = self._conv()
        elif self.done is not None and (self.now is None or self.now >= self.done):
            self.result, self.done = self._conv(), None

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self._finish()
        self.ptr = data[0] & 3
        if len(data) >= 3:
            w = (data[1] << 8) | data[2]
            if self.ptr == 1:
                self.config = w
                if w & 0x8000 and w & 0x100:
                    self.done = (self.now or 0.0) + 1 / self._RATES[w >> 5 & 7]
            elif self.ptr == 2:
                self.lo_thresh = w
            elif self.ptr == 3:
                self.hi_thresh = w

    def reply(self) -> bytes:
        self._finish()
        ready = 0x8000 if self.done is None else 0
        return _bytes({0: self.result, 1: self.config & 0x7FFF | ready, 2: self.lo_thresh, 3: self.hi_thresh}[self.ptr])


class ADS1015(ADS1115):
    _RATES = (128, 250, 490, 920, 1600, 2400, 3300, 3300)

    def __init__(self) -> None:
        super().__init__(bits=12)


class MCP3008(SPIDevice):
    """Microchip MCP3008 (10-bit) / MCP3208 (12-bit) 8-channel SPI ADC.

    Works bit by bit: it waits for the start bit, so any number of leading zeros is fine.
    """

    def __init__(self, bits: int = 10, vref: float = 5.0) -> None:
        self.bits = bits
        self.vref = float(vref)
        self.ch = [0.0] * 8
        self.spi_open()

    def spi_open(self) -> None:
        self._clock, self._setup, self._code = -1, 0, 0     # clocks since the start bit

    def spi_close(self) -> None:
        pass

    def _convert(self, setup: int) -> int:
        ch = setup & 7
        v = self.ch[ch] if setup & 8 else self.ch[ch] - self.ch[ch ^ 1]
        steps = 1 << self.bits
        return max(0, min(steps - 1, round(v / self.vref * steps))) if self.vref > 0 else 0

    def spi_bit_out(self) -> int:
        """The bit the controller is about to sample: a null bit, then the result with its highest bit first."""
        position = self._clock - 6
        return self._code >> self.bits - 1 - position & 1 if 0 <= position < self.bits else 0

    def spi_bit_in(self, bit: int) -> None:
        if self._clock < 0:
            self._clock = 0 if bit else -1
            return
        self._clock += 1
        if self._clock <= 4:
            self._setup = self._setup << 1 | bit
            if self._clock == 4:
                self._code = self._convert(self._setup)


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


class MCP4725(ReplyDevice):
    """Microchip MCP4725 12-bit I2C DAC. Its reference is the supply."""

    DEFAULT_ADDR = 0x60

    def __init__(self, vdd: float = 5.0) -> None:
        self.vdd = vdd
        self.dac_code = 0
        self.eeprom_code = 0
        self.power_down = 0

    @property
    def vout(self) -> float:
        return 0.0 if self.power_down else self.vdd * self.dac_code / 4096.0

    def i2c_write(self, data: bytes) -> None:
        if len(data) >= 2 and not data[0] & 0xC0:           # fast mode, may be repeated
            at = len(data) - len(data) % 2 - 2
            self.power_down = data[at] >> 4 & 3
            self.dac_code = ((data[at] & 0x0F) << 8) | data[at + 1]
            return
        for at in range(0, len(data) - 2, 3):               # command and two data bytes, may be repeated
            command, high, low = data[at:at + 3]
            if command >> 5 in (2, 3):
                self.power_down = command >> 1 & 3
                self.dac_code = high << 4 | low >> 4
                if command >> 5 == 3:
                    self.eeprom_code = self.dac_code

    def reply(self) -> bytes:
        return bytes([0xC0 | self.power_down << 1, self.dac_code >> 4, (self.dac_code & 0x0F) << 4,
                      self.eeprom_code >> 8, self.eeprom_code & 0xFF])


class MCP4728(ReplyDevice):
    """Microchip MCP4728 quad 12-bit I2C DAC. `vref` is the supply; each channel can select 2.048 V instead."""

    DEFAULT_ADDR = 0x60

    def __init__(self, vref: float = 4.096) -> None:
        self.vref = vref
        self.codes = [0, 0, 0, 0]
        self.modes = [0, 0, 0, 0]                           # internal reference (8), power down (6), gain 2 (1)

    def vout(self, ch: int) -> float:
        mode, code = self.modes[ch & 3], self.codes[ch & 3]
        if mode & 6:
            return 0.0
        if mode & 8:
            return min(self.vref, 2.048 * (2 if mode & 1 else 1) * code / 4096.0)
        return self.vref * code / 4096.0

    def _set(self, ch: int, high: int, low: int) -> None:
        self.modes[ch], self.codes[ch] = high >> 4, (high & 0x0F) << 8 | low

    def i2c_write(self, data: bytes) -> None:
        if len(data) < 2:
            return
        if not data[0] & 0xC0:                              # fast write: channels A, B, C, D
            for ch in range(min(4, len(data) // 2)):
                self.modes[ch] = self.modes[ch] & 9 | data[2 * ch] >> 3 & 6
                self.codes[ch] = (data[2 * ch] & 0x0F) << 8 | data[2 * ch + 1]
        elif data[0] >> 3 == 0x08:                          # multi-write: a channel number in every group
            for at in range(0, len(data) - 2, 3):
                self._set(data[at] >> 1 & 3, data[at + 1], data[at + 2])
        elif data[0] >> 3 in (0x0A, 0x0B):                  # sequential from a channel on, or one channel, with EEPROM
            first, last = data[0] >> 1 & 3, 3 if data[0] >> 3 == 0x0A else data[0] >> 1 & 3
            for k, ch in enumerate(range(first, last + 1)):
                if 2 * k + 2 < len(data):
                    self._set(ch, data[2 * k + 1], data[2 * k + 2])

    def reply(self) -> bytes:
        out = bytearray()
        for ch in range(4):                                 # register and EEPROM; the model keeps them equal
            out += bytes((0xC0 | ch << 4, self.modes[ch] << 4 | self.codes[ch] >> 8, self.codes[ch] & 0xFF)) * 2
        return bytes(out)


class MCP4922(SPIDevice):
    """Microchip MCP4922 dual 12-bit SPI DAC."""

    def __init__(self, vref: float = 4.096, vdd: float | None = None) -> None:
        self.vref, self.vdd = vref, vdd
        self.codes = [0, 0]
        self.gain = [1, 1]

    def vout(self, ch: int) -> float:
        volts = self.vref * self.gain[ch & 1] * self.codes[ch & 1] / 4096.0
        return min(self.vdd if self.vdd is not None else 2 * self.vref, volts)

    def latch(self, data: bytes) -> None:
        if len(data) >= 2:
            w = data[0] << 8 | data[1]
            ch = w >> 15
            self.gain[ch] = 1 if w >> 13 & 1 else 2
            self.codes[ch] = w & 0x0FFF if w >> 12 & 1 else 0   # SHDN = 0 turns the output off


class AD9833(SPIDevice):
    """Analog Devices AD9833 SPI waveform generator (direct digital synthesis)."""

    clock_mode = 2

    def __init__(self, mclk_hz: float = 25e6) -> None:
        self.mclk_hz = mclk_hz
        self.ctrl = 0x0100
        self.freq = [0, 0]
        self.phase = [0, 0]
        self._low_first = [True, True]

    @property
    def freq0(self) -> int:
        return self.freq[0]

    @property
    def output_frequency_hz(self) -> float:
        return self.freq[self.ctrl >> 11 & 1] * self.mclk_hz / (1 << 28)

    @property
    def output_phase_deg(self) -> float:
        return self.phase[self.ctrl >> 10 & 1] * 360 / 4096

    @property
    def waveform(self) -> str:
        if self.ctrl & 0x0020:  # OPBITEN
            return "SQUARE"
        return "TRIANGLE" if (self.ctrl & 0x0002) else "SINE"

    @property
    def running(self) -> bool:
        return not self.ctrl & 0x01C0                       # reset, or a sleep mode

    def latch(self, data: bytes) -> None:
        for i in range(0, len(data) - 1, 2):
            w = data[i] << 8 | data[i + 1]
            kind = w >> 14
            if kind == 0:
                self.ctrl = w
                self._low_first = [True, True]
            elif kind == 3:
                self.phase[w >> 13 & 1] = w & 0x0FFF
            else:
                n, value = kind - 1, w & 0x3FFF
                if self.ctrl & 0x2000:                      # B28: the low half, then the high half
                    low, self._low_first[n] = self._low_first[n], not self._low_first[n]
                else:
                    low = not self.ctrl & 0x1000
                self.freq[n] = self.freq[n] & ~0x3FFF | value if low else self.freq[n] & 0x3FFF | value << 14


class AD5241(ReplyDevice):
    """Analog Devices AD5241 256-position I2C digital potentiometer."""

    DEFAULT_ADDR = 0x2C

    def __init__(self, r_ab: float = 10000.0) -> None:
        self.r_ab = r_ab
        self.wiper = 128
        self.shutdown = False

    @property
    def r_wb(self) -> float:
        return self.r_ab * (self.wiper / 256.0) + 60.0

    @property
    def r_wa(self) -> float:
        return self.r_ab * ((256 - self.wiper) / 256.0) + 60.0

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.shutdown = bool(data[0] & 0x20)
            if data[0] & 0x40:                              # RS: midscale
                self.wiper = 128
            elif len(data) >= 2:
                self.wiper = data[-1]

    def reply(self) -> bytes:
        return bytes([self.wiper])


class MCP41010(SPIDevice):
    """Microchip MCP41010 256-position SPI digital potentiometer."""

    def __init__(self, r_ab: float = 10000.0) -> None:
        self.r_ab = r_ab
        self.wiper = 128
        self.shutdown = False

    @property
    def r_wb(self) -> float:
        return self.r_ab * (self.wiper / 256.0) + 52.0

    @property
    def r_wa(self) -> float:
        return self.r_ab * ((256 - self.wiper) / 256.0) + 52.0

    def latch(self, data: bytes) -> None:
        if len(data) >= 2 and data[0] & 1:
            if data[0] >> 4 & 3 == 1:
                self.wiper, self.shutdown = data[1], False
            elif data[0] >> 4 & 3 == 2:
                self.shutdown = True


class INA219(ReplyDevice):
    """TI INA219 I2C current and power monitor. Averaging and conversion times are not modelled."""

    DEFAULT_ADDR = 0x40

    def __init__(self, r_shunt: float = 0.1) -> None:
        self.r_shunt = r_shunt
        self.shunt_v = 0.0
        self.bus_v = 0.0
        self.config = 0x399F
        self.calibration = 0
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        if len(data) >= 3:
            w = data[1] << 8 | data[2]
            if self.ptr == 0:
                self.config = 0x399F if w & 0x8000 else w
                self.calibration = 0 if w & 0x8000 else self.calibration
            elif self.ptr == 5:
                self.calibration = w & 0xFFFE

    def reply(self) -> bytes:
        limit = 0.04 * (1 << (self.config >> 11 & 3))       # range of the shunt voltage
        shunt = round(max(-limit, min(limit, self.shunt_v)) / 10e-6)
        bus = max(0, min(8191, round(self.bus_v / 4e-3)))
        current = shunt * self.calibration // 4096
        power = abs(current) * bus // 5000
        w = {0: self.config, 1: _word(shunt), 2: bus << 3 | 2, 3: power & 0xFFFF, 4: _word(current),
             5: self.calibration}.get(self.ptr, 0)
        return _bytes(w)


class INA260(ReplyDevice):
    """TI INA260 current, voltage and power monitor with a 2 mOhm shunt inside."""

    DEFAULT_ADDR = 0x40

    def __init__(self) -> None:
        self.current_a = 0.0
        self.bus_v = 0.0
        self.regs = {0: 0x6127, 6: 0, 7: 0}
        self.ptr = 0

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0]
            if len(data) >= 3 and self.ptr in self.regs:
                self.regs[self.ptr] = data[1] << 8 | data[2]
                if self.ptr == 0 and data[1] & 0x80:
                    self.regs = {0: 0x6127, 6: 0, 7: 0}

    def reply(self) -> bytes:
        current, bus = self.current_a / 1.25e-3, max(0.0, self.bus_v / 1.25e-3)
        power = min(0xFFFF, round(abs(self.current_a) * max(0.0, self.bus_v) / 10e-3))
        w = {1: _word(current), 2: min(0x7FFF, round(bus)), 3: power, 0xFE: 0x5449, 0xFF: 0x2270}
        return _bytes(w.get(self.ptr, self.regs.get(self.ptr, 0) | (8 if self.ptr == 6 else 0)))


class PAC1921(I2CDevice):
    """Microchip PAC1921 high-side power and current monitor, measuring freely at gain 1.

    Gain, integration time and the analog output are not modelled.
    """

    DEFAULT_ADDR = 0x4C

    def __init__(self) -> None:
        self.vbus = 5.0
        self.vsense = 0.02
        self.ptr = 0xFD
        self.regs = bytearray(256)
        self.regs[0xFD:0x100] = b"\x5B\x5D\x82"

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.ptr = data[0]
            for value in data[1:]:
                if self.ptr < 0x10:
                    self.regs[self.ptr] = value
                self.ptr = self.ptr + 1 & 0xFF

    def i2c_read(self, count: int) -> bytes:
        bus, sense = max(0.0, min(1.0, self.vbus / 32)), max(0.0, min(1.0, self.vsense / 0.1))
        for at, part in ((0x10, bus), (0x12, sense), (0x1D, bus * sense)):
            code = round(1023 * part) << 6
            self.regs[at:at + 2] = _bytes(code)
        out = bytes(self.regs[self.ptr + i & 0xFF] for i in range(count))
        self.ptr = self.ptr + count & 0xFF
        return out
