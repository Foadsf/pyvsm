"""Signals of a plant: read from `<plant>.link.json` or derived from the schematic."""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any

from ..mcu.common import MCUError
from ..model import ComponentKind as K
from .board import Board, default_board, load_board

FORMAT = "board-link-profile/1"
TYPES = ("bool", "int", "float", "string", "bytes")
ZERO = {"bool": False, "int": 0, "float": 0.0, "string": "", "bytes": ""}
SOURCES = {"pin", "pwm", "probe", "uart", "uart_line", "uart_bytes", "rules"}
SINKS = {"pin", "param", "uart", "uart_bytes", "map"}


class SignalError(ValueError):
    """A value a client may not write; `code` is an error code of the protocol."""

    def __init__(self, code: str, message: str, signal: str | None = None):
        super().__init__(message)
        self.code, self.signal = code, signal


@dataclass
class Signal:
    name: str
    direction: str  # "in": written by the client, "out": read by the client
    type: str
    unit: str = ""
    minimum: float | None = None
    maximum: float | None = None
    initial: Any = None
    description: str = ""
    pin: str | None = None
    mode: str | None = None
    choices: list[str] | None = None
    source: dict[str, Any] = field(default_factory=dict)
    sinks: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        data = {"name": self.name, "direction": self.direction, "type": self.type}
        for key, value in (("unit", self.unit), ("min", self.minimum), ("max", self.maximum),
                           ("initial", self.initial), ("description", self.description),
                           ("pin", self.pin), ("mode", self.mode), ("choices", self.choices)):
            if value not in (None, ""):
                data[key] = value
        uart = self.uart_part()
        if uart:
            data["uart"] = uart
        return data

    def uart_part(self) -> dict[str, Any] | None:
        """What a client needs to exchange this signal with a real board running the firmware."""
        if self.direction == "out":
            for key in ("uart", "uart_line", "uart_bytes", "rules"):
                if key in self.source:
                    return {key: self.source[key]}
            return None
        sinks = [_only_uart(sink) for sink in self.sinks]
        sinks = [sink for sink in sinks if sink]
        return {"sinks": sinks} if sinks else None

    def convert(self, value: Any) -> Any:
        """Check a value from a client. Numbers outside of the range are limited to it."""
        def bad(expected):
            return SignalError("bad_value", f"{self.name} expects {expected}, got {value!r}", self.name)
        if self.type == "bool":
            if not isinstance(value, bool):
                raise bad("true or false")
            return value
        if self.type in ("int", "float"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise bad("a finite number")
            if self.type == "int":
                if value != int(value):
                    raise bad("an integer")
                value = int(value)
            else:
                value = float(value)
            if self.minimum is not None:
                value = max(type(value)(self.minimum), value)
            if self.maximum is not None:
                value = min(type(value)(self.maximum), value)
            return value
        if not isinstance(value, str):
            raise bad("a string")
        if self.choices:
            match = next((c for c in self.choices if c.lower() == value.lower()), None)
            if match is None:
                raise bad("one of " + ", ".join(self.choices))
            return match
        if self.type == "bytes":
            try:
                base64.b64decode(value, validate=True)
            except ValueError:
                raise bad("base64") from None
        elif any(sink.get("uart") for sink in self.sinks) and not value.isascii():
            raise bad("ASCII text")
        return value


def _only_uart(sink: dict[str, Any]) -> dict[str, Any] | None:
    if "map" in sink:
        mapped = {}
        for key, items in sink["map"].items():
            kept = [i for i in map(_only_uart, _as_list(items)) if i]
            if kept:
                mapped[key] = kept
        return {"map": mapped} if mapped else None
    return dict(sink) if "uart" in sink or "uart_bytes" in sink else None


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


@dataclass
class Profile:
    board: Board
    signals: list[Signal]
    uart: dict[str, Any] = field(default_factory=dict)
    step_s: float = 0.01
    tick_s: float | None = None
    min_cycles: int = 0
    legacy: dict[str, Any] = field(default_factory=dict)
    title: str = ""

    def inputs(self) -> dict[str, Signal]:
        return {s.name: s for s in self.signals if s.direction == "in"}

    def outputs(self) -> dict[str, Signal]:
        return {s.name: s for s in self.signals if s.direction == "out"}


def profile_path(plant: Path) -> Path:
    return plant.with_name(plant.stem + ".link.json")


def load_profile(plant: Path, circuit, mcu) -> Profile:
    path = profile_path(plant)
    if not path.is_file():
        return derive_profile(circuit, mcu)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise MCUError(f"invalid profile {path}: {exc}") from exc
    try:
        return parse_profile(data, circuit, mcu, path.parent)
    except (KeyError, TypeError, ValueError) as exc:
        raise MCUError(f"invalid profile {path}: {exc!r}") from exc


def parse_profile(data: dict[str, Any], circuit, mcu, directory: Path | None = None) -> Profile:
    if data.get("format") != FORMAT:
        raise ValueError(f"unsupported format {data.get('format')!r}, expected {FORMAT}")
    board = load_board(data["board"], directory) if "board" in data else default_board(mcu.kind.value)
    if board.mcu != mcu.kind.value:
        raise ValueError(f"board {board.id} has a {board.mcu}, but the plant contains {mcu.kind.value}")
    signals = [_parse_signal(item, board, circuit) for item in data["signals"]]
    names = [(s.direction, s.name) for s in signals]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate signals: {sorted({n for n in names if names.count(n) > 1})}")
    timing = data.get("timing", {})
    step = float(timing.get("step_s", 0.01))
    if not 0.0001 <= step <= 0.5:
        raise ValueError("step_s must be within 0.0001..0.5")
    return Profile(board, signals, data.get("uart", {}), step, timing.get("tick_s"),
                   int(timing.get("min_cycles", 0)), data.get("legacy", {}), data.get("title", ""))


def _parse_signal(item: dict[str, Any], board: Board, circuit) -> Signal:
    name, direction, kind = item["name"], item["direction"], item["type"]
    if not isinstance(name, str) or not name or direction not in ("in", "out") or kind not in TYPES:
        raise ValueError(f"signal {name!r}: name, direction (in/out) and type ({'/'.join(TYPES)}) are mandatory")
    signal = Signal(name, direction, kind, item.get("unit", ""), item.get("min"), item.get("max"),
                    item.get("initial"), item.get("description", ""), mode=item.get("mode"),
                    source=item.get("source", {}), sinks=_as_list(item.get("sink", [])))
    if direction == "out":
        known = set(signal.source) & SOURCES
        if len(known) != 1:
            raise ValueError(f"signal {name}: source needs exactly one of {sorted(SOURCES)}")
        if "uart" in signal.source:
            signal.source = {"uart": {"type": kind, **signal.source["uart"]}}
        if "probe" in signal.source:
            labels = {p.label for p in circuit.probes.values()}
            if signal.source["probe"] not in labels:
                raise ValueError(f"signal {name}: the plant has no probe {signal.source['probe']!r}")
        pin = signal.source.get("pin") or signal.source.get("pwm")
        if signal.initial is None:
            signal.initial = ZERO[kind]
    else:
        for sink in signal.sinks:
            if not set(sink) & SINKS:
                raise ValueError(f"signal {name}: sink needs one of {sorted(SINKS)}")
            if "param" in sink:
                _parameter(circuit, sink["param"])
        pin = next((sink["pin"] for sink in signal.sinks if "pin" in sink), None)
        mapped = next((sink["map"] for sink in signal.sinks if "map" in sink), None)
        if mapped is not None and kind == "string":
            signal.choices = list(mapped)
    if pin:
        found = board.pin(pin)
        signal.pin = found.name
        signal.mode = signal.mode or _mode(signal, found)
    return signal


def _mode(signal: Signal, pin) -> str:
    if "pwm" in signal.source:
        return "pwm"
    if signal.type == "float" and "analog" in pin.modes:
        return "analog"
    return "input" if signal.direction == "in" else "output"


def _parameter(circuit, name: str):
    ref, _, parameter = name.partition(".")
    component = circuit.components.get(ref)
    if component is None or parameter not in component.params:
        raise ValueError(f"the plant has no component value {name!r}")
    return component, parameter


def derive_profile(circuit, mcu) -> Profile:
    """Signals of a plant without a profile: wired pins, switches, potentiometers and probes."""
    board = default_board(mcu.kind.value)
    wired = {point for wire in circuit.wires.values() for point in (wire.start, wire.end)}
    signals = []
    uart = "uart" in board.capabilities
    for pin in board.pins.values():
        if (uart and set(pin.modes) & {"uart.rx", "uart.tx"}) or mcu.pin_world(pin.mcu) not in wired:
            continue
        signals.append({"name": pin.name, "direction": "out", "type": "bool", "source": {"pin": pin.name},
                        "description": f"Level of {pin.name} ({pin.mcu})"})
    for ref, component in circuit.components.items():
        if component.kind == K.SWITCH:
            signals.append({"name": ref, "direction": "in", "type": "bool", "sink": {"param": f"{ref}.closed"},
                            "initial": bool(component.params["closed"]), "description": f"Switch {ref} closed"})
        elif component.kind == K.POTENTIOMETER:
            signals.append({"name": ref, "direction": "in", "type": "float", "min": 0, "max": 1,
                            "initial": float(component.params["alpha"]), "sink": {"param": f"{ref}.alpha"},
                            "description": f"Wiper of {ref}"})
    for probe in circuit.probes.values():
        signals.append({"name": probe.label, "direction": "out", "type": "float", "unit": "V",
                        "source": {"probe": probe.label}, "description": f"Voltage of probe {probe.label}"})
    if uart:
        signals += [
            {"name": "uart.tx", "direction": "out", "type": "bytes", "source": {"uart_bytes": True},
             "description": "Bytes sent by the board"},
            {"name": "uart.rx", "direction": "in", "type": "bytes", "sink": {"uart_bytes": True},
             "description": "Bytes received by the board"}]
    return parse_profile({"format": FORMAT, "board": board.id, "signals": signals}, circuit, mcu)
