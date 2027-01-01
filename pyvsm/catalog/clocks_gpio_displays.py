"""Models of real-time clocks, I/O expanders, PWM and LED drivers, a character LCD and a graphic OLED."""

from __future__ import annotations

from datetime import datetime, timedelta

from .buses import I2CDevice, ReplyDevice, SPIDevice


def _to_bcd(v: int) -> int:
    v = max(0, min(99, int(v)))
    return ((v // 10) << 4) | (v % 10)


def _from_bcd(b: int) -> int:
    return ((b >> 4) & 0x0F) * 10 + (b & 0x0F)


class DS1307(I2CDevice):
    """Maxim DS1307 real-time clock with 56 bytes of RAM. `now` moves the clock on."""

    DEFAULT_ADDR = 0x68
    SIZE = 64
    # registers of second, minute, hour, day of the week, day, month, year; the first day of the week
    FIELDS, FIRST_DAY = (0, 1, 2, 3, 4, 5, 6), 1

    def __init__(self) -> None:
        self.mem = bytearray(self.SIZE)
        self.ptr = 0
        self._second_from = 0.0         # when the present second began
        self.set_datetime(2026, 12, 27, 12, 0, 0)

    def set_datetime(self, year: int, month: int, day: int, hour: int, minute: int, second: int, dow: int | None = None) -> None:
        s, m, h, w, d, mo, y = self.FIELDS
        when = datetime(year, month, day, hour, minute, second)
        self.mem[s] = _to_bcd(second)
        self.mem[m] = _to_bcd(minute)
        self.mem[h] = _to_bcd(hour)
        self.mem[w] = when.isoweekday() % 7 + self.FIRST_DAY if dow is None else dow & 7
        self.mem[d] = _to_bcd(day)
        self.mem[mo] = self.mem[mo] & 0x80 | _to_bcd(month)
        self.mem[y] = _to_bcd(year % 100)

    def _hour(self) -> int:
        value = self.mem[self.FIELDS[2]]
        if value & 0x40 and self.FIRST_DAY:                 # 12-hour mode of the Maxim clocks
            return _from_bcd(value & 0x1F) % 12 + (12 if value & 0x20 else 0)
        return _from_bcd(value & 0x3F)

    @property
    def running(self) -> bool:
        return not self.mem[0] & 0x80

    def tick_seconds(self, seconds: int = 1) -> None:
        if not self.running or seconds <= 0:
            return
        s, m, h, w, d, mo, y = self.FIELDS
        mem, twelve = self.mem, self.mem[h] & 0x40 if self.FIRST_DAY else 0
        flags = mem[s] & 0x80
        try:
            when = datetime(2000 + _from_bcd(mem[y]), _from_bcd(mem[mo] & 0x1F), _from_bcd(mem[d] & 0x3F), self._hour(),
                            _from_bcd(mem[m] & 0x7F), min(59, _from_bcd(mem[s] & 0x7F)))
        except ValueError:                                  # the program wrote a date that does not exist
            when = datetime(2000, 1, 1)
        later = when + timedelta(seconds=int(seconds))
        weekday = (mem[w] - self.FIRST_DAY + (later.date() - when.date()).days) % 7 + self.FIRST_DAY
        self.set_datetime(later.year, later.month, later.day, later.hour, later.minute, later.second, weekday)
        mem[s] |= flags
        if twelve:
            mem[h] = 0x40 | (0x20 if later.hour >= 12 else 0) | _to_bcd(later.hour % 12 or 12)

    def update(self) -> None:
        """Bring the registers to the present time."""
        if self.now is None:
            return
        if not self.running:
            self._second_from = self.now
        seconds = int(self.now - self._second_from + 1e-9)
        if seconds > 0:
            self.tick_seconds(seconds)
            self._second_from += seconds

    def _store(self, at: int, value: int) -> None:
        self.mem[at] = value
        if at == self.FIELDS[0]:
            self._second_from = self.now or 0.0             # writing the seconds starts a new second

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.update()
        self.ptr = data[0] % self.SIZE
        for b in data[1:]:
            self._store(self.ptr, b)
            self.ptr = (self.ptr + 1) % self.SIZE

    def i2c_start_read(self) -> None:
        self.update()

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.mem[self.ptr])
            self.ptr = (self.ptr + 1) % self.SIZE
        return bytes(out)

    @property
    def square_wave_hz(self) -> float:
        """Frequency of the SQW output, 0 while it is a plain level."""
        return (1.0, 4096.0, 8192.0, 32768.0)[self.mem[7] & 3] if self.mem[7] & 0x10 else 0.0

    @property
    def square_wave_level(self) -> int:
        return self.mem[7] >> 7


class DS3231(DS1307):
    """Maxim DS3231/DS3232 RTC with a temperature sensor. The alarms are stored but do not trigger."""

    SIZE = 0x13

    def __init__(self, temp_c: float = 25.25) -> None:
        super().__init__()
        self.temp_c = temp_c
        self.mem[0x0E], self.mem[0x0F] = 0x1C, 0x88         # square wave off, oscillator stop flag set

    @property
    def running(self) -> bool:
        return True

    def i2c_start_read(self) -> None:
        super().i2c_start_read()
        quarter = round(max(-40, min(85, self.temp_c)) * 4)
        self.mem[0x11], self.mem[0x12] = quarter >> 2 & 0xFF, (quarter & 3) << 6

    def _store(self, at: int, value: int) -> None:
        if at < 0x11:
            super()._store(at, value & (self.mem[0x0F] | 0x7C) if at == 0x0F else value)

    @property
    def square_wave_hz(self) -> float:
        return 0.0 if self.mem[0x0E] & 4 else (1.0, 1024.0, 4096.0, 8192.0)[self.mem[0x0E] >> 3 & 3]

    @property
    def square_wave_level(self) -> int:
        return 1


class PCF8563(DS1307):
    """NXP PCF8563 real-time clock. Alarm, timer and clock output are stored but do nothing."""

    DEFAULT_ADDR = 0x51
    SIZE = 16
    FIELDS, FIRST_DAY = (2, 3, 4, 6, 5, 7, 8), 0

    @property
    def running(self) -> bool:
        return not self.mem[0] & 0x20

    @property
    def square_wave_hz(self) -> float:
        return 0.0


class MCP23017(I2CDevice):
    """Microchip MCP23017 16-bit I2C I/O expander with its interrupts."""

    DEFAULT_ADDR = 0x20
    IODIR, IPOL, GPINTEN, DEFVAL, INTCON, IOCON, GPPU, INTF, INTCAP, GPIO, OLAT = range(0, 22, 2)

    def __init__(self) -> None:
        self.regs = bytearray(0x16)
        self.regs[0x00] = self.regs[0x01] = 0xFF            # all pins are inputs
        self.ext = [0, 0]
        self.ptr = 0

    ext_a = property(lambda self: self.ext[0])
    ext_b = property(lambda self: self.ext[1])
    inta = property(lambda self: bool(self.regs[self.INTF]))
    intb = property(lambda self: bool(self.regs[self.INTF + 1]))

    def port(self, n: int) -> int:
        """Levels at the pins of a port, before the polarity register."""
        direction = self.regs[self.IODIR + n]
        return self.ext[n] & direction | self.regs[self.OLAT + n] & ~direction & 0xFF

    def set_external(self, n: int, val: int) -> None:
        r, before = self.regs, self.port(n)
        self.ext[n] = val & 0xFF
        level = self.port(n)
        compare = r[self.INTCON + n]
        wrong = ((level ^ r[self.DEFVAL + n]) & compare | (level ^ before) & ~compare) & r[self.GPINTEN + n] & r[self.IODIR + n]
        if wrong and not r[self.INTF + n]:                  # the first change is captured until it is read
            r[self.INTF + n], r[self.INTCAP + n] = wrong, level

    def set_external_a(self, val: int) -> None:
        self.set_external(0, val)

    def _address(self, value: int) -> int:
        if self.regs[self.IOCON] & 0x80:                    # BANK = 1: the registers of a port are together
            return (value & 0x0F) << 1 | value >> 4 & 1
        return value

    def _next(self) -> None:
        if not self.regs[self.IOCON] & 0x20:
            self.ptr = (self.ptr + 1) % 0x16
        elif not self.regs[self.IOCON] & 0x80:
            self.ptr ^= 1                                   # byte mode toggles between the two ports

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = self._address(data[0]) % 0x16
        for b in data[1:]:
            self._put(b)

    def _put(self, b: int) -> None:
        group = self.ptr & ~1
        if group == self.IOCON:
            self.regs[self.IOCON] = self.regs[self.IOCON + 1] = b & 0xFE
        elif group in (self.GPIO, self.OLAT):
            self.regs[self.OLAT + (self.ptr & 1)] = b
        elif group not in (self.INTF, self.INTCAP):
            self.regs[self.ptr] = b
        self._next()

    def _peek(self) -> int:
        group, n = self.ptr & ~1, self.ptr & 1
        return self.port(n) ^ self.regs[self.IPOL + n] if group == self.GPIO else self.regs[self.ptr]

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            group, n = self.ptr & ~1, self.ptr & 1
            out.append(self._peek())
            if group in (self.GPIO, self.INTCAP):
                self.regs[self.INTF + n] = 0
                self.set_external(n, self.ext[n])           # a level compared with DEFVAL asks again
            self._next()
        return bytes(out)


class PCF8574(I2CDevice):
    """NXP PCF8574 8-bit quasi-bidirectional I2C I/O expander."""

    DEFAULT_ADDR = 0x27

    def __init__(self) -> None:
        self.latch = 0xFF
        self.ext_in = 0xFF
        self.seen = 0xFF

    @property
    def interrupt(self) -> bool:
        return self.latch & self.ext_in != self.seen

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.latch = data[-1] & 0xFF
            self.seen = self.latch & self.ext_in

    def i2c_read(self, count: int) -> bytes:
        self.seen = self.latch & self.ext_in
        return bytes([self.seen] * count)


class PCA9685(I2CDevice):
    """NXP PCA9685 16-channel 12-bit I2C PWM / servo controller."""

    DEFAULT_ADDR = 0x40

    def __init__(self, osc_hz: float = 25e6) -> None:
        self.osc_hz = osc_hz
        self.regs = bytearray(256)
        self.regs[0], self.regs[1] = 0x11, 0x04             # asleep; push-pull outputs
        self.regs[2:6] = b"\xE2\xE4\xE8\xE0"
        for ch in range(16):
            self.regs[0x09 + 4 * ch] = 0x10                 # every channel fully off
        self.regs[0xFE] = 0x1E                              # 200 Hz
        self.ptr = 0

    @property
    def pwm_freq_hz(self) -> float:
        return self.osc_hz / (4096.0 * (self.regs[0xFE] + 1))

    @property
    def asleep(self) -> bool:
        return bool(self.regs[0] & 0x10)

    def channel(self, ch: int) -> tuple[int, int] | bool:
        """(count at which the output turns on, count at which it turns off), or a constant level."""
        r = self.regs[0x06 + 4 * ch:0x0A + 4 * ch]
        if r[3] & 0x10:
            return False
        if r[1] & 0x10:
            return True
        on, off = r[0] | (r[1] & 15) << 8, r[2] | (r[3] & 15) << 8
        return (on, off) if on != off else False

    def channel_duty(self, ch: int) -> float:
        value = self.channel(ch & 15)
        return float(value) if isinstance(value, bool) else (value[1] - value[0]) % 4096 / 4096.0

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0]
        for b in data[1:]:
            if 0xFA <= self.ptr <= 0xFD:                    # all channels at once
                for ch in range(16):
                    self.regs[6 + 4 * ch + self.ptr - 0xFA] = b
            elif self.ptr == 0:
                self.regs[0] = b & 0x7F
            elif self.ptr != 0xFE or self.asleep:           # the prescaler is locked while the outputs run
                self.regs[self.ptr] = max(3, b) if self.ptr == 0xFE else b
            self._next()

    def _next(self) -> None:
        if self.regs[0] & 0x20:
            self.ptr = 0 if self.ptr == 0x45 else self.ptr + 1 & 0xFF

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.regs[self.ptr])
            self._next()
        return bytes(out)


