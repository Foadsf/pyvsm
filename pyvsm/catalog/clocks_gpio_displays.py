"""Clean-room Real-Time Clocks, GPIO Expanders, PWM/LED Drivers, HD44780 LCD, and SSD1306 OLED."""

from __future__ import annotations

from .buses import I2CDevice, SPIDevice


def _to_bcd(v: int) -> int:
    v = max(0, min(99, int(v)))
    return ((v // 10) << 4) | (v % 10)


def _from_bcd(b: int) -> int:
    return ((b >> 4) & 0x0F) * 10 + (b & 0x0F)


class DS1307(I2CDevice):
    DEFAULT_ADDR = 0x68

    def __init__(self) -> None:
        self.mem = bytearray(64)
        self.ptr = 0
        self.set_datetime(2026, 12, 27, 12, 0, 0)

    def set_datetime(self, year: int, month: int, day: int, hour: int, minute: int, second: int, dow: int = 1) -> None:
        self.mem[0] = _to_bcd(second) & 0x7F
        self.mem[1] = _to_bcd(minute)
        self.mem[2] = _to_bcd(hour) & 0x3F
        self.mem[3] = dow & 7
        self.mem[4] = _to_bcd(day)
        self.mem[5] = _to_bcd(month)
        self.mem[6] = _to_bcd(year % 100)

    def tick_seconds(self, seconds: int = 1) -> None:
        if self.mem[0] & 0x80:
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


class DS3231(DS1307):
    """Maxim DS3231/DS3232 TCXO RTC with internal temperature registers 0x11 (MSB) & 0x12 (LSB)."""

    def __init__(self, temp_c: float = 25.25) -> None:
        super().__init__()
        self.temp_c = temp_c

    def i2c_read(self, count: int) -> bytes:
        if self.ptr == 0x11:
            q = int(round(self.temp_c * 4.0))
            msb = (q >> 2) & 0xFF
            lsb = (q & 3) << 6
            return bytes([msb, lsb])[:count]
        return super().i2c_read(count)


class PCF8563(DS1307):
    DEFAULT_ADDR = 0x51


class MCP23017(I2CDevice):
    """Microchip MCP23017 16-bit I2C GPIO Expander with interrupt capture and clear-on-read."""

    DEFAULT_ADDR = 0x20

    def __init__(self) -> None:
        self.regs = bytearray(0x16)
        self.regs[0x00] = 0xFF  # IODIRA
        self.regs[0x01] = 0xFF  # IODIRB
        self.ext_a = 0x00
        self.ext_b = 0x00
        self.inta = False
        self.intb = False
        self.ptr = 0

    def set_external_a(self, val: int) -> None:
        changed = (val ^ self.ext_a) & self.regs[0x00] & self.regs[0x04]  # GPINTENA
        self.ext_a = val & 0xFF
        if changed:
            self.regs[0x0E] = changed  # INTFA
            self.regs[0x10] = self.ext_a  # INTCAPA
            self.inta = True

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] % len(self.regs)
        for b in data[1:]:
            self.regs[self.ptr] = b
            if self.ptr == 0x12:
                self.regs[0x14] = b
            elif self.ptr == 0x13:
                self.regs[0x15] = b
            self.ptr = (self.ptr + 1) % len(self.regs)

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            if self.ptr == 0x12:
                iodir = self.regs[0x00]
                out.append((self.ext_a & iodir) | (self.regs[0x14] & (~iodir & 0xFF)))
                self.inta = False
                self.regs[0x0E] = 0
            elif self.ptr == 0x13:
                iodir = self.regs[0x01]
                out.append((self.ext_b & iodir) | (self.regs[0x15] & (~iodir & 0xFF)))
                self.intb = False
                self.regs[0x0F] = 0
            else:
                out.append(self.regs[self.ptr])
            self.ptr = (self.ptr + 1) % len(self.regs)
        return bytes(out)


class PCF8574(I2CDevice):
    """NXP PCF8574 8-bit quasi-bidirectional I2C I/O expander."""

    DEFAULT_ADDR = 0x27

    def __init__(self) -> None:
        self.latch = 0xFF
        self.ext_in = 0xFF

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.latch = data[-1] & 0xFF

    def i2c_read(self, count: int) -> bytes:
        return bytes([self.latch & self.ext_in] * count)


class PCA9685(I2CDevice):
    """NXP PCA9685 16-channel 12-bit I2C PWM / Servo Controller."""

    DEFAULT_ADDR = 0x40

    def __init__(self, osc_hz: float = 25e6) -> None:
        self.osc_hz = osc_hz
        self.regs = bytearray(256)
        self.regs[0xFE] = 0x1E  # ~200 Hz default prescaler
        self.ptr = 0

    @property
    def pwm_freq_hz(self) -> float:
        return self.osc_hz / (4096.0 * (self.regs[0xFE] + 1))

    def channel_duty(self, ch: int) -> float:
        base = 0x06 + (ch & 0x0F) * 4
        on = self.regs[base] | ((self.regs[base + 1] & 0x0F) << 8)
        off = self.regs[base + 2] | ((self.regs[base + 3] & 0x0F) << 8)
        if self.regs[base + 1] & 0x10:
            return 1.0
        if self.regs[base + 3] & 0x10:
            return 0.0
        return ((off - on) % 4096) / 4096.0

    def i2c_write(self, data: bytes) -> None:
        if not data:
            return
        self.ptr = data[0] & 0xFF
        ai = bool(self.regs[0x00] & 0x20)
        for b in data[1:]:
            self.regs[self.ptr] = b
            if ai:
                self.ptr = (self.ptr + 1) & 0xFF

    def i2c_read(self, count: int) -> bytes:
        return bytes(self.regs[(self.ptr + i) & 0xFF] for i in range(count))


class MAX7219(SPIDevice):
    """Maxim MAX7219 8-digit 7-segment / 8x8 LED matrix SPI driver."""

    def __init__(self) -> None:
        self.digits = bytearray(8)
        self.decode_mode = 0
        self.intensity = 0
        self.scan_limit = 7
        self.shutdown = 0

    def spi_transfer(self, tx: bytes) -> bytes:
        for i in range(0, len(tx) - 1, 2):
            reg, val = tx[i] & 0x0F, tx[i + 1]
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
        return bytes(len(tx))


class TM1637:
    """Titan Micro TM1637 4/6-digit 7-segment 2-wire display driver."""

    def __init__(self) -> None:
        self.segments = bytearray(6)
        self.brightness = 7
        self.display_on = True

    def write_digits(self, start_addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            if start_addr + i < 6:
                self.segments[start_addr + i] = b


class HD44780:
    """Hitachi HD44780 16x2 / 20x4 character LCD controller (8-bit & 4-bit, DDRAM + CGRAM)."""

    def __init__(self, cols: int = 16, rows: int = 2) -> None:
        self.cols = cols
        self.rows = rows
        self.ddram = bytearray(b" " * 128)
        self.cgram = bytearray(64)
        self.addr = 0
        self.in_cgram = False
        self.display_on = True
        self.cursor_on = False

    def write_command(self, cmd: int) -> None:
        cmd &= 0xFF
        if cmd == 0x01:  # Clear display
            self.ddram[:] = b" " * 128
            self.addr = 0
            self.in_cgram = False
        elif cmd == 0x02:  # Return home
            self.addr = 0
            self.in_cgram = False
        elif (cmd & 0xF8) == 0x08:  # Display on/off
            self.display_on = bool(cmd & 0x04)
            self.cursor_on = bool(cmd & 0x02)
        elif (cmd & 0xC0) == 0x40:  # Set CGRAM addr
            self.addr = cmd & 0x3F
            self.in_cgram = True
        elif cmd & 0x80:  # Set DDRAM addr
            self.addr = cmd & 0x7F
            self.in_cgram = False

    def write_data(self, byte: int) -> None:
        if self.in_cgram:
            self.cgram[self.addr & 0x3F] = byte & 0xFF
            self.addr = (self.addr + 1) & 0x3F
        else:
            self.ddram[self.addr & 0x7F] = byte & 0xFF
            self.addr = (self.addr + 1) & 0x7F

    def write_text(self, text: str) -> None:
        for ch in text:
            self.write_data(ord(ch))

    def lines(self) -> list[str]:
        offsets = [0x00, 0x40, 0x14, 0x54][:self.rows]
        return [self.ddram[o:o + self.cols].decode("ascii", errors="replace") for o in offsets]


class SSD1306(I2CDevice):
    """Solomon Systech SSD1306 128x64 monochrome I2C OLED controller."""

    DEFAULT_ADDR = 0x3C

    def __init__(self, width: int = 128, height: int = 64) -> None:
        self.width = width
        self.height = height
        self.pages = height // 8
        self.fb = bytearray(width * self.pages)
        self.display_on = False
        self.page = 0
        self.col = 0

    def i2c_write(self, data: bytes) -> None:
        if len(data) < 2:
            return
        ctrl = data[0]
        payload = data[1:]
        if ctrl == 0x00:  # commands
            for c in payload:
                if c == 0xAE:
                    self.display_on = False
                elif c == 0xAF:
                    self.display_on = True
                elif 0xB0 <= c <= 0xB7:
                    self.page = c & 7
                elif c <= 0x0F:
                    self.col = (self.col & 0xF0) | (c & 0x0F)
                elif 0x10 <= c <= 0x1F:
                    self.col = (self.col & 0x0F) | ((c & 0x0F) << 4)
        elif ctrl == 0x40:  # GDDRAM pixel bytes
            for b in payload:
                idx = (self.page % self.pages) * self.width + (self.col % self.width)
                self.fb[idx] = b
                self.col = (self.col + 1) % self.width

    def i2c_read(self, count: int) -> bytes:
        return bytes([0x00 if self.display_on else 0x40] * count)

    def pixel(self, x: int, y: int) -> int:
        return (self.fb[(y // 8) * self.width + x] >> (y % 8)) & 1
