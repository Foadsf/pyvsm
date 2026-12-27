"""Device model registry by synthetic model identifier.

Model identifiers are synthetic placeholders (e.g. ``"ina226"``,
``"tp4056"``) until DLL export names resolve (UNKNOWNS.md U-001).
"""

from __future__ import annotations

from ..kernel.device import DeviceModel
from .ina226 import INA226
from .tp4056 import TP4056

_REGISTRY: dict[str, type[DeviceModel]] = {
    "ina226": INA226,
    "tp4056": TP4056,
}


def lookup(model_id: str) -> type[DeviceModel]:
    """Return the device-model class for ``model_id``.

    Raises :class:`KeyError` for unknown identifiers.
    """
    if model_id not in _REGISTRY:
        raise KeyError(f"devices.registry: unknown model id {model_id!r}")
    return _REGISTRY[model_id]


def register(model_id: str, model_class: type[DeviceModel]) -> None:
    """Register an additional device-model class (tests may extend the registry)."""
    _REGISTRY[model_id] = model_class