# Segments of the BCD decoder: bit 6 is A, bit 0 is G, as in the MAX7219.
_CODE_B = (0x7E, 0x30, 0x6D, 0x79, 0x33, 0x5B, 0x5F, 0x70, 0x7F, 0x7B, 0x01, 0x4F, 0x37, 0x0E, 0x67, 0x00)


class MAX7219(SPIDevice):
    """Maxim MAX7219 driver for 8 seven-segment digits or an 8x8 LED matrix, with its output for a chain."""

    def __init__(self) -> None:
        self.digits = bytearray(8)
        self.decode_mode = 0
        self.intensity = 0
        self.scan_limit = 7
        self.shutdown = 0                                   # 1 is normal operation, as in the register
        self.test = 0
        self.chain = 0

    # The shift register keeps its contents between two transfers.
    def spi_open(self) -> None:
        pass

    def spi_bit_out(self) -> int:
        return self.chain >> 15 & 1

    def spi_bit_in(self, bit: int) -> None:
        self.chain = self.chain << 1 & 0xFFFF | bit

    def spi_close(self) -> None:
        reg, val = self.chain >> 8 & 0x0F, self.chain & 0xFF
        if 1 <= reg <= 8:
            self.digits[reg - 1] = val
        elif reg == 0x09:
            self.decode_mode = val
        elif reg == 0x0A:
            self.intensity = val & 0x0F
        elif reg == 0x0B:
            self.scan_limit = val & 0x07
        elif reg == 0x0C:
            self.shutdown = val & 1
        elif reg == 0x0F:
            self.test = val & 1

    def segments(self) -> bytes:
        """Lit segments per digit: bit 7 is the point, bits 6..0 are A..G."""
        if self.test:
            return b"\xFF" * 8
        if not self.shutdown:
            return bytes(8)
        return bytes(0 if n > self.scan_limit else value & 0x80 | _CODE_B[value & 15] if self.decode_mode >> n & 1 else value
                     for n, value in enumerate(self.digits))


