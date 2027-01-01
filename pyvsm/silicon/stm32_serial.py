"""I2C and SPI units of the STM32F4 and F1, as controllers and targets (masters and slaves), after RM0090 and RM0008.

Not modelled: I2S, CRC, SMBus and 10-bit addresses.
"""

from __future__ import annotations

from .serial_units import I2CController, I2CTarget, Later, SPITarget, shift_spi

NEVER = 1 << 62


class _Unit:
    """Common to both: registers, pins with an alternate function, copying for snapshots."""
    PINS: dict[str, tuple[tuple[str, int], ...]] = {}
    FUNCTION = 0
    irq: tuple[int, ...] = ()
    name, apb = "", 1
    pin_hint = ""                   # what the firmware has to do with a pin, for messages

    def __init__(self, core, **other) -> None:
        self.core = core
        vars(self).update(other)    # the name, pins and interrupts of a further unit of the same kind
        self.reset()

    def __deepcopy__(self, memo):
        from copy import deepcopy
        other = object.__new__(type(self))
        for name, value in vars(self).items():
            setattr(other, name, value if name in ("core", "wire") else deepcopy(value, memo))
        if hasattr(self, "wire"):
            other.wire = I2CController(other.emit, other.sample, "SCL", "SDA", other._bus)
            other.wire.active = self.wire.active
        return other

    def reset(self) -> None:
        raise NotImplementedError

    def input_roles(self) -> tuple[str, ...]:
        """The signals that the unit only listens to."""
        return ("MISO",)

    def watched(self) -> list[tuple[str, int, str]]:
        """(port, bit, signal) of the inputs whose edges the unit must hear: those of a target."""
        return []

    def pins(self, role: str) -> list[tuple[str, int]]:
        """Pins that the firmware has given to this signal."""
        return [(port_name, bit) for port_name, bit in self.PINS[role]
                if self.core.selects(port_name, bit, self.FUNCTION, self, role)]

    def names(self, *roles: str) -> list[str]:
        """Pin names on the symbol, one for each role; empty if a role has none or several."""
        found = [self.pins(role) for role in roles]
        if self.core.link is None or any(len(pins) != 1 for pins in found):
            return []
        return [f"P{pins[0][0][-1]}{pins[0][1]}" for pins in found]

    def emit(self, role: str, level: int, cycle: int) -> None:
        if self.level[role] == level:
            return
        self.level[role] = level
        if self.core.link is not None:
            for port_name, bit in self.pins(role):
                self.core.link.moved(f"P{port_name[-1]}{bit}", cycle)

    def sample(self, role: str) -> bool:
        for port_name, bit in self.pins(role):
            level = self.core.link.level(f"P{port_name[-1]}{bit}") if self.core.link is not None else None
            return bool(self.core.gpio[port_name].ext_in >> bit & 1) if level is None else level
        return False


