"""What the server may touch: files inside one folder, and circuits that carry no program code."""

from __future__ import annotations

import os
from pathlib import Path
import re

from ..model import SPECS, CircuitGraph, ComponentKind as K


class Refused(ValueError):
    """The request is not allowed; the message says why."""


class Workspace:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(os.path.realpath(root))
        if not self.root.is_dir():
            raise Refused(f"the workspace {root} is not a folder")

    def resolve(self, path: str | Path, base: Path | None = None) -> Path:
        """The real location of a path; links are followed before the check."""
        text = str(path).strip()
        if not text or "\0" in text:
            raise Refused("empty or invalid path")
        # A network path is refused before anything looks at it: Windows would log on to the other computer.
        # Either slash separates there, also mixed.
        if text.replace("/", "\\").startswith("\\\\") and not str(self.root).startswith("\\\\"):
            raise Refused(f"{text}: network paths are outside of the workspace")
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = (base or self.root) / candidate
        real = Path(os.path.realpath(candidate))
        inside, root = os.path.normcase(str(real)), os.path.normcase(str(self.root))
        if inside != root and not inside.startswith(root.rstrip(os.sep) + os.sep):
            raise Refused(f"{text}: outside of the workspace {self.root}")
        return real

    def relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def confine_files(self, circuit: CircuitGraph, base: Path) -> None:
        """Make every file parameter of the circuit absolute; refuse those that leave the workspace."""
        for comp in circuit.components.values():
            for spec in SPECS[comp.kind].params:
                value = str(comp.params.get(spec.name, "")).strip() if spec.kind == "file" else ""
                if value:
                    try:
                        comp.params[spec.name] = str(self.resolve(value, base))
                    except Refused as exc:
                        raise Refused(f"{comp.ref}.{spec.name}: {exc}") from None


# ngspice runs commands from a netlist (".control", "*#"), includes files, and some code models start
# programs or read files. A deck may only hold plain circuit lines.
_DIRECTIVES = {".model", ".subckt", ".ends", ".param", ".func", ".global", ".end", ".ic", ".options", ".tran",
               ".temp", ".nodeset"}
_FILE_MODELS = re.compile(r"\b(filesource|d_source|d_state|d_process|d_cosim|table2d|table3d|xfer)\b")
_FILE_ARGUMENT = re.compile(r"file\s*=")


def unsafe_deck_line(deck: str) -> str:
    """The first line of a SPICE deck that could do more than describe a circuit, or an empty string."""
    joined: list[str] = []
    for line in deck.splitlines():                  # as the engines split it, also at unusual line breaks
        text = line.strip()
        if text.lower().startswith(("*#", "*ng_")):
            return text
        if text.startswith("*") or not text:        # a comment may stand between a line and its continuation
            continue
        if text.startswith("+") and joined:
            joined[-1] += " " + text[1:]
        else:
            joined.append(text)
    for line in joined:
        lower = line.lower()
        if lower.startswith("."):
            if lower.split()[0] not in _DIRECTIVES or (lower.startswith(".model") and _FILE_MODELS.search(lower)) \
                    or _FILE_ARGUMENT.search(lower):
                return line
        elif not lower[0].isalpha() or _FILE_ARGUMENT.search(lower):
            return line
    return ""


def check_code(circuit: CircuitGraph, allow_scripts: bool) -> None:
    """Refuse to simulate a circuit that carries program code. Call after `confine_files`."""
    if allow_scripts:
        return
    for comp in circuit.components.values():
        if comp.kind == K.PYBOARD:
            raise Refused(f"{comp.ref} runs Python code; the server was started without --allow-scripts")
    from ..engine.analysis import check_compiles
    line = unsafe_deck_line(check_compiles(circuit))
    if line:
        raise Refused(f"the SPICE text of this circuit holds a command ({line[:80]!r}); "
                      "the server was started without --allow-scripts")


__all__ = ["Refused", "Workspace", "check_code", "unsafe_deck_line"]
