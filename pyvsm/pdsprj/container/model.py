"""Data classes for the project container model.

Immutable, deterministic data classes with equality and ``__repr__``.
"""

from __future__ import annotations

from typing import Any


class Timestamp:
    """PROJECT.XML ``<TIMESTAMP>`` field values."""

    def __init__(self, filever: int, modified: int, created: int, release: int) -> None:
        self.filever = filever
        self.modified = modified
        self.created = created
        self.release = release

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Timestamp):
            return NotImplemented
        return (
            self.filever == other.filever
            and self.modified == other.modified
            and self.created == other.created
            and self.release == other.release
        )

    def __repr__(self) -> str:
        return (
            f"Timestamp(filever={self.filever!r}, modified={self.modified!r}, "
            f"created={self.created!r}, release={self.release!r})"
        )


class ScriptEntry:
    """Ordered script entry name from ``<SCRIPTS><STRING>``."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ScriptEntry):
            return NotImplemented
        return self.name == other.name

    def __repr__(self) -> str:
        return f"ScriptEntry(name={self.name!r})"


class Project:
    """Project metadata parsed from a ``.pdsprj`` container."""

    def __init__(
        self,
        title: str,
        timestamp: Timestamp,
        description_text: str,
        keywords: list[str],
        scripts: list[str],
        variants: list[Any],
        debug: dict[str, Any],
    ) -> None:
        self.title = title
        self.timestamp = timestamp
        self.description_text = description_text
        self.keywords = list(keywords)
        self.scripts = list(scripts)
        self.variants = list(variants)
        self.debug = dict(debug)
        self._entries: list[str] = []
        self._entry_bytes: dict[str, bytes] = {}

    def entry_names(self) -> list[str]:
        """All ZIP entry names (populated by :func:`container.open`)."""
        return list(self._entries)

    def set_entries(self, entries: list[str]) -> None:
        self._entries = list(entries)

    def read_entry(self, name: str) -> bytes:
        """Raw entry bytes recorded at open time.

        Raises ``KeyError`` if the entry was not recorded at open time.
        """
        if name not in self._entry_bytes:
            raise KeyError(name)
        return self._entry_bytes[name]

    def store_entry_bytes(self, name: str, data: bytes) -> None:
        self._entry_bytes[name] = data

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Project):
            return NotImplemented
        return (
            self.title == other.title
            and self.timestamp == other.timestamp
            and self.description_text == other.description_text
            and self.keywords == other.keywords
            and self.scripts == other.scripts
            and self.variants == other.variants
            and self.debug == other.debug
        )

    def __repr__(self) -> str:
        return (
            f"Project(title={self.title!r}, timestamp={self.timestamp!r}, "
            f"keywords={self.keywords!r}, scripts={self.scripts!r})"
        )

    def metadata_equal(self, other: Project) -> bool:
        """Metadata equality used for round-trip checks (excludes entry bytes)."""
        return self.__eq__(other)