class SpiUnit(_Unit):
    PINS = {"SCK": (("GPIOA", 5), ("GPIOB", 3)), "MISO": (("GPIOA", 6), ("GPIOB", 4)), "MOSI": (("GPIOA", 7), ("GPIOB", 5)),
            "NSS": (("GPIOA", 4), ("GPIOA", 15))}
    FUNCTION = 5
    irq = (35,)
    name, apb = "SPI1", 2
    pin_hint = "the alternate function AF5"

    def reset(self) -> None:
        self.cr1 = self.cr2 = 0
        self.level = {"SCK": 0, "MOSI": 0}
        self.txe, self.rxne, self.overrun = True, False, False
        self.dr = self.received = 0
        self.holding: int | None = None
        self.end = NEVER
        self.sent = NEVER                   # end of the word on the wires, as a controller
        self.target = SPITarget()
        self.later = Later()
        self._overrun_read = False

    def on(self) -> bool:
        return bool(self.cr1 & 0x40)

    @property
    def is_target(self) -> bool:
        return self.cr1 & 0x44 == 0x40

    def input_roles(self) -> tuple[str, ...]:
        return ("SCK", "MOSI", "NSS") if self.is_target else ("MISO",)

    def watched(self) -> list[tuple[str, int, str]]:
        if not self.is_target:
            return []
        return [(port, bit, role) for role in ("SCK", "NSS") for port, bit in self.pins(role)]

    def selected(self) -> bool:
        if self.cr1 & 0x200:                                    # software slave management: SSI stands for the pin
            return not self.cr1 & 0x100
        return bool(self.pins("NSS")) and not self.sample("NSS")

    def edge(self, role: str, level: int, cycle: int) -> None:
        self._at = cycle
        if role == "NSS":
            if not self.cr1 & 0x200:
                self.target.select(self, not level, cycle)
                if level:
                    self.emit("MISO", None, cycle)
        elif role == "SCK":
            self.target.edge(self, level, int(self.sample("MOSI")), cycle)
        self._wake()

    # What the shift register of a target asks
    def spi_format(self) -> tuple[int, int, int, bool]:
        return 16 if self.cr1 & 0x800 else 8, self.cr1 >> 1 & 1, self.cr1 & 1, bool(self.cr1 & 0x80)

    def spi_load(self) -> int | None:
        value, self.holding = self.holding, None
        if value is not None:
            self.later.add(self._at, "txe")
        return value

    def drive(self, role: str, level: int, cycle: int) -> None:
        self.emit("MISO", level, cycle)

    def spi_done(self, word: int, cycle: int) -> None:
        self.later.add(cycle, "rx", word)

    _at = 0

    def _wake(self) -> None:
        if self.later.queue:
            self.end = min(self.sent, self.later.end)
            self.core.event_at(self.end)

    def request(self) -> bool:
        return bool(self.cr2 & 0x40 and self.rxne or self.cr2 & 0x80 and self.txe or self.cr2 & 0x20 and self.overrun)

    def steady(self, off: int) -> bool:
        """Whether reading this register changes nothing. Its value changes at events only."""
        return off != 0x0C and not self._overrun_read

    def dma_pending(self, side: str) -> bool:
        if side == "TX":
            return bool(self.cr2 & 2 and self.txe and self.cr1 & 0x40)
        return bool(self.cr2 & 1 and self.rxne)

    def _start(self, value: int, at: int) -> None:
        half = (1 << (self.cr1 >> 3 & 7)) * self.core.bus_divider(self.apb)
        self.received, self.sent = shift_spi(
            self.emit, self.sample, ("SCK", "MOSI", "MISO"), value, at, half, bits=16 if self.cr1 & 0x800 else 8,
            polarity=self.cr1 >> 1 & 1, phase=self.cr1 & 1, lsb_first=bool(self.cr1 & 0x80), direct=self._direct)
        self.end = self.sent

    def _direct(self, value, bits, polarity, phase, cycle):
        names = self.names("SCK", "MOSI", "MISO")
        return self.core.link.spi(tuple(names), value, bits, polarity, phase, cycle) if names else None

    def run(self, now: int) -> None:
        for at, what, value in self.later.due(now):
            if what == "txe":
                self.txe = self.holding is None
            else:
                self._received(value)
        while self.sent <= now:
            at, self.sent = self.sent, NEVER
            self._received(self.received)
            if self.holding is not None:
                value, self.holding, self.txe = self.holding, None, True
                self._start(value, at)
        self.end = min(self.sent, self.later.end)

    def _received(self, value: int) -> None:
        if self.rxne:
            self.overrun = True                             # the received data is lost
        else:
            self.dr, self.rxne = value, True

    def read(self, off: int, peek: bool) -> int:
        if off == 0x08:
            busy = self.target.count > 0 if self.is_target else self.sent != NEVER
            value = self.rxne | self.txe << 1 | self.overrun << 6 | busy << 7
            if not peek and self._overrun_read:
                self.overrun = self._overrun_read = False   # reading DR, then SR clears it
            return value
        if off == 0x0C:
            if not peek:
                self.rxne = False
                self._overrun_read = self.overrun
            return self.dr
        return {0x00: self.cr1, 0x04: self.cr2, 0x10: 7}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            was, self.cr1 = self.is_target, value & 0xFFFF
            if value & 0x2000:
                self.core.note(f"{self.name}: the CRC is not simulated")
            if self.is_target != was:
                self._change_role()
            if self.is_target:
                self.target.clock = int(self.sample("SCK"))
                self.target.select(self, self.selected(), self.core.cycles)
            if value & 0x44 == 0x44 and self.sent == NEVER:
                self.emit("SCK", value >> 1 & 1, self.core.cycles)
        elif off == 0x04:
            self.cr2 = value & 0xFF
        elif off == 0x1C and value & 0x800:
            self.core.note(f"{self.name}: I2S is not simulated")
        elif off == 0x0C:
            value &= 0xFFFF if self.cr1 & 0x800 else 0xFF
            if not self.cr1 & 0x40:
                return
            if not self.cr1 & 4:
                self.holding, self.txe = value, False
                self._at = self.core.cycles
                self.target.refill(self, self.core.cycles)
                self.run(self.core.cycles)
                return
            if not self.pins("SCK"):
                self.core.note(f"{self.name}: no pin has {self.pin_hint} for SCK, nothing leaves the chip")
            if self.sent == NEVER:
                self._start(value, self.core.cycles)
            else:
                self.holding, self.txe = value, False

    def _change_role(self) -> None:
        """Other pins are driven now: MISO as a target, only while selected."""
        self.target.reset()
        self.holding, self.txe, self.sent, self.end = None, True, NEVER, NEVER
        self.level = {"MISO": None} if self.is_target else {"SCK": self.cr1 >> 1 & 1, "MOSI": 0}
        self.core.pins_changed()


