"""The TWI and SPI of the AVR chips as targets (data sheet of the ATmega328P, chapters "2-wire Serial Interface" and
"SPI"), a part of `AvrCore`.

The wires are those of `serial_units`; here are the status codes of TWSR, TWINT holding SCL, SS and the direction of
the SPI pins. A status reaches the program when the CPU gets to the cycle of the edge that made it.
"""

from __future__ import annotations

from .serial_units import I2CTarget, Later, SPITarget

_FLOATING, _PULL_UP, _HIGH, _LOW = 0, 1, 2, -2


class AvrTargets:
    edge_cycle: int | None = None       # when the edge happened that the pins are being told of

    def reset_targets(self) -> None:
        self._tw, self._sp = I2CTarget(), SPITarget()
        self._later = Later()
        self._tw_role: str | None = None        # "receive" or "send" while addressed
        self._tw_general = self._tw_last_byte = False
        self._tw_at = 0                         # the latest change that the target has put on its pins
        self._twi_retry: tuple[int, int] | None = None
        self._spi_slave = self._target_on = False
        self._spi_shift = 0xFF
        spi = self.chip.spi
        self._ss = -1
        if spi:
            sck, mosi = (self.names.index(pin) for pin in spi[:2])
            ss = int(spi[1][2]) - 1 if int(spi[1][2]) < int(spi[0][2]) else int(spi[0][2]) - 1       # ATmega2560: below SCK
            name = f"{spi[0][:2]}{ss}"
            self._ss = self.names.index(name) if name in self.names else -1
            self._spi_pins = frozenset((sck, mosi, self._miso, self._ss))
        else:
            self._spi_pins = frozenset()

    def _pin_level(self, pin: int) -> int:
        base, bit = self._place[pin]
        return self.external[base] >> bit & 1

    def setup_targets(self) -> None:
        """After a write of TWCR or SPCR: which edges count from now on."""
        m = self.mem
        listening = bool(self.chip.twi and m[self._twcr] & 4)
        slave = bool(self.chip.spi and self._ss >= 0 and m[self._spcr] & 0x50 == 0x40)
        if slave != self._spi_slave:
            self._spi_slave = slave
            self._sp.reset()
            self._spi_out = {}
            self._spi_shift = m[self._spdr]
            if slave:
                self._sp.clock = self._pin_level(self._sck)
            for pin in sorted(self._spi_pins):
                self.drive_changed(pin, self.now)
        if slave:
            self._sp.select(self, not self._pin_level(self._ss), self.now)
        self._target_on = listening or slave

    def target_pins(self) -> list[str]:
        """The pins of the units that answer a controller at present."""
        m, out = self.mem, []
        if self.chip.twi and m[self._twcr] & 0x44 == 0x44:
            out += self.chip.twi
        if self._usi and m[self._usi[0]] & 0x38 > 0x08:       # a wire mode, clocked from outside
            out += [self.names[self._usi[4]], self.names[self._usi[6]]]
        if self._spi_slave:
            out += self.chip.spi
        return out

    # The edges -------------------------------------------------------------------
    def target_edges(self, base: int, changed: int, value: int) -> None:
        cycle = self.now if self.edge_cycle is None else self.edge_cycle

        def moved(pin: int) -> int | None:
            at, bit = self._place[pin]
            return value >> bit & 1 if at == base and changed >> bit & 1 else None

        m = self.mem
        if self.chip.twi and m[self._twcr] & 4:
            for role, pin in (("scl", self._scl), ("sda", self._sda)):
                level = moved(pin)
                if level is None:
                    continue
                if self._twi.active or m[self._twcr] & 0x20:       # its own controller: only the levels count
                    self._tw.idle()
                    setattr(self._tw, role, level)
                    continue
                self._tw.edge(self, role, level, cycle)
                if role == "scl" and not level and m[self._twcr] & 0x80 and self._tw.state == "address" and not self._tw.count:
                    self._tw.hold(self, cycle)                      # the program has not answered the last event yet
        if self._usi and m[self._usi[0]] & 0x38 > 0x08:       # a wire mode, clocked from outside
            out += [self.names[self._usi[4]], self.names[self._usi[6]]]
        if self._spi_slave:
            level = moved(self._ss)
            if level is not None:
                self._sp.select(self, not level, cycle)
                self.drive_changed(self._miso, cycle)
            level = moved(self._sck)
            if level is not None:
                self._sp.edge(self, level, self._pin_level(self._mosi), cycle)
        if self._later.queue:
            self.due = min(self.due, self._later.end)
            self.state[1] = 1

    # What the wires ask --------------------------------------------------------------
    def drive(self, role: str, level: int, cycle: int) -> None:
        if role == "miso":
            pin = self._miso
            self._spi_out[pin] = level
        else:
            pin = self._scl if role == "scl" else self._sda
            self._twi_out[pin] = level
            cycle = self._tw_at = max(cycle, self._tw_at)           # never before what was put there last
        code = self._drive(pin)
        self._future.append((cycle, pin, code))
        if pin in self.linked:
            self.link.drive(self.names[pin], code, cycle)

    def _drive_target(self, pin: int, base: int, mask: int) -> int:
        """In slave mode SCK, MOSI and SS are inputs whatever DDR says; MISO drives while SS is low."""
        m = self.mem
        if pin == self._miso and m[base + 1] & mask and self._sp.selected:
            return _HIGH if self._spi_out.get(pin, 1) else _LOW
        return _PULL_UP if m[base + 2] & mask and not m[self._pud] & self._pud_bit else _FLOATING

    def i2c_started(self, cycle: int) -> None:
        if self._tw_role == "receive":
            self._stopped(cycle)
        self._tw_role = None

    def i2c_stopped(self, cycle: int) -> None:
        if self._tw_role == "receive":
            self._stopped(cycle)
        self._tw_role = None

    def _stopped(self, cycle: int) -> None:
        self._later.add(cycle, "tw", 0xA0 << 8 | self.mem[self._twdr])

    def i2c_address(self, byte: int, cycle: int) -> bool:
        m = self.mem
        if m[self._twcr] & 0x44 != 0x44:
            return False
        own = m[self.chip.io.twar]
        # TWAMR exists in the chips with the TWI in the extended I/O space.
        mask = m[self._twcr + 1] >> 1 if self._twcr >= 0x60 else 0
        self._tw_general = byte == 0 and bool(own & 1)
        return self._tw_general or byte > 1 and not (byte >> 1 ^ own >> 1) & ~mask & 0x7F

    def i2c_received(self, byte: int, cycle: int) -> bool:
        return bool(self.mem[self._twcr] & 0x40)

    def i2c_byte(self, kind: str, value: int, acked: bool, cycle: int) -> None:
        if kind == "address":
            if not acked:
                return
            self._tw_role = "send" if value & 1 else "receive"
            status = 0xA8 if value & 1 else 0x70 if self._tw_general else 0x60
        elif self._tw_role != "receive":
            return
        else:
            status = (0x90 if self._tw_general else 0x80) + (0 if acked else 8)
            if not acked:
                self._tw_role = None
        self._tw.hold(self, cycle)
        self._later.add(cycle, "tw", status << 8 | value)

    def i2c_sent(self, acked: bool, cycle: int) -> None:
        status = 0xC8 if acked and self._tw_last_byte else 0xB8 if acked else 0xC0
        if status != 0xB8:
            self._tw_role = None
            self._tw.idle()
        self._tw.hold(self, cycle)
        self._later.add(cycle, "tw", status << 8 | self.mem[self._twdr])

    def spi_format(self) -> tuple[int, int, int, bool]:
        control = self.mem[self._spcr]
        return 8, control >> 3 & 1, control >> 2 & 1, bool(control & 0x20)

    def spi_load(self) -> int:
        return self._spi_shift

    def spi_done(self, word: int, cycle: int) -> None:
        self._spi_shift = word                  # what came in goes out next unless SPDR is written
        self._later.add(cycle, "spi", word)

    # The program -----------------------------------------------------------------------
    def target_events(self, now: int) -> None:
        """Bring the registers up to the cycle `now`."""
        m = self.mem
        for _, what, value in self._later.due(now):
            if what == "tw":
                m[self._twdr] = value & 0xFF
                m[self._twsr] = m[self._twsr] & 3 | value >> 8
                m[self._twcr] |= 0x80
            else:
                m[self._spdr] = value
                m[self._spsr] |= 0x80
            self.effects += 1

    def twi_target_write(self, value: int) -> bool:
        """A write of TWCR while it is a target; whether nothing else is left to do."""
        m, status = self.mem, self._twsr
        if self._tw_role is None and m[status] & 0xF8 < 0x60 or m[status] & 0xF8 == 0xF8:
            return False
        if value & 0x80:                        # TWINT cleared: go on
            at = max(self.now, self._tw_at)
            if any(what == "tw" for _, what, _ in self._later.queue):
                pass                            # SCL is held for the status that comes next, not for this one
            elif value & 0x10:                    # TWSTO as a target only lets the lines go
                self._tw_role = None
                self._tw.idle()
                self.drive("sda", 1, at)
                self._tw.release(self, at)
            elif self._tw_role == "send" and m[status] & 0xF8 in (0xA8, 0xB8):
                self._tw_last_byte = not value & 0x40
                self._tw.load(self, m[self._twdr], at)
                self._tw.release(self, at)
            else:
                self._tw.release(self, at)
            m[status] = m[status] & 3 | 0xF8
        return not value & 0x20

    def spi_target_write(self, value: int) -> None:
        """A write of SPDR in slave mode."""
        m = self.mem
        if self._sp.count:
            m[self._spsr] |= 0x40               # write collision: a word is on its way
            return
        m[self._spdr] = self._spi_shift = value
        m[self._spsr] &= 0x3F
        self._sp.out = None
        self._sp.refill(self, self.now)

    def twi_wait(self, value: int, at: int, half: int) -> int | None:
        """The cycle from which the controller may go on, or None while a target stretches the clock; it then tries again."""
        free = self.link.line_free(self.chip.twi[0], at) if self.link is not None else at
        if free is None:
            self._twi_retry = self.cycles + max(8, half), value
            self.due = min(self.due, self._twi_retry[0])
            self.state[1] = 1
        return free
