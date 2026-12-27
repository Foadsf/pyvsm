"""Finds the source files that the debug information names."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

MAX_BYTES = 4_000_000


def find_source(name: str, firmware: Path, folders: list[Path] | tuple = ()) -> Path | None:
    """The file `name` of a firmware image.

    Firmware is often built on another computer or in a container, so after the recorded path the
    folder of the firmware file, its parents and `folders` are searched for the longest matching end
    of the path."""
    recorded = Path(name)
    parts = [part for part in PurePosixPath(name).parts if part != ".." and not part.startswith("/") and not part.endswith(":")]
    # Never a network path: looking at it would already contact a server that the firmware file chose.
    candidates = [recorded] if recorded.is_absolute() and not name.startswith(("//", "\\\\")) else []
    for folder in (*reversed(folders), firmware.parent, *list(firmware.parent.parents)[:3]):
        candidates += [folder.joinpath(*parts[k:]) for k in range(len(parts))]
        candidates += [folder / sub / parts[-1] for sub in ("src", "source", "Src", "Core/Src") if parts]
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size <= MAX_BYTES:
                return path
        except OSError:
            continue
    return None


__all__ = ["find_source"]
