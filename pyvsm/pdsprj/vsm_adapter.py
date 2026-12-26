"""VSM plugin adapter.

Specified module only. Left as a deliberate stub until the VSM plugin ABI
entry-point names (VSMSTUDIO.dll / device-model DLL exports) are resolved
(UNKNOWNS.md U-001, BLOCKING).
"""

from __future__ import annotations

from .errors import DeviceError

U001_REASON = "VSM ABI unresolved: see UNKNOWNS.md U-001"


def load_plugin(path: str) -> None:
    """Load a VSM device-model plugin from ``path``.

    Stub: always raises :class:`DeviceError` with the U-001 reason.
    """
    raise DeviceError(f"VSM ABI unresolved: see UNKNOWNS.md U-001 ({path})")


def unplugin(handle: object) -> None:
    """Unload a previously loaded plugin (stub: no-op)."""
    return None
