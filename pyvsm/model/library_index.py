"""Everything that can be picked from the library: the kinds of part and the part numbers, searchable by words."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from . import logic_parts
from .catalog import CHIPS, SPECS
from .part_numbers import TABLES, figures, parts_of
from .parts import EEPROM_SIZES, SPI_EEPROMS
from .types import PIC_KINDS, ComponentKind as K


@dataclass(frozen=True)
class Entry:
    name: str                       # part number, or the title of a kind
    text: str                       # what it is
    category: str
    kind: K
    params: dict = field(default_factory=dict)
    words: str = ""                 # further words that find it
    figures: str = ""               # the data-sheet figures behind its model

    @property
    def label(self) -> str:
        return f"{self.name}  {self.text}" if self.text else self.name

    def matches(self, needles: list[str]) -> bool:
        haystack = f"{self.name} {self.text} {self.category} {self.kind.value} {self.words}".casefold()
        return all(needle in haystack for needle in needles)


_FAMILY_WORDS = {"74HC": "74xx hc cmos logic", "74HCT": "74xx hct cmos ttl levels logic", "74LS": "74xx ls ttl logic",
                 "CD": "4000 series cmos logic"}


@lru_cache(maxsize=None)
def part_entries() -> tuple[Entry, ...]:
    """One entry for every part number."""
    return (*_logic_entries(), *_analog_entries(), *_chip_entries())


def _analog_entries():
    for name in TABLES:
        kind = K(name)
        for part, row in parts_of(name).items():
            colour = part.replace("_", " ")
            label, text = (f"LED {colour}", row["text"]) if kind == K.LED else (part, row["text"])
            yield Entry(label, text, SPECS[kind].category, kind, {"part": part}, f"{SPECS[kind].title} {_other_names(name, part)}", figures(name, part))


def _other_names(kind: str, part: str) -> str:
    """What else people type for a part."""
    if kind == "REGULATOR" and part[0] in "78":
        return f"LM{part} L{part} MC{part} 78xx 79xx"
    if kind == "OPAMP":
        return "op-amp opamp operational amplifier"
    if kind == "DIAC" or kind == "SCR" or kind == "TRIAC":
        return "thyristor"
    return TABLES[kind][0][0][part]["type"] if "type" in TABLES[kind][0][0].get(part, {}) else ""


_FAMILIES = {K.AT89S52: ("8051", "mcs-51 8051 8052"), K.AT89C2051: ("8051", "mcs-51 8051 20 pin"),
             K.STM32F103: ("ARM Cortex-M3", "arm stm32 cortex blue pill"), K.STM32F4: ("ARM Cortex-M4F", "arm stm32 cortex black pill"),
             K.MSP430G2: ("MSP430", "msp430 ti launchpad"), **dict.fromkeys(PIC_KINDS, ("PIC", "pic microchip mplab"))}


def _chip_entries():
    yield from (Entry(chip, f"{size} byte I2C EEPROM", SPECS[K.EEPROM_24C256].category, K.EEPROM_24C256, {"chip": chip},
                      f"eeprom memory at24 m24 {chip.replace('24C', '24LC')}") for chip, (size, *_) in EEPROM_SIZES.items())
    yield from (Entry(chip, "SPI EEPROM", SPECS[K.EEPROM_25LC].category, K.EEPROM_25LC, {"chip": chip}, f"eeprom memory {chip.replace('25LC', '25AA')}")
                for chip in SPI_EEPROMS)
    for kind, chips in CHIPS.items():
        text, words = _FAMILIES.get(kind, ("AVR", "avr atmega arduino"))
        yield from (Entry(chip, f"{text} microcontroller (built-in core)", "Microcontrollers", kind, {"chip": chip}, words) for chip in chips)


def _logic_entries():
    return (Entry(name, logic_parts.title(name), "Digital Logic", K.LOGIC_IC, {"device": name},
                       _FAMILY_WORDS[family] + " " + name.removeprefix(family))
            for name, (family, _key) in sorted(logic_parts.DEVICES.items()))


@lru_cache(maxsize=None)
def kind_entries() -> tuple[Entry, ...]:
    return tuple(Entry(spec.title, "", spec.category, kind) for kind, spec in SPECS.items()
                 if kind != K.SHEET_SYMBOL)            # that is drawn in subcircuit mode


@lru_cache(maxsize=None)
def _by_choice() -> dict:
    return {(entry.kind, *entry.params.items()): entry for entry in part_entries()}


def entry_of(kind: K, params: dict) -> Entry | None:
    """The part number that a part with these parameters stands for."""
    for name in ("device", "part", "chip"):
        if name in params:
            return _by_choice().get((kind, (name, params[name])))
    return None


def search(text: str, category: str = "All", limit: int | None = None) -> list[Entry]:
    """Kinds first, then part numbers; every word of `text` must occur."""
    needles = text.casefold().split()
    found = [entry for entry in (*kind_entries(), *part_entries())
             if (category == "All" or entry.category == category) and entry.matches(needles)]
    return found[:limit]
