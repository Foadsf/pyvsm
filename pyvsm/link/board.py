"""Boards described by JSON files: names, controller pins and abilities of the connectors."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

from ..mcu.common import MCUError

FORMAT = "board-link-board/1"
BOARD_DIRECTORY = Path(__file__).with_name("boards")
MODES = ("input", "output", "pullup", "analog", "pwm", "uart.rx", "uart.tx")


@dataclass(frozen=True)
class BoardPin:
    name: str
    mcu: str
    modes: tuple[str, ...]


@dataclass(frozen=True)
class Board:
    id: str
    name: str
    mcu: str
    clock_hz: int
    pins: dict[str, BoardPin]

    @property
    def capabilities(self) -> list[str]:
        modes = {mode for pin in self.pins.values() for mode in pin.modes}
        found = ["gpio"]
        found += ["adc"] if "analog" in modes else []
        found += ["pwm"] if "pwm" in modes else []
        found += ["uart"] if {"uart.rx", "uart.tx"} <= modes else []
        return found

    def pin(self, name: str) -> BoardPin:
        """Find a pin by the name on the board or on the controller."""
        found = self.pins.get(name) or next((p for p in self.pins.values() if p.mcu == name), None)
        if found is None:
            raise MCUError(f"board {self.id} has no pin {name!r}")
        return found

    def to_dict(self, supply_v: float, clock_hz: int) -> dict:
        return {"id": self.id, "name": self.name, "mcu": self.mcu, "clock_hz": clock_hz,
                "supply_v": round(supply_v, 3)}


def parse_board(data: dict, origin: str) -> Board:
    try:
        if data["format"] != FORMAT:
            raise ValueError(f"unsupported format {data['format']!r}, expected {FORMAT}")
        pins = {}
        for item in data["pins"]:
            pin = BoardPin(item["name"], item["mcu"], tuple(item["modes"]))
            if set(pin.modes) - set(MODES):
                raise ValueError(f"pin {pin.name}: unknown modes {sorted(set(pin.modes) - set(MODES))}")
            if pin.name in pins:
                raise ValueError(f"duplicate pin {pin.name}")
            pins[pin.name] = pin
        return Board(data["id"], data["name"], data["mcu"], int(data["clock_hz"]), pins)
    except (KeyError, TypeError, ValueError) as exc:
        raise MCUError(f"invalid board file {origin}: {exc!r}") from exc


def load_board(name: str, directory: Path | None = None) -> Board:
    """Load a board by id, or from a JSON file next to the plant."""
    candidates = [BOARD_DIRECTORY / f"{name}.json"]
    if directory is not None:
        candidates.insert(0, Path(directory) / (name if name.endswith(".json") else f"{name}.json"))
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise MCUError(f"invalid board file {path}: {exc}") from exc
            return parse_board(data, str(path))
    raise MCUError(f"unknown board {name!r}; known boards: {', '.join(known_boards())}")


def known_boards() -> list[str]:
    return sorted(path.stem for path in BOARD_DIRECTORY.glob("*.json"))


def default_board(mcu: str) -> Board:
    """The board used for a plant without a profile."""
    boards = [load_board(name) for name in known_boards()]
    matching = [board for board in boards if board.mcu == mcu]
    if not matching:
        raise MCUError(f"there is no board with the controller {mcu}; add one to {BOARD_DIRECTORY}")
    return matching[0]
