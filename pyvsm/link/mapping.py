"""Mapping between signals and the text lines a firmware exchanges over its UART.

The rules are data (docs/BOARD_LINK.md, "UART lines"), so a new firmware needs no parser.
MyLibreLab implements the same rules for real boards; both run the cases of
spec/conformance.json.
"""
from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER = re.compile(r"\{(\w+)(?::(d|0?\d*X|\.\dfx?))?\}")


class MappingError(ValueError):
    pass


def format_command(template: str, value: Any, values: dict[str, Any], scale: float = 1.0) -> str:
    """Replace `{value}` and `{other_input}` in a command.

    `:d` rounds half to even, `:X` and `:02X` write hexadecimal digits, `:.2f` a fixed number
    of decimals. `scale` applies to `{value}` only.
    """
    def replace(match: re.Match) -> str:
        name, spec = match.groups()
        if name != "value" and name not in values:
            raise MappingError(f"unknown input {name!r} in command {template!r}")
        item = value if name == "value" else values[name]
        if isinstance(item, str):
            return item
        if name == "value" and scale != 1.0:
            item = item * scale
        if spec is None:
            if isinstance(item, float):
                raise MappingError(f"command {template!r} needs a format such as {{{name}:d}} for a float")
            return str(int(item))
        if spec.endswith("f"):
            return f"{item:{spec}}"
        return f"{round(item):{spec}}"
    return _PLACEHOLDER.sub(replace, template)


class LineParser:
    """Reads `key=value` lines. A line counts only if all its mandatory fields are valid."""

    def __init__(self, line: dict[str, Any], fields: dict[str, dict[str, Any]], constants: list[str] = ()):
        self.prefix = line.get("prefix", "")
        self.separator = line.get("separator", ",")
        self.assign = line.get("assign", "=")
        self.fields = fields
        self.line_signals = list(constants)

    def parse(self, text: str) -> dict[str, Any] | None:
        """The values of a line, or None if it is not a complete telemetry line."""
        text = text.strip()
        result: dict[str, Any] = {name: text for name in self.line_signals}
        if not text:
            return None
        if self.fields:
            if not text.startswith(self.prefix):
                return None
            pairs = {}
            for part in text.split(self.separator):
                if self.assign in part:
                    key, value = part.split(self.assign, 1)
                    pairs[key.strip()] = value.strip()
            for name, field in self.fields.items():
                raw = pairs.get(field["key"], field.get("default"))
                if raw is None:
                    return None
                try:
                    result[name] = parse_field(raw, field)
                except ValueError:
                    return None
        return result


def parse_field(raw: str, field: dict[str, Any]) -> Any:
    """Convert one field. `index` picks a character, `equals` compares, `map` translates."""
    if "index" in field:
        raw = raw[field["index"]:field["index"] + 1]
    if "equals" in field:
        return raw == field["equals"]
    if "map" in field:
        if raw not in field["map"]:
            raise ValueError(raw)
        return field["map"][raw]
    kind = field.get("type", "string")
    if kind == "string":
        return raw
    if kind == "bool":
        return raw == "1"
    if kind == "int":
        return int(raw, field.get("base", 10))
    scale, digits = field.get("scale", 1.0), field.get("digits")
    # Dividing by 10 gives the nearest decimal, multiplying by 0.1 does not.
    number = float(raw) / round(1 / scale) if 0 < scale < 1 else float(raw) * scale
    return number if digits is None else round(number, digits)


def apply_rules(rules: list[dict[str, Any]], values: dict[str, Any]) -> str:
    """The text of the first rule whose `when` values all match."""
    for rule in rules:
        if all(values.get(name) == expected for name, expected in rule.get("when", {}).items()):
            return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], "")), rule["text"])
    return ""
