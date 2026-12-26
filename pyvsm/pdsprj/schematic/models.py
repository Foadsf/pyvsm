"""Data models for the Slice 5 schematic and library formats.

These models are authored clean-room from the spec bundle (synthetic
fixtures only). They are designed so a future PySide6 canvas (M4) can render
them directly: every placed object carries a :class:`Placement`, every label
carries a font reference and an anchor, and pin offsets live on the symbol so
rotation/mirroring can be applied generically.
"""

from __future__ import annotations

from typing import Literal

from ..container.model import Project

__all__ = [
    "Placement",
    "Label",
    "PinDef",
    "Marker",
    "DsnObject",
    "PlacedComponent",
    "Wire",
    "Junction",
    "NetLabel",
    "Terminal",
    "GraphicPrimitive",
    "OpaqueChunk",
    "DsnDocument",
    "SchematicDocument",
    "Sheet",
    "SymbolDef",
    "CdbRecord",
    "LibHeader",
    "SchematicModel",
    "Project",
]


class Placement:
    """Geometric placement of a placed object.

    ``x`` and ``y`` are canonical float units (reader normalizes,
    writer emits little-endian doubles so round-trip preserves them exactly).
    ``rotation`` is an opaque double preserved as-is; ``mirror`` flips the pin
    offsets across the Y axis before rotation is applied.
    """

    def __init__(self, x: float, y: float, rotation: float = 0.0, mirror: bool = False) -> None:
        self.x = x
        self.y = y
        self.rotation = rotation
        self.mirror = mirror

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Placement):
            return NotImplemented
        return (
            self.x == other.x
            and self.y == other.y
            and self.rotation == other.rotation
            and self.mirror == other.mirror
        )

    def __repr__(self) -> str:
        return (
            f"Placement(x={self.x!r}, y={self.y!r}, "
            f"rotation={self.rotation!r}, mirror={self.mirror!r})"
        )


class Label:
    """A text label: {string, font reference, anchor point}."""

    def __init__(self, text: str, font: str, anchor: Placement) -> None:
        self.text = text
        self.font = font
        self.anchor = anchor

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Label):
            return NotImplemented
        return self.text == other.text and self.font == other.font and self.anchor == other.anchor

    def __repr__(self) -> str:
        return f"Label(text={self.text!r}, font={self.font!r}, anchor={self.anchor!r})"


class PinDef:
    """A symbol pin: number, name, and offset from the component placement."""

    def __init__(self, num: int, name: str, x: float, y: float) -> None:
        self.num = num
        self.name = name
        self.x = x
        self.y = y

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PinDef):
            return NotImplemented
        return (
            self.num == other.num
            and self.name == other.name
            and self.x == other.x
            and self.y == other.y
        )

    def __repr__(self) -> str:
        return f"PinDef(num={self.num!r}, name={self.name!r}, x={self.x!r}, y={self.y!r})"


