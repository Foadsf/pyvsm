"""Models of graphic displays: KS0108 and PCD8544 LCDs, ST7735 and ILI9341 colour TFTs, WS2812 LED strips.

Each display gives its picture as RGB bytes, from left to right and from top to bottom of its glass."""

from __future__ import annotations

from array import array

import numpy as np

from .buses import SPIDevice

LCD_PAPER, LCD_INK = (0x9C, 0xC2, 0x4E), (0x14, 0x2B, 0x0E)


def _two_colours(dots: np.ndarray, paper, ink) -> bytes:
    return np.where(dots[..., None], np.array(ink, np.uint8), np.array(paper, np.uint8)).astype(np.uint8).tobytes()


class KS0108:
    """One Samsung KS0108B column driver, 64x64 dots. A 128x64 glass has two of them."""

    def __init__(self) -> None:
        self.ram = bytearray(512)
        self.reset()

    def reset(self) -> None:
        """RST low: display off, start line 0. The memory keeps its contents."""
        self.on, self.line = False, 0
        self.page = self.column = self.latch = 0

    def command(self, value: int) -> None:
        if value & 0xFE == 0x3E:
            self.on = bool(value & 1)
        elif value & 0xC0 == 0x40:
            self.column = value & 0x3F
        elif value & 0xF8 == 0xB8:
            self.page = value & 7
        elif value & 0xC0 == 0xC0:
            self.line = value & 0x3F

    def write(self, value: int) -> None:
        self.ram[self.page * 64 + self.column] = value
        self.column = self.column + 1 & 0x3F

    def read(self) -> int:
        """The output register; the addressed byte follows with the next reading, hence the dummy read."""
        value, self.latch = self.latch, self.ram[self.page * 64 + self.column]
        self.column = self.column + 1 & 0x3F
        return value

    def dots(self) -> np.ndarray:
        if not self.on:
            return np.zeros((64, 64), bool)
        pages = np.frombuffer(bytes(self.ram), np.uint8).reshape(8, 1, 64)
        dots = (pages >> np.arange(8, dtype=np.uint8).reshape(1, 8, 1) & 1).reshape(64, 64).astype(bool)
        return np.roll(dots, -self.line, axis=0)


class GLCD12864:
    """128x64 LCD with two KS0108B behind CS1 (left) and CS2 (right)."""
    now: float | None = None

    def __init__(self) -> None:
        self.halves = (KS0108(), KS0108())

    def image(self) -> bytes:
        return _two_colours(np.hstack([half.dots() for half in self.halves]), LCD_PAPER, LCD_INK)


class PCD8544(SPIDevice):
    """Philips PCD8544, 84x48 dots, known from the Nokia 5110. D/C is sampled with the last bit of a byte."""
    WIDTH, BANKS = 84, 6

    def __init__(self) -> None:
        self.ram = bytearray(self.WIDTH * self.BANKS)
        self.dc = False
        self.reset()

    def reset(self) -> None:
        self.asleep, self.vertical, self.extended = True, False, False
        self.mode = 0                                       # blank
        self.x = self.y = self.vop = 0

    def byte_in(self, value: int) -> None:
        if self.dc:
            self.ram[self.y * self.WIDTH + self.x] = value
            if self.vertical:
                self.y = (self.y + 1) % self.BANKS
                if not self.y:
                    self.x = (self.x + 1) % self.WIDTH
            else:
                self.x = (self.x + 1) % self.WIDTH
                if not self.x:
                    self.y = (self.y + 1) % self.BANKS
        elif value & 0xF8 == 0x20:
            self.asleep, self.vertical, self.extended = bool(value & 4), bool(value & 2), bool(value & 1)
        elif self.extended:
            if value & 0x80:
                self.vop = value & 0x7F
        elif value & 0x80:
            self.x = min(value & 0x7F, self.WIDTH - 1)
        elif value & 0xC0 == 0x40:
            self.y = min(value & 7, self.BANKS - 1)
        elif value & 0xF8 == 0x08:
            self.mode = (value >> 1 & 2) | value & 1        # bits D and E

    def image(self) -> bytes:
        """D E: 00 blank, 01 all segments on, 10 normal, 11 inverse."""
        pages = np.frombuffer(bytes(self.ram), np.uint8).reshape(self.BANKS, 1, self.WIDTH)
        dots = (pages >> np.arange(8, dtype=np.uint8).reshape(1, 8, 1) & 1).reshape(8 * self.BANKS, self.WIDTH).astype(bool)
        mode = 0 if self.asleep or not self.vop else self.mode
        dots = {0: np.zeros_like(dots), 1: np.ones_like(dots), 2: dots, 3: ~dots}[mode]
        return _two_colours(dots, (0xB4, 0xC4, 0xB4), (0x1E, 0x28, 0x1E))


