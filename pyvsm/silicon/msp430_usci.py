"""The universal serial units of the MSP430G2553 as SPI and I2C controllers and targets (masters and slaves).

USCI_B0: I2C on P1.6 (SCL) and P1.7 (SDA), or SPI on P1.5 (CLK), P1.6 (SOMI) and P1.7 (SIMO).
USCI_A0 in its synchronous mode: SPI on P1.4 (CLK), P1.1 (SOMI) and P1.2 (SIMO).
As a target the unit hears the edges that `follow` is told of. SPI with a select pin (STE, P1.5 for A0 and P1.4 for B0)
is for targets only. Not modelled: 4-pin SPI as a controller, 10-bit addresses.
"""

from __future__ import annotations

from .serial_units import I2CController, I2CTarget, Later, SPITarget, shift_spi

NEVER = 1 << 62
IE2, IFG2 = 0x01, 0x03


class UsciSpi:
    """USCI_A0; `UsciB0` adds the I2C mode."""
    CTL0, CTL1, BR0, BR1, STAT, RXBUF, TXBUF = 0x60, 0x61, 0x62, 0x63, 0x65, 0x66, 0x67
    RXIFG, TXIFG = 1, 2
    PINS = {"CLK": 4, "SOMI": 1, "SIMO": 2, "STE": 5}
    name = "A0"
    role = ""                   # "spi" or "i2c" while the unit is a target
    _at = 0                     # when the latest edge happened, or the program last wrote

    def __init__(self, core) -> None:
        self.core = core
        self.registers = frozenset(range(self.CTL0, self.TXBUF + 1))
        self.reset()

    def __deepcopy__(self, memo):
        from copy import deepcopy
        other = object.__new__(type(self))
        for name, value in vars(self).items():
            setattr(other, name, value if name in ("core", "registers", "wire") else deepcopy(value, memo))
        if hasattr(self, "wire"):
            other.wire = I2CController(other.emit, other.sample, "SCL", "SDA", other._bus)
            other.wire.active = self.wire.active
        return other

    def reset(self) -> None:
        self.core.mem[self.CTL1] = 1                        # held in reset
        self.level = {"CLK": 0, "SIMO": 0}
        self.received = 0
        self.holding: int | None = None
        self.end = NEVER
        self.sent = NEVER               # end of the word on the wires, as a controller
        self.role = ""
        self.spi_target, self.later = SPITarget(), Later()

    @property
    def enabled(self) -> bool:
        """In use as a synchronous unit."""
        return bool(self.core.mem[self.CTL0] & 1)

    i2c = False

    # Pins ---------------------------------------------------------------------
    def selected(self, role: str) -> bool:
        mask, mem = 1 << self.PINS[role], self.core.mem
        return bool(mem[0x26] & mem[0x41] & mask)           # P1SEL and P1SEL2

    def pin_drive(self, port: int, bit: int) -> int | None:
        """Level that the unit puts on a selected pin, -1 if it only listens, None if the pin is not its own."""
        if port == 1 and self.enabled:
            for role in self.level if self.i2c else ("CLK", "SIMO", "SOMI", *(("STE",) if self.role else ())):
                if self.PINS[role] == bit:
                    return self._drive(role)
        return None

    def _drive(self, role: str) -> int:
        level = self.level.get(role)
        return -1 if level is None else level

    def emit(self, role: str, level: int, cycle: int) -> None:
        if self.level[role] != level:
            self.level[role] = level
            if self.core.link is not None and self.selected(role):
                self.core.link.moved(f"P1_{self.PINS[role]}", cycle)

    def sample(self, role: str) -> bool:
        if not self.selected(role):
            return False
        bit = self.PINS[role]
        level = self.core.link.level(f"P1_{bit}") if self.core.link is not None else None
        return bool(self.core.p1_ext >> bit & 1) if level is None else level

    def _divider(self) -> float:
        mem = self.core.mem
        source = self.core.clock_hz / 32768 if mem[self.CTL1] >> 6 == 1 else 1.0
        return max(1, mem[self.BR0] | mem[self.BR1] << 8) * source

    def _direct(self, value, bits, polarity, phase, cycle):
        """A whole word instead of edges while nobody looks at the bus."""
        link, roles = self.core.link, ("CLK", "SIMO", "SOMI")
        if link is None or not all(self.selected(role) for role in roles):
            return None
        return link.spi(tuple(f"P1_{self.PINS[role]}" for role in roles), value, bits, polarity, phase, cycle)

    # Target -------------------------------------------------------------------
    def target_role(self) -> str:
        """What the registers make of the unit: "spi" or "i2c" as a target, "" otherwise."""
        control = self.core.mem[self.CTL0]
        if not control & 1 or control & 8 or self.core.mem[self.CTL1] & 1:
            return ""
        return "i2c" if control & 6 == 6 else "spi"

    def _change_role(self) -> None:
        role = self.target_role()
        if role == self.role:
            return
        self.role = role
        self.spi_target.reset()
        self.holding, self.sent, self.end = None, NEVER, NEVER
        self.level = {"SOMI": None} if role == "spi" else {"CLK": self.level.get("CLK", 0), "SIMO": 0}
        self.core.pin_events.append((self.core.cycles, "P1", 0))

    def follow(self, cycle: int) -> None:
        """The levels of its pins may have changed, at `cycle`."""
        if self.role != "spi":
            return
        self._at = cycle
        target = self.spi_target
        mode = self.core.mem[self.CTL0] >> 1 & 3
        selected = True if not mode else self.sample("STE") == (mode == 1)
        if selected != target.selected:
            target.select(self, selected, cycle)
            if not selected:
                self.emit("SOMI", None, cycle)
        target.edge(self, int(self.sample("CLK")), int(self.sample("SIMO")), cycle)
        self._wake()

    def _wake(self) -> None:
        if self.later.queue:
            self.end = min(self.sent, self.later.end)
            self.core._dirty = True

    def target_pins(self) -> list[str]:
        roles = {"spi": ("CLK", "SIMO", "SOMI"), "i2c": ("SCL", "SDA")}.get(self.role, ())
        return [f"P1_{self.PINS[role]}" for role in roles if self.selected(role)]

    def spi_format(self) -> tuple[int, int, int, bool]:
        control = self.core.mem[self.CTL0]
        return 7 if control & 0x10 else 8, control >> 6 & 1, not control >> 7 & 1, not control & 0x20

    def spi_load(self) -> int | None:
        value, self.holding = self.holding, None
        if value is not None:
            self.later.add(self._at, "txe")
        return value

    def drive(self, role: str, level: int, cycle: int) -> None:
        self.emit("SOMI", level, cycle)

    def spi_done(self, word: int, cycle: int) -> None:
        self.later.add(cycle, "rx", word)

    def _received(self, value: int) -> None:
        mem = self.core.mem
        if mem[IFG2] & self.RXIFG:
            mem[self.STAT] |= 0x20                          # overrun
        mem[self.RXBUF] = value
        mem[IFG2] |= self.RXIFG

    def _apply(self, what: str, value: int) -> None:
        if what == "txe":
            if self.holding is None:
                self.core.mem[IFG2] |= self.TXIFG
        else:
            self._received(value)

    # SPI ----------------------------------------------------------------------
    def _start(self, value: int, at: int) -> None:
        control = self.core.mem[self.CTL0]
        self.received, self.sent = shift_spi(
            self.emit, self.sample, ("CLK", "SIMO", "SOMI"), value, at, max(1, round(self._divider() / 2)),
            bits=7 if control & 0x10 else 8, polarity=control >> 6 & 1, phase=not control >> 7 & 1, lsb_first=not control & 0x20,
            direct=self._direct)
        self.end = self.sent
        self.core.mem[IFG2] |= self.TXIFG

    def run(self, now: int) -> None:
        for _, what, value in self.later.due(now):
            self._apply(what, value)
            self.core._dirty = True
        while self.sent <= now:
            at, self.sent = self.sent, NEVER
            self._received(self.received)
            if self.holding is not None:
                value, self.holding = self.holding, None
                self._start(value, at)
            self.core._dirty = True
        self.end = min(self.sent, self.later.end)

    def read(self, address: int) -> int:
        self.run(self.core.cycles)
        mem = self.core.mem
        if address == self.RXBUF:
            mem[IFG2] &= ~self.RXIFG
            mem[self.STAT] &= ~0x20
        elif address == self.STAT:
            return mem[address] & 0xFE | (self.spi_target.count > 0 if self.role else self.sent != NEVER)
        return mem[address]

    def write(self, address: int, value: int, old: int) -> bool:
        """The register already holds the value. Returns whether the write is dealt with."""
        mem = self.core.mem
        if address == self.CTL0 and (value ^ old) & 1:
            self.core.pin_events.append((self.core.cycles, "P1", 0))
        if address in (self.CTL0, self.CTL1):
            self._change_role()
        if not self.enabled:
            return False
        if address in (self.CTL0, self.CTL1) and mem[self.CTL1] & 1:        # held in reset: ready to send
            self.holding, self.end, self.sent = None, NEVER, NEVER
            self.later.queue.clear()
            mem[IFG2] = mem[IFG2] & ~self.RXIFG | self.TXIFG
        elif address in (self.CTL0, self.CTL1):
            if mem[self.CTL0] & 8:
                if mem[self.CTL0] >> 1 & 3:
                    self.core.notes[self.name] = f"USCI_{self.name}: the select pin STE is simulated for a slave only"
                self.emit("CLK", mem[self.CTL0] >> 6 & 1, self.core.cycles)
            else:                                           # as a slave it is selected or not from the start
                self.spi_target.clock = int(self.sample("CLK"))
                self.follow(self.core.cycles)
        elif address == self.TXBUF and not mem[self.CTL1] & 1:
            mem[IFG2] &= ~self.TXIFG
            if self.role:
                self.holding, self._at = value, self.core.cycles
                self.spi_target.refill(self, self.core.cycles)
                self.run(self.core.cycles)
            elif self.sent == NEVER:
                self._start(value, self.core.cycles)
            else:
                self.holding = value
        return True


