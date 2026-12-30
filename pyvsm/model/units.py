"""SPICE engineering-notation parsing (f p n u m k Meg G T). SPICE is case-insensitive: M == milli."""

from __future__ import annotations

import math
import re

_SUFFIX = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3,
           "k": 1e3, "meg": 1e6, "g": 1e9, "t": 1e12}
_RE = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*(meg|[fpnuµmkgt])?\s*$", re.I)


def parse_spice_value(text: str | float | int) -> float:
    """Parse '4.7k', '1Meg', '10u' or a plain number. Raises ValueError on anything else
    (e.g. '10kOhm' - trailing unit words are rejected on purpose)."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError("SPICE values must be finite")
        return value
    m = _RE.match(str(text))
    if not m:
        raise ValueError(f"not a valid SPICE value: {text!r}. Examples: 4.7k, 2k2, 10u, 1Meg")
    mantissa, suffix = m.groups()
    value = float(mantissa) * (_SUFFIX[suffix.lower()] if suffix else 1.0)
    if not math.isfinite(value):
        raise ValueError("SPICE values must be finite")
    return value


# The letter in the place of the point, as printed on parts and used in circuit diagrams: 2k2, 4R7, R47, 10R.
_PRINTED = re.compile(r"^\s*([+-]?\d*)(meg|[rfpnuµmkgt])(\d*)\s*$", re.I)


def plain_value(text: str | float | int) -> str:
    """A typed value the way SPICE reads it: 2k2 -> 2.2k, 4R7 -> 4.7. ngspice itself would take 2k2 for 2k."""
    text = str(text).strip()
    found = _PRINTED.match(text)
    if not found:
        return text
    whole, letter, part = found.groups()
    if not part and (letter not in "Rr" or not whole.strip("+-")):
        return text                                     # 10k as it is; a lone letter is an error of the parser
    if letter == "M" and part:
        raise ValueError(f"{text}: SPICE reads M as milli. Write {whole or 0}.{part}Meg or {whole or 0}.{part}m")
    whole = whole if whole.strip("+-") else f"{whole}0"
    return f"{whole}{'.' + part if part else ''}{'' if letter in 'Rr' else letter}"


def reads_as_milli(text) -> bool:
    """1M: a megohm to most people, a milliohm to SPICE."""
    return isinstance(text, str) and bool(re.match(r"^\s*[+-]?[\d.]+\s*M\s*$", text))


def format_si(value: float, unit: str = "") -> str:
    """Compact human-readable value ('2.50 V', '1.00 mA').

    Magnitudes below 1 pV/pA are under ngspice's numerical floor (gmin leakage,
    round-off such as -1.47e-14 V at a sine zero crossing) and display as 0,
    like a meter's last digit would."""
    if not math.isfinite(value):
        return f"{value} {unit}".strip()
    if abs(value) < 1e-12:
        return f"0 {unit}".strip()
    for factor, prefix in ((1e9, "G"), (1e6, "M"), (1e3, "k"), (1.0, ""), (1e-3, "m"),
                           (1e-6, "u"), (1e-9, "n"), (1e-12, "p")):
        if abs(value) >= factor * (1 - 5e-4):  # 999.97 m rounds to "1 V", not "1e+03 mV"
            return f"{value / factor:.3g} {prefix}{unit}".strip()
    return f"{value:.3g} {unit}".strip()
