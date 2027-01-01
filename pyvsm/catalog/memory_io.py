"""Models of SPI memories, further I/O expanders, the DS1302 clock and the PCF8591 converter."""

from __future__ import annotations

from .buses import I2CDevice, SPIDevice
from .clocks_gpio_displays import DS1307, MCP23017


class MCP23S17(MCP23017, SPIDevice):
    """Microchip MCP23S17: the registers of the MCP23017 behind an operation code with three address bits."""

    def __init__(self, address: int = 0) -> None:
        super().__init__()
        self.address = address
        self.changed = False

    def begin(self) -> None:
        self._place, self._mine, self._reading = 0, False, False

    @property
    def answering(self) -> bool:
        """Only the chip that is addressed drives SO; several can share one chip select."""
        return self._mine and self._reading and self._place >= 2

    def next_byte(self) -> int:
        return self._peek() if self.answering else 0

    def byte_in(self, value: int) -> None:
        self._place += 1
        if self._place == 1:
            wanted = self.address if self.regs[self.IOCON] & 8 else 0       # without HAEN the address pins do not count
            self._mine, self._reading = value & 0xFE == 0x40 | wanted << 1, bool(value & 1)
        elif self._mine and self._place == 2:
            self.ptr = self._address(value) % 0x16
        elif self._mine:
            if self._reading:
                self.i2c_read(1)                            # what was shifted out has been read, with its consequences
            else:
                self._put(value)
            self.changed = True

    def end(self) -> None:
        pass


class MCP23008(MCP23017):
    """Microchip MCP23008: one port, and its registers one after the other."""

    def _address(self, value: int) -> int:
        return value % 11 * 2

    def _next(self) -> None:
        if not self.regs[self.IOCON] & 0x20:
            self.ptr = (self.ptr + 2) % 0x16


class PCF8575(I2CDevice):
    """NXP PCF8575, 16 quasi-bidirectional pins: the low byte first, then the high one, and so on."""

    DEFAULT_ADDR = 0x20

    def __init__(self) -> None:
        self.latch = self.ext_in = self.seen = 0xFFFF
        self._high = False

    @property
    def interrupt(self) -> bool:
        return self.latch & self.ext_in != self.seen

    def i2c_write(self, data: bytes) -> None:
        for n, value in enumerate(data):
            self.latch = self.latch & 0x00FF | value << 8 if n & 1 else self.latch & 0xFF00 | value
        self.seen = self.latch & self.ext_in

    def i2c_start_read(self) -> None:
        self._high = False

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            self.seen = self.latch & self.ext_in
            out.append(self.seen >> 8 if self._high else self.seen & 0xFF)
            self._high = not self._high
        return bytes(out)


# Bytes, bytes of a page, address bytes
SPI_EEPROM_SIZES = {"25LC010": (128, 16, 1), "25LC020": (256, 16, 1), "25LC040": (512, 16, 1), "25LC080": (1024, 16, 2), "25LC160": (2048, 16, 2),
                    "25LC320": (4096, 32, 2), "25LC640": (8192, 32, 2), "25LC128": (16384, 64, 2), "25LC256": (32768, 64, 2),
                    "25LC512": (65536, 128, 2), "25LC1024": (131072, 256, 3)}


