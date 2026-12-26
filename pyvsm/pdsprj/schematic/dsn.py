"""ROOT.DSN binary reader.

Clean-room layout convention (all fixtures synthetic; no proprietary format
claims, format structure deferred to M6 for anything beyond this skeleton):

    magic       b"ISIS SCHEMATIC FILE"   (19 bytes)
    tail        0x1a 0x00
    title       64 bytes, UTF-8, NUL padded
    date stamp 1  11 bytes ASCII "DD-Mon-YY"
    date stamp 2  10 bytes ASCII "MM/DD/YY"
    section     b"DESIGN CONFIGURATION DATA"
    font table  u32 count LE; per font: u8 length + UTF-8 bytes
    object stream  u32 count LE; per object:
                      u8 kind length + kind bytes
                      kind-specific payload
                      u8 label count; per label:
                          u8 text length + text
                          u8 font length + font
                          f64 LE anchor x, f64 LE anchor y

Payloads (coordinates and offsets are little-endian doubles):

    COMPONENT:  u8 refdes length + refdes
                u8 value length + value
                f64 x, f64 y, f64 rotation
                u8 pin count; per pin: u16 num, u8 name length + name,
                                         f64 offset x, f64 offset y
    WIRE:       u16 vertex count; per vertex f64 x, f64 y
    JUNCTION:   f64 x, f64 y
    NETLABEL:   u8 name length + name, f64 x, f64 y
    TERMINAL:   u8 name length + name, f64 x, f64 y
    GRAPHIC:    u32 blob length + blob
    $MKR*:      u8 label length + label; 16 raw GUID bytes;
                f64 origin x, f64 origin y

All integers little-endian. Unknown kind tokens are preserved as opaque
chunks (u32 blob length + blob) so forward compatibility is lossless.
"""

from __future__ import annotations

import struct

from .errors import FormatError
from .models import (
    DsnDocument,
    DsnObject,
    GraphicPrimitive,
    Junction,
    Label,
    Marker,
    NetLabel,
    OpaqueChunk,
    PinDef,
    PlacedComponent,
    Placement,
    Terminal,
    Wire,
)

__all__ = [
    "DsnDocument",
    "DsnReader",
    "GraphicPrimitive",
    "Junction",
    "Marker",
    "NetLabel",
    "OpaqueChunk",
    "PlacedComponent",
    "Terminal",
    "Wire",
]


class _Cursor:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self._pos + n > len(self._data):
            raise FormatError("dsn.read: unexpected end of ROOT.DSN data")
        chunk = self._data[self._pos : self._pos + n]
        self._pos += n
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int(struct.unpack("<H", self.take(2))[0])

    def u32(self) -> int:
        return int(struct.unpack("<I", self.take(4))[0])

    def f64(self) -> float:
        return float(struct.unpack("<d", self.take(8))[0])

    def string(self) -> str:
        length = self.u8()
        return self.take(length).decode("utf-8")


