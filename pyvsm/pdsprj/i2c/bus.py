"""Minimal deterministic I2C bus model.

Devices attach at 7-bit addresses; duplicate address on the bus raises
:class:`~pyvsm.errors.DeviceError`. Transactions are deterministic and
ordered.
"""

from __future__ import annotations

from typing import cast

from ..errors import DeviceError


class Bus:
    """Minimal deterministic I2C bus model."""

    def __init__(self) -> None:
        self._devices: dict[int, object] = {}
        self._transactions: list[tuple[int, bytes]] = []

    def attach(self, address: int, device: object) -> None:
        """Attach ``device`` at 7-bit ``address``.

        Raises :class:`DeviceError` if ``address`` is already occupied.
        """
        if address in self._devices:
            raise DeviceError(f"i2c.Bus.attach: duplicate 7-bit address 0x{address:02X}")
        self._devices[address] = device

    def transaction(self, address: int, write_bytes: bytes) -> bytes:
        """Perform a deterministic I2C transaction at ``address``.

        Records the transaction; returns the device's response (empty bytes
        unless the device overrides bus behaviour).
        """
        self._transactions.append((address, bytes(write_bytes)))
        device = self._devices.get(address)
        if device is None:
            return b""
        if hasattr(device, "i2c_transaction"):
            return cast(bytes, device.i2c_transaction(bytes(write_bytes)))
        return b""

    @property
    def transactions(self) -> list[tuple[int, bytes]]:
        return list(self._transactions)

    @property
    def addresses(self) -> list[int]:
        return sorted(self._devices.keys())
