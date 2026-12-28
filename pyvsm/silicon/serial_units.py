"""Bit timing of the I2C and SPI controllers that the built-in cores share.

A byte is worked out as a whole when it starts, because nothing can interfere with it: `emit(pin,
level, cycle)` puts every edge on its pin in advance, and `sample(pin)` returns the level that the
devices on the net answer with. For the open-drain pins of I2C, level 1 means "released".
"""

from __future__ import annotations


def shift_spi(emit, sample, pins: tuple[str, str, str], value: int, start: int, half: int, *, bits: int = 8,
              polarity: int = 0, phase: int = 0, lsb_first: bool = False, direct=None) -> tuple[int, int]:
    """Send `value` and receive as many bits; `pins` are SCK, MOSI and MISO. Returns (received, end).

    With phase 0 the data changes half a clock before the sampling edge, with phase 1 at the edge before.
    `direct(value, bits, polarity, phase, cycle)` may exchange the word without any edge; None if it cannot.
    """
    if direct is not None:
        turn = (lambda word: int(f"{word:0{bits}b}"[::-1], 2)) if lsb_first else lambda word: word
        answer = direct(turn(value & (1 << bits) - 1), bits, polarity, phase, start)
        if answer is not None:
            return turn(answer), start + 2 * bits * half
    sck, mosi, miso = pins
    received = 0
    for k in range(bits):
        shift = k if lsb_first else bits - 1 - k
        begin = start + 2 * k * half
        if phase:
            emit(sck, polarity ^ 1, begin)
            emit(mosi, value >> shift & 1, begin)
            received |= bool(sample(miso)) << shift
            emit(sck, polarity, begin + half)
        else:
            emit(mosi, value >> shift & 1, begin)
            received |= bool(sample(miso)) << shift
            emit(sck, polarity ^ 1, begin + half)
            emit(sck, polarity, begin + 2 * half)
    return received, start + 2 * bits * half


class I2CController:
    """Start, stop and byte transfers of the only controller on a bus. `half` is half a clock period in cycles.

    `direct()` returns an object that exchanges whole bytes with the devices (`written`, `read`,
    `acknowledged`), or None while the bus needs its edges.
    """

    def __init__(self, emit, sample, scl: str, sda: str, direct=lambda: None) -> None:
        self.emit, self.sample, self.scl, self.sda, self.direct = emit, sample, scl, sda, direct
        self.active = False                                 # between start and stop: SCL is held low

    def __deepcopy__(self, _memo) -> "I2CController":
        """For the snapshots of a core: the functions belong to the core and stay."""
        other = I2CController(self.emit, self.sample, self.scl, self.sda, self.direct)
        other.active = self.active
        return other

    def start(self, at: int, half: int) -> int | None:
        """A start or repeated start condition. Returns its end, or None if the bus does not become free."""
        if self.active:
            self.emit(self.sda, 1, at + half // 4)
            self.emit(self.scl, 1, at + half)
            at += 2 * half
        if not self.sample(self.scl) or not self.sample(self.sda):
            return None
        self.emit(self.sda, 0, at)
        self.emit(self.scl, 0, at + half)
        self.active = True
        return at + half

    def stop(self, at: int, half: int) -> int:
        self.emit(self.sda, 0, at + half // 4)
        self.emit(self.scl, 1, at + half)
        self.emit(self.sda, 1, at + 2 * half)
        self.active = False
        return at + 2 * half

    def _bit(self, level: int, at: int, half: int) -> int:
        self.emit(self.sda, level, at + max(1, half // 4))
        self.emit(self.scl, 1, at + half)
        seen = int(bool(self.sample(self.sda)))
        self.emit(self.scl, 0, at + 2 * half)
        return seen

    def write(self, value: int, at: int, half: int) -> tuple[str, int]:
        """Returns ("ack" | "nack" | "lost", end). "lost": another pin holds SDA low."""
        if (bus := self.direct()) is not None:
            return "ack" if bus.written(value, at + 16 * half) else "nack", at + 18 * half
        for k in range(8):
            bit = value >> 7 - k & 1
            if not self._bit(bit, at + 2 * k * half, half) and bit:
                self.release(at + 2 * (k + 1) * half)
                return "lost", at + 2 * (k + 1) * half
        answer = self._bit(1, at + 16 * half, half)
        return "nack" if answer else "ack", at + 18 * half

    def read(self, at: int, half: int) -> tuple[int, int]:
        """The eight data bits; `acknowledge` has to follow."""
        if (bus := self.direct()) is not None:
            return bus.read(), at + 16 * half
        value = 0
        for k in range(8):
            value = value << 1 | self._bit(1, at + 2 * k * half, half)
        return value, at + 16 * half

    def acknowledge(self, more: bool, at: int, half: int) -> int:
        if (bus := self.direct()) is not None:
            bus.acknowledged(more, at + 2 * half)
        else:
            self._bit(0 if more else 1, at, half)
        return at + 2 * half

    def release(self, at: int) -> None:
        self.emit(self.sda, 1, at)
        self.emit(self.scl, 1, at)
        self.active = False