class TM1637:
    """Titan Micro TM1637 4/6-digit seven-segment driver with its own two-wire bus. No keys are connected."""

    def __init__(self) -> None:
        self.segments = bytearray(6)
        self.brightness = 7
        self.display_on = True
        self.address, self.fixed = 0, False

    def write_digits(self, start_addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            if start_addr + i < 6:
                self.segments[start_addr + i] = b

    def message(self, data: bytes) -> None:
        """Everything between a start and a stop condition."""
        if not data:
            return
        kind = data[0] >> 6
        if kind == 1:
            self.fixed = bool(data[0] & 4)
        elif kind == 2:
            self.brightness, self.display_on = data[0] & 7, bool(data[0] & 8)
        elif kind == 3:
            self.address = data[0] & 7
            for b in data[1:]:
                self.write_digits(self.address, bytes([b]))
                if not self.fixed:
                    self.address = (self.address + 1) % 6


class HD44780:
    """Hitachi HD44780 character LCD controller (DDRAM, CGRAM, cursor, display shift)."""

    def __init__(self, cols: int = 16, rows: int = 2) -> None:
        self.cols = cols
        self.rows = rows
        self.ddram = bytearray(b" " * 128)
        self.cgram = bytearray(64)
        self.addr = 0
        self.in_cgram = False
        self.display_on = True
        self.cursor_on = self.blink = False
        self.increment, self.shifting = 1, False
        self.shift = 0
        self.two_lines = rows > 1

    def write_command(self, cmd: int) -> None:
        cmd &= 0xFF
        if cmd & 0x80:                                      # DDRAM address
            self.addr, self.in_cgram = cmd & 0x7F, False
        elif cmd & 0x40:                                    # CGRAM address
            self.addr, self.in_cgram = cmd & 0x3F, True
        elif cmd & 0x20:                                    # function set: the interface width is up to the pins
            self.two_lines = bool(cmd & 8)
        elif cmd & 0x10:                                    # move the cursor or the display
            step = 1 if cmd & 4 else -1
            if cmd & 8:
                self.shift = (self.shift - step) % self._length()
            else:
                self._move(step)
        elif cmd & 0x08:
            self.display_on, self.cursor_on, self.blink = bool(cmd & 4), bool(cmd & 2), bool(cmd & 1)
        elif cmd & 0x04:                                    # entry mode
            self.increment, self.shifting = 1 if cmd & 2 else -1, bool(cmd & 1)
        elif cmd:                                           # clear, or return home
            if cmd == 1:
                self.ddram[:] = b" " * 128
                self.increment = 1
            self.addr, self.in_cgram, self.shift = 0, False, 0

    def _length(self) -> int:
        return 40 if self.two_lines else 80

    def _move(self, step: int) -> None:
        """The lines of 40 characters begin at 0x00 and 0x40, and one continues in the other."""
        if self.in_cgram:
            self.addr = self.addr + step & 0x3F
        elif self.two_lines:
            column = (self.addr & 0x3F) + (40 if self.addr & 0x40 else 0)
            column = (column + step) % 80
            self.addr = column if column < 40 else 0x40 + column - 40
        else:
            self.addr = (self.addr + step) % 80

    def write_data(self, byte: int) -> None:
        if self.in_cgram:
            self.cgram[self.addr & 0x3F] = byte & 0xFF
        else:
            self.ddram[self.addr & 0x7F] = byte & 0xFF
            if self.shifting:
                self.shift = (self.shift + self.increment) % self._length()
        self._move(self.increment)

    def read_data(self) -> int:
        value = self.cgram[self.addr & 0x3F] if self.in_cgram else self.ddram[self.addr & 0x7F]
        self._move(self.increment)
        return value

    def write_text(self, text: str) -> None:
        for ch in text:
            self.write_data(ord(ch))

    def cells(self) -> list[bytes]:
        """Character codes that the glass shows, row by row; blanks while the display is off."""
        if not self.display_on:
            return [b" " * self.cols] * self.rows
        out = []
        for row in range(self.rows):
            line = 0x40 if row & 1 else 0
            first = self.cols if row >= 2 else 0            # rows 3 and 4 continue rows 1 and 2
            if row & 1 and not self.two_lines:
                out.append(b" " * self.cols)
                continue
            out.append(bytes(self.ddram[line + (first + self.shift + i) % self._length()] for i in range(self.cols)))
        return out

    def lines(self) -> list[str]:
        return [row.decode("ascii", errors="replace") for row in self.cells()]


class SSD1306(ReplyDevice):
    """Solomon Systech SSD1306 128x64 monochrome I2C OLED controller. Scrolling is not modelled."""

    DEFAULT_ADDR = 0x3C
    # Number of argument bytes of the commands that have some.
    _ARGUMENTS = {0x20: 1, 0x21: 2, 0x22: 2, 0x26: 6, 0x27: 6, 0x29: 5, 0x2A: 5, 0x81: 1, 0x8D: 1, 0xA3: 2, 0xA8: 1,
                  0xD3: 1, 0xD5: 1, 0xD9: 1, 0xDA: 1, 0xDB: 1}

    def __init__(self, width: int = 128, height: int = 64) -> None:
        self.width = width
        self.height = height
        self.pages = height // 8
        self.fb = bytearray(width * self.pages)
        self.reset()

    def reset(self) -> None:
        self.display_on = self.charge_pump = self.inverted = self.all_on = False
        self.page = self.col = 0
        self.mode = 2                                       # page addressing
        self.columns, self.page_range = [0, self.width - 1], [0, 7]
        self.remap = self.flipped = False
        self.start_line = self.offset = 0
        self.contrast = 0x7F
        self._command: list[int] = []

    def i2c_write(self, data: bytes) -> None:
        at = 0
        while at < len(data):
            control = data[at]
            end = at + 2 if control & 0x80 else len(data)   # Co = 1: only one byte follows
            for b in data[at + 1:end]:
                self.data_byte(b) if control & 0x40 else self.command(b)
            at = end

    def command(self, value: int) -> None:
        self._command.append(value)
        c, *arguments = self._command
        if len(arguments) < self._ARGUMENTS.get(c, 0):
            return
        self._command = []
        if c <= 0x0F:
            self.col = self.col & 0xF0 | c
        elif c <= 0x1F:
            self.col = self.col & 0x0F | (c & 0x07) << 4
        elif c == 0x20:
            self.mode = arguments[0] & 3
        elif c == 0x21:
            self.columns = [a & 0x7F for a in arguments]
            self.col = self.columns[0]
        elif c == 0x22:
            self.page_range = [a & 7 for a in arguments]
            self.page = self.page_range[0]
        elif 0x40 <= c <= 0x7F:
            self.start_line = c & 0x3F
        elif c == 0x81:
            self.contrast = arguments[0]
        elif c == 0x8D:
            self.charge_pump = bool(arguments[0] & 4)
        elif c in (0xA0, 0xA1):
            self.remap = c == 0xA1
        elif c in (0xA4, 0xA5):
            self.all_on = c == 0xA5
        elif c in (0xA6, 0xA7):
            self.inverted = c == 0xA7
        elif c in (0xAE, 0xAF):
            self.display_on = c == 0xAF
        elif 0xB0 <= c <= 0xB7:
            self.page = c & 7
        elif 0xC0 <= c <= 0xCF:
            self.flipped = bool(c & 8)
        elif c == 0xD3:
            self.offset = arguments[0] & 0x3F

    def data_byte(self, value: int) -> None:
        self.fb[(self.page % self.pages) * self.width + self.col % self.width] = value
        if self.mode == 2:
            self.col = (self.col + 1) % self.width
        elif self.mode == 1:                                # vertical: down the pages first
            self.page = self.page_range[0] if self.page == self.page_range[1] else self.page + 1 & 7
            if self.page == self.page_range[0]:
                self._next_column()
        elif self._next_column():
            self.page = self.page_range[0] if self.page == self.page_range[1] else self.page + 1 & 7

    def _next_column(self) -> bool:
        wrapped = self.col == self.columns[1]
        self.col = self.columns[0] if wrapped else (self.col + 1) % self.width
        return wrapped

    def reply(self) -> bytes:
        return bytes([0x00 if self.display_on else 0x40])

    def pixel(self, x: int, y: int) -> int:
        return (self.fb[(y // 8) * self.width + x] >> (y % 8)) & 1

    def image(self) -> bytes:
        """What the glass shows, as pages of 8 rows like the memory. Modules are mounted for A1 and C8."""
        if not self.display_on or not self.charge_pump:
            return bytes(len(self.fb))
        if self.all_on:
            return b"\xFF" * len(self.fb)
        rows = self.pages * 8
        shift = (self.start_line + self.offset) % rows
        out = bytearray(len(self.fb))
        for x in range(self.width):
            column = x if self.remap else self.width - 1 - x
            word = sum(self.fb[page * self.width + column] << 8 * page for page in range(self.pages))
            word = (word >> shift | word << rows - shift) & (1 << rows) - 1
            if not self.flipped:
                word = int(f"{word:0{rows}b}"[::-1], 2)
            if self.inverted:
                word ^= (1 << rows) - 1
            for page in range(self.pages):
                out[page * self.width + x] = word >> 8 * page & 0xFF
        return bytes(out)
