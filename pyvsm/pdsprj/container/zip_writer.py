"""Round-trip ZIP writer for :class:`~container.model.Project`.

Produces a ZIP that :func:`container.open` re-reads with equal metadata
(byte-identical output is not required; metadata equality is).
"""

from __future__ import annotations

import io
import os
import zipfile
from typing import cast
from xml.dom import minidom
from xml.etree.ElementTree import Element, SubElement, tostring

from ..container import PROJECT_XML_NAME
from ..errors import ContainerError
from .model import Project


def _build_project_xml(project: Project) -> bytes:
    root = Element("PROJECT", {"TITLE": project.title})
    SubElement(
        root,
        "TIMESTAMP",
        {
            "FILEVER": str(project.timestamp.filever),
            "MODIFIED": str(project.timestamp.modified),
            "CREATED": str(project.timestamp.created),
            "RELEASE": str(project.timestamp.release),
        },
    )
    description = SubElement(root, "DESCRIPTION")
    SubElement(description, "TEXT")
    keywords = SubElement(description, "KEYWORDS")
    for keyword in project.keywords:
        SubElement(keywords, "STRING").text = keyword
    SubElement(root, "VARIANTS")
    debug = SubElement(root, "DEBUG")
    for key, value in project.debug.items():
        debug.set(key, str(value))
    scripts = SubElement(root, "SCRIPTS")
    for script in project.scripts:
        SubElement(scripts, "STRING").text = script

    rough = tostring(root, encoding="utf-8")
    reparsed = minidom.parseString(rough)
    return reparsed.toprettyxml(encoding="utf-8")


def _iter_non_project_entries(project: Project) -> list[str]:
    entries = list(project.entry_names())
    if PROJECT_XML_NAME not in entries:
        entries = [PROJECT_XML_NAME] + entries
    return [name for name in entries if name != PROJECT_XML_NAME]


def _read_opaque(project: Project, name: str) -> bytes:
    try:
        return project.read_entry(name)
    except KeyError:
        return b""


def write_project(project: Project, path: str | bytes | io.BufferedIOBase) -> None:
    """Write ``project`` to a ZIP container at ``path``."""
    xml_bytes = _build_project_xml(project)

    try:
        if isinstance(path, (str, bytes)):
            with zipfile.ZipFile(
                cast("str | os.PathLike[str]", path), "w", zipfile.ZIP_DEFLATED
            ) as zip_file:
                zip_file.writestr(PROJECT_XML_NAME, xml_bytes)
                for name in _iter_non_project_entries(project):
                    zip_file.writestr(name, _read_opaque(project, name))
        else:
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zip_file:
                zip_file.writestr(PROJECT_XML_NAME, xml_bytes)
                for name in _iter_non_project_entries(project):
                    zip_file.writestr(name, _read_opaque(project, name))
    except (OSError, zipfile.BadZipFile) as exc:
        raise ContainerError(f"zip_writer.write_project: failed to write ZIP: {exc}") from exc
