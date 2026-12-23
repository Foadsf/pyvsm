"""Temporary folders that a program in a Windows AppContainer can use.

Python 3.12.4 and later create ``tempfile`` folders on Windows with permissions for the person, the system and
the administrators only (CVE-2024-4030). A program in an AppContainer needs a permission for its container as
well, so it is refused in the very folder it has just made. The container's temporary folder already belongs to
that one person and container, so there the folder takes over its permissions. Everywhere else ``tempfile`` is
used as it is.
"""

from __future__ import annotations

import os
import secrets
import tempfile
import weakref
from pathlib import Path


def _usable(folder: str) -> bool:
    try:
        os.listdir(folder)
    except PermissionError:
        return False
    return True


class TemporaryDirectory(tempfile.TemporaryDirectory):
    """``tempfile.TemporaryDirectory``, also usable inside an AppContainer."""

    def __init__(self, suffix: str | None = None, prefix: str | None = None, dir: str | os.PathLike[str] | None = None,
                 ignore_cleanup_errors: bool = False) -> None:
        super().__init__(suffix, prefix, dir, ignore_cleanup_errors)
        if os.name != "nt" or _usable(self.name):
            return
        self._finalizer.detach()
        try:
            os.rmdir(self.name)
        except OSError:
            pass  # empty, and its container's folder is removed as a whole
        folder = Path(self.name).parent / f"{prefix or 'tmp'}{secrets.token_hex(8)}{suffix or ''}"
        folder.mkdir()
        self.name = str(folder)
        self._finalizer = weakref.finalize(self, self._cleanup, self.name, warn_message=f"Implicitly cleaning up {self!r}",
                                           ignore_errors=ignore_cleanup_errors)
