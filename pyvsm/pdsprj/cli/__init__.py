"""CLI package.

The package surface is intentionally minimal: :func:`run` and
:data:`DEFAULT_STEPS` are re-exported here. The ``main`` / ``main_entry``
entry points live in :mod:`pyvsm.cli.main` and are imported on demand (by the
console script and by tests) rather than eagerly at package import time, which
keeps ``pyvsm --help`` free of import-time warnings.
"""

from __future__ import annotations

from .runner import DEFAULT_STEPS, run

__all__ = ["run", "DEFAULT_STEPS"]
