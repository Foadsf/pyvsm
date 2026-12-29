"""The universal serial units of the MSP430G2553 as SPI and I2C controllers (masters).

USCI_B0: I2C on P1.6 (SCL) and P1.7 (SDA), or SPI on P1.5 (CLK), P1.6 (SOMI) and P1.7 (SIMO).
USCI_A0 in its synchronous mode: SPI on P1.4 (CLK), P1.1 (SOMI) and P1.2 (SIMO).
Not modelled: target (slave) modes, 4-pin SPI, 10-bit addresses.
"""

from __future__ import annotations

from .serial_units import I2CController, shift_spi

NEVER = 1 << 62
IE2, IFG2 = 0x01, 0x03


class UsciSpi:
    """USCI_A0; `UsciB0` adds the I2C mode."""
    CTL0, CTL1, BR0, BR1, STAT, RXBUF, TXBUF = 0x60, 0x61, 0x62, 0x63, 0x65, 0x66, 0x67
    RXIFG, TXIFG = 1, 2
    PINS = {"CLK": 4, "SOMI": 1, "SIMO": 2}
    name = "A0"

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
            for role in self.level if self.i2c else ("CLK", "SIMO", "SOMI"):
                if self.PINS[role] == bit:
                    return self._drive(role)
        return None

    def _drive(self, role: str) -> int:
        return self.level.get(role, -1)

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

    # SPI ----------------------------------------------------------------------
    def _start(self, value: int, at: int) -> None:
        control = self.core.mem[self.CTL0]
        self.received, self.end = shift_spi(
            self.emit, self.sample, ("CLK", "SIMO", "SOMI"), value, at, max(1, round(self._divider() / 2)),
            bits=7 if control & 0x10 else 8, polarity=control >> 6 & 1, phase=not control >> 7 & 1, lsb_first=not control & 0x20,
            direct=self._direct)
        self.core.mem[IFG2] |= self.TXIFG

    def run(self, now: int) -> None:
        mem = self.core.mem
        while self.end <= now:
            at, self.end = self.end, NEVER
            if mem[IFG2] & self.RXIFG:
                mem[self.STAT] |= 0x20                      # overrun
            mem[self.RXBUF] = self.received
            mem[IFG2] |= self.RXIFG
            if self.holding is not None:
                value, self.holding = self.holding, None
                self._start(value, at)
            self.core._dirty = True

    def read(self, address: int) -> int:
        self.run(self.core.cycles)
        mem = self.core.mem
        if address == self.RXBUF:
            mem[IFG2] &= ~self.RXIFG
            mem[self.STAT] &= ~0x20
        elif address == self.STAT:
            return mem[address] & 0xFE | (self.end != NEVER)
        return mem[address]

    def write(self, address: int, value: int, old: int) -> bool:
        """The register already holds the value. Returns whether the write is dealt with."""
        mem = self.core.mem
        if address == self.CTL0 and (value ^ old) & 1:
            self.core.pin_events.append((self.core.cycles, "P1", 0))
        if not self.enabled:
            return False
        if address in (self.CTL0, self.CTL1) and mem[self.CTL1] & 1:        # held in reset: ready to send
            self.holding, self.end = None, NEVER
            mem[IFG2] = mem[IFG2] & ~self.RXIFG | self.TXIFG
        elif address in (self.CTL0, self.CTL1):
            if not mem[self.CTL1] & 1 and mem[self.CTL0] & 8:
                self.emit("CLK", mem[self.CTL0] >> 6 & 1, self.core.cycles)
        elif address == self.TXBUF and not mem[self.CTL1] & 1:
            if not mem[self.CTL0] & 8:
                self.core.notes[self.name] = f"USCI_{self.name}: the slave mode is not simulated"
                return True
            mem[IFG2] &= ~self.TXIFG
            if self.end == NEVER:
                self._start(value, self.core.cycles)
            else:
                self.holding = value
        return True


class UsciB0(UsciSpi):
    CTL0, CTL1, BR0, BR1, STAT, RXBUF, TXBUF = 0x68, 0x69, 0x6A, 0x6B, 0x6D, 0x6E, 0x6F
    I2CIE, OA, SA = 0x6C, 0x118, 0x11A
    RXIFG, TXIFG = 4, 8
    PINS = {"CLK": 5, "SOMI": 6, "SIMO": 7, "SCL": 6, "SDA": 7}
    name = "B0"
    TR, STP, STT = 0x10, 4, 2
    NACKIFG = 8

    def reset(self) -> None:
        super().reset()
        self.wire = I2CController(self.emit, self.sample, "SCL", "SDA", self._bus)
        self.phase = ""
        self.free = 0
        self.level.update(SCL=1, SDA=1)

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
        if address in (self.CTL0, self.CTL1) and mem[self.CTL1] & 1:
            for role in ("SDA", "SCL"):
                self.emit(role, 1, self.core.cycles)
            self.wire.active, self.phase, self.end, self.holding = False, "", NEVER, None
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
        if control & self.STT:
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
        while self.end <= now:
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
            return value & ~0x10 | self.wire.active << 4
        if address == self.RXBUF:
            mem[IFG2] &= ~self.RXIFG
            self._next(self.core.cycles)
        return value
