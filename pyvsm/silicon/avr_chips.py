"""What differs between the megaAVR chips: memories, ports, pins of the peripherals, interrupt vectors.

The figures come from Microchip's datasheets: ATmega48A/PA/88A/PA/168A/PA/328/P, ATmega164A/PA/324A/PA/644A/PA/1284/P
and ATmega640/V-1280/V-1281/V-2560/V-2561/V. A peripheral has the same registers at the same address in all of them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

# (number, control register, first compare register, interrupt mask, interrupt flags); 1, 3, 4 and 5 have 16 bits
_TIMERS = {0: (0x44, 0x47, 0x6E, 0x35), 1: (0x80, 0x88, 0x6F, 0x36), 2: (0xB0, 0xB3, 0x70, 0x37),
           3: (0x90, 0x98, 0x71, 0x38), 4: (0xA0, 0xA8, 0x72, 0x39), 5: (0x120, 0x128, 0x73, 0x3A)}


def _pins(port: str, *bits: int) -> tuple[str, ...]:
    return tuple(f"P{port}{bit}" for bit in bits)


@dataclass(frozen=True, eq=False)
class Chip:
    name: str
    architectures: tuple[int, ...]              # of ELF files that fit
    flash: int                                  # bytes
    ram_end: int                                # last data address
    eeprom: int
    page: int                                   # bytes of a flash page
    boot: int                                   # word address of the largest boot section; 0: the chip has none
    ports: dict[str, tuple[int, int]]           # letter: (address of PINx, existing pins)
    vectors: str
    timer_pins: dict[int, tuple[str, ...]]      # compare outputs A, B, C
    clocks: dict[str, int]                      # pin: timer that can count its edges
    captures: dict[str, int]                    # pin: timer that can catch its edges
    usarts: tuple[tuple[int, str, str], ...]    # (address of UCSRnA, RXD, TXD)
    external: tuple[str, ...]                   # INT0, INT1, ...
    changes: tuple[tuple[str, ...], ...]        # the pins of each pin change interrupt, "" where there is none
    spi: tuple[str, str, str]                   # SCK, MOSI, MISO
    twi: tuple[str, str]                        # SCL, SDA
    adc: tuple[str, ...]
    comparator: tuple[str, str]                 # AIN0, AIN1
    reset: str = ""                             # the port pin that is the reset input; empty: a pin of its own
    ram_start: int = 0x100
    vector_words: int = 2
    references: dict[int, float] = field(default_factory=lambda: {3: 1.1})         # REFS bits: volts of the internal ones
    channels: dict[int, float] = field(default_factory=lambda: {8: 0.314, 14: 1.1, 15: 0.0})   # inner channels, volts
    mux_mask: int = 15
    extra: dict[int, int] = field(default_factory=dict)                             # further registers: writable bits

    def __deepcopy__(self, _memo):
        return self

    @property
    def words(self) -> int:
        return self.flash // 2

    @property
    def stack_mask(self) -> int:
        """The bits that exist in the high byte of the stack pointer."""
        return (1 << max(4, (self.ram_end >> 8).bit_length())) - 1 if self.ram_start == 0x100 else 0xFF

    @property
    def big(self) -> bool:
        """Return addresses have three bytes."""
        return self.flash > 0x20000

    @cached_property
    def pin_names(self) -> tuple[str, ...]:
        return tuple(f"P{port}{bit}" for port, (_, mask) in self.ports.items() for bit in range(8) if mask >> bit & 1)

    @cached_property
    def place(self) -> dict[int, tuple[int, int]]:
        """Pin number: (address of PINx, bit)."""
        return {k: (self.ports[name[1]][0], int(name[2])) for k, name in enumerate(self.pin_names)}

    @cached_property
    def pin_at(self) -> dict[tuple[int, int], int]:
        return {place: k for k, place in self.place.items()}

    @cached_property
    def port_bit(self) -> dict[int, int]:
        """Address of PINx: one bit for each port."""
        return {base: 1 << k for k, (base, _) in enumerate(self.ports.values())}

    @cached_property
    def port_masks(self) -> dict[int, int]:
        return dict(self.ports.values())

    @cached_property
    def port_registers(self) -> dict[int, int]:
        """Address of PINx, DDRx or PORTx: address of PINx."""
        return {base + k: base for base, _ in self.ports.values() for k in range(3)}

    @cached_property
    def pin_registers(self) -> frozenset[int]:
        return frozenset(self.port_bit)

    @cached_property
    def timers(self) -> tuple[tuple, ...]:
        return tuple((number, *_TIMERS[number], tuple(self.pin_names.index(p) for p in pins))
                     for number, pins in sorted(self.timer_pins.items()))

    @cached_property
    def flag_registers(self) -> frozenset[int]:
        """Interrupt flags are cleared by writing ones."""
        return frozenset((0x3B, 0x3C, *(t[4] for t in self.timers)))

    @cached_property
    def volatile(self) -> frozenset[int]:
        """Registers whose reading depends on the cycle or changes something, or that a program may poll."""
        out = {0x78, 0x79, 0x4E, *(base + 6 for base, _, _ in self.usarts)}
        for number, control, _, _, flags, _ in self.timers:
            out |= {flags, control + 4, control + 6} if number % 2 or number == 4 else {flags, control + 2}
        return frozenset(out)

    @cached_property
    def numbers(self) -> dict[str, int]:
        """Interrupt vectors by name."""
        return {name: k for k, name in enumerate(self.vectors.split())}

    @cached_property
    def requests(self) -> list[tuple]:
        """Where interrupts come from, in order of priority: (first vector, flags, enable, bits, wanted, (bit, vector)...).

        With an enable register the request is `flags & enable & bits`; without one, `flags & bits == wanted`."""
        at, out = self.numbers, []
        both = [(0x3B, 0x68, [(1 << k, f"PCINT{k}") for k in range(len(self.changes))]), (0x4D, 0x4C, [(0x80, "SPI")])]
        for number, _, _, mask, flags, _ in self.timers:
            names = [(0x20, "CAPT"), (2, "COMPA"), (4, "COMPB"), (8, "COMPC"), (1, "OVF")]
            both.append((flags, mask, [(bit, f"TIMER{number}_{name}") for bit, name in names if f"TIMER{number}_{name}" in at]))
        for k, (base, _, _) in enumerate(self.usarts):
            both.append((base, base + 1, [(0x80, f"USART{k}_RX"), (0x20, f"USART{k}_UDRE"), (0x40, f"USART{k}_TX")]))
        for flags, enable, bits in both:
            bits = tuple((bit, at[name]) for bit, name in bits)
            out.append((bits[0][1], flags, enable, sum(bit for bit, _ in bits), 0, bits))
        for name, register, mask, wanted in (("WDT", 0x60, 0xC0, 0xC0), ("ADC", 0x7A, 0x18, 0x18), ("EE_READY", 0x3F, 0x0A, 0x08),
                                             ("ANALOG_COMP", 0x50, 0x18, 0x18), ("TWI", 0xBC, 0x81, 0x81), ("SPM_READY", 0x57, 0x81, 0x80)):
            out.append((at[name], register, 0, mask, wanted, ()))
        return sorted(out)


def _vectors(text: str) -> str:
    names = {"T1": "TIMER1_CAPT TIMER1_COMPA TIMER1_COMPB", "SER": "USART0_RX USART0_UDRE USART0_TX"}
    return " ".join(names.get(word, word) for word in text.split())


_SMALL = _vectors("RESET INT0 INT1 PCINT0 PCINT1 PCINT2 WDT TIMER2_COMPA TIMER2_COMPB TIMER2_OVF T1 TIMER1_OVF "
                  "TIMER0_COMPA TIMER0_COMPB TIMER0_OVF SPI SER ADC EE_READY ANALOG_COMP TWI SPM_READY")
_MIDDLE = _vectors("RESET INT0 INT1 INT2 PCINT0 PCINT1 PCINT2 PCINT3 WDT TIMER2_COMPA TIMER2_COMPB TIMER2_OVF T1 TIMER1_OVF "
                   "TIMER0_COMPA TIMER0_COMPB TIMER0_OVF SPI SER ANALOG_COMP ADC EE_READY TWI SPM_READY "
                   "USART1_RX USART1_UDRE USART1_TX")


def _wide(number: int) -> str:
    return " ".join(f"TIMER{number}_{name}" for name in ("CAPT", "COMPA", "COMPB", "COMPC", "OVF"))


def _serial(number: int) -> str:
    return " ".join(f"USART{number}_{name}" for name in ("RX", "UDRE", "TX"))


_LARGE = " ".join(["RESET", *(f"INT{k}" for k in range(8)), "PCINT0 PCINT1 PCINT2 WDT TIMER2_COMPA TIMER2_COMPB TIMER2_OVF",
                   _wide(1), "TIMER0_COMPA TIMER0_COMPB TIMER0_OVF SPI", _serial(0), "ANALOG_COMP ADC EE_READY", _wide(3), _serial(1),
                   "TWI SPM_READY", _wide(4), _wide(5), _serial(2), _serial(3)])


def _small(name: str, architectures, kilobytes: int, ram: int, eeprom: int, page: int, words: int) -> Chip:
    """28 pins, as in the Arduino Uno and Nano."""
    return Chip(name, architectures, kilobytes * 1024, 0xFF + ram, eeprom, page, {4: 0, 32: 0x3800}.get(kilobytes, kilobytes * 512 - 0x400),
                {"B": (0x23, 0xFF), "C": (0x26, 0x7F), "D": (0x29, 0xFF)}, _SMALL,
                {0: ("PD6", "PD5"), 1: ("PB1", "PB2"), 2: ("PB3", "PD3")}, {"PD4": 0, "PD5": 1}, {"PB0": 1},
                ((0xC0, "PD0", "PD1"),), ("PD2", "PD3"), (_pins("B", *range(8)), (*_pins("C", *range(7)), ""), _pins("D", *range(8))),
                ("PB5", "PB3", "PB4"), ("PC5", "PC4"), (*_pins("C", *range(6)), "", ""), ("PD6", "PD7"), "PC6", vector_words=words)


def _middle(name: str, architectures, kilobytes: int, ram: int, eeprom: int) -> Chip:
    """40 pins."""
    large = kilobytes == 128
    timers = {0: ("PB3", "PB4"), 1: ("PD5", "PD4"), 2: ("PD7", "PD6"), **({3: ("PB6", "PB7")} if large else {})}
    return Chip(name, architectures, kilobytes * 1024, 0xFF + ram, eeprom, 256 if kilobytes >= 64 else 128,
                kilobytes * 512 - (0x1000 if kilobytes >= 64 else 0x800 if kilobytes == 32 else 0x400),
                {"A": (0x20, 0xFF), "B": (0x23, 0xFF), "C": (0x26, 0xFF), "D": (0x29, 0xFF)},
                _MIDDLE + (" TIMER3_CAPT TIMER3_COMPA TIMER3_COMPB TIMER3_OVF" if large else ""), timers,
                {"PB0": 0, "PB1": 1, **({"PD0": 3} if large else {})}, {"PD6": 1, **({"PB5": 3} if large else {})},
                ((0xC0, "PD0", "PD1"), (0xC8, "PD2", "PD3")), ("PD2", "PD3", "PB2"), tuple(_pins(p, *range(8)) for p in "ABCD"),
                ("PB7", "PB5", "PB6"), ("PC0", "PC1"), _pins("A", *range(8)), ("PB2", "PB3"), references={2: 1.1, 3: 2.56},
                channels={30: 1.1, 31: 0.0}, mux_mask=31,
                extra={0x65: 1, 0x73: 0xFF, **({0x5B: 1} if large else {})} if large else {0x73: 0xFF})


def _large(name: str, architectures, kilobytes: int, bank: int) -> Chip:
    """100 pins, as in the Arduino Mega."""
    ports = {**{letter: (0x20 + 3 * k, 0x3F if letter == "G" else 0xFF) for k, letter in enumerate("ABCDEFG")},
             **{letter: (0x100 + 3 * k, 0xFF) for k, letter in enumerate("HJKL")}}
    return Chip(name, architectures, kilobytes * 1024, 0x21FF, 4096, 256, kilobytes * 512 - 0x1000, ports, _LARGE,
                {0: ("PB7", "PG5"), 1: ("PB5", "PB6", "PB7"), 2: ("PB4", "PH6"), 3: ("PE3", "PE4", "PE5"), 4: ("PH3", "PH4", "PH5"),
                 5: ("PL3", "PL4", "PL5")},
                {"PD7": 0, "PD6": 1, "PE6": 3, "PH7": 4, "PL2": 5}, {"PD4": 1, "PE7": 3, "PL0": 4, "PL1": 5},
                ((0xC0, "PE0", "PE1"), (0xC8, "PD2", "PD3"), (0xD0, "PH0", "PH1"), (0x130, "PJ0", "PJ1")),
                (*_pins("D", 0, 1, 2, 3), *_pins("E", 4, 5, 6, 7)), (_pins("B", *range(8)), ("PE0", *_pins("J", *range(7))), _pins("K", *range(8))),
                ("PB1", "PB2", "PB3"), ("PD0", "PD1"), (*_pins("F", *range(8)), *_pins("K", *range(8))), ("PE2", "PE3"), ram_start=0x200,
                references={2: 1.1, 3: 2.56}, channels={30: 1.1, 31: 0.0}, mux_mask=31,
                extra={0x6A: 0xFF, 0x65: 0x3F, 0x74: 0xFF, 0x75: 0x87, 0x7D: 0xFF, **({0x5B: bank} if bank else {}), **({0x5C: 1} if kilobytes == 256 else {})})


CHIPS = {chip.name: chip for chip in (
    _small("ATmega48", (4,), 4, 512, 256, 64, 1), _small("ATmega88", (4,), 8, 1024, 512, 64, 1),
    _small("ATmega168", (5, 4), 16, 1024, 512, 128, 2), _small("ATmega328P", (5, 4, 25, 2), 32, 2048, 1024, 128, 2),
    _middle("ATmega164P", (5,), 16, 1024, 512), _middle("ATmega324P", (5,), 32, 2048, 1024), _middle("ATmega644P", (5,), 64, 4096, 2048),
    _middle("ATmega1284P", (51, 5), 128, 16384, 4096),
    _large("ATmega640", (5,), 64, 0), _large("ATmega1280", (51, 5), 128, 1), _large("ATmega2560", (6,), 256, 3))}
ATMEGA328P = CHIPS["ATmega328P"]
