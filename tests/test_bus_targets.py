"""Registers of the units that answer a controller: the SPI of the AVR and the USCI_B0 of the MSP430."""

from __future__ import annotations

from pyvsm.silicon.avr_core import AvrCore
from pyvsm.silicon.msp430_core import MSP430Core

CTL0, CTL1, STAT, RXBUF, OA, IFG2 = 0x68, 0x69, 0x6D, 0x6E, 0x118, 0x03


def test_an_avr_target_reads_the_received_byte_after_writing_the_answer():
    """ATmega328P data sheet 18.2: the last incoming byte is kept in the buffer register."""
    core = AvrCore()
    core._spi_slave = True
    core.spi_done(0x11, 0)
    core.target_events(1)
    core.spi_target_write(0x22)
    assert core.mem[core._spdr] == 0x11 and core.spi_load() == 0x22


def msp430_target(own: int = 0x8048):
    core = MSP430Core()
    core.write8(CTL1, 1)
    core.write8(CTL0, 0x07)
    core.write16(OA, own)
    core.write8(CTL1, 0)
    unit = next(unit for unit in core.usci.values() if unit.name == "B0")
    assert unit.role == "i2c"
    return core, unit


def byte(unit, kind: str, value: int, now: int) -> None:
    unit.target.scl = 0
    unit.i2c_byte(kind, value, True, now)
    unit.run(now + 5)


def test_an_msp430_target_tells_a_general_call():
    core, unit = msp430_target()
    byte(unit, "address", 0, 0)
    assert core.mem[STAT] & 0x22 == 0x22            # UCGC and UCSTTIFG
    unit.i2c_started(20)
    unit.run(21)
    assert not core.mem[STAT] & 0x20
    byte(unit, "address", 0x48 << 1, 30)
    assert core.mem[STAT] & 0x22 == 2


def test_uctxnack_lets_go_of_a_clock_that_is_held():
    """SLAU144 17.3.4.1.2: the bus is released and UCB0RXBUF gets the last byte; the one before is lost."""
    core, unit = msp430_target()
    byte(unit, "address", 0x48 << 1, 0)
    byte(unit, "data", 1, 20)
    assert not unit.target.held
    byte(unit, "data", 2, 40)
    assert unit.target.held and core.mem[RXBUF] == 1
    core.write8(CTL1, core.mem[CTL1] | 8)
    assert not unit.target.held and core.mem[RXBUF] == 2 and core.mem[IFG2] & 4
    assert not unit.i2c_received(3, 60)             # the next one is refused
    byte(unit, "data", 4, 60)                       # not stalled either, had the bit come first
    assert not unit.target.held and core.mem[RXBUF] == 4
