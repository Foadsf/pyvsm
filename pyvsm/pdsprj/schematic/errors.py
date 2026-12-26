"""Error types for the Slice 5 schematic and library formats.

All errors derive from :class:`SchematicError`, which itself derives from
:class:`~pyvsm.errors.PyvsmError` so the slice fits the project-wide
error hierarchy.
"""

from __future__ import annotations

from ..errors import PyvsmError


class SchematicError(PyvsmError):
    """Base error for all Slice 5 schematic/library failures."""


class FormatError(SchematicError):
    """Malformed binary entry: bad magic, truncation, bad length prefix."""


class NetlistError(SchematicError):
    """Raised when a compiled schematic netlist fails topology validation.

    Triggers: dangling pin, orphan net, duplicate component/net id, circular
    connection references. Maps to exit code 1.
    """