class DsnReader:
    MAGIC = b"ISIS SCHEMATIC FILE"
    TAIL = b"\x1a\x00"
    TITLE_LEN = 64
    SECTION = b"DESIGN CONFIGURATION DATA"
    DATE_LEN_1 = 11
    DATE_LEN_2 = 10

    @classmethod
    def read(cls, data: bytes) -> DsnDocument:
        """Parse ``ROOT.DSN`` bytes into a :class:`~pyvsm.schematic.DsnDocument`.

        Raises :class:`FormatError` on bad magic, truncated header fields, or
        any truncation inside the object stream.
        """
        cur = _Cursor(data)
        if cur.take(len(cls.MAGIC)) != cls.MAGIC:
            raise FormatError("dsn.read: bad ROOT.DSN magic")
        if cur.take(len(cls.TAIL)) != cls.TAIL:
            raise FormatError("dsn.read: bad ROOT.DSN header tail")
        title_raw = cur.take(cls.TITLE_LEN)
        title = title_raw.split(b"\x00", 1)[0].decode("utf-8")
        date_1 = cur.take(cls.DATE_LEN_1).decode("ascii").rstrip("\x00")
        date_2 = cur.take(cls.DATE_LEN_2).decode("ascii").rstrip("\x00")
        section = cur.take(len(cls.SECTION))
        if section != cls.SECTION:
            raise FormatError("dsn.read: missing DESIGN CONFIGURATION DATA section")
        font_count = cur.u32()
        fonts = [cur.string() for _ in range(font_count)]
        object_count = cur.u32()
        objects: list[DsnObject] = []
        for _ in range(object_count):
            objects.append(cls._read_object(cur, fonts))
        markers: list[Marker] = []
        graphs: list[OpaqueChunk] = []
        labels: list[Label] = []
        for obj in objects:
            if isinstance(obj, Marker):
                markers.append(obj)
            elif isinstance(obj, OpaqueChunk) and obj.kind == "GRAPH":
                graphs.append(obj)
        return DsnDocument(
            magic=cls.MAGIC.decode("ascii"),
            title=title,
            dates=[date_1, date_2],
            objects=objects,
            labels=labels,
            markers=markers,
            graphs=graphs,
        )

    @classmethod
    def _read_object(cls, cur: _Cursor, fonts: list[str]) -> DsnObject:
        kind = cur.string()
        if kind == "COMPONENT":
            return cls._read_component(cur, fonts)
        if kind == "WIRE":
            return cls._read_wire(cur, fonts)
        if kind == "JUNCTION":
            return cls._read_junction(cur, fonts)
        if kind == "NETLABEL":
            return cls._read_net_label(cur, fonts)
        if kind == "TERMINAL":
            return cls._read_terminal(cur, fonts)
        if kind == "GRAPHIC":
            return cls._read_graphic(cur, fonts)
        if kind.startswith("$MKR"):
            return cls._read_marker(cur, fonts)
        # Unknown token: preserved as an opaque chunk (record-internal layout
        # deferred to M6; convention: u32 length + blob).
        blob_len = cur.u32()
        return OpaqueChunk(kind=kind, blob=cur.take(blob_len), labels=cls._read_labels(cur, fonts))

    @classmethod
    def _read_component(cls, cur: _Cursor, fonts: list[str]) -> PlacedComponent:
        refdes = cur.string()
        value = cur.string()
        placement = Placement(cur.f64(), cur.f64(), cur.f64())
        pin_count = cur.u8()
        pins = [PinDef(cur.u16(), cur.string(), cur.f64(), cur.f64()) for _ in range(pin_count)]
        return PlacedComponent(
            refdes=refdes,
            value=value,
            placement=placement,
            pins=pins,
            labels=cls._read_labels(cur, fonts),
        )

    @classmethod
    def _read_wire(cls, cur: _Cursor, fonts: list[str]) -> Wire:
        vertex_count = cur.u16()
        vertices = [Placement(cur.f64(), cur.f64()) for _ in range(vertex_count)]
        return Wire(vertices=vertices, labels=cls._read_labels(cur, fonts))

    @classmethod
    def _read_junction(cls, cur: _Cursor, fonts: list[str]) -> Junction:
        return Junction(
            placement=Placement(cur.f64(), cur.f64()),
            labels=cls._read_labels(cur, fonts),
        )

    @classmethod
    def _read_net_label(cls, cur: _Cursor, fonts: list[str]) -> NetLabel:
        return NetLabel(
            name=cur.string(),
            placement=Placement(cur.f64(), cur.f64()),
            labels=cls._read_labels(cur, fonts),
        )

    @classmethod
    def _read_terminal(cls, cur: _Cursor, fonts: list[str]) -> Terminal:
        return Terminal(
            name=cur.string(),
            placement=Placement(cur.f64(), cur.f64()),
            labels=cls._read_labels(cur, fonts),
        )

    @classmethod
    def _read_graphic(cls, cur: _Cursor, fonts: list[str]) -> GraphicPrimitive:
        return GraphicPrimitive(blob=cur.take(cur.u32()), labels=cls._read_labels(cur, fonts))

    @classmethod
    def _read_marker(cls, cur: _Cursor, fonts: list[str]) -> Marker:
        return Marker(
            kind="$MKR*",
            label=cur.string(),
            guid=cur.take(16).hex(),
            placement=Placement(cur.f64(), cur.f64()),
            labels=cls._read_labels(cur, fonts),
        )

    @classmethod
    def _read_labels(cls, cur: _Cursor, fonts: list[str]) -> list[Label]:
        labels: list[Label] = []
        for _ in range(cur.u8()):
            text = cur.string()
            font = cur.string()
            if font not in fonts:
                font = "Default Font"
            anchor = Placement(cur.f64(), cur.f64())
            labels.append(Label(text=text, font=font, anchor=anchor))
        return labels
