"""The Universal Serial Interface of the ATtiny chips: a shift register and a 4-bit counter (datasheet, chapter USI).

The program builds SPI and I2C from it. It works on the pins of an `AvrCore`: clocked by its strobes or by the
edges on USCK/SCL, three-wire and two-wire outputs, start and stop detectors and the clock held low. The state is in
the registers and in a few attributes of the core, so that snapshots and resets need nothing of their own.
"""

from __future__ import annotations

_DRIVE_HIGH, _FLOATING, _DRIVE_LOW = 2, 0, -2


def reset(core) -> None:
    core._usi_out = 1                       # the output latch
    core._usi_pins = frozenset()            # pins that the unit drives in the present wire mode
    core._usi_open = frozenset()            # those of them with open drain outputs


def drive(core, pin: int, base: int, mask: int):
    """What the unit does to one of its pins, or None if the port does."""
    m = core.mem
    if not m[base + 1] & mask:
        return None
    cr, sr, _, _, di, do, sck = core._usi
    if not m[cr] & 0x20:                                    # three-wire: DO follows the latch
        return _DRIVE_HIGH if core._usi_out else _DRIVE_LOW
    high = m[base + 2] & mask
    if pin == di:                                           # SDA
        high = high and core._usi_out
    else:                                                   # SCL is held low by the detectors until their flags are cleared
        where, bit = core._place[sck]
        held = m[sr] & 0x80 or m[cr] & 0x10 and m[sr] & 0x40
        high = high and not (held and not m[where] >> bit & 1)
    return _FLOATING if high else _DRIVE_LOW


def _redrive(core, pins) -> None:
    moved = False
    for pin in pins:
        moved |= core.drive_changed(pin, core.now) and pin not in core.prompt
    if moved and core.lockstep:
        core.state[0] = 1
    for base in dict.fromkeys(core._place[pin][0] for pin in pins):
        core._levels(base)


def _latch(core) -> None:
    level = core.mem[core._usi[2]] >> 7
    if level != core._usi_out:
        core._usi_out = level
        _redrive(core, core._usi_pins)


def _level(core, pin: int) -> int:
    """What the data input sees."""
    if core.pin_codes[pin] == _DRIVE_LOW:
        return 0
    base, bit = core._place[pin]
    if core.pin_codes[pin] == _DRIVE_HIGH:
        return 1
    return int(core._sample(core.names[pin]))


def _shift(core) -> None:
    data = core._usi[2]
    core.mem[data] = (core.mem[data] << 1 | _level(core, core._usi[4])) & 0xFF


def _count(core) -> None:
    m = core.mem
    _, sr, dr, br, _, _, sck = core._usi
    count = (m[sr] & 15) + 1
    m[sr] = m[sr] & 0xF0 | count & 15
    if count == 16:
        m[sr] |= 0x40
        m[br] = m[dr]
        core.state[1] = 1
        if m[core._usi[0]] & 0x30 == 0x30:
            _redrive(core, (sck,))
    core.effects += 1


def write(core, address: int, value: int) -> None:
    m = core.mem
    cr, sr, dr, _, di, do, sck = core._usi
    core.effects += 1
    core.state[1] = 1
    if address == dr:
        m[dr] = value
        _latch(core)
        return
    if address == sr:
        m[sr] = m[sr] & ~(value & 0xE0) & 0xF0 | value & 15
        _redrive(core, core._usi_pins)
        return
    old, clock = m[cr], value >> 2 & 3
    external = clock >= 2
    # With an external clock the second bit is not a strobe: it makes USITC the clock of the counter.
    strobes = value & 2 and (not external or value & 1)
    if value & 3 and core.state[0] and (core.link is None or core.link.level(core.names[di]) is None):
        core._ask_circuit()                                 # the input may still change: look at the circuit first
    m[cr] = value & (0xFE if external else 0xFC)
    if (old ^ value) & 0x30:
        before = core._usi_pins
        mode = value >> 4 & 3
        core._usi_pins = frozenset() if not mode else frozenset((do,) if mode == 1 else (di, sck))
        core._usi_open = core._usi_pins if mode & 2 else frozenset()
        core._usi_out = m[dr] >> 7
        _redrive(core, before | core._usi_pins)
    if clock == 1:
        core.notes["USI"] = "the USI clocked by the compare match of Timer0 is not simulated"
    if clock == 0 and value & 2:
        _shift(core)
        _latch(core)
        _count(core)
    elif strobes and external:
        _count(core)
    if value & 1:                                           # USITC toggles the PORT bit of the clock pin
        base, bit = core._place[sck]
        core._write_port(base + 2, m[base + 2] ^ 1 << bit)


def edges(core, base: int, changed: int, value: int) -> None:
    """Levels of a port changed: the clock of the shift register and the detectors of start and stop."""
    m = core.mem
    cr, sr, _, _, di, do, sck = core._usi
    control = m[cr]
    where, bit = core._place[sck]
    if where == base and changed >> bit & 1:
        level = value >> bit & 1
        if control & 8:
            if level == (0 if control & 4 else 1):
                _shift(core)
            else:
                _latch(core)
            if not control & 2:
                _count(core)
        if control & 0x20 and not level:
            _redrive(core, (sck,))
    where, bit = core._place[di]
    if control & 0x20 and where == base and changed >> bit & 1:
        clock, at = core._place[sck]
        if m[clock] >> at & 1:                              # SDA moves while SCL is high: start or stop
            m[sr] |= 0x20 if value >> bit & 1 else 0x80
            if getattr(core.link, "shared", None) and core.link.shared(core.names[sck]):
                core.notes["USI I2C"] = ("the I2C units of another built-in controller read the acknowledge without waiting for this "
                                         "program, so as a target the USI does not answer them")
            core.effects += 1
            core.state[1] = 1