class I2cUnit(_Unit):
    """The event sequences of the master and slave modes: SB, ADDR, TXE / RXNE, BTF, STOPF, AF."""
    PINS = {"SCL": (("GPIOB", 6), ("GPIOB", 8)), "SDA": (("GPIOB", 7), ("GPIOB", 9))}
    FUNCTION = 4
    irq = (31, 32)
    name = "I2C1"
    pin_hint = "the alternate function AF4"
    SB, ADDR, BTF, STOPF, RXNE, TXE, ARLO, AF, OVR = 1, 2, 4, 0x10, 0x40, 0x80, 0x200, 0x400, 0x800

    def reset(self) -> None:
        self.cr1 = self.cr2 = self.oar1 = self.oar2 = self.ccr = self.sr1 = 0
        self.trise = 2
        self.level = {"SCL": 1, "SDA": 1}
        self.wire = I2CController(self.emit, self.sample, "SCL", "SDA", self._bus)
        self.dr = self.shift = 0
        self.holding: int | None = None
        self.phase, self.end = "", NEVER                    # what is on the wires at present, and until when
        self.free = 0                                       # end of the last stop condition
        self.sending = False
        self.reads = 0
        self.last = False                                   # the last byte was not acknowledged: no more follow
        self._sr1_read = False
        self.target = I2CTarget()
        self.later = Later()
        self.tra = self.gencall = self.dualf = False
        self.matched = False                                # addressed since the last start
        self.wait = None                                    # a received byte that found the data register full
        self.owed = False                                   # a byte to receive that waits for the clock
        self.stopping = self.stretch_at = 0

    def steady(self, off: int) -> bool:
        """Whether reading this register changes nothing. Its value changes at events only."""
        return off not in (0x10, 0x18)

    def on(self) -> bool:
        return bool(self.cr1 & 1)

    def request(self) -> tuple[bool, bool]:
        """(event interrupt, error interrupt)."""
        event = self.sr1 & (self.SB | self.ADDR | self.BTF | self.STOPF) or self.cr2 & 0x400 and self.sr1 & (self.TXE | self.RXNE)
        return bool(self.cr2 & 0x200 and event), bool(self.cr2 & 0x100 and self.sr1 & (self.ARLO | self.AF | self.OVR))

    def dma_pending(self, side: str) -> bool:
        if not self.cr2 & 0x800:
            return False
        if side == "RX":
            return bool(self.sr1 & self.RXNE)
        sending = self.tra and self.matched or self.sending and self.wire.active and not self.last
        return bool(sending and self.sr1 & self.TXE and not self.sr1 & self.ADDR and self.holding is None)

    # The target ---------------------------------------------------------------
    def watched(self) -> list[tuple[str, int, str]]:
        if not self.cr1 & 1 or self.wire.active or self.cr1 & 0x100:
            return []
        return [(port, bit, role) for role in ("SCL", "SDA") for port, bit in self.pins(role)]

    def edge(self, role: str, level: int, cycle: int) -> None:
        if self.wire.active or self.cr1 & 0x300:            # its own controller: only the levels count
            self.target.idle()
            setattr(self.target, role.lower(), level)
            return
        self.target.edge(self, role.lower(), level, cycle)
        if self.later.queue:
            self.end = self.later.end
            self.core.event_at(self.end)

    def drive(self, role: str, level: int, cycle: int) -> None:
        # Nothing leaves before the edge that holds the clock, whenever the program gets round to it.
        self.emit(role.upper(), level, max(cycle, self.stretch_at) if self.target.held else cycle)

    def i2c_started(self, cycle: int) -> None:
        self.matched = False
        if self.sr1 & self.TXE:
            self.sr1 &= ~self.TXE

    def i2c_address(self, byte: int, cycle: int) -> bool:
        if not self.cr1 & 0x400 or not self.cr1 & 1:
            return False
        address = byte >> 1
        self.gencall = byte == 0 and bool(self.cr1 & 0x40)
        self.dualf = bool(self.oar2 & 1) and address == self.oar2 >> 1 & 0x7F
        if self.oar1 & 0x8000:
            self.core.note(f"{self.name}: 10-bit addresses are not simulated")
            return self.dualf or self.gencall
        return self.gencall or self.dualf or address != 0 and address == self.oar1 >> 1 & 0x7F

    def i2c_received(self, byte: int, cycle: int) -> bool:
        return bool(self.cr1 & 0x400)

    def i2c_byte(self, kind: str, value: int, acked: bool, cycle: int) -> None:
        if not acked and kind == "address":
            return
        if not self.cr1 & 0x80:                             # NOSTRETCH: the controller is not held up
            self.stretch_at = cycle + 1
            self.target.hold(self, cycle)
        if kind == "address":
            self.matched, self.tra, self.holding = True, bool(value & 1), None
            self.later.add(cycle, "addr")
        else:
            self.later.add(cycle, "rx", value)

    def i2c_sent(self, acked: bool, cycle: int) -> None:
        if not acked:
            self.later.add(cycle, "nack")
        elif self.holding is not None:
            value, self.holding = self.holding, None
            self.target.load(self, value, cycle)
            self.later.add(cycle, "txe")
        else:
            self.stretch_at = cycle + 1
            if not self.cr1 & 0x80:
                self.target.hold(self, cycle)
            self.later.add(cycle, "empty")

    def i2c_stopped(self, cycle: int) -> None:
        if self.matched:
            self.later.add(cycle, "stop")

    def _apply(self, what: str, value: int) -> None:
        if what == "addr":
            self.sr1 |= self.ADDR
            self._sr1_read = False
            if self.tra:
                self.sr1 |= self.TXE
        elif what == "rx":
            if self.sr1 & self.RXNE:
                if self.cr1 & 0x80:
                    self.sr1 |= self.OVR
                else:
                    self.wait = value
                    self.sr1 |= self.BTF
            else:
                self.dr = value
                self.sr1 |= self.RXNE
                if not self.sr1 & self.ADDR:
                    self.target.release(self, self.core.cycles)
        elif what == "txe":
            if self.holding is None:
                self.sr1 |= self.TXE
        elif what == "empty":
            if self.target.held or self.cr1 & 0x80:
                self.sr1 |= self.TXE | self.BTF
        elif what == "nack":
            self.sr1 |= self.AF
            self.holding = None
        else:
            if not self.tra:
                self.sr1 |= self.STOPF
            self.matched = self.tra = False
            self.sr1 &= ~self.TXE

    def _feed(self, now: int) -> None:
        """A byte for the target that waits with its clock held."""
        if self.holding is None or not self.tra or not self.target.held or self.sr1 & self.ADDR:
            return
        value, self.holding = self.holding, None
        self.target.load(self, value, max(now, self.stretch_at))
        self.target.release(self, max(now, self.stretch_at))
        self.sr1 = (self.sr1 | self.TXE) & ~self.BTF

    # Clock stretching of another controller that is a target --------------------
    def _free(self, at: int) -> int | None:
        """The cycle from which SCL is nobody else`s, or None while a target holds it."""
        link, names = self.core.link, self.pins("SCL")
        if link is None or len(names) != 1:
            return at
        return link.line_free(f"P{names[0][0][-1]}{names[0][1]}", at)

    def _half(self) -> int:
        ccr = max(1, self.ccr & 0xFFF)
        clocks = ccr if not self.ccr & 0x8000 else ccr * (12.5 if self.ccr & 0x4000 else 1.5)
        return max(2, round(clocks * self.core.bus_divider(self.apb)))

    def _bus(self):
        """Whole bytes instead of edges while nobody looks at the bus."""
        names = self.names("SCL", "SDA")
        return self.core.link.i2c(*names) if names else None

    # What happens on the wires ------------------------------------------------
    def _next(self, at: int) -> None:
        """The wires are idle or stretched at `at`: begin the next action that was asked for."""
        if self.phase or not (self.wire.active or self.cr1 & 0x300):
            return
        half = self._half()
        receive = self.wire.active and not self.sr1 & (self.SB | self.ADDR) and not self.last and not self.sending \
            and self.reads >= 0 and not self.sr1 & self.BTF
        if not (receive or self.owed or self.cr1 & 0x300 or self.sending and self.holding is not None):
            return                                          # nothing was asked for
        free = self._free(at)
        if free is None:                                    # a target stretches the clock
            self.owed = self.owed or receive and not self.cr1 & 0x300
            self.phase, self.end = "wait", max(at, self.core.cycles) + max(8, half // 2)
            return
        at = free
        if self.owed:                                       # asked for before a stop or start was: that byte comes first
            self.owed = False
            self.shift, self.end = self.wire.read(at, half)
            self.phase = "read"
        elif self.cr1 & 0x200 and self.wire.active:         # stop
            self.free = self.wire.stop(at, half)
            self.cr1 &= ~0x200
            if self.sending:                                # received bytes stay
                self.sr1 &= ~(self.TXE | self.BTF)
        elif self.cr1 & 0x100:                              # start, or a repeated one
            end = self.wire.start(max(at, self.free), half)
            if end is None:
                self.core.note(f"{self.name}: SCL or SDA stays low. The bus needs a pull-up resistor on both lines, "
                               f"and its pins need {self.pin_hint}")
                self.phase, self.end = "wait", at + 200 * half     # look again later
            else:
                self.core.warnings[:] = [text for text in self.core.warnings if not text.startswith(f"{self.name}: SCL or SDA")]
                self.phase, self.end = "start", end
        elif self.wire.active and not self.sr1 & (self.SB | self.ADDR) and not self.last:
            if self.sending and self.holding is not None:
                self.shift, self.holding = self.holding, None
                self.sr1 = (self.sr1 | self.TXE) & ~self.BTF
                self._answer, self.end = self.wire.write(self.shift, at, half)
                self.phase = "write"
            elif not self.sending and self.reads >= 0 and not self.sr1 & self.BTF:
                self.shift, self.end = self.wire.read(at, half)
                self.phase = "read"

    def run(self, now: int) -> None:
        for _, what, value in self.later.due(now):
            self._apply(what, value)
            self.core._dirty = True
        if not self.phase and self.end <= now:
            self.end = self.later.end
        while self.phase and self.end <= now:
            at, self.end, phase, self.phase = self.end, NEVER, self.phase, ""
            half = self._half()
            if phase == "start":
                self.cr1 &= ~0x100
                self.sr1 = self.sr1 & ~(self.TXE | self.BTF) | self.SB
                self.last = False
            elif phase == "address":
                if self._answer == "ack":
                    self.sr1 |= self.ADDR
                else:
                    self._refused()
            elif phase == "write":
                if self._answer != "ack":
                    self._refused()
                elif self.holding is None:
                    self.sr1 |= self.BTF | self.TXE
            elif phase == "read":                           # eight bits are in; now the ACK bit counts
                more = bool(self.cr1 & 0x400) or bool(self.cr1 & 0x800) and self.reads == 0
                if self.cr2 & 0x1800 == 0x1800 and self.core.dma_left(f"{self.name}_RX") == 1:
                    more = False                            # LAST: the byte that ends the DMA transfer is not acknowledged
                self.last = not more
                self.reads += 1
                self.phase, self.end = "ack", self.wire.acknowledge(more, at, half)
                continue
            elif phase == "ack":
                if self.sr1 & self.RXNE:
                    self.sr1 |= self.BTF                    # both registers are full: the clock is held low
                else:
                    self.dr = self.shift
                    self.sr1 |= self.RXNE
            self._next(at)

    def _refused(self) -> None:
        self.sending = self.sending and self._answer == "ack"
        self.sr1 |= self.ARLO if self._answer == "lost" else self.AF
        self.holding, self.last = None, True

    # Registers ----------------------------------------------------------------
    def read(self, off: int, peek: bool) -> int:
        if off == 0x14:
            self._sr1_read = self._sr1_read or not peek
            return self.sr1
        if off == 0x18:
            if self.wire.active:
                value = 3 | self.sending << 2
            else:
                value = (self.target.state != "idle" or self.matched) << 1 | self.tra << 2 | self.gencall << 4 | self.dualf << 7
            if not peek and self._sr1_read and self.sr1 & self.ADDR:
                self.sr1 &= ~self.ADDR
                self._sr1_read = False
                if self.matched:
                    if self.tra:
                        self._feed(self.core.cycles)
                    else:
                        self.target.release(self, self.core.cycles)
                elif self.sending:
                    self.sr1 |= self.TXE
                self._next(self.core.cycles)
            return value
        if off == 0x10:
            value = self.dr
            if not peek and self.sr1 & self.RXNE:
                if self.sr1 & self.BTF:
                    self.dr = self.shift if self.wait is None else self.wait
                    self.sr1 &= ~self.BTF
                    if self.wait is not None:               # the target took a second byte: the clock is free again
                        self.wait = None
                        self.target.release(self, self.core.cycles)
                else:
                    self.sr1 &= ~self.RXNE
                self._next(self.core.cycles)
            return value
        return {0x00: self.cr1, 0x04: self.cr2, 0x08: self.oar1, 0x0C: self.oar2, 0x1C: self.ccr, 0x20: self.trise}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        now = self.core.cycles
        if off == 0x00:
            if self._sr1_read and self.sr1 & self.STOPF:    # reading SR1, then writing CR1 clears STOPF
                self.sr1 &= ~self.STOPF
                self._sr1_read = False
            if value & 0x8000 or not value & 1:             # software reset, or the unit is off
                keep = self.cr2, self.ccr, self.trise, self.oar1, self.oar2
                for role in ("SDA", "SCL"):
                    self.emit(role, 1, now)
                self.reset()
                if not value & 0x8000:
                    self.cr2, self.ccr, self.trise, self.oar1, self.oar2 = keep
            self.cr1 = value & 0xFFFF
            self._next(now)
        elif off == 0x04:
            self.cr2 = value & 0x1FFF
        elif off == 0x10:
            value &= 0xFF
            if self.sr1 & self.SB:
                self.sr1 &= ~self.SB
                self.sending, self.reads, self.last = not value & 1, 0, False
                self._answer, self.end = self.wire.write(value, now, self._half())
                self.phase = "address"
            elif self.matched and self.tra:
                self.holding = value
                self.sr1 &= ~(self.TXE | self.BTF)
                self._feed(now)
            elif self.sending:
                self.holding = value
                self.sr1 &= ~(self.TXE | self.BTF)
                self._next(now)
        elif off == 0x14:
            self.sr1 &= value | 0xFF                        # the error flags are cleared by writing 0
        elif off in (0x08, 0x0C, 0x1C, 0x20):
            setattr(self, {0x08: "oar1", 0x0C: "oar2", 0x1C: "ccr", 0x20: "trise"}[off], value & 0xFFFF)
