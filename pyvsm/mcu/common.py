"""The GPIO contract shared by actual external CPU sessions."""
from dataclasses import dataclass, field
from ..engine.base import SimulationError


class MCUError(SimulationError):
    """A native CPU or its coupling could not provide a valid measurement."""


class CaptureCancelled(MCUError):
    """The user stopped a capture; incomplete results must not be published."""


@dataclass(frozen=True)
class Drive:
    level: int | None
    pullup: bool = False

    def __post_init__(self):
        if self.level not in (0, 1, None):
            raise ValueError("GPIO level must be zero, one, or high impedance")


@dataclass(frozen=True)
class Snapshot:
    cycles: int
    pc: int | None
    pins: dict[str, Drive]
    uart_tx: bytes = b""
    # Fraction of the last advance during which a pad was high; empty if the backend cannot measure it.
    high: dict[str, float] = field(default_factory=dict)
