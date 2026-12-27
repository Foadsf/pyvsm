"""Project container reader for ``.pdsprj`` ZIP containers.

Public entry point: :func:`open`. Pure XML parser: :func:`parse_project_xml`.
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path

from ..errors import ContainerError
from .model import Project
from .project_xml import parse as parse_project_xml

PROJECT_XML_NAME = "PROJECT.XML"
ZIP_MAGIC = b"PK\x03\x04"

__all__ = ["open", "PROJECT_XML_NAME", "Project", "ContainerError"]


def open(path: str | Path) -> Project:
    """Open a ``.pdsprj`` ZIP container and parse its ``PROJECT.XML``.

    Raises :class:`ContainerError` when the file is missing, is not a ZIP
    (bad local-header magic), or does not contain ``PROJECT.XML``.
    """
    path = Path(path)

    if not path.is_file():
        raise ContainerError(f"container.open: file not found: {path}")

    raw = path.read_bytes()
    if raw[:4] != ZIP_MAGIC:
        raise ContainerError(f"container.open: not a ZIP container (bad magic {raw[:4]!r}): {path}")

    try:
        zip_file = zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise ContainerError(f"container.open: invalid ZIP structure: {path}") from exc

    # Structural validity check (mirrors ZipFile.testzip() on observed samples).
    bad = zip_file.testzip()
    if bad is not None:
        raise ContainerError(f"container.open: corrupt ZIP entry {bad!r} in {path}")

    names = zip_file.namelist()
    if PROJECT_XML_NAME not in names:
        raise ContainerError(f"container.open: PROJECT.XML absent from {path}")

    xml_bytes = zip_file.read(PROJECT_XML_NAME)
    metadata = parse_project_xml(xml_bytes)

    project = Project(
        title=metadata.title,
        timestamp=metadata.timestamp,
        description_text=metadata.description_text,
        keywords=metadata.keywords,
        scripts=[s.name for s in metadata.scripts],
        variants=metadata.variants,
        debug=metadata.debug,
    )
    project.set_entries(list(names))
    for name in names:
        try:
            project.store_entry_bytes(name, zip_file.read(name))
        except KeyError:
            # Opaque/binary entries that cannot be read are stored as empty.
            project.store_entry_bytes(name, b"")

    return project
