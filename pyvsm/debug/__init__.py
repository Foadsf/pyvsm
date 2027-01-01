"""Source-level debugging: DWARF debug information, and breakpoints of a live simulation."""

from .dwarf import DwarfError
from .mcs51_program import Mcs51Program, sidecar
from .program import Frame, Location, Program, Variable


def load_program(path, mcs51: bool = False) -> Program | Mcs51Program:
    """The debug information of a firmware file: DWARF in an ELF file, and for an 8051 the files next to a HEX file."""
    with open(path, "rb") as file:
        elf = file.read(4) == b"\x7fELF"
    return Mcs51Program(path) if mcs51 and not elf else Program(path)

__all__ = ["DwarfError", "Frame", "Location", "Mcs51Program", "Program", "Variable", "load_program", "sidecar"]
