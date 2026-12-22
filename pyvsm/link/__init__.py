"""Board Link: simulated boards which describe their signals (docs/BOARD_LINK.md)."""
from .simulation import LinkSimulation

PROTOCOL = "board-link"
VERSION = "1.0"

__all__ = ["LinkSimulation", "PROTOCOL", "VERSION"]
