"""Analog/digital bridge contract.

Configurable thresholds with defaults marked ``DEFAULT_UNKNOWN`` (U-003).
"""

from __future__ import annotations

DEFAULT_UNKNOWN = object()


class Bridge:
    """Sample/hold bridge between analog and digital domains."""

    def __init__(
        self,
        high_threshold: float = 0.5,
        low_threshold: float = 0.5,
    ) -> None:
        self.high_threshold = high_threshold
        self.low_threshold = low_threshold

    def sample(self, analog_value: float) -> float:
        """Convert an analog value to a digital level (0.0 or 1.0)."""
        return 1.0 if analog_value >= self.high_threshold else 0.0

    def hold(self, digital_level: float) -> float:
        """Convert a digital level back to an analog value."""
        return 5.0 if digital_level >= self.high_threshold else 0.0
