"""Device-model interface used by the simulator and the I2C bus.

All device models implement this interface. Parameters are strings/numbers
only; unknown or rejected parameters raise :class:`~pyvsm.errors.DeviceError`.

The clean-room plugin factory contract (U-001, resolved) lives here:
:func:`create_plugin` builds and configures a device model from a type and a
parameter dictionary; :func:`destroy_plugin` releases it.
:class:`PluginHandle` is the handle returned to callers.

Convergence and contention hooks (U-003 kernel contract) are defined here with
conservative defaults: a device that does not override them is considered
converged immediately and never asserts logic contention.
"""

from __future__ import annotations

from ..errors import DeviceError
from ..i2c.bus import Bus


class DeviceModel:
    """Base interface for a simulated device model.

    Subclasses override ``initialize``, ``step``, and ``trace_ports``.
    """

    def initialize(self, parameters: dict[str, str | int | float]) -> None:
        """Attach and configure the device with ``parameters``.

        Unknown or rejected parameters raise :class:`~pyvsm.errors.DeviceError`.
        """
        raise DeviceError("device model does not support initialize")

    def step(self, time: float, inputs: dict[str, float]) -> dict[str, float]:
        """Advance the device by one time step; pure over ``inputs``."""
        raise DeviceError("device model does not support step")

    def trace_ports(self) -> dict[str, float]:
        """Snapshot of port name -> value at the current time."""
        return {}

    def attach_i2c(self, bus: Bus, address: int) -> None:
        """Attach this device to an :class:`~pyvsm.i2c.bus.Bus` at ``address``."""
        raise DeviceError("device model does not support I2C attachment")

    def register_read(self, reg: int) -> int:
        """Read a register; register map is model-specific."""
        raise DeviceError("device model does not support register read")

    def register_write(self, reg: int, value: int) -> None:
        """Write a register; register map is model-specific."""
        raise DeviceError("device model does not support register write")

    # -- convergence / contention / lifecycle (kernel contract) -----------

    def needs_convergence(self) -> bool:
        """True if the device requires another solve iteration this step.

        The default returns ``False``: the device is converged after a single
        ``step`` call, so the simulator's convergence loop performs exactly
        one iteration per time step.
        """
        return False

    def contention_bits(self) -> int:
        """Bitmask of logic-contention assertions contributed by this device.

        The default returns ``0``: no contention. The simulator ORs every
        device's bits into a status byte; bit 0 set means contention detected.
        """
        return 0

    def destroy(self, flag: bool = True) -> None:
        """Release device resources."""
        return None


# Opaque handle returned by :func:`create_plugin`; backed by a DeviceModel.
PluginHandle = DeviceModel


def create_plugin(
    device_type: type,
    parameters: dict[str, str | int | float] | None = None,
) -> PluginHandle | None:
    """Build and configure a device-model plugin.

    Returns a :class:`PluginHandle`, or ``None`` if the type cannot be
    instantiated or the parameters are rejected (:class:`DeviceError`).
    """
    if parameters is None:
        parameters = {}
    try:
        device: DeviceModel = device_type()
        device.initialize(dict(parameters))
        return device
    except DeviceError:
        return None
    except (TypeError, ValueError):
        return None


def destroy_plugin(handle: PluginHandle | None) -> None:
    """Release a plugin previously created by :func:`create_plugin`.

    Passing ``None`` is a safe no-op.
    """
    if handle is None:
        return None
    handle.destroy(flag=True)
    return None