class UsciB0(UsciSpi):
    CTL0, CTL1, BR0, BR1, STAT, RXBUF, TXBUF = 0x68, 0x69, 0x6A, 0x6B, 0x6D, 0x6E, 0x6F
    I2CIE, OA, SA = 0x6C, 0x118, 0x11A
    RXIFG, TXIFG = 4, 8
    PINS = {"CLK": 5, "SOMI": 6, "SIMO": 7, "STE": 4, "SCL": 6, "SDA": 7}
    name = "B0"
    TR, STP, STT = 0x10, 4, 2
    NACKIFG = 8

    def reset(self) -> None:
        super().reset()
        self.wire = I2CController(self.emit, self.sample, "SCL", "SDA", self._bus)
        self.phase = ""
        self.free = 0
        self.level.update(SCL=1, SDA=1)
        self.target = I2CTarget()
        self.matched = self.owed = False
        self.waiting: int | None = None                     # a byte that found RXBUF full
        self.held_at = 0

    # The I2C target -------------------------------------------------------------
    def _change_role(self) -> None:
        if self.target_role() == "i2c":
            if self.role != "i2c":
                self.role, self.matched, self.waiting = "i2c", False, None
                self.target.reset()
                self.target.scl, self.target.sda = int(self.sample("SCL")), int(self.sample("SDA"))
                self.level = {"CLK": 0, "SIMO": 0, "SCL": 1, "SDA": 1}
                self.core.pin_events.append((self.core.cycles, "P1", 0))
            return
        if self.role == "i2c":
            self.role = ""
            self.target.release(self, self.core.cycles)
            self.emit("SDA", 1, self.core.cycles)
        super()._change_role()

    def follow(self, cycle: int) -> None:
        if self.role != "i2c":
            super().follow(cycle)
            return
        self._at = cycle
        scl, sda = int(self.sample("SCL")), int(self.sample("SDA"))
        # Where both moved between two looks at the circuit, the data moved while the clock was low.
        order = (("scl", scl), ("sda", sda)) if not scl else (("sda", sda), ("scl", scl))
        for role, level in order:
            self.target.edge(self, role, level, cycle)
        self._wake()

    def drive(self, role: str, level: int, cycle: int) -> None:
        if role == "miso":
            super().drive(role, level, cycle)
            return
        self.emit(role.upper(), level, max(cycle, self.held_at) if self.target.held else cycle)

    def _hold(self, cycle: int) -> None:
        self.held_at = cycle + 1
        self.target.hold(self, cycle)

    def i2c_started(self, cycle: int) -> None:
        self.matched = False
        if self.core.mem[self.STAT] & 0x20:
            self.later.add(cycle, "start")

    def i2c_stopped(self, cycle: int) -> None:
        if self.matched:
            self.matched = False
            self.later.add(cycle, "stop")

    def i2c_address(self, byte: int, cycle: int) -> bool:
        mem = self.core.mem
        if byte == 0:
            return bool(mem[self.OA + 1] & 0x80)            # UCGCEN
        return byte >> 1 == mem[self.OA] & 0x7F

    def i2c_received(self, byte: int, cycle: int) -> bool:
        return not self.core.mem[self.CTL1] & 8             # UCTXNACK

    def i2c_byte(self, kind: str, value: int, acked: bool, cycle: int) -> None:
        if kind == "address":
            if acked:
                self.matched, self.holding = True, None
                self._hold(cycle)
                self.later.add(cycle, "addr", value)
            return
        if acked:
            self._hold(cycle)
            self.later.add(cycle, "byte", value)
        else:
            self.core.mem[self.CTL1] &= ~8

    def i2c_sent(self, acked: bool, cycle: int) -> None:
        if not acked:
            return
        if self.holding is not None:
            value, self.holding = self.holding, None
            self.target.load(self, value, cycle)
            self.later.add(cycle, "txe")
        else:
            self._hold(cycle)
            self.later.add(cycle, "txe")

    def _apply(self, what: str, value: int) -> None:
        mem = self.core.mem
        if what == "addr":
            mem[self.STAT] = mem[self.STAT] & ~0x24 | 2 | (not value) << 5      # UCSTTIFG, and UCGC for address 0
            if value & 1:
                mem[self.CTL1] |= self.TR
                mem[IFG2] |= self.TXIFG                     # SCL stays low until TXBUF is written
            else:
                mem[self.CTL1] &= ~self.TR
                mem[IFG2] &= ~self.TXIFG
                self.target.release(self, self.core.cycles)
        elif what == "byte":
            if mem[IFG2] & self.RXIFG and mem[self.CTL1] & 8:       # not stalled then: the byte before is lost
                mem[self.RXBUF] = value
                self.target.release(self, self.core.cycles)
            elif mem[IFG2] & self.RXIFG:
                self.waiting = value
            else:
                self._received(value)
                self.target.release(self, self.core.cycles)
        elif what == "start":
            mem[self.STAT] &= ~0x20
        elif what == "stop":
            mem[self.STAT] = mem[self.STAT] & ~2 | 4        # UCSTPIFG
            mem[IFG2] &= ~self.TXIFG
        else:
            super()._apply(what, value)

    def _feed(self) -> None:
        """A byte that the controller waits for with SCL held."""
        if self.holding is None or not self.target.held or not self.matched:
            return
        value, self.holding = self.holding, None
        at = max(self.core.cycles, self.held_at)
        self.target.load(self, value, at)
        self.target.release(self, at)
        self.core.mem[IFG2] |= self.TXIFG

    def _bus(self):
        link = self.core.link
        return link.i2c("P1_6", "P1_7") if link is not None and self.selected("SCL") and self.selected("SDA") else None

    @property
    def i2c(self) -> bool:
        return self.core.mem[self.CTL0] & 7 == 7

    def pin_drive(self, port: int, bit: int) -> int | None:
        if self.i2c and port == 1 and bit in (6, 7):
            return -1 if self.level["SCL" if bit == 6 else "SDA"] else 0
        return super().pin_drive(port, bit) if not self.i2c else None

    def _clear(self, at: int) -> int | None:
        """The cycle from which SCL is nobody else`s, None while a target stretches the clock."""
        free = getattr(self.core.link, "line_free", None)
        return free("P1_6", at) if free is not None and self.selected("SCL") else at

    def status_request(self) -> bool:
        """The status interrupts of I2C share a vector with the receiver."""
        mem = self.core.mem
        return self.i2c and bool(mem[self.STAT] & mem[self.I2CIE] & 0x0F)

    def _half(self) -> int:
        return max(2, round(self._divider() / 2))

    def write(self, address: int, value: int, old: int) -> bool:
        if not self.i2c:
            return super().write(address, value, old)
        mem = self.core.mem
        if address in (self.CTL0, self.CTL1):
            self._change_role()
        if self.role == "i2c":
            if address == self.TXBUF:
                mem[IFG2] &= ~self.TXIFG
                self.holding = value
                self._feed()
            elif address == self.CTL1 and value & 8 and self.waiting is not None:
                # UCTXNACK lets the clock go. The byte that waits has had its acknowledge here, so the next one is refused.
                mem[self.RXBUF], self.waiting = self.waiting, None
                mem[IFG2] |= self.RXIFG
                self.target.release(self, self.core.cycles)
            return True
        if address in (self.CTL0, self.CTL1) and mem[self.CTL1] & 1:
            self.later.queue.clear()
            for role in ("SDA", "SCL"):
                self.emit(role, 1, self.core.cycles)
            self.wire.active, self.phase, self.end, self.holding, self.owed = False, "", NEVER, None, False
            mem[IFG2] &= ~(self.RXIFG | self.TXIFG)
            mem[self.STAT] &= 0x40
            self.core.pin_events.append((self.core.cycles, "P1", 0))
        elif address == self.TXBUF:
            mem[IFG2] &= ~self.TXIFG
            self.holding = value
        self._next(self.core.cycles)
        return True

    def _next(self, at: int) -> None:
        """Begin what the control bits ask for, as soon as the wires are idle or held."""
        mem = self.core.mem
        if self.phase or mem[self.CTL1] & 1:
            return
        half, control = self._half(), mem[self.CTL1]
        receive = self.wire.active and not control & (self.TR | self.STT) and not mem[self.STAT] & self.NACKIFG and not mem[IFG2] & self.RXIFG
        sending = self.wire.active and control & self.TR and self.holding is not None
        if not (control & (self.STT | self.STP) or receive or sending or self.owed):
            return
        free = self._clear(at)
        if free is None:                                    # a target stretches the clock
            self.owed = self.owed or bool(receive and not control & self.STP)
            self.phase, self.end = "wait", max(at, self.core.cycles) + max(8, half // 2)
            return
        at = free
        if self.owed:                                       # asked for before the stop was: that byte comes first
            self.owed = False
            self.received, self.end = self.wire.read(at, half)
            self.phase = "read"
        elif control & self.STT:
            end = self.wire.start(max(at, self.free), half)
            if end is None:
                self.core.notes["B0"] = ("USCI_B0: SCL or SDA stays low. The bus needs a pull-up resistor on both lines, "
                                         "and P1.6 and P1.7 need P1SEL and P1SEL2")
                self.phase, self.end = "wait", at + 200 * half
                return
            self.core.notes.pop("B0", None)
            mem[self.STAT] &= ~self.NACKIFG                 # a start condition clears it
            address = (mem[self.SA] & 0x7F) << 1 | (not control & self.TR)
            if control & self.TR:
                mem[IFG2] |= self.TXIFG                     # the first byte may be written already
                self.holding = None
            self._answer, self.end = self.wire.write(address, end, half)
            self.phase = "address"
        elif self.wire.active and control & self.STP and not (control & self.TR and self.holding is not None):
            self.free = self.wire.stop(at, half)
            mem[self.CTL1] &= ~self.STP
            mem[IFG2] &= ~self.TXIFG
            self.holding = None
        elif self.wire.active and not mem[self.STAT] & self.NACKIFG:
            if control & self.TR:
                if self.holding is not None:
                    value, self.holding = self.holding, None
                    mem[IFG2] |= self.TXIFG
                    self._answer, self.end = self.wire.write(value, at, half)
                    self.phase = "write"
            elif not mem[IFG2] & self.RXIFG:                # a full buffer holds the clock
                self.received, self.end = self.wire.read(at, half)
                self.phase = "read"

    def run(self, now: int) -> None:
        if not self.i2c:
            super().run(now)
            return
        mem = self.core.mem
        for _, what, value in self.later.due(now):
            self._apply(what, value)
            self.core._dirty = True
        if not self.phase and self.end <= now:
            self.end = self.later.end
        while self.phase and self.end <= now:
            at, self.end, phase, self.phase = self.end, NEVER, self.phase, ""
            self.core._dirty = True
            if phase == "address":
                mem[self.CTL1] &= ~self.STT
            if phase in ("address", "write") and self._answer != "ack":
                mem[self.STAT] |= self.NACKIFG
                mem[IFG2] &= ~self.TXIFG
                self.holding = None
            elif phase == "read":                           # a stop that was asked for ends the reception
                self.phase, self.end = "ack", self.wire.acknowledge(not mem[self.CTL1] & self.STP, at, self._half())
                continue
            elif phase == "ack":
                mem[self.RXBUF] = self.received
                mem[IFG2] |= self.RXIFG
            self._next(at)

    def read(self, address: int) -> int:
        if not self.i2c:
            return super().read(address)
        self.run(self.core.cycles)
        mem = self.core.mem
        value = mem[address]
        if address == self.STAT:
            return value & ~0x10 | (self.wire.active or self.target.state != "idle") << 4
        if address == self.RXBUF:
            mem[IFG2] &= ~self.RXIFG
            if self.role == "i2c":
                if self.waiting is not None:
                    waiting, self.waiting = self.waiting, None
                    self._received(waiting)
                    self.target.release(self, self.core.cycles)
                return value
            self._next(self.core.cycles)
        return value