class TFT(SPIDevice):
    """Commands that the small colour TFT controllers have in common (MIPI DCS) in their 4-wire serial interface.

    The display memory holds 16 bits per pixel; 18-bit colours lose their lowest bit."""
    COLUMNS, ROWS = 240, 320            # of the memory
    GLASS = (240, 320)                  # part of it that is visible, in its middle
    UPSIDE_DOWN = False                 # how the glass is mounted on the usual modules; all of them mirror the columns
    BGR = True                          # the colour order of the glass
    PIXELS = 0x66                       # COLMOD after a reset
    ANSWERS: dict[int, bytes] = {}
    SETTLE_S = 5e-3                     # no command so soon after the reset line has risen
    LOAD_S = 5e-3                       # nor after a software reset, or the beginning or end of the sleep

    def __init__(self) -> None:
        self.ram = array("H", bytes(2 * self.COLUMNS * self.ROWS))
        self.dc = False
        self.reset()

    def reset(self, software: bool = False) -> None:
        """A software reset keeps the orientation and the colour format; both kinds keep the picture."""
        self.asleep, self.on, self.inverted, self._slow = True, False, False, False
        if not software:
            self.madctl, self.pixels = 0, self.PIXELS
        self.scroll = (0, self.ROWS, 0)                     # fixed lines on top, lines that scroll, first line of these
        self._command, self._arguments = 0, bytearray()
        self._pixel = bytearray()
        self._reply: list[int] = []
        self.settled, self.early = (self.now or 0.0) + (self.LOAD_S if software else self.SETTLE_S), 0.0
        self._window_x, self._window_y = (0, self.COLUMNS - 1), (0, self.ROWS - 1)
        if self.madctl & 0x20:
            self._window_x, self._window_y = self._window_y, self._window_x
        self.x = self.y = 0

    # The bytes ------------------------------------------------------------------
    def byte_in(self, value: int) -> None:
        if not self.dc:
            self._begin(value)
        elif self._command == 0x2C:
            self._colour(value)
        elif len(self._arguments) < 16:
            self._arguments.append(value)
            self._argument()

    def bytes_in(self, data: bytes) -> None:
        form, at = self.pixels & 7, 0
        if self.dc and self._command == 0x2C and form in (5, 6):
            size = form - 3
            while self._pixel and at < len(data):           # first complete the pixel that had begun
                self._colour(data[at])
                at += 1
            count = (len(data) - at) // size
            if count >= 8:
                part = np.frombuffer(data, np.uint8, count * size, at).reshape(count, size).astype(np.uint16)
                colours = part[:, 0] << 8 | part[:, 1] if form == 5 else (part[:, 0] & 0xF8) << 8 | (part[:, 1] & 0xFC) << 3 | part[:, 2] >> 3
                if self._put_all(colours):
                    at += count * size
        for value in data[at:]:
            self.byte_in(value)

    answering = False       # the byte that is shifted out next belongs to an answer

    def next_byte(self) -> int:
        self.answering = bool(self._reply)
        return self._reply.pop(0) if self._reply else 0

    def _begin(self, command: int) -> None:
        if self.now is not None and self.now < self.settled - 1e-9:
            self.early = self.LOAD_S if self._slow else self.SETTLE_S
        self._arguments, self._reply = bytearray(), []
        self._command = command
        if command == 0x01:
            self.reset(software=True)
            self._slow = True
        elif command in (0x10, 0x11):
            self.asleep = command == 0x10
            self.settled, self._slow = (self.now or 0.0) + self.LOAD_S, True
        elif command in (0x20, 0x21):
            self.inverted = command == 0x21
        elif command in (0x28, 0x29):
            self.on = command == 0x29
        elif command == 0x2C:
            self.x, self.y = self._window_x[0], self._window_y[0]
            self._pixel.clear()
        elif command == 0x3C:                               # go on where the last write ended
            self._command = 0x2C
            self._pixel.clear()
        elif command == 0x13:
            self.scroll = (0, self.ROWS, 0)
        elif command == 0x0A:
            self._reply = [0x08 | self.on << 2 | (not self.asleep) << 4 | 0x80 * (not self.asleep)]
        elif command in (0x0B, 0x0C):
            self._reply = [self.madctl if command == 0x0B else self.pixels]
        elif command in self.ANSWERS:
            self._reply = list(self.ANSWERS[command])

    def _argument(self) -> None:
        command, data = self._command, self._arguments
        if command in (0x2A, 0x2B) and len(data) == 4:
            first, last = data[0] << 8 | data[1], data[2] << 8 | data[3]
            if first <= last:                               # otherwise it is not accepted
                if command == 0x2A:
                    self._window_x = (first, last)
                else:
                    self._window_y = (first, last)
        elif command == 0x36 and len(data) == 1:
            self.madctl = data[0]
        elif command == 0x3A and len(data) == 1:
            self.pixels = data[0]
        elif command == 0x33 and len(data) == 6:
            self.scroll = (data[0] << 8 | data[1], data[2] << 8 | data[3], self.scroll[2])
        elif command == 0x37 and len(data) == 2:
            self.scroll = (*self.scroll[:2], data[0] << 8 | data[1])

    def _colour(self, value: int) -> None:
        pixel, form = self._pixel, self.pixels & 7
        pixel.append(value)
        if form == 5:
            if len(pixel) == 2:
                self._put(pixel[0] << 8 | pixel[1])
                pixel.clear()
        elif form == 6:
            if len(pixel) == 3:
                self._put((pixel[0] & 0xF8) << 8 | (pixel[1] & 0xFC) << 3 | pixel[2] >> 3)
                pixel.clear()
        elif form == 3 and len(pixel) == 3:                 # two pixels of 12 bits in three bytes
            both = pixel[0] << 16 | pixel[1] << 8 | pixel[2]
            for code in (both >> 12, both & 0xFFF):
                r, g, b = code >> 8, code >> 4 & 15, code & 15
                self._put((r << 1 | r >> 3) << 11 | (g << 2 | g >> 2) << 5 | b << 1 | b >> 3)
            pixel.clear()

    def _put(self, colour: int) -> None:
        x, y, control = self.x, self.y, self.madctl
        column, row = (y, x) if control & 0x20 else (x, y)  # MV exchanges, then MX and MY mirror
        if control & 0x40:
            column = self.COLUMNS - 1 - column
        if control & 0x80:
            row = self.ROWS - 1 - row
        if 0 <= column < self.COLUMNS and 0 <= row < self.ROWS:
            self.ram[row * self.COLUMNS + column] = colour
        if x < self._window_x[1]:
            self.x = x + 1
        else:
            self.x = self._window_x[0]
            self.y = y + 1 if y < self._window_y[1] else self._window_y[0]

    def _put_all(self, colours: np.ndarray) -> bool:
        """`_put` with each of them. False, and nothing done, if the writing position is outside of the window."""
        (left, right), (top, bottom), control = self._window_x, self._window_y, self.madctl
        if not (left <= self.x <= right and top <= self.y <= bottom):
            return False
        width, size = right - left + 1, (right - left + 1) * (bottom - top + 1)
        first = (self.y - top) * width + self.x - left
        end = first + len(colours)
        last = colours[-size:]                              # what is overwritten again does not count
        places = np.arange(end - len(last), end) % size
        x, y = left + places % width, top + places // width
        column, row = (y, x) if control & 0x20 else (x, y)
        if control & 0x40:
            column = self.COLUMNS - 1 - column
        if control & 0x80:
            row = self.ROWS - 1 - row
        inside = (column >= 0) & (column < self.COLUMNS) & (row >= 0) & (row < self.ROWS)
        np.frombuffer(self.ram, np.uint16)[(row * self.COLUMNS + column)[inside]] = last[inside]
        self.x, self.y = left + end % size % width, top + end % size // width
        return True

    # The glass --------------------------------------------------------------------
    @property
    def lit(self) -> bool:
        return self.on and not self.asleep

    def image(self) -> bytes:
        width, height = self.GLASS
        if not self.lit:
            return bytes(3 * width * height)
        ram = np.frombuffer(self.ram, np.uint16).reshape(self.ROWS, self.COLUMNS)
        fixed, moving, first = self.scroll
        if first != fixed and moving and fixed + moving <= self.ROWS:
            lines = np.arange(self.ROWS)
            lines[fixed:fixed + moving] = fixed + (np.arange(moving) + first - fixed) % moving
            ram = ram[lines]
        left, top = (self.COLUMNS - width) // 2, (self.ROWS - height) // 2
        seen = ram[top:top + height, left:left + width][:, ::-1]
        if self.UPSIDE_DOWN:
            seen = seen[::-1]
        if self.inverted:
            seen = ~seen
        red, green, blue = (seen >> 11).astype(np.uint8), (seen >> 5 & 63).astype(np.uint8), (seen & 31).astype(np.uint8)
        if bool(self.madctl & 8) != self.BGR:
            red, blue = blue, red
        return np.dstack((red << 3 | red >> 2, green << 2 | green >> 4, blue << 3 | blue >> 2)).tobytes()