class DsnObject:
    """Base class for objects in the ROOT.DSN object token stream."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.labels: list[Label] = []

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DsnObject):
            return NotImplemented
        return self.kind == other.kind and type(self) is type(other)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(kind={self.kind!r})"


class Marker(DsnObject):
    """A ``$MKR*`` subcircuit/sheet boundary marker with a 128-bit GUID.

    ``guid`` is the 32-hex-digit string of the marker's 128-bit GUID.
    """

    def __init__(
        self,
        kind: str,
        label: str,
        guid: str,
        placement: Placement | None = None,
        decrement: str = "",
        device_ref: str = "",
        device_value: str = "",
        grid: str = "",
        bus_node: str = "",
        labels: list[Label] | None = None,
    ) -> None:
        super().__init__(kind)
        self.label = label
        self.guid = guid
        self.placement = placement
        self.decrement = decrement
        self.device_ref = device_ref
        self.device_value = device_value
        self.grid = grid
        self.bus_node = bus_node
        self.labels = list(labels or [])

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Marker):
            return NotImplemented
        return super().__eq__(other) and (
            self.label == other.label
            and self.guid == other.guid
            and self.placement == other.placement
            and self.decrement == other.decrement
            and self.device_ref == other.device_ref
            and self.device_value == other.device_value
            and self.grid == other.grid
            and self.bus_node == other.bus_node
            and self.labels == other.labels
        )

    def __repr__(self) -> str:
        return f"Marker(kind={self.kind!r}, label={self.label!r}, guid={self.guid!r})"


class PlacedComponent(DsnObject):
    """A placed component instance: refdes, value, placement, pins, labels."""

    def __init__(
        self,
        refdes: str,
        value: str,
        placement: Placement,
        pins: list[PinDef],
        labels: list[Label],
    ) -> None:
        super().__init__("COMPONENT")
        self.refdes = refdes
        self.value = value
        self.placement = placement
        self.pins = list(pins)
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, PlacedComponent):
            return NotImplemented
        return super().__eq__(other) and (
            self.refdes == other.refdes
            and self.value == other.value
            and self.placement == other.placement
            and self.pins == other.pins
            and self.labels == other.labels
        )

    def __repr__(self) -> str:
        return (
            f"PlacedComponent(refdes={self.refdes!r}, value={self.value!r}, "
            f"placement={self.placement!r}, pins={self.pins!r})"
        )


class Wire(DsnObject):
    """A wire: polyline vertex list of double coordinates."""

    def __init__(self, vertices: list[Placement], labels: list[Label]) -> None:
        super().__init__("WIRE")
        self.vertices = list(vertices)
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Wire):
            return NotImplemented
        return (
            super().__eq__(other)
            and self.vertices == other.vertices
            and self.labels == other.labels
        )

    def __repr__(self) -> str:
        return f"Wire(vertices={self.vertices!r})"


class Junction(DsnObject):
    """A junction dot: a zero-length wire join at a shared vertex."""

    def __init__(self, placement: Placement, labels: list[Label]) -> None:
        super().__init__("JUNCTION")
        self.placement = placement
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Junction):
            return NotImplemented
        return (
            super().__eq__(other)
            and self.placement == other.placement
            and self.labels == other.labels
        )

    def __repr__(self) -> str:
        return f"Junction(placement={self.placement!r})"


class NetLabel(DsnObject):
    """A terminal label attaching a net name to an anchor point."""

    def __init__(self, name: str, placement: Placement, labels: list[Label]) -> None:
        super().__init__("NETLABEL")
        self.name = name
        self.placement = placement
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, NetLabel):
            return NotImplemented
        return (
            super().__eq__(other)
            and self.name == other.name
            and self.placement == other.placement
            and self.labels == other.labels
        )

    def __repr__(self) -> str:
        return f"NetLabel(name={self.name!r}, placement={self.placement!r})"


class Terminal(DsnObject):
    """A placed terminal object carrying a name."""

    def __init__(self, name: str, placement: Placement, labels: list[Label]) -> None:
        super().__init__("TERMINAL")
        self.name = name
        self.placement = placement
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Terminal):
            return NotImplemented
        return (
            super().__eq__(other)
            and self.name == other.name
            and self.placement == other.placement
            and self.labels == other.labels
        )

    def __repr__(self) -> str:
        return f"Terminal(name={self.name!r}, placement={self.placement!r})"


class GraphicPrimitive(DsnObject):
    """Pure 2D graphic: carried through round-trip as an opaque graphic blob."""

    def __init__(self, blob: bytes, labels: list[Label]) -> None:
        super().__init__("GRAPHIC")
        self.blob = bytes(blob)
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, GraphicPrimitive):
            return NotImplemented
        return super().__eq__(other) and self.blob == other.blob and self.labels == other.labels

    def __repr__(self) -> str:
        return f"GraphicPrimitive(blob={len(self.blob)} bytes)"


class OpaqueChunk(DsnObject):
    """An unknown/unsupported chunk preserved byte-for-byte across round-trip."""

    def __init__(self, kind: str, blob: bytes, labels: list[Label]) -> None:
        super().__init__(kind)
        self.blob = bytes(blob)
        self.labels = list(labels)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, OpaqueChunk):
            return NotImplemented
        return super().__eq__(other) and self.blob == other.blob and self.labels == other.labels

    def __repr__(self) -> str:
        return f"OpaqueChunk(kind={self.kind!r}, blob={len(self.blob)} bytes)"


class DsnDocument:
    """Parsed ``ROOT.DSN`` document.

    Attributes mirror the observed skeleton: magic, 64-byte zero-padded
    title, date stamps, font-derived labels, placed objects, markers, and
    graph traces (opaque, structure deferred to M6).
    """

    def __init__(
        self,
        magic: str,
        title: str,
        dates: list[str],
        objects: list[DsnObject],
        labels: list[Label],
        markers: list[Marker],
        graphs: list[OpaqueChunk],
    ) -> None:
        self.magic = magic
        self.title = title
        self.dates = list(dates)
        self.objects = list(objects)
        self.labels = list(labels)
        self.markers = list(markers)
        self.graphs = list(graphs)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DsnDocument):
            return NotImplemented
        return (
            self.magic == other.magic
            and self.title == other.title
            and self.dates == other.dates
            and self.objects == other.objects
            and self.labels == other.labels
            and self.markers == other.markers
            and self.graphs == other.graphs
        )

    def __repr__(self) -> str:
        return (
            f"DsnDocument(magic={self.magic!r}, title={self.title!r}, "
            f"objects={len(self.objects)}, markers={len(self.markers)})"
        )


# Alias for the data-model naming used in the slice-5 task description.
SchematicDocument = DsnDocument


class Sheet:
    """Canvas-facing sheet: a named collection of placed objects."""

    def __init__(self, name: str, objects: list[DsnObject], placement: Placement) -> None:
        self.name = name
        self.objects = list(objects)
        self.placement = placement

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Sheet):
            return NotImplemented
        return (
            self.name == other.name
            and self.objects == other.objects
            and self.placement == other.placement
        )

    def __repr__(self) -> str:
        return f"Sheet(name={self.name!r}, objects={len(self.objects)})"


class SymbolDef:
    """Canvas-facing symbol definition: named pin layout plus graphics."""

    def __init__(self, name: str, pins: list[PinDef], graphics: list[GraphicPrimitive]) -> None:
        self.name = name
        self.pins = list(pins)
        self.graphics = list(graphics)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SymbolDef):
            return NotImplemented
        return (
            self.name == other.name and self.pins == other.pins and self.graphics == other.graphics
        )

    def __repr__(self) -> str:
        return f"SymbolDef(name={self.name!r}, pins={len(self.pins)})"


class CdbRecord:
    """A length-prefixed ``ROOT.CDB`` record."""

    def __init__(
        self,
        refdes: str,
        type: str,
        value: str,
        properties: dict[str, str],
        pins: list[str],
    ) -> None:
        self.refdes = refdes
        self.type = type
        self.value = value
        self.properties = dict(properties)
        self.pins = list(pins)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CdbRecord):
            return NotImplemented
        return (
            self.refdes == other.refdes
            and self.type == other.type
            and self.value == other.value
            and self.properties == other.properties
            and self.pins == other.pins
        )

    def __repr__(self) -> str:
        return (
            f"CdbRecord(refdes={self.refdes!r}, type={self.type!r}, "
            f"value={self.value!r}, properties={self.properties!r}, pins={self.pins!r})"
        )


class LibHeader:
    """Parsed ``.LIB`` header: library kind plus the 32-byte u32 counts."""

    def __init__(self, kind: Literal["DEVICE", "PACKAGE"], counts: list[int]) -> None:
        self.kind = kind
        self.counts = list(counts)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, LibHeader):
            return NotImplemented
        return self.kind == other.kind and self.counts == other.counts

    def __repr__(self) -> str:
        return f"LibHeader(kind={self.kind!r}, counts={self.counts!r})"


class SchematicModel:
    """In-memory model handed to :class:`SchematicWriter`.

    Aggregates the container project metadata, the parsed DSN document, the
    CDB records, and optional graph blobs into one round-trippable unit.
    """

    def __init__(
        self,
        project: Project,
        dsn: DsnDocument,
        cdb: list[CdbRecord],
        graphs: list[OpaqueChunk] | None = None,
    ) -> None:
        self.project = project
        self.dsn = dsn
        self.cdb = list(cdb)
        self.graphs = list(graphs or [])

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SchematicModel):
            return NotImplemented
        return (
            self.project == other.project
            and self.dsn == other.dsn
            and self.cdb == other.cdb
            and self.graphs == other.graphs
        )

    def __repr__(self) -> str:
        return (
            f"SchematicModel(project={self.project.title!r}, "
            f"objects={len(self.dsn.objects)}, records={len(self.cdb)})"
        )
