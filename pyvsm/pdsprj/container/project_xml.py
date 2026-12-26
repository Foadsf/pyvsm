"""Pure PROJECT.XML parser for the observed schema excerpt.

Tolerant of unknown elements and attributes (U-006 convention). Only the
known subset is parsed; everything else is ignored without exception.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .model import ScriptEntry, Timestamp


class ProjectMetadata:
    """Parsed PROJECT.XML metadata (pure, container-independent)."""

    def __init__(
        self,
        title: str,
        timestamp: Timestamp,
        description_text: str,
        keywords: list[str],
        scripts: list[ScriptEntry],
        variants: list[str],
        debug: dict[str, str],
    ) -> None:
        self.title = title
        self.timestamp = timestamp
        self.description_text = description_text
        self.keywords = keywords
        self.scripts = scripts
        self.variants = variants
        self.debug = debug


def _int_attr(element: ET.Element, name: str) -> int:
    value = element.get(name)
    if value is None:
        return 0
    try:
        return int(value)
    except ValueError:
        return 0


def _text_of(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return "".join(element.itertext())


def parse(xml_bytes: bytes) -> ProjectMetadata:
    """Parse PROJECT.XML bytes into :class:`ProjectMetadata`.

    Unknown elements/attributes are ignored. ``title`` is required on the
    root ``<PROJECT>`` element (empty string allowed).
    """
    root = ET.fromstring(xml_bytes)

    title = root.get("TITLE", "")

    timestamp = Timestamp(0, 0, 0, 0)
    description_text = ""
    keywords: list[str] = []
    scripts: list[ScriptEntry] = []
    variants: list[str] = []
    debug: dict[str, str] = {}

    for child in root:
        tag = child.tag
        if tag == "TIMESTAMP":
            timestamp = Timestamp(
                filever=_int_attr(child, "FILEVER"),
                modified=_int_attr(child, "MODIFIED"),
                created=_int_attr(child, "CREATED"),
                release=_int_attr(child, "RELEASE"),
            )
        elif tag == "DESCRIPTION":
            text_el = child.find("TEXT")
            description_text = _text_of(text_el)
            keywords_el = child.find("KEYWORDS")
            if keywords_el is not None:
                seen: set[str] = set()
                for string_el in keywords_el.findall("STRING"):
                    value = string_el.text or ""
                    if value not in seen:
                        seen.add(value)
                        keywords.append(value)
        elif tag == "VARIANTS":
            variants = []
        elif tag == "DEBUG":
            debug = dict(child.attrib)
        elif tag == "SCRIPTS":
            for string_el in child.findall("STRING"):
                scripts.append(ScriptEntry(string_el.text or ""))
        # Unknown elements are silently ignored (U-006).

    return ProjectMetadata(
        title=title,
        timestamp=timestamp,
        description_text=description_text,
        keywords=keywords,
        scripts=scripts,
        variants=variants,
        debug=debug,
    )


def parse_project_xml(xml_bytes: bytes) -> ProjectMetadata:
    """Public alias for :func:`parse` (keeps the container namespace stable)."""
    return parse(xml_bytes)
