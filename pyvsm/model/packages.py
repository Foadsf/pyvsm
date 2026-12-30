"""Packages with several units: one chip drawn as U1:A, U1:B, ...

A unit is an ordinary part whose reference is the reference of its package and a unit letter. The units of a
package have the same parameters, and their supply pins are hidden: the package joins the two nets named in the
parameters `vcc_net` and `gnd_net`. A logic chip without a unit letter is one box with all its pins, as before.
"""

from __future__ import annotations

from functools import lru_cache
import re

from . import logic_parts
from .types import ComponentKind as K, Pin

LETTERS = "ABCDEFGH"
_OPAMP_UNITS = {"LM358": 2, "LM324": 4, "TL072": 2, "TL074": 4, "TL082": 2, "TL084": 4, "NE5532": 2, "LM833": 2,
                "OPA2134": 2, "LMV358": 2, "TLV2372": 2}
_COMPARATOR_UNITS = {"LM393": 2, "LM339": 4, "LM2903": 2}
_SINGLE_SUPPLY = {"LM358", "LM324", "LMV358", "TLV2372", *_COMPARATOR_UNITS}
ANALOG = {K.OPAMP: _OPAMP_UNITS, K.COMPARATOR: _COMPARATOR_UNITS}
KINDS = frozenset((K.LOGIC_IC, *ANALOG))
SUPPLY_PARAMS = ("vcc_net", "gnd_net", "show_supply")


def split(ref: str) -> tuple[str, str]:
    """("U1", "B") of "U1:B"; the letter is empty for a part that is no unit."""
    base, _, letter = ref.partition(":")
    return base, letter


def base_of(ref: str) -> str:
    return ref.partition(":")[0]


def with_suffix(ref: str, suffix: str) -> str:
    """The name of a part in an instance of a child sheet: the suffix belongs to the package."""
    base, letter = split(ref)
    return base + suffix + (":" + letter if letter else "")


def without_suffix(ref: str, suffix: str) -> str | None:
    base, letter = split(ref)
    if not suffix or not base.endswith(suffix):
        return None
    return base[:-len(suffix)] + (":" + letter if letter else "")


@lru_cache(maxsize=None)
def logic_units(device: str) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
    """(input pins, output pins) of each unit of a logic chip, or () if its parts are not independent.

    They are independent when every pin name starts with the number of its unit and all units have the same pins."""
    left, right = logic_parts.layout(device)
    units: dict[str, list[list[str]]] = {}
    for side, pins in enumerate((left, right)):
        for name in pins:
            found = re.fullmatch(r"/?([1-9])[A-Z].*", name)
            if found is None:
                return ()
            units.setdefault(found[1], [[], []])[side].append(name)
    if len(units) < 2 or len({tuple(tuple(map(pin_label, side)) for side in unit) for unit in units.values()}) != 1:
        return ()
    return tuple((tuple(units[n][0]), tuple(units[n][1])) for n in sorted(units))


def pin_label(name: str) -> str:
    """The name of a pin of a unit without the number of the unit: "/1PRE" -> "/PRE"."""
    return re.sub(r"^(/?)[1-9](?=[A-Z])", r"\1", name)


def unit_count(kind: K, params: dict) -> int:
    """How many units the package of a part with these parameters has; 0 if it is not one with several."""
    if kind == K.LOGIC_IC:
        device = params.get("device", "74HC00")
        return len(logic_units(device)) if device in logic_parts.DEVICES else 0
    table = ANALOG.get(kind)
    return table.get(params.get("part", ""), 0) if table else 0


def part_name(kind: K, params: dict) -> str:
    return str(params.get("device" if kind == K.LOGIC_IC else "part", kind.value))


@lru_cache(maxsize=None)
def gate_shape(device: str) -> tuple[str, bool, bool] | None:
    """(symbol text, inverting, Schmitt trigger) if the units of a chip are gates or buffers."""
    units = logic_units(device)
    if not units:
        return None
    inputs, outputs = ([pin_label(p).lstrip("/") for p in side] for side in units[0])
    if outputs != ["Y"] or not all(re.fullmatch(r"[A-H]|OE", p) for p in inputs):
        return None
    title = logic_parts.title(device)
    text = next((symbol for word, symbol in (("XNOR", "=1"), ("NOR", ">=1"), ("NAND", "&"), ("XOR", "=1"), ("AND", "&"), ("OR", ">=1"))
                 if re.search(rf"\b{word}\b", title)), "1")
    return text, bool(re.search(r"XNOR|NOR|NAND|invert", title)), "Schmitt" in title