class ST7735(TFT):
    """Sitronix ST7735R/S on a 128x160 module. `offset` is that of modules whose memory is larger than the glass."""
    COLUMNS, ROWS, GLASS = 128, 160, (128, 160)
    UPSIDE_DOWN, BGR, PIXELS = True, False, 0x06
    LOAD_S = 0.12

    def __init__(self, offset: tuple[int, int] = (0, 0)) -> None:
        self.COLUMNS, self.ROWS = 128 + 2 * offset[0], 160 + 2 * offset[1]
        super().__init__()

    def move_glass(self, offset: tuple[int, int]) -> None:
        """Another module in the place of this one; what was written stays at its addresses."""
        columns, rows = 128 + 2 * offset[0], 160 + 2 * offset[1]
        if (columns, rows) != (self.COLUMNS, self.ROWS):
            old = np.frombuffer(self.ram, np.uint16).reshape(self.ROWS, self.COLUMNS)
            new = np.zeros((rows, columns), np.uint16)
            part = np.s_[:min(rows, self.ROWS), :min(columns, self.COLUMNS)]
            new[part] = old[part]
            whole = self.scroll == (0, self.ROWS, 0)
            self.ram, self.COLUMNS, self.ROWS = array("H", new.tobytes()), columns, rows
            if whole:
                self.scroll = (0, rows, 0)


