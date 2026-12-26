"""ROOT.DSN / ROOT.CDB / PROJECT.XML writer and container assembler.

Emits a :class:`~pyvsm.container.model.Project` container whose entries are
exactly the slice-5 binary framing implemented by :class:`DsnReader` and
:class:`CdbReader`, so round-trip is byte-stable for the canonical fields.
"""

from __future__ import annotations

import io
import struct
import zipfile
from xml.sax.saxutils import quoteattr

from .cdb import CdbRecord as CdbRecordModel
from .dsn import DsnReader
from .models import (
    DsnDocument,
    DsnObject,
    GraphicPrimitive,
    Junction,
    Label,
    Marker,
    NetLabel,
    OpaqueChunk,
    PlacedComponent,
    Placement,
    Project,
    SchematicModel,
    Terminal,
    Wire,
)


def _lstr(text: str) -> bytes:
    encoded = text.encode("utf-8")
    return bytes([len(encoded)]) + encoded


class SchematicWriter:
    """Serializes a :class:`SchematicModel` into a project container."""

    MAGIC = DsnReader.MAGIC
    TAIL = DsnReader.TAIL
    TITLE_LEN = DsnReader.TITLE_LEN
    SECTION = DsnReader.SECTION
    DATE_LEN_1 = DsnReader.DATE_LEN_1
    DATE_LEN_2 = DsnReader.DATE_LEN_2

    @classmethod
    def build(cls, model: SchematicModel) -> bytes:
        """Serialize ``model`` into ZIP container bytes (deflate)."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("PROJECT.XML", cls._write_project_xml(model.project))
            zf.writestr("ROOT.DSN", cls._write_dsn(model.dsn))
            zf.writestr("ROOT.CDB", cls._write_cdb(model.cdb))
            if model.graphs:
                zf.writestr("GRAPHS.DAT", b"".join(chunk.blob for chunk in model.graphs))
        return buffer.getvalue()

    @classmethod
    def _write_dsn(cls, dsn: DsnDocument) -> bytes:
        out = bytearray()
        out += cls.MAGIC
        out += cls.TAIL
        title = dsn.title.encode("utf-8")[: cls.TITLE_LEN]
        out += title + b"\x00" * (cls.TITLE_LEN - len(title))
        date_1, date_2 = (dsn.dates + ["", ""])[:2]
        out += date_1.encode("ascii")[: cls.DATE_LEN_1].ljust(cls.DATE_LEN_1, b"\x00")
        out += date_2.encode("ascii")[: cls.DATE_LEN_2].ljust(cls.DATE_LEN_2, b"\x00")
        out += cls.SECTION
        fonts = cls._font_table(dsn)
        out += struct.pack("<I", len(fonts))
        for font in fonts:
            encoded = font.encode("utf-8")
            out += bytes([len(encoded)]) + encoded
        out += struct.pack("<I", len(dsn.objects))
        for obj in dsn.objects:
            cls._write_object(out, obj, fonts)
        return bytes(out)

    @classmethod
    def _write_object(cls, out: bytearray, obj: DsnObject, fonts: list[str]) -> None:
        # The kind token leads every object so DsnReader._read_object can
        # dispatch on it; payload writers below emit only their payload.
        out += bytes([len(obj.kind)]) + obj.kind.encode("utf-8")
        if isinstance(obj, PlacedComponent):
            cls._write_component(out, obj, fonts)
        elif isinstance(obj, Wire):
            cls._write_wire(out, obj, fonts)
        elif isinstance(obj, Junction):
            cls._write_junction(out, obj, fonts)
        elif isinstance(obj, NetLabel):
            cls._write_net_label(out, obj, fonts)
        elif isinstance(obj, Terminal):
            cls._write_terminal(out, obj, fonts)
        elif isinstance(obj, GraphicPrimitive):
            cls._write_graphic(out, obj, fonts)
        elif isinstance(obj, Marker):
            cls._write_marker(out, obj, fonts)
        elif isinstance(obj, OpaqueChunk):
            out += struct.pack("<I", len(obj.blob))
            out += obj.blob
            cls._write_labels(out, obj.labels, fonts)
        else:
            out += struct.pack("<I", 0)
            cls._write_labels(out, [], fonts)

    @classmethod
    def _write_component(cls, out: bytearray, obj: PlacedComponent, fonts: list[str]) -> None:
        out += bytes([len(obj.refdes)]) + obj.refdes.encode("utf-8")
        out += bytes([len(obj.value)]) + obj.value.encode("utf-8")
        out += struct.pack("<ddd", obj.placement.x, obj.placement.y, obj.placement.rotation)
        out += bytes([len(obj.pins)])
        for pin in obj.pins:
            out += struct.pack("<H", pin.num)
            out += bytes([len(pin.name)]) + pin.name.encode("utf-8")
            out += struct.pack("<dd", pin.x, pin.y)
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_wire(cls, out: bytearray, obj: Wire, fonts: list[str]) -> None:
        out += struct.pack("<H", len(obj.vertices))
        for vertex in obj.vertices:
            out += struct.pack("<dd", vertex.x, vertex.y)
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_junction(cls, out: bytearray, obj: Junction, fonts: list[str]) -> None:
        out += struct.pack("<dd", obj.placement.x, obj.placement.y)
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_net_label(cls, out: bytearray, obj: NetLabel, fonts: list[str]) -> None:
        out += bytes([len(obj.name)]) + obj.name.encode("utf-8")
        out += struct.pack("<dd", obj.placement.x, obj.placement.y)
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_terminal(cls, out: bytearray, obj: Terminal, fonts: list[str]) -> None:
        out += bytes([len(obj.name)]) + obj.name.encode("utf-8")
        out += struct.pack("<dd", obj.placement.x, obj.placement.y)
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_graphic(cls, out: bytearray, obj: GraphicPrimitive, fonts: list[str]) -> None:
        out += struct.pack("<I", len(obj.blob))
        out += obj.blob
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_marker(cls, out: bytearray, obj: Marker, fonts: list[str]) -> None:
        out += bytes([len(obj.label)]) + obj.label.encode("utf-8")
        out += bytes.fromhex(obj.guid)
        placement = obj.placement or Placement(0.0, 0.0)
        out += struct.pack("<dd", placement.x, placement.y)
        cls._write_labels(out, obj.labels, fonts)

    @classmethod
    def _write_labels(cls, out: bytearray, labels: list[Label], fonts: list[str]) -> None:
        out += bytes([len(labels)])
        for label in labels:
            encoded = label.text.encode("utf-8")
            out += bytes([len(encoded)]) + encoded
            font_encoded = label.font.encode("utf-8")
            out += bytes([len(font_encoded)]) + font_encoded
            out += struct.pack("<dd", label.anchor.x, label.anchor.y)

    @classmethod
    def _font_table(cls, dsn: DsnDocument) -> list[str]:
        fonts = ["Default Font"]
        for obj in dsn.objects:
            for label in obj.labels:
                if label.font not in fonts:
                    fonts.append(label.font)
        return fonts

    @classmethod
    def _write_cdb(cls, records: list[CdbRecordModel]) -> bytes:
        out = bytearray()
        for record in records:
            body = bytearray()
            body += _lstr(record.refdes)
            body += _lstr(record.type)
            body += _lstr(record.value)
            body += bytes([len(record.properties)])
            for key, val in record.properties.items():
                body += _lstr(key)
                body += _lstr(val)
            body += bytes([len(record.pins)])
            for pin in record.pins:
                body += _lstr(pin)
            out += struct.pack("<I", len(body))
            out += body
        return bytes(out)

    @classmethod
    def _write_project_xml(cls, project: Project) -> bytes:
        lines = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            f"<PROJECT TITLE={quoteattr(project.title)}>",
            (
                f'  <TIMESTAMP FILEVER="{project.timestamp.filever}" '
                f'MODIFIED="{project.timestamp.modified}" '
                f'CREATED="{project.timestamp.created}" '
                f'RELEASE="{project.timestamp.release}"/>'
            ),
            "  <DESCRIPTION>",
            f"    <TEXT>{project.description_text}</TEXT>",
            "    <KEYWORDS>",
        ]
        for keyword in project.keywords:
            lines.append(f"      <STRING>{keyword}</STRING>")
        lines += ["    </KEYWORDS>", "  </DESCRIPTION>", "  <VARIANTS/>", "  <DEBUG>"]
        for key, value in project.debug.items():
            lines.append(f"    <{key}>{value}</{key}>")
        lines += ["  </DEBUG>", "  <SCRIPTS>"]
        for script in project.scripts:
            lines.append(f"    <STRING>{script}</STRING>")
        lines += ["  </SCRIPTS>", "</PROJECT>"]
        return ("\n".join(lines) + "\n").encode("utf-8")
