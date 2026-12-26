"""Slice 5: clean-room schematic and library parsers (ROOT.DSN / ROOT.CDB / .LIB).

Exposes the typed data models, the binary readers, the netlist compiler, and
the writer used by :mod:`pyvsm.container` and :mod:`pyvsm.cli`.
"""

from __future__ import annotations

from .cdb import CdbReader
from .dsn import DsnReader
from .errors import FormatError, NetlistError, SchematicError
from .lib import LibReader
from .models import (
    CdbRecord,
    DsnDocument,
    GraphicPrimitive,
    Junction,
    Label,
    LibHeader,
    Marker,
    NetLabel,
    OpaqueChunk,
    PinDef,
    PlacedComponent,
    Placement,
    Project,
    SchematicDocument,
    SchematicModel,
    Sheet,
    SymbolDef,
    Terminal,
    Wire,
)
from .netlist_reader import SchematicNetlistReader, pin_absolute_position
from .writer import SchematicWriter

__all__ = [
    "CdbReader",
    "CdbRecord",
    "DsnDocument",
    "DsnReader",
    "FormatError",
    "GraphicPrimitive",
    "Junction",
    "Label",
    "LibHeader",
    "LibReader",
    "Marker",
    "NetLabel",
    "NetlistError",
    "OpaqueChunk",
    "Placement",
    "PlacedComponent",
    "PinDef",
    "Project",
    "SchematicDocument",
    "SchematicError",
    "SchematicModel",
    "SchematicNetlistReader",
    "SchematicWriter",
    "Sheet",
    "SymbolDef",
    "Terminal",
    "Wire",
    "pin_absolute_position",
]