def supply_defaults(kind: K, params: dict) -> tuple[str, str]:
    """The nets that the hidden supply pins of a package join unless its parameters say otherwise."""
    if kind == K.LOGIC_IC:
        cmos = str(params.get("device", "")).startswith("CD")
        return ("VDD", "VSS") if cmos else ("VCC", "GND")
    return ("VCC", "GND") if params.get("part") in _SINGLE_SUPPLY else ("VCC", "VEE")


def supply_nets(comp) -> tuple[str, str]:
    default = supply_defaults(comp.kind, comp.params)
    return tuple(str(comp.params.get(key) or name).strip() for key, name in zip(("vcc_net", "gnd_net"), default))


def supply_pin_names(kind: K, params: dict) -> tuple[str, str]:
    return supply_defaults(kind, params) if kind == K.LOGIC_IC else ("V+", "V-")


def _gate_pins(inputs: list[str], shown: bool, kind: K, params: dict) -> tuple[Pin, ...]:
    data = [p for p in inputs if pin_label(p).lstrip("/") != "OE"]
    first = 1 - len(data)
    pins = [Pin(name, (-3, first + 2 * i)) for i, name in enumerate(data)]
    half = max(2, len(data))
    pins += [Pin(name, (0, -half - 1)) for name in inputs if name not in data]
    if shown:
        high, low = supply_pin_names(kind, params)
        pins += [Pin(high, (2, -half - 1)), Pin(low, (2, half + 1))]
    return tuple(pins)


def unit_pins(kind: K, params: dict, letter: str) -> tuple[Pin, ...]:
    """The pins of one unit. Those of a logic chip keep the names that they have in the package."""
    shown = bool(params.get("show_supply"))
    if kind != K.LOGIC_IC:
        pins = [Pin("IN+", (-2, -1)), Pin("IN-", (-2, 1)), Pin("OUT", (2, 0))]
        return tuple(pins + ([Pin("V+", (0, -2)), Pin("V-", (0, 2))] if shown else []))
    device = params.get("device", "74HC00")
    inputs, outputs = logic_units(device)[LETTERS.index(letter)]
    if gate_shape(device):
        return _gate_pins(list(inputs), shown, kind, params) + (Pin(outputs[0], (3, 0)),)
    top = 1 - max(len(inputs), len(outputs))
    bottom = top + 2 * (max(len(inputs), len(outputs)) - 1)
    pins = [*(Pin(name, (-4, top + 2 * i)) for i, name in enumerate(inputs)),
            *(Pin(name, (4, top + 2 * i)) for i, name in enumerate(outputs))]
    if shown:
        high, low = supply_pin_names(kind, params)
        pins += [Pin(high, (0, top - 3)), Pin(low, (0, bottom + 3))]
    return tuple(pins)


def packages(components) -> dict[str, list]:
    """The units of each package, by reference of the package, in the order of their letters."""
    out: dict[str, list] = {}
    for ref, comp in components.items():
        base, letter = split(ref)
        if letter:
            out.setdefault(base, []).append(comp)
    for units in out.values():
        units.sort(key=lambda c: split(c.ref)[1])
    return out


def check(circuit) -> list[list]:
    """Findings about packages as [severity, code, message, references]."""
    out = []
    for base, units in packages(circuit.components).items():
        first, refs = units[0], [c.ref for c in units]
        name = part_name(first.kind, first.params)
        if base in circuit.components:
            out.append(["error", "ERC_DUPLICATE_UNIT", f"{base} is used by a whole part and by the units {', '.join(refs)}.",
                        [base, *refs]])
        if any(c.kind != first.kind or c.params != first.params for c in units[1:]):
            out.append(["error", "ERC_UNIT_MISMATCH",
                        f"The units of {base} differ in their part number or values: {', '.join(refs)}. They are one package.", refs])
            continue
        count = unit_count(first.kind, first.params)
        free = [f"{base}:{letter}" for letter in LETTERS[:count] if f"{base}:{letter}" not in circuit.components]
        if free:
            out.append(["warning", "ERC_UNUSED_UNIT", f"{base} ({name}): not placed: {', '.join(free)}.", refs])
    return out


__all__ = ["ANALOG", "KINDS", "LETTERS", "SUPPLY_PARAMS", "base_of", "check", "gate_shape", "logic_units", "packages", "part_name",
           "pin_label", "split", "supply_defaults", "supply_nets", "supply_pin_names", "unit_count", "unit_pins", "with_suffix",
           "without_suffix"]
