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
        raise ValueError(f"not a valid SPICE value: {text!r}")
    mantissa, suffix = m.groups()
    value = float(mantissa) * (_SUFFIX[suffix.lower()] if suffix else 1.0)
    if not math.isfinite(value):
        raise ValueError("SPICE values must be finite")
    return value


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
