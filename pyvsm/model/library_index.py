"""Everything that can be picked from the library: the kinds of part and the part numbers, searchable by words."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from . import logic_parts
from .catalog import SPECS
from .types import ComponentKind as K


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
    return tuple(Entry(name, logic_parts.title(name), "Digital Logic", K.LOGIC_IC, {"device": name},
                       _FAMILY_WORDS[family] + " " + name.removeprefix(family))
                 for name, (family, _key) in sorted(logic_parts.DEVICES.items()))


@lru_cache(maxsize=None)
def kind_entries() -> tuple[Entry, ...]:
    return tuple(Entry(spec.title, "", spec.category, kind) for kind, spec in SPECS.items())


def search(text: str, category: str = "All", limit: int | None = None) -> list[Entry]:
    """Kinds first, then part numbers; every word of `text` must occur."""
    needles = text.casefold().split()
    found = [entry for entry in (*kind_entries(), *part_entries())
             if (category == "All" or entry.category == category) and entry.matches(needles)]
    return found[:limit]