class SPIEEPROM(SPIDevice):
    """Microchip 25xx SPI EEPROM: read, page write with its 5 ms, write enable, status with block protection."""
    WRITE_S = 5e-3

    def __init__(self, size: int = 32768, page: int = 64, address_bytes: int = 2) -> None:
        self.mem = bytearray(b"\xFF" * size)
        self.size, self.page, self.address_bytes = size, page, address_bytes
        self.wren, self.writing, self.status, self.busy_until = False, False, 0, -1.0

    @property
    def busy(self) -> bool:
        if self.now is not None and self.now < self.busy_until:
            return True
        if self.writing:                                    # the write enable latch falls when the write is complete
            self.writing = self.wren = False
        return False

    def power_up(self) -> None:
        self.wren = self.writing = False

    def _target(self, data: bytes) -> int:
        address = int.from_bytes(data[1:1 + self.address_bytes], "big")
        if self.size == 512:                                # the ninth address bit is part of the instruction
            address |= (data[0] >> 3 & 1) << 8
        return address % self.size

    def _command(self, data: bytes) -> int:
        return data[0] & 0xF7 if self.size == 512 else data[0]

    def next_byte(self) -> int:
        data = self._received
        if not data:
            return 0
        command, head = self._command(data), 1 + self.address_bytes
        if command == 5:
            return self.busy | self.wren << 1 | self.status
        if command == 3 and len(data) >= head and not self.busy:
            return self.mem[(self._target(data) + len(data) - head) % self.size]
        return 0

    def byte_in(self, value: int) -> None:
        self._received.append(value)

    def latch(self, data: bytes) -> None:
        """Writing begins when the chip select rises."""
        if self.busy:
            return
        command, head = self._command(data), 1 + self.address_bytes
        if command in (4, 6):
            self.wren = command == 6
        elif self.wren and command == 1 and len(data) >= 2:
            self.status = data[1] & (0x8C if self.address_bytes > 1 else 0x0C)      # the small ones have no WPEN
            self._busy()
        elif self.wren and command == 2 and len(data) > head:
            at = self._target(data)
            base = at & ~(self.page - 1)
            guarded = (0, self.size // 4, self.size // 2, self.size)[self.status >> 2 & 3]
            if at < self.size - guarded:
                for k, value in enumerate(data[head:]):     # beyond the page it goes on at the page's beginning
                    self.mem[base | at + k & self.page - 1] = value
            self._busy()

    def _busy(self) -> None:
        self.writing, self.busy_until = True, (self.now or 0.0) + self.WRITE_S


class SPIRAM(SPIDevice):
    """Microchip 23LC1024, 128 KB, in single-bit mode. The mode register chooses byte, page or sequential access."""
    SIZE, PAGE = 131072, 32

    def __init__(self) -> None:
        self.mem = bytearray(self.SIZE)
        self.mode = 0x40

    def begin(self) -> None:
        self._head, self._at = bytearray(), 0

    def _advance(self) -> None:
        if self.mode & 0xC0 == 0x40:
            self._at = (self._at + 1) % self.SIZE
        elif self.mode & 0xC0 == 0x80:
            self._at = self._at & ~(self.PAGE - 1) | self._at + 1 & self.PAGE - 1

    def next_byte(self) -> int:
        head = self._head
        if head and head[0] == 5:
            return self.mode
        return self.mem[self._at] if len(head) == 4 and head[0] == 3 else 0

    def byte_in(self, value: int) -> None:
        head = self._head
        if len(head) < 4:
            head.append(value)
            if len(head) == 2 and head[0] == 1:
                self.mode = value & 0xC0
            if len(head) == 4:
                self._at = int.from_bytes(head[1:4], "big") % self.SIZE
        elif head[0] in (2, 3):
            if head[0] == 2:
                self.mem[self._at] = value
            self._advance()

    def end(self) -> None:
        pass


class DS1302(DS1307):
    """Maxim DS1302 clock with 31 bytes of RAM, behind its three-wire interface."""
    SIZE = 40                           # the registers 0 to 8, then the RAM
    FIELDS, FIRST_DAY = (0, 1, 2, 5, 3, 4, 6), 1
    PROTECT, CHARGE, RAM = 7, 8, 9

    def begin(self) -> None:
        self._at, self._ram, self._reading, self._burst, self._head = 0, False, False, False, False
        self._together = bytearray()

    def _place(self) -> int | None:
        if self._ram:
            return self.RAM + self._at if self._at < 31 else None
        return self._at if self._at < (8 if self._burst else 9) else None

    def command(self, value: int) -> None:
        self.update()
        self._ram, self._at, self._reading = bool(value & 0x40), value >> 1 & 31, bool(value & 1)
        self._burst, self._head = self._at == 31, bool(value & 0x80)
        if self._burst:
            self._at = 0

    def _step(self) -> None:
        if self._burst:
            self._at += 1

    def read(self) -> int:
        place = self._place() if self._head else None
        value = 0 if place is None else self.mem[place]
        if place == 2 and value & 0x40:                     # 12-hour mode is bit 7 here
            value = value & 0x3F | 0x80
        self._step()
        return value

    def write(self, value: int) -> None:
        if self._burst and not self._ram and self._head and not self._reading:
            self._together.append(value)                    # a burst sets the clock only with all of its eight bytes
            if len(self._together) == 8 and not self.mem[self.PROTECT] & 0x80:
                for place, byte in enumerate(self._together):
                    self._set(place, byte)
            return
        place = self._place() if self._head and not self._reading else None
        if place is not None and (place == self.PROTECT or not self.mem[self.PROTECT] & 0x80):
            self._set(place, value)
        self._step()

    def _set(self, place: int, value: int) -> None:
        if place == 2 and value & 0x80:
            value = value & 0x3F | 0x40
        self._store(place, value & 0x80 if place == self.PROTECT else value)


class PCF8591(I2CDevice):
    """NXP PCF8591: four analog inputs and one output with 8 bits. A reading gives the conversion before it."""

    DEFAULT_ADDR = 0x48

    def __init__(self) -> None:
        self.ain, self.vref, self.agnd = [0.0] * 4, 0.0, 0.0
        self.control, self.channel, self.code, self.last = 0, 0, 0, 0x80

    def i2c_write(self, data: bytes) -> None:
        if data:
            self.control, self.channel = data[0], data[0] & 3
        if len(data) > 1:
            self.code = data[-1]

    def _convert(self) -> int:
        a, span = self.ain, self.vref - self.agnd
        if span <= 0:
            return 0
        single = [(v - self.agnd, False) for v in a]
        channels = (single, [(a[k] - a[3], True) for k in range(3)], [*single[:2], (a[2] - a[3], True)],
                    [(a[0] - a[1], True), (a[2] - a[3], True)])[self.control >> 4 & 3]
        volts, signed = channels[min(self.channel, len(channels) - 1)]
        code = int(volts / span * 256 // 1)
        code = max(-128, min(127, code)) & 0xFF if signed else max(0, min(255, code))
        if self.control & 4:
            self.channel = (min(self.channel, len(channels) - 1) + 1) % len(channels)
        return code

    def i2c_read(self, count: int) -> bytes:
        out = bytearray()
        for _ in range(count):
            out.append(self.last)
            self.last = self._convert()
        return bytes(out)

    def vout(self) -> float | None:
        """Voltage of the output, None while it is switched off."""
        return self.agnd + (self.vref - self.agnd) * self.code / 256 if self.control & 0x40 else None


__all__ = ["DS1302", "MCP23008", "MCP23S17", "PCF8575", "PCF8591", "SPIEEPROM", "SPIRAM", "SPI_EEPROM_SIZES"]
