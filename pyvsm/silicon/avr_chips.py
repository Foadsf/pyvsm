"""What differs between the AVR chips: memories, registers, ports, pins of the peripherals, timers, interrupts.

The figures come from Microchip's datasheets: ATmega48A/PA/88A/PA/168A/PA/328/P, ATmega164A/PA/324A/PA/644A/PA/1284/P,
ATmega640/V-1280/V-1281/V-2560/V-2561/V, ATmega8A, ATmega16A, ATmega32A, ATmega16U4/32U4, ATtiny13A,
ATtiny25/45/85, ATtiny24A/44A/84A and ATtiny2313A/4313. The defaults below are those of the megaAVR chips with
their registers at the same address everywhere (ATmega328P, 1284P, 2560); the others say where they differ.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import NamedTuple


class Io(NamedTuple):
    """Data-space addresses of the registers that are not those of a port, timer or USART. -1: there is none."""
    smcr: int = 0x53
    mcucr: int = 0x55
    mcusr: int = 0x54
    eecr: int = 0x3F
    eedr: int = 0x40
    eearl: int = 0x41
    eearh: int = 0x42
    spcr: int = 0x4C
    spsr: int = 0x4D
    spdr: int = 0x4E
    acsr: int = 0x50
    spmcsr: int = 0x57
    wdtcsr: int = 0x60
    adcl: int = 0x78
    adch: int = 0x79
    adcsra: int = 0x7A
    adcsrb: int = 0x7B
    admux: int = 0x7C
    gtccr: int = 0x43
    twbr: int = 0xB8
    twsr: int = 0xB9
    twar: int = 0xBA
    twdr: int = 0xBB
    twcr: int = 0xBC
    assr: int = 0xB6
    clkpr: int = 0x61


class TimerSpec(NamedTuple):
    number: int
    kind: str                           # "m8": TCCRnA/B, "m16": 16 bits, "c8": one control register, "x5": Timer1 of the ATtiny85
    a: int                              # control registers
    b: int
    cnt: int                            # counter
    ocr: tuple[int, ...]                # compare registers A, B, C
    mask: int                           # interrupt enables
    flags: int                          # interrupt flags
    tov: int                            # bits in both
    ocf: tuple[int, ...]
    icf: int
    pins: tuple[str, ...]               # compare outputs
    icr: int = -1
    force: int = -1                     # register with the FOC strobes, their bits and the bits it stores
    force_bits: tuple[int, ...] = ()
    keep: int = 0xFF
    psr: int = 1                        # bit that resets the prescaler
    top: int = -1                       # OCR1C of the ATtiny85

    @property
    def wide(self) -> bool:
        return self.kind == "m16"


def _megatimer(number: int, control: int, compare: int, mask: int, flags: int, pins: tuple[str, ...]) -> TimerSpec:
    psr = 2 if number == 2 else 1
    if compare - control == 8:
        return TimerSpec(number, "m16", control, control + 1, control + 4, tuple(compare + 2 * k for k in range(len(pins))), mask,
                         flags, 1, (2, 4, 8), 0x20, pins, control + 6, control + 2, (0x80, 0x40, 0x20)[:len(pins)], 0, psr)
    return TimerSpec(number, "m8", control, control + 1, control + 2, (compare, compare + 1), mask, flags, 1, (2, 4), 0, pins,
                     -1, control + 1, (0x80, 0x40), 0x0F, psr)


# (number, control register, first compare register, interrupt mask, interrupt flags); 1, 3, 4 and 5 have 16 bits
_TIMERS = {0: (0x44, 0x47, 0x6E, 0x35), 1: (0x80, 0x88, 0x6F, 0x36), 2: (0xB0, 0xB3, 0x70, 0x37),
           3: (0x90, 0x98, 0x71, 0x38), 4: (0xA0, 0xA8, 0x72, 0x39), 5: (0x120, 0x128, 0x73, 0x3A)}

_TRIGGERS = {0: "free", 1: "AC", 2: "INT0", 3: "T0A", 4: "T0V", 5: "T1B", 6: "T1V", 7: "T1C"}
_TRIGGERS_X5 = {0: "free", 1: "AC", 2: "INT0", 3: "T0A", 4: "T0V", 5: "T0B", 6: "PC"}
_OFF = ("idle", "adc", "off", "off", "off", "off", "standby", "standby")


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
    timer_pins: dict[int, tuple[str, ...]]      # compare outputs A, B, C of the megaAVR timers
    clocks: dict[str, int]                      # pin: timer that can count its edges
    captures: dict[str, int]                    # pin: timer that can catch its edges
    usarts: tuple[tuple[int, str, str], ...]    # (address of UCSRnA, RXD, TXD)
    external: tuple[str, ...]                   # INT0, INT1, ...; "" for a number the chip skips
    changes: tuple[tuple[str, ...], ...]        # the pins of each pin change interrupt, "" where there is none
    spi: tuple[str, ...]                        # SCK, MOSI, MISO
    twi: tuple[str, ...]                        # SCL, SDA
    adc: tuple[str, ...]
    comparator: tuple[str, str]                 # AIN0, AIN1
    reset: str = ""                             # the port pin that is the reset input; empty: a pin of its own
    ram_start: int = 0x100
    vector_words: int = 2
    references: dict[int, float] = field(default_factory=lambda: {3: 1.1})         # REFS bits: volts of the internal ones
    channels: dict[int, float] = field(default_factory=lambda: {8: 0.314, 14: 1.1, 15: 0.0})   # inner channels, volts
    mux_mask: int = 15
    extra: dict[int, int] = field(default_factory=dict)                             # further registers: writable bits
    io: Io = Io()
    specs: tuple[TimerSpec, ...] = ()           # timers, if they are not those of `timer_pins`
    external_at: tuple[tuple, ...] = ()         # (enable register, flags, bit, sense register, shift, edge only)
    change_at: tuple[tuple, ...] = ()           # (mask of pins, enable register, flags, bit)
    usart_io: tuple[tuple[int, ...], ...] = ()  # (UCSRA, UCSRB, UCSRC, UBRRL, UBRRH, UDR) if not in a row
    plain: frozenset[int] = frozenset((0x3E, 0x4A, 0x4B, 0x40, 0x41, 0x42, 0xBB, 0xB8, 0xBA, 0xBD, 0x66, 0x7E, 0x7F))
    control: tuple[int, ...] = ()               # further registers that the hardware reads
    sleep: tuple = (0x53, 0x01, (1, 2, 3), _OFF)    # register, sleep enable, mode bits from the low one, modes
    pud: tuple[int, int] = (0x55, 0x10)         # bit that turns the pull-ups off
    ivsel: tuple[int, int] = (0x55, 0x02)       # bit that moves the vectors to the boot section
    startup: int = 16384                        # cycles to wake from power-down
    pin_toggle: bool = True                     # a one written to PINx toggles PORTx
    wdt_classic: bool = False                   # a watchdog without interrupt
    eeprom_time: float = 3.4e-3
    eeprom_control: int = 0x38                  # writable bits of EECR besides the strobes
    mux5: int = 0                               # bit of ADCSRB that selects the second group of channels
    single: int = 8                             # MUX codes below this one are pins
    reference_bit: int = 0                      # further bit of ADMUX for the reference, counted as 4
    adlar: tuple[int, int] = (0x7C, 0x20)
    differential: bool = False                  # other MUX codes are differential channels, which are not simulated
    aref: str = ""                              # pin that REFS 01 takes the reference from
    adts: tuple[int, int] = (0x7B, 0)           # register and shift of the trigger source; register -1: free running only
    triggers: dict[int, str] = field(default_factory=lambda: _TRIGGERS)
    trigger_mask: int = 7                       # bits of that register that select
    missing: frozenset[str] = frozenset()       # instructions that the core of this chip lacks
    unsupported: dict[int, tuple[str, str]] = field(default_factory=dict)          # register: (note, text)
    usi: tuple | None = None                    # (USICR, USISR, USIDR, USIBR, DI/SDA, DO, USCK/SCL)
    pll: int = -1                               # PLLCSR
    sp_zero: bool = False                       # the stack pointer is 0 after a reset

    def __deepcopy__(self, _memo):
        return self

    @property
    def words(self) -> int:
        return self.flash // 2

    @property
    def stack_mask(self) -> int:
        """The bits that exist in the high byte of the stack pointer."""
        if self.ram_start == 0x100:
            return (1 << max(4, (self.ram_end >> 8).bit_length())) - 1
        return 0xFF if self.ram_start > 0x100 else (1 << (self.ram_end >> 8).bit_length()) - 1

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
    def timer_specs(self) -> tuple[TimerSpec, ...]:
        return self.specs or tuple(_megatimer(number, *_TIMERS[number], pins) for number, pins in sorted(self.timer_pins.items()))

    @cached_property
    def timer_flags(self) -> tuple[int, ...]:
        """The registers with interrupt flags of timers."""
        return tuple(dict.fromkeys(spec.flags for spec in self.timer_specs))

    @cached_property
    def interrupts(self) -> tuple[tuple, ...]:
        """How each external interrupt is wired, in the order of `external`."""
        return self.external_at or tuple((0x3D, 0x3C, 1 << n, 0x69 + n // 4, 2 * (n % 4), False) for n in range(len(self.external)))

    @cached_property
    def change_groups(self) -> tuple[tuple, ...]:
        return self.change_at or tuple((0x73 if k == 3 else 0x6B + k, 0x68, 0x3B, 1 << k) for k in range(len(self.changes)))

    @cached_property
    def usart_registers(self) -> tuple[tuple[int, ...], ...]:
        return self.usart_io or tuple((base, base + 1, base + 2, base + 4, base + 5, base + 6) for base, _, _ in self.usarts)

    @cached_property
    def flag_registers(self) -> frozenset[int]:
        """Interrupt flags are cleared by writing ones."""
        return frozenset((*(c[2] for c in self.change_groups), *(i[1] for i in self.interrupts), *self.timer_flags))

    @cached_property
    def volatile(self) -> frozenset[int]:
        """Registers whose reading depends on the cycle or changes something, or that a program may poll."""
        out = {self.io.adcl, self.io.adch, self.io.spdr, *(u[5] for u in self.usart_registers)}
        out |= {u[2] for u in self.usart_registers if u[2] == u[4]}                 # UBRRH and UCSRC at one address
        for spec in self.timer_specs:
            out |= {spec.flags, spec.cnt, spec.icr}
        out.discard(-1)
        return frozenset(out)

    @cached_property
    def numbers(self) -> dict[str, int]:
        """Interrupt vectors by name."""
        return {name: k for k, name in enumerate(self.vectors.split())}

    @cached_property
    def requests(self) -> list[tuple]:
        """Where interrupts come from, in order of priority: (first vector, flags, enable, bits, wanted, (bit, vector)...).

        With an enable register the request is `flags & enable & bits`; without one, `flags & bits == wanted`.
        External interrupts that can be triggered by a level are not here."""
        at, io, found = self.numbers, self.io, []                                   # (vector, flags, enable, bit, wanted)

        def add(name: str, flags: int, enable: int, bit: int, wanted: int = 0) -> None:
            if name in at and flags >= 0:
                found.append((at[name], flags, enable, bit, wanted))

        for n, (enable, flags, bit, _, _, edge) in enumerate(self.interrupts):
            if edge:
                add(f"INT{n}", flags, enable, bit)
        for k, (_, enable, flags, bit) in enumerate(self.change_groups):
            add(f"PCINT{k}", flags, enable, bit)
        add("SPI", io.spsr, io.spcr, 0x80)
        for spec in self.timer_specs:
            for bit, name in ((spec.icf, "CAPT"), *zip(spec.ocf, ("COMPA", "COMPB", "COMPC")), (spec.tov, "OVF")):
                add(f"TIMER{spec.number}_{name}", spec.flags, spec.mask, bit)
        for k, unit in enumerate(self.usart_registers):
            for bit, name in ((0x80, "RX"), (0x20, "UDRE"), (0x40, "TX")):
                add(f"USART{k}_{name}", unit[0], unit[1], bit)
        if self.usi:
            add("USI_START", self.usi[1], self.usi[0], 0x80)
            add("USI_OVF", self.usi[1], self.usi[0], 0x40)
        if not self.wdt_classic:
            add("WDT", io.wdtcsr, 0, 0xC0, 0xC0)
        for name, register, mask, wanted in (("ADC", io.adcsra, 0x18, 0x18), ("EE_READY", io.eecr, 0x0A, 0x08),
                                             ("ANALOG_COMP", io.acsr, 0x18, 0x18), ("TWI", io.twcr, 0x81, 0x81),
                                             ("SPM_READY", io.spmcsr, 0x81, 0x80)):
            add(name, register, 0, mask, wanted)
        out: list[list] = []
        for vector, flags, enable, bit, wanted in sorted(found):
            if enable and out and out[-1][1:3] == [flags, enable]:          # neighbours in priority in one register
                out[-1][3] |= bit
                out[-1][5] += ((bit, vector),)
            else:
                out.append([vector, flags, enable, bit, wanted, ((bit, vector),) if enable else ()])
        return [tuple(entry) for entry in out]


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


_MEGA_CONTROL = (0x3D, 0x68, 0x69, 0x6B, 0x6C, 0x6D, 0x53, 0x55, 0x7E, 0x7F, 0x7C, 0x7B, 0x61, 0xB6, 0x64)


def _small(name: str, architectures, kilobytes: int, ram: int, eeprom: int, page: int, words: int) -> Chip:
    """28 pins, as in the Arduino Uno and Nano."""
    return Chip(name, architectures, kilobytes * 1024, 0xFF + ram, eeprom, page, {4: 0, 32: 0x3800}.get(kilobytes, kilobytes * 512 - 0x400),
                {"B": (0x23, 0xFF), "C": (0x26, 0x7F), "D": (0x29, 0xFF)}, _SMALL,
                {0: ("PD6", "PD5"), 1: ("PB1", "PB2"), 2: ("PB3", "PD3")}, {"PD4": 0, "PD5": 1}, {"PB0": 1},
                ((0xC0, "PD0", "PD1"),), ("PD2", "PD3"), (_pins("B", *range(8)), (*_pins("C", *range(7)), ""), _pins("D", *range(8))),
                ("PB5", "PB3", "PB4"), ("PC5", "PC4"), (*_pins("C", *range(6)), "", ""), ("PD6", "PD7"), "PC6", vector_words=words,
                control=_MEGA_CONTROL)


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
                channels={30: 1.1, 31: 0.0}, mux_mask=31, differential=True, control=_MEGA_CONTROL,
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
                references={2: 1.1, 3: 2.56}, channels={30: 1.1, 31: 0.0}, mux_mask=31, differential=True, mux5=8, control=_MEGA_CONTROL,
                extra={0x6A: 0xFF, 0x65: 0x3F, 0x74: 0xFF, 0x75: 0x87, 0x7D: 0xFF, **({0x5B: bank} if bank else {}), **({0x5C: 1} if kilobytes == 256 else {})})


# ------------------------------------------------------------------ ATmega32U4
def _u4() -> Chip:
    vectors = ("RESET INT0 INT1 INT2 INT3 _5 _6 INT6 _8 PCINT0 USB_GEN USB_COM WDT _13 _14 _15 "
               "TIMER1_CAPT TIMER1_COMPA TIMER1_COMPB TIMER1_COMPC TIMER1_OVF TIMER0_COMPA TIMER0_COMPB TIMER0_OVF SPI "
               "USART0_RX USART0_UDRE USART0_TX ANALOG_COMP ADC EE_READY TIMER3_CAPT TIMER3_COMPA TIMER3_COMPB TIMER3_COMPC "
               "TIMER3_OVF TWI SPM_READY TIMER4_COMPA TIMER4_COMPB TIMER4_COMPD TIMER4_OVF TIMER4_FPF")
    usb = ("USB", "the USB interface of the ATmega32U4 is not simulated")
    fourth = ("TIMER4", "Timer4 of the ATmega32U4 is not simulated")
    unsupported = {**dict.fromkeys((0xD7, 0xD8, 0xD9, 0xDA, *range(0xE0, 0xF5)), usb),
                   **dict.fromkeys((0x39, 0x72, 0xBE, 0xBF, *range(0xC0, 0xC5), *range(0xCF, 0xD3), 0xD4), fourth)}
    externals = tuple((0x3D, 0x3C, 1 << n, 0x69, 2 * n, False) for n in range(4))
    nothing = (0x3D, 0x3C, 0, 0x69, 0, True)                    # INT4 and INT5 do not exist
    return Chip("ATmega32U4", (5,), 32 * 1024, 0xAFF, 1024, 128, 0x3800,
                {"B": (0x23, 0xFF), "C": (0x26, 0xC0), "D": (0x29, 0xFF), "E": (0x2C, 0x44), "F": (0x2F, 0xF3)}, vectors,
                {0: ("PB7", "PD0"), 1: ("PB5", "PB6", "PB7"), 3: ("PC6",)}, {"PD7": 0, "PD6": 1}, {"PD4": 1, "PC7": 3},
                ((0xC8, "PD2", "PD3"),), ("PD0", "PD1", "PD2", "PD3", "", "", "PE6"), (_pins("B", *range(8)),),
                ("PB1", "PB2", "PB3"), ("PD0", "PD1"),
                ("PF0", "PF1", "", "", "PF4", "PF5", "PF6", "PF7", "PD4", "PD6", "PD7", "PB4", "PB5", "PB6"), ("PE6", ""),
                references={3: 2.56}, channels={30: 1.1, 31: 0.0, 39: 0.314}, mux_mask=31, differential=True, mux5=0x20,
                external_at=(*externals, nothing, nothing, (0x3D, 0x3C, 0x40, 0x6A, 4, False)),
                extra={0x6A: 0xFF, 0x65: 0xFF, 0x74: 0xFF, 0x75: 0x87, 0x7D: 0xFF, 0x52: 0xFF},
                control=(0x3D, 0x68, 0x69, 0x6B, 0x53, 0x55, 0x7E, 0x7F, 0x7C, 0x7B, 0x61, 0x64),
                plain=frozenset((0x3E, 0x4A, 0x4B, 0x40, 0x41, 0x42, 0x51, 0x66, 0x67, 0xBB, 0xB8, 0xBA, 0xBD, 0x7E, 0x7F)),
                unsupported=unsupported, pll=0x49, trigger_mask=15)


# ------------------------------------------------------------------ ATmega8, 16, 32
_CLASSIC_IO = Io(smcr=0x55, mcucr=0x55, mcusr=0x54, eecr=0x3C, eedr=0x3D, eearl=0x3E, eearh=0x3F, spcr=0x2D, spsr=0x2E, spdr=0x2F,
                 acsr=0x28, spmcsr=0x57, wdtcsr=0x41, adcl=0x24, adch=0x25, adcsra=0x26, adcsrb=-1, admux=0x27, gtccr=0x50,
                 twbr=0x20, twsr=0x21, twar=0x22, twdr=0x23, twcr=0x56, assr=0x42, clkpr=-1)


def _classic_timers(t0: str, a: str, b: str, t2: str) -> tuple[TimerSpec, ...]:
    """`t0`: compare output of Timer0, empty on the ATmega8, whose Timer0 only counts."""
    return (TimerSpec(0, "c8", 0x53, 0x53, 0x52, (0x5C,) if t0 else (), 0x59, 0x58, 1, (2,) if t0 else (), 0, (t0,) if t0 else (),
                      force=0x53 if t0 else -1, force_bits=(0x80,) if t0 else (), keep=0x7F if t0 else 0x07),
            TimerSpec(1, "m16", 0x4F, 0x4E, 0x4C, (0x4A, 0x48), 0x59, 0x58, 4, (0x10, 0x08), 0x20, (a, b), 0x46, 0x4F, (0x08, 0x04), 0xF3),
            TimerSpec(2, "c8", 0x45, 0x45, 0x44, (0x43,), 0x59, 0x58, 0x40, (0x80,), 0, (t2,), force=0x45, force_bits=(0x80,), keep=0x7F,
                      psr=2))


def _classic(name: str, kilobytes: int, vectors: str, sleep: tuple, **fields) -> Chip:
    eight = kilobytes == 8
    twenty_eight = eight
    ports = {"B": (0x36, 0xFF), "C": (0x33, 0x7F if twenty_eight else 0xFF), "D": (0x30, 0xFF)}
    if not twenty_eight:
        ports = {"A": (0x39, 0xFF), **ports}
    external = ("PD2", "PD3") if eight else ("PD2", "PD3", "PB2")
    interrupts = ((0x5B, 0x5A, 0x40, 0x55, 0, False), (0x5B, 0x5A, 0x80, 0x55, 2, False), (0x5B, 0x5A, 0x20, 0x54, 6, True))
    return Chip(name, (4,) if eight else (5,), kilobytes * 1024, 0x85F if kilobytes == 32 else 0x45F, 1024 if kilobytes == 32 else 512,
                64 if eight else 128, kilobytes * 512 - (2048 if kilobytes == 32 else 1024), ports, vectors, {},
                {"PD4": 0, "PD5": 1} if eight else {"PB0": 0, "PB1": 1}, {"PB0": 1} if eight else {"PD6": 1},
                ((0x2B, "PD0", "PD1"),), external, (), ("PB5", "PB3", "PB4") if eight else ("PB7", "PB5", "PB6"),
                ("PC5", "PC4") if eight else ("PC0", "PC1"), (*_pins("C", *range(6)), "", "") if eight else _pins("A", *range(8)),
                ("PD6", "PD7") if eight else ("PB2", "PB3"), "PC6" if eight else "", ram_start=0x60, vector_words=1 if eight else 2,
                references={3: 2.56}, channels={14: 1.3, 15: 0.0} if eight else {30: 1.22, 31: 0.0}, mux_mask=15 if eight else 31,
                io=_CLASSIC_IO, external_at=interrupts[:len(external)], usart_io=((0x2B, 0x2A, 0x40, 0x29, 0x40, 0x2C),),
                plain=frozenset((0x3D, 0x3E, 0x3F, 0x23, 0x20, 0x22, 0x31, 0x51)),
                control=(0x5B, 0x55, 0x27, 0x42), sleep=sleep, pud=(0x50, 0x04), ivsel=(0x5B, 0x02), pin_toggle=False,
                wdt_classic=True, eeprom_time=8.5e-3, eeprom_control=0x08, adlar=(0x27, 0x20), differential=not eight, sp_zero=True,
                **fields)


def _classics() -> tuple[Chip, ...]:
    head = "RESET INT0 INT1"
    body = "TIMER1_CAPT TIMER1_COMPA TIMER1_COMPB TIMER1_OVF"
    serial = "SPI USART0_RX USART0_UDRE USART0_TX ADC EE_READY ANALOG_COMP TWI"
    eight = _classic("ATmega8", 8, f"{head} TIMER2_COMPA TIMER2_OVF {body} TIMER0_OVF {serial} SPM_READY",
                     (0x55, 0x80, (4, 5, 6), _OFF), specs=_classic_timers("", "PB1", "PB2", "PB3"), adts=(-1, 0), triggers={0: "free"})
    others = dict(specs=_classic_timers("PB3", "PD5", "PD4", "PD7"), adts=(0x50, 5))
    sixteen = _classic("ATmega16", 16, f"{head} TIMER2_COMPA TIMER2_OVF {body} TIMER0_OVF {serial} INT2 TIMER0_COMPA SPM_READY",
                       (0x55, 0x40, (4, 5, 7), _OFF), **others)
    large = _classic("ATmega32", 32, f"{head} INT2 TIMER2_COMPA TIMER2_OVF {body} TIMER0_COMPA TIMER0_OVF {serial} SPM_READY",
                     (0x55, 0x80, (4, 5, 6), _OFF), **others)
    return eight, sixteen, large


# ------------------------------------------------------------------ ATtiny
_TINY_IO = Io(smcr=0x55, mcucr=0x55, mcusr=0x54, eecr=0x3C, eedr=0x3D, eearl=0x3E, eearh=0x3F, spcr=-1, spsr=-1, spdr=-1, acsr=0x28,
              spmcsr=0x57, wdtcsr=0x41, adcl=0x24, adch=0x25, adcsra=0x26, adcsrb=0x23, admux=0x27, gtccr=0x43, twbr=-1, twsr=-1,
              twar=-1, twdr=-1, twcr=-1, assr=-1, clkpr=0x46)
_NO_MUL = frozenset(("MUL", "MULS", "MULSU", "FMUL", "FMULS", "FMULSU", "JMP", "CALL", "ELPM", "ELPM0", "EIJMP", "EICALL"))


def _tiny(name: str, kilobytes: int, ram: int, eeprom: int, page: int, ports, vectors: str, specs, **fields) -> Chip:
    values = dict(ram_start=0x60, vector_words=1, io=_TINY_IO, specs=specs, pud=(0x55, 0x40), ivsel=(0x55, 0), startup=6,
                  missing=_NO_MUL, mux_mask=15)
    values.update(fields)
    clocks, captures = values.pop("clocks"), values.pop("captures", {})
    usarts, external, changes = values.pop("usarts", ()), values.pop("external"), values.pop("changes")
    adc, comparator, reset = values.pop("adc", ()), values.pop("comparator"), values.pop("reset")
    return Chip(name, (25, 2), kilobytes * 1024, 0x5F + ram, eeprom, page, 0, ports, vectors, {}, clocks, captures, usarts, external,
                changes, (), (), adc, comparator, reset, **values)


def _x5(name: str, kilobytes: int, ram: int) -> Chip:
    specs = (TimerSpec(0, "m8", 0x4A, 0x53, 0x52, (0x49, 0x48), 0x59, 0x58, 0x02, (0x10, 0x08), 0, ("PB0", "PB1"), force=0x53,
                       force_bits=(0x80, 0x40), keep=0x0F),
             TimerSpec(1, "x5", 0x50, 0x4C, 0x4F, (0x4E, 0x4B), 0x59, 0x58, 0x04, (0x40, 0x20), 0, ("PB1", "PB4", "PB0", "PB3"),
                       force=0x4C, force_bits=(0x04, 0x08), psr=2, top=0x4D))
    return _tiny(name, kilobytes, ram, ram, 32 if kilobytes == 2 else 64, {"B": (0x36, 0x3F)},
                 "RESET INT0 PCINT0 TIMER1_COMPA TIMER1_OVF TIMER0_OVF EE_READY ANALOG_COMP ADC TIMER1_COMPB TIMER0_COMPA "
                 "TIMER0_COMPB WDT USI_START USI_OVF", specs, clocks={"PB2": 0}, external=("PB2",),
                 changes=(_pins("B", 0, 1, 2, 3, 4, 5),), adc=("PB5", "PB2", "PB4", "PB3"), comparator=("PB0", "PB1"), reset="PB5",
                 external_at=((0x5B, 0x5A, 0x40, 0x55, 0, False),), change_at=((0x35, 0x5B, 0x5A, 0x20),),
                 references={2: 1.1, 6: 2.56, 7: 2.56}, channels={12: 1.1, 13: 0.0, 15: 0.314}, single=4, reference_bit=0x10,
                 aref="PB0", differential=True, adlar=(0x27, 0x20), triggers=_TRIGGERS_X5, adts=(0x23, 0),
                 sleep=(0x55, 0x20, (3, 4), ("idle", "adc", "off", "off")), usi=(0x2D, 0x2E, 0x2F, 0x30, "PB0", "PB1", "PB2"),
                 plain=frozenset((0x31, 0x32, 0x33, 0x34, 0x3D, 0x3E, 0x3F, 0x40, 0x51)),
                 control=(0x23, 0x27, 0x35, 0x55, 0x5B, 0x46), pll=0x47,
                 unsupported=dict.fromkeys((0x43, 0x44, 0x45), ("DEADTIME", "the dead time of Timer1 is not simulated")))


def _x4(name: str, kilobytes: int, ram: int) -> Chip:
    specs = (TimerSpec(0, "m8", 0x50, 0x53, 0x52, (0x56, 0x5C), 0x59, 0x58, 1, (2, 4), 0, ("PB2", "PA7"), force=0x53,
                       force_bits=(0x80, 0x40), keep=0x0F),
             TimerSpec(1, "m16", 0x4F, 0x4E, 0x4C, (0x4A, 0x48), 0x2C, 0x2B, 1, (2, 4), 0x20, ("PA6", "PA5"), 0x44, 0x42, (0x80, 0x40), 0))
    return _tiny(name, kilobytes, ram, ram, 32 if kilobytes == 2 else 64, {"A": (0x39, 0xFF), "B": (0x36, 0x0F)},
                 "RESET INT0 PCINT0 PCINT1 WDT TIMER1_CAPT TIMER1_COMPA TIMER1_COMPB TIMER1_OVF TIMER0_COMPA TIMER0_COMPB TIMER0_OVF "
                 "ANALOG_COMP ADC EE_READY USI_START USI_OVF", specs, clocks={"PA3": 0, "PA4": 1}, captures={"PA7": 1},
                 external=("PB2",), changes=(_pins("A", *range(8)), _pins("B", *range(4))), adc=_pins("A", *range(8)),
                 comparator=("PA1", "PA2"), reset="PB3", external_at=((0x5B, 0x5A, 0x40, 0x55, 0, False),),
                 change_at=((0x32, 0x5B, 0x5A, 0x10), (0x40, 0x5B, 0x5A, 0x20)), references={2: 1.1},
                 channels={32: 0.0, 33: 1.1, 34: 0.314}, mux_mask=63, aref="PA0", differential=True, adlar=(0x23, 0x10),
                 triggers=_TRIGGERS, adts=(0x23, 0), sleep=(0x55, 0x20, (3, 4), ("idle", "adc", "off", "standby")),
                 usi=(0x2D, 0x2E, 0x2F, 0x30, "PA6", "PA5", "PA4"),
                 plain=frozenset((0x21, 0x33, 0x34, 0x35, 0x3D, 0x3E, 0x3F, 0x51)),
                 control=(0x20, 0x23, 0x27, 0x32, 0x40, 0x55, 0x5B, 0x46))


def _tiny13() -> Chip:
    specs = (TimerSpec(0, "m8", 0x4F, 0x53, 0x52, (0x56, 0x49), 0x59, 0x58, 0x02, (0x04, 0x08), 0, ("PB0", "PB1"), force=0x53,
                       force_bits=(0x80, 0x40), keep=0x0F),)
    return _tiny("ATtiny13", 1, 64, 64, 32, {"B": (0x36, 0x3F)},
                 "RESET INT0 PCINT0 TIMER0_OVF EE_READY ANALOG_COMP TIMER0_COMPA TIMER0_COMPB WDT ADC", specs, clocks={"PB2": 0},
                 external=("PB1",), changes=(_pins("B", 0, 1, 2, 3, 4, 5),), adc=("PB5", "PB2", "PB4", "PB3"), comparator=("PB0", "PB1"),
                 reset="PB5", external_at=((0x5B, 0x5A, 0x40, 0x55, 0, False),), change_at=((0x35, 0x5B, 0x5A, 0x20),),
                 references={1: 1.1, 3: 1.1}, channels={}, mux_mask=3, single=4, adlar=(0x27, 0x20), triggers=_TRIGGERS_X5,
                 adts=(0x23, 0), sleep=(0x55, 0x20, (3, 4), ("idle", "adc", "off", "off")),
                 plain=frozenset((0x34, 0x3D, 0x3E, 0x45, 0x51)), control=(0x23, 0x27, 0x35, 0x55, 0x5B, 0x46))


def _x313(name: str, kilobytes: int, ram: int) -> Chip:
    large = kilobytes == 4
    specs = (TimerSpec(0, "m8", 0x50, 0x53, 0x52, (0x56, 0x5C), 0x59, 0x58, 0x02, (0x01, 0x04), 0, ("PB2", "PD5"), force=0x53,
                       force_bits=(0x80, 0x40), keep=0x0F),
             TimerSpec(1, "m16", 0x4F, 0x4E, 0x4C, (0x4A, 0x48), 0x59, 0x58, 0x80, (0x40, 0x20), 0x08, ("PB3", "PB4"), 0x44, 0x42,
                       (0x80, 0x40), 0))
    changes = (_pins("B", *range(8)), *((("PA0", "PA1", "PA2"), (*_pins("D", *range(7)), "")) if large else ()))
    masks = ((0x40, 0x5B, 0x5A, 0x20), (0x24, 0x5B, 0x5A, 0x08), (0x25, 0x5B, 0x5A, 0x10))
    vectors = ("RESET INT0 INT1 TIMER1_CAPT TIMER1_COMPA TIMER1_OVF TIMER0_OVF USART0_RX USART0_UDRE USART0_TX ANALOG_COMP PCINT0 "
               "TIMER1_COMPB TIMER0_COMPA TIMER0_COMPB USI_START USI_OVF EE_READY WDT" + (" PCINT1 PCINT2" if large else ""))
    return _tiny(name, kilobytes, ram, ram, 64 if large else 32, {"A": (0x39, 0x07), "B": (0x36, 0xFF), "D": (0x30, 0x7F)}, vectors, specs,
                 clocks={"PD4": 0, "PD5": 1}, captures={"PD6": 1}, usarts=((0x2B, "PD0", "PD1"),), external=("PD2", "PD3"),
                 changes=changes, comparator=("PB0", "PB1"), reset="PA2",
                 external_at=((0x5B, 0x5A, 0x40, 0x55, 0, False), (0x5B, 0x5A, 0x80, 0x55, 2, False)),
                 change_at=masks[:len(changes)], usart_io=((0x2B, 0x2A, 0x23, 0x29, 0x22, 0x2C),),
                 sleep=(0x55, 0x20, (4, 6), ("idle", "off", "standby", "off")), pud=(0x55, 0x80),
                 usi=(0x2D, 0x2E, 0x2F, 0x20, "PB5", "PB6", "PB7"),
                 io=_TINY_IO._replace(adcl=-1, adch=-1, adcsra=-1, adcsrb=-1, admux=-1),
                 plain=frozenset((0x21, 0x26, 0x27, 0x33, 0x34, 0x35, 0x3D, 0x3E, 0x51)),
                 control=(0x24, 0x25, 0x40, 0x55, 0x5B, 0x46))


CHIPS = {chip.name: chip for chip in (
    _tiny13(), _x5("ATtiny25", 2, 128), _x5("ATtiny45", 4, 256), _x5("ATtiny85", 8, 512),
    _x4("ATtiny24", 2, 128), _x4("ATtiny44", 4, 256), _x4("ATtiny84", 8, 512),
    _x313("ATtiny2313", 2, 128), _x313("ATtiny4313", 4, 256),
    *_classics(), _u4(),
    _small("ATmega48", (4,), 4, 512, 256, 64, 1), _small("ATmega88", (4,), 8, 1024, 512, 64, 1),
    _small("ATmega168", (5, 4), 16, 1024, 512, 128, 2), _small("ATmega328P", (5, 4, 25, 2), 32, 2048, 1024, 128, 2),
    _middle("ATmega164P", (5,), 16, 1024, 512), _middle("ATmega324P", (5,), 32, 2048, 1024), _middle("ATmega644P", (5,), 64, 4096, 2048),
    _middle("ATmega1284P", (51, 5), 128, 16384, 4096),
    _large("ATmega640", (5,), 64, 0), _large("ATmega1280", (51, 5), 128, 1), _large("ATmega2560", (6,), 256, 3))}
ATMEGA328P = CHIPS["ATmega328P"]
