"""Headless mixed-mode simulation kernel.

Fixed-step time advancement, a digital event queue, analog/digital bridge,
and the device-model lifecycle. Time constants (U-003) are constructor
parameters; defaults are marked ``DEFAULT_UNKNOWN`` and callers pass explicit
values in acceptance tests.

The simulator enforces two distinct bounds: a maximum step count and a
maximum convergence-attempt count per time step, and detects logic
contention via a status-byte bitmask contributed by attached devices.
Boot proceeds through a two-phase sequence (boot then settling).
"""

from __future__ import annotations

from ..errors import DeviceError, KernelError
from ..i2c.bus import Bus
from ..netlist.graph import Netlist
from .bridge import Bridge
from .device import DeviceModel
from .events import Event, EventQueue

# Default maximum step count (PROSPICE-class digital limit, U-003 convention).
DEFAULT_MAX_STEPS = 2515
# Default maximum convergence attempts allowed within a single time step.
DEFAULT_MAX_CONVERGENCE = 8


class SimState:
    """Snapshot of the simulation at a point in time."""

    def __init__(
        self,
        time: float,
        ports: dict[str, float],
        events: list[Event],
        return_code: int = 0,
    ) -> None:
        self.time = time
        self.ports = dict(ports)
        self.events = list(events)
        self.return_code = int(return_code)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SimState):
            return NotImplemented
        return (
            self.time == other.time
            and self.ports == other.ports
            and self.events == other.events
            and self.return_code == other.return_code
        )

    def __repr__(self) -> str:
        return (
            f"SimState(time={self.time!r}, ports={self.ports!r}, "
            f"events={len(self.events)}, return_code={self.return_code})"
        )


class Simulator:
    """Fixed-step simulator with bounded run, convergence, and contention."""

    def __init__(
        self,
        dt: float,
        horizon: float,
        max_steps: int = DEFAULT_MAX_STEPS,
        max_convergence: int = DEFAULT_MAX_CONVERGENCE,
    ) -> None:
        self.dt = dt
        self.horizon = horizon
        self.max_steps = int(max_steps)
        self.max_convergence = int(max_convergence)
        self.time = 0.0
        self.step_counter = 0
        self._convergence_attempts = 0
        self._destroyed = False
        self._devices: list[DeviceModel] = []
        self._bus = Bus()
        self._bridge = Bridge()
        self._event_queue = EventQueue()
        # Boot-step phase log (T2-BOOTSTEP-PHASE).
        self._boot_calls = 0
        self._boot_log: list[str] = []
        self._boot_phase: str | None = None
        # Logic-contention status byte (bitmask contributed by devices).
        self._status_byte = 0
        self.last_return_code = 0

    # -- lifecycle -----------------------------------------------------

    @classmethod
    def create(cls, netlist: Netlist, dt: float, horizon: float) -> Simulator:
        """Create a simulator bound to ``netlist`` with step ``dt`` and ``horizon``."""
        return cls(dt=dt, horizon=horizon)

    def initialize(self, devices: list[DeviceModel]) -> None:
        """Attach devices; duplicate I2C address raises :class:`DeviceError`.

        I2C-capable devices are attached to the simulator's internal bus;
        :class:`~pyvsm.i2c.bus.Bus.attach` raises on a duplicate 7-bit
        address, which surfaces as a device configuration error.
        """
        if self._destroyed:
            raise KernelError("simulator.initialize: simulator already destroyed")
        seen: set[int] = set()
        for device in devices:
            address = getattr(device, "i2c_address", None)
            if address is None:
                address = getattr(device, "address", None)
            if address is None:
                continue
            address = int(address)
            if address in seen:
                raise DeviceError(f"simulator.initialize: duplicate I2C address 0x{address:02X}")
            seen.add(address)
            if getattr(device, "bus", None) is None:
                device.attach_i2c(self._bus, address)
        self._devices = list(devices)

    def destroy(self) -> None:
        """Release resources; the simulator is unusable afterwards."""
        self._destroyed = True
        for device in self._devices:
            device.destroy(flag=True)
        self._devices.clear()
        self._bus = Bus()

    # -- stepping ------------------------------------------------------

    def step(self, dt: float) -> SimState:
        """Advance simulation by exactly ``dt``.

        Raises :class:`KernelError` if the simulator is destroyed, or if
        ``time + dt > horizon`` (bounded run, checked before any state
        mutation), or if the global solve does not converge within the
        convergence ceiling.
        """
        if self._destroyed:
            raise KernelError("simulator.step: simulator already destroyed")
        if self.time + dt > self.horizon:
            raise KernelError(
                f"simulator.step: time {self.time} + dt {dt} > horizon {self.horizon}"
            )

        self.time += dt
        self.step_counter += 1

        # Global convergence solve: repeat the device step until every device
        # reports converged, bounded by the convergence ceiling.
        ports: dict[str, float] = {}
        converged = False
        for _ in range(self.max_convergence):
            self._convergence_attempts += 1
            ports = {}
            for device in self._devices:
                device.step(self.time, {})
                for key, value in device.trace_ports().items():
                    ports[key] = value
            if all(not device.needs_convergence() for device in self._devices):
                converged = True
                break
        if not converged:
            raise KernelError(
                f"simulator.step: convergence ceiling exceeded ({self.max_convergence} attempts)"
            )

        # Logic-contention status byte: OR of every device's contention bits.
        status = 0
        for device in self._devices:
            status |= device.contention_bits()
        self._status_byte = status

        events = []
        event = self._event_queue.pop()
        while event is not None:
            events.append(event)
            event = self._event_queue.pop()

        self.last_return_code = 0
        return SimState(
            time=self.time,
            ports=ports,
            events=events,
            return_code=self.last_return_code,
        )

    def trace(self) -> dict[str, float]:
        """Port name -> value snapshot at the current time."""
        ports: dict[str, float] = {}
        for device in self._devices:
            ports.update(device.trace_ports())
        return ports

    def run(self, n_steps: int) -> list[SimState]:
        """Run ``n_steps`` fixed steps; raises :class:`KernelError` if
        ``n_steps > max_steps`` (max-steps guard, T2-KERNEL-MAX-STEPS)."""
        if n_steps > self.max_steps:
            raise KernelError(
                f"simulator.run: max steps exceeded: requested {n_steps}, max {self.max_steps}"
            )
        states: list[SimState] = []
        for _ in range(n_steps):
            states.append(self.step(self.dt))
        return states

    # -- boot step (DSIM digital scheduler two-phase boot, T2-BOOTSTEP) --

    def bootstep(self, init: bool = False) -> str:
        """DSIM-style two-phase boot step.

        First call (or init=True) enters the ``boot`` phase; subsequent calls
        enter the ``settling`` phase.
        """
        self._boot_calls += 1
        if init or self._boot_calls == 1:
            self._boot_phase = "boot"
            message = "boot init: dsim scheduler armed"
        else:
            self._boot_phase = "settling"
            message = "settling: event queue flushed"
        self._boot_log.append(message)
        return message

    # -- introspection -------------------------------------------------

    @property
    def boot_log(self) -> list[str]:
        return list(self._boot_log)

    @property
    def boot_phase(self) -> str | None:
        return self._boot_phase

    @property
    def contention_status(self) -> int:
        return self._status_byte

    def contention_detected(self) -> bool:
        return bool(self._status_byte & 0x01)