class ILI9341(TFT):
    """Ilitek ILI9341, 240x320. Reading the display memory is not modelled."""
    ANSWERS = {0xD3: b"\x00\x00\x93\x41", 0xDA: b"\x00", 0xDB: b"\x00", 0xDC: b"\x00", 0x0E: b"\x00", 0x0F: b"\xC0"}

    def _begin(self, command: int) -> None:
        picked = self._arguments[0] & 15 if self._command == 0xD9 and self._arguments and self._arguments[0] & 16 else None
        super()._begin(command)
        if picked is not None and command in self.ANSWERS:  # D9 chooses one byte of the answer
            self._reply = [self.ANSWERS[command][picked % len(self.ANSWERS[command])]]


class WS2812:
    """A chain of WS2812B LEDs: 24 bits each, green first, highest bit first; shown after a pause."""
    now: float | None = None

    def __init__(self, count: int = 8) -> None:
        self.shifted, self.leds = bytearray(3 * count), bytearray(3 * count)
        self.bits = 0

    @property
    def full(self) -> bool:
        """All LEDs have their colour; further bits belong to the next ones in the chain."""
        return self.bits >= 8 * len(self.shifted)

    def bit(self, value: int) -> None:
        if not self.full:
            at, mask = self.bits >> 3, 0x80 >> (self.bits & 7)
            self.shifted[at] = self.shifted[at] | mask if value else self.shifted[at] & ~mask
            self.bits += 1

    def show(self) -> None:
        whole = self.bits // 24 * 3                         # an LED without all of its bits keeps its colour
        for at in range(0, whole, 3):
            green, red, blue = self.shifted[at:at + 3]
            self.leds[at:at + 3] = bytes((red, green, blue))
        self.bits = 0


__all__ = ["GLCD12864", "ILI9341", "KS0108", "PCD8544", "ST7735", "TFT", "WS2812"]
