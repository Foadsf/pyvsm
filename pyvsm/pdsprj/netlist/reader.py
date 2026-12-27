"""Netlist extraction from a project container.

When a container carries ``ROOT.DSN``/``ROOT.CDB`` entries, the slice-5
readers (specs/06_SLICE5_SCHEMATIC_AND_LIBRARY_FORMATS.md) parse them and the
netlist is compiled through :class:`pyvsm.schematic.SchematicNetlistReader`.
Malformed entries fall back to an empty opaque netlist so the pipeline stays
alive; direct reader calls still raise :class:`pyvsm.schematic.FormatError`.
Synthetic fixtures build graphs directly via :mod:`pyvsm.netlist.graph`.
"""

from __future__ import annotations

from ..container import Project
from .graph import Component, Net, Netlist

OPAQUE_ENTRIES = ("ROOT.DSN", "ROOT.CDB", "GRAPHS.DAT")


def _read_entry(container: Project, name: str) -> bytes | None:
    try:
        return container.read_entry(name)
    except KeyError:
        return None


def extract(container: Project) -> Netlist:
    """Extract a netlist from ``container``.

    Parses ROOT.DSN + ROOT.CDB via the slice-5 readers when present. Any
    malformed entry or topology violation falls back to an empty netlist with
    ``source="opaque"`` rather than aborting the pipeline.
    """
    dsn_bytes = _read_entry(container, "ROOT.DSN")
    cdb_bytes = _read_entry(container, "ROOT.CDB")
    if dsn_bytes is None and cdb_bytes is None:
        return Netlist(components=[], nets=[], source="opaque")
    try:
        from ..schematic import CdbReader, DsnReader, SchematicNetlistReader

        dsn = DsnReader.read(dsn_bytes) if dsn_bytes is not None else None
        cdb = CdbReader.read(cdb_bytes) if cdb_bytes is not None else []
        if dsn is None:
            return Netlist(components=[], nets=[], source="opaque")
        return SchematicNetlistReader.build(dsn, cdb)
    except Exception:
        return Netlist(components=[], nets=[], source="opaque")


def extract_from_fixture(components: list[Component], nets: list[Net]) -> Netlist:
    """Build a netlist from synthetic fixture data (test authors only)."""
    return Netlist(components=components, nets=nets, source="synthetic")
