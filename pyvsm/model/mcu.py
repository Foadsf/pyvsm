"""Hardware-agnostic MCU interface. In the MVP the MCU is only a placeholder with static pin levels;
real emulators (simavr / gpsim / gdb RSP) implement AbstractMCUCore in a later phase."""

from __future__ import annotations

from abc import ABC, abstractmethod


class AbstractMCUCore(ABC):
    def __init__(self, name: str, clock_hz: float = 4_000_000.0) -> None:
        self.name = name
        self.clock_hz = clock_hz

    @abstractmethod
    def reset(self) -> None:
        """Return to power-on state."""

    @abstractmethod
    def step_instruction(self) -> float:
        """Execute one instruction; return the simulated time it took in seconds."""

    @abstractmethod
    def read_pin_voltage(self, pin: str) -> float:
        """Voltage the MCU currently senses on `pin` (set by the analog solver)."""

    @abstractmethod
    def write_pin_voltage(self, pin: str, volts: float) -> None:
        """Voltage the analog solver should see the MCU driving on `pin`."""


class PlaceholderMCUCore(AbstractMCUCore):
    """No firmware: pins just remember what they were told. Used until a real core is plugged in."""

    def __init__(self) -> None:
        super().__init__("placeholder")
        self._pins: dict[str, float] = {}

    def reset(self) -> None:
        self._pins.clear()

    def step_instruction(self) -> float:
        return 1.0 / self.clock_hz

    def read_pin_voltage(self, pin: str) -> float:
        return self._pins.get(pin, 0.0)

    def write_pin_voltage(self, pin: str, volts: float) -> None:
        self._pins[pin] = volts
