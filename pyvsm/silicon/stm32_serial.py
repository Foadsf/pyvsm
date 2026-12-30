"""I2C and SPI units of the STM32F4 and F1 as controllers (masters), after RM0090 and RM0008.

Not modelled: the target (slave) modes, DMA requests, I2S, CRC, SMBus and 10-bit addresses.
"""

from __future__ import annotations

from .serial_units import I2CController, shift_spi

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
    PINS = {"SCK": (("GPIOA", 5), ("GPIOB", 3)), "MISO": (("GPIOA", 6), ("GPIOB", 4)), "MOSI": (("GPIOA", 7), ("GPIOB", 5))}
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

    def on(self) -> bool:
        return bool(self.cr1 & 0x40)

    def request(self) -> bool:
        return bool(self.cr2 & 0x40 and self.rxne or self.cr2 & 0x80 and self.txe or self.cr2 & 0x20 and self.overrun)

    def steady(self, off: int) -> bool:
        """Whether reading this register changes nothing. Its value changes at events only."""
        return off != 0x0C and not self._overrun_read

    def _start(self, value: int, at: int) -> None:
        half = (1 << (self.cr1 >> 3 & 7)) * self.core.bus_divider(self.apb)
        self.received, self.end = shift_spi(
            self.emit, self.sample, ("SCK", "MOSI", "MISO"), value, at, half, bits=16 if self.cr1 & 0x800 else 8,
            polarity=self.cr1 >> 1 & 1, phase=self.cr1 & 1, lsb_first=bool(self.cr1 & 0x80), direct=self._direct)

    def _direct(self, value, bits, polarity, phase, cycle):
        names = self.names("SCK", "MOSI", "MISO")
        return self.core.link.spi(tuple(names), value, bits, polarity, phase, cycle) if names else None

    def run(self, now: int) -> None:
        while self.end <= now:
            at, self.end = self.end, NEVER
            if self.rxne:
                self.overrun = True                         # the received data is lost
            else:
                self.dr, self.rxne = self.received, True
            if self.holding is not None:
                value, self.holding, self.txe = self.holding, None, True
                self._start(value, at)

    def read(self, off: int, peek: bool) -> int:
        if off == 0x08:
            value = self.rxne | self.txe << 1 | self.overrun << 6 | (self.end != NEVER) << 7
            if not peek and self._overrun_read:
                self.overrun = self._overrun_read = False   # reading DR, then SR clears it
            return value
        if off == 0x0C:
            if not peek:
                self.rxne = False
                self._overrun_read = self.overrun
            return self.dr
        return {0x00: self.cr1, 0x04: self.cr2, 0x10: 7}.get(off, 0)

    _overrun_read = False

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            self.cr1 = value & 0xFFFF
            if value & 0x44 == 0x44 and self.end == NEVER:
                self.emit("SCK", value >> 1 & 1, self.core.cycles)
        elif off == 0x04:
            self.cr2 = value & 0xFF
        elif off == 0x0C:
            value &= 0xFFFF if self.cr1 & 0x800 else 0xFF
            if not self.cr1 & 0x40:
                return
            if not self.cr1 & 4:
                self.core.note(f"{self.name}: the slave mode is not simulated")
                return
            if not self.pins("SCK"):
                self.core.note(f"{self.name}: no pin has {self.pin_hint} for SCK, nothing leaves the chip")
            if self.end == NEVER:
                self._start(value, self.core.cycles)
            else:
                self.holding, self.txe = value, False


class I2cUnit(_Unit):
    """The event sequence of the master modes: SB, ADDR, TXE / RXNE, BTF, AF."""
    PINS = {"SCL": (("GPIOB", 6), ("GPIOB", 8)), "SDA": (("GPIOB", 7), ("GPIOB", 9))}
    FUNCTION = 4
    irq = (31, 32)
    name = "I2C1"
    pin_hint = "the alternate function AF4"
    SB, ADDR, BTF, RXNE, TXE, ARLO, AF, OVR = 1, 2, 4, 0x40, 0x80, 0x200, 0x400, 0x800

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

    def steady(self, off: int) -> bool:
        """Whether reading this register changes nothing. Its value changes at events only."""
        return off not in (0x10, 0x18)

    def on(self) -> bool:
        return bool(self.cr1 & 1)

    def request(self) -> tuple[bool, bool]:
        """(event interrupt, error interrupt)."""
        event = self.sr1 & (self.SB | self.ADDR | self.BTF) or self.cr2 & 0x400 and self.sr1 & (self.TXE | self.RXNE)
        return bool(self.cr2 & 0x200 and event), bool(self.cr2 & 0x100 and self.sr1 & (self.ARLO | self.AF | self.OVR))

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
        if self.phase:
            return
        half = self._half()
        if self.cr1 & 0x200 and self.wire.active:           # stop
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
        while self.end <= now:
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
        self.sr1 |= self.ARLO if self._answer == "lost" else self.AF
        self.holding, self.last = None, True

    # Registers ----------------------------------------------------------------
    def read(self, off: int, peek: bool) -> int:
        if off == 0x14:
            self._sr1_read = self._sr1_read or not peek
            return self.sr1
        if off == 0x18:
            value = self.wire.active * 3 | (self.wire.active and self.sending) << 2
            if not peek and self._sr1_read and self.sr1 & self.ADDR:
                self.sr1 &= ~self.ADDR
                self._sr1_read = False
                if self.sending:
                    self.sr1 |= self.TXE
                self._next(self.core.cycles)
            return value
        if off == 0x10:
            value = self.dr
            if not peek and self.sr1 & self.RXNE:
                if self.sr1 & self.BTF:
                    self.dr = self.shift
                    self.sr1 &= ~self.BTF
                else:
                    self.sr1 &= ~self.RXNE
                self._next(self.core.cycles)
            return value
        return {0x00: self.cr1, 0x04: self.cr2, 0x08: self.oar1, 0x0C: self.oar2, 0x1C: self.ccr, 0x20: self.trise}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        now = self.core.cycles
        if off == 0x00:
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
            elif self.sending:
                self.holding = value
                self.sr1 &= ~(self.TXE | self.BTF)
                self._next(now)
        elif off == 0x14:
            self.sr1 &= value | 0xFF                        # the error flags are cleared by writing 0
        elif off in (0x08, 0x0C, 0x1C, 0x20):
            setattr(self, {0x08: "oar1", 0x0C: "oar2", 0x1C: "ccr", 0x20: "trise"}[off], value & 0xFFFF)
