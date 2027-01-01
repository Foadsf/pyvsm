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


class Later:
    """Events of a target unit that the program may see only once its core has reached their cycle.

    The edges of a controller arrive as soon as it computes them, which can be before this core has run that far.
    """

    def __init__(self) -> None:
        self.queue: list[tuple[int, str, int]] = []

    @property
    def end(self) -> int:
        return self.queue[0][0] if self.queue else 1 << 62

    def add(self, cycle: int, what: str, value: int = 0) -> None:
        self.queue.append((cycle, what, value))
        self.queue.sort(key=lambda item: item[0])

    def due(self, now: int):
        while self.queue and self.queue[0][0] <= now:
            yield self.queue.pop(0)


class I2CTarget:
    """The wires of a hardware I2C target: start, stop, bits, acknowledge and clock stretching.

    The unit that owns it decides at every byte. It provides `drive(role, level, cycle)` for "scl" and "sda"
    (level 1 releases the line) and:
    `i2c_address(byte, cycle) -> bool` and `i2c_received(byte, cycle) -> bool`, whether to acknowledge;
    `i2c_byte(kind, value, acked, cycle)` after the ninth clock, kind "address" or "data": it may call `hold`;
    `i2c_sent(acked, cycle)` after the ninth clock of a byte it sent: it calls `load` or `hold`;
    `i2c_started(cycle)` and `i2c_stopped(cycle)`.
    """
    SETUP = 4                   # cycles between a clock edge and the answer on SDA

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.state = "idle"         # "address", "receive", "send"
        self.scl = self.sda = 1
        self.count = self.shift = 0
        self.ack = None             # between the eighth and ninth falling edge: whether the byte was acknowledged
        self.held = False           # SCL is being stretched
        self.sent_ack = False

    def idle(self) -> None:
        self.state, self.ack = "idle", None

    def edge(self, owner, role: str, level: int, cycle: int) -> None:
        if role == "sda":
            old, self.sda = self.sda, level
            if old != level and self.scl and not self.held:
                if level:                                   # stop
                    if self.state != "idle":
                        self.idle()
                    owner.i2c_stopped(cycle)
                else:                                       # start, or a repeated one
                    self.state, self.count, self.shift, self.ack = "address", 0, 0, None
                    owner.i2c_started(cycle)
            return
        old, self.scl = self.scl, level
        if old == level or self.state == "idle":
            return
        if level:
            self._rise()
        else:
            self._fall(owner, cycle)

    def _rise(self) -> None:
        if self.state == "send":
            if self.count == 8:
                self.sent_ack = not self.sda
            self.count += 1
        elif self.count < 8:
            self.shift = (self.shift << 1 | self.sda) & 0xFF
            self.count += 1

    def _fall(self, owner, cycle: int) -> None:
        answer = cycle + self.SETUP
        if self.state == "send":
            if 0 < self.count < 8:
                owner.drive("sda", self.shift >> 7 - self.count & 1, answer)
            elif self.count == 8:
                owner.drive("sda", 1, answer)
            elif self.count > 8:                            # the controller has answered
                if not self.sent_ack:
                    self.idle()
                self.count = 0
                owner.i2c_sent(self.sent_ack, cycle)
            return
        if self.count < 8:
            return
        if self.ack is None:                                # the eighth clock is over: answer now
            ask = owner.i2c_address if self.state == "address" else owner.i2c_received
            self.ack = bool(ask(self.shift, cycle))
            if self.ack:
                owner.drive("sda", 0, answer)
            elif self.state == "address":
                self.idle()                                 # somebody else is meant
            return
        acked, kind, value = self.ack, "address" if self.state == "address" else "data", self.shift
        self.ack, self.count, self.shift = None, 0, 0
        owner.drive("sda", 1, answer)
        if kind == "address":
            self.state = "send" if value & 1 else "receive"
        elif not acked:
            self.idle()
        owner.i2c_byte(kind, value, acked, cycle)

    def hold(self, owner, cycle: int) -> None:
        """Stretch the clock: SCL is low now and stays so."""
        if not self.held and not self.scl:
            self.held = True
            owner.drive("scl", 0, cycle + 1)

    def release(self, owner, cycle: int) -> None:
        if self.held:
            self.held = False
            owner.drive("scl", 1, cycle + 2 * self.SETUP)

    def load(self, owner, value: int, cycle: int) -> None:
        """The byte to send next, while SCL is low."""
        self.shift, self.count = value & 0xFF, 0
        owner.drive("sda", value >> 7 & 1, cycle + self.SETUP)


class SPITarget:
    """The shift register of a hardware SPI target.

    The owner provides `spi_format() -> (bits, polarity, phase, lsb_first)`, `spi_load() -> word or None` for the
    next word to send, `drive("miso", level, cycle)` and `spi_done(word, cycle)`.
    """

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.selected = False
        self.clock = 0
        self.count = self.taken = 0
        self.out: int | None = None         # the word that is being sent

    def select(self, owner, selected: bool, cycle: int) -> None:
        if selected == self.selected:
            return
        if self.count:                      # a word that had begun is lost; one that is only loaded stays
            self.out = None
        self.selected, self.count, self.taken = selected, 0, 0
        if not selected:
            return
        if self.out is None:
            self.refill(owner, cycle)
        else:
            bits, _, phase, lsb_first = owner.spi_format()
            if not phase:
                owner.drive("miso", self._bit(bits, lsb_first), cycle + 1)

    def refill(self, owner, cycle: int) -> None:
        """Between two words: load the shift register, and with phase 0 show its first bit."""
        if not self.selected or self.count or self.out is not None:
            return
        self.out = owner.spi_load()
        bits, _, phase, lsb_first = owner.spi_format()
        if self.out is not None and not phase:
            owner.drive("miso", self._bit(bits, lsb_first), cycle + 1)

    def _bit(self, bits: int, lsb_first: bool) -> int:
        shift = self.count if lsb_first else bits - 1 - self.count
        return (self.out or 0) >> shift & 1

    def edge(self, owner, level: int, mosi: int, cycle: int) -> None:
        """A clock edge; `mosi` is the level of the data input now."""
        if level == self.clock:
            return
        self.clock = level
        if not self.selected:
            return
        bits, polarity, phase, lsb_first = owner.spi_format()
        leading = level != polarity
        if leading == bool(phase):              # the edge that puts out data
            if phase:
                if self.count == 0 and self.out is None:
                    self.out = owner.spi_load()
                owner.drive("miso", self._bit(bits, lsb_first), cycle + 1)
            elif self.count == 0:
                self.refill(owner, cycle)
            else:
                owner.drive("miso", self._bit(bits, lsb_first), cycle + 1)
            return
        if not phase and self.count == 0 and self.out is None:
            self.out = owner.spi_load()
        self.taken |= mosi << (self.count if lsb_first else bits - 1 - self.count)
        self.count += 1
        if self.count >= bits:
            word, self.taken, self.count, self.out = self.taken, 0, 0, None
            owner.spi_done(word, cycle)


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
