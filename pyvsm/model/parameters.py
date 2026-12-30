"""Values per instance of a subcircuit sheet.

A child sheet declares parameters with a default each. A value of one of its parts names a parameter in braces,
`{R}` or `{Cf}`, and every sheet symbol of the circuit can give its own values (`R=2k2;Cf=10n`).
"""

from __future__ import annotations

import re

from .types import ComponentKind as K

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
PLACEHOLDER = re.compile(r"\{\s*(" + _NAME + r")\s*\}")
# The kinds whose values may name a parameter. The others are turned by hand in a run or read as they stand.
KINDS = frozenset((K.V_SOURCE, K.I_SOURCE, K.RESISTOR, K.CAPACITOR, K.INDUCTOR, K.POTENTIOMETER, K.ZENER, K.SIGNAL_GEN,
                   K.DCLOCK, K.TRANSFORMER, K.DC_MOTOR, K.TLINE))


def uses(value) -> bool:
    return isinstance(value, str) and PLACEHOLDER.search(value) is not None


def substitute(text: str, values: dict) -> str:
    """Names that `values` does not have stay as they are, so that the circuit check can point them out."""
    return PLACEHOLDER.sub(lambda m: str(values.get(m[1], m[0])), text)


def _pairs(entries) -> dict[str, str]:
    out: dict[str, str] = {}
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        name, equals, value = (s.strip() for s in entry.partition("="))
        if not re.fullmatch(_NAME, name) or not equals or not value:
            raise ValueError(f"{entry!r}: write name = value; a name has letters, digits and underscores")
        if name in out:
            raise ValueError(f"{name} is listed twice")
        if ";" in value:
            raise ValueError(f"{name}: a value cannot contain ;")
        out[name] = value
    return out


def parse_values(text) -> dict[str, str]:
    """The values of a sheet symbol, `R=2k2;C=1u`, or "none"."""
    text = str(text or "").strip()
    return {} if text in ("", "none") else _pairs(text.split(";"))


def format_values(values: dict) -> str:
    return ";".join(f"{name}={value}" for name, value in values.items()) or "none"


def from_lines(text: str) -> dict[str, str]:
    """Parameters as typed in a dialog, one `name = default` per line."""
    return _pairs(text.splitlines())


def to_lines(values: dict) -> str:
    return "\n".join(f"{name} = {value}" for name, value in values.items())


__all__ = ["KINDS", "PLACEHOLDER", "format_values", "from_lines", "parse_values", "substitute", "to_lines", "uses"]
