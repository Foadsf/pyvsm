"""What in a circuit is program code? A project from somebody else must not run it unasked. No Qt.

Three ways exist: the script of a Python part, commands in SPICE text (ngspice runs `.control` blocks, which can
start any program), and files on another computer, where Windows logs on as soon as something looks at them."""

from __future__ import annotations

import re

from ..model import CircuitGraph, ComponentKind as K

# ngspice runs commands from a netlist (".control", "*#"), includes files, and some code models start
# programs or read files. A deck may only hold plain circuit lines.
_DIRECTIVES = {".model", ".subckt", ".ends", ".param", ".func", ".global", ".end", ".ic", ".options", ".tran",
               ".temp", ".nodeset"}
_FILE_MODELS = re.compile(r"\b(filesource|d_source|d_state|d_process|d_cosim|table2d|table3d|xfer)\b")
_FILE_ARGUMENT = re.compile(r"file\s*=")


def unsafe_deck_lines(deck: str) -> list[str]:
    """The lines of a SPICE deck that could do more than describe a circuit; a `.control` block is one entry."""
    found: list[str] = []
    joined: list[str] = []
    block: list[str] | None = None
    for line in deck.splitlines():                  # as the engines split it, also at unusual line breaks
        text = line.strip()
        if block is None and text.lower().startswith(".control"):
            block = []
        if block is not None:
            block.append(text)
            if text.lower().startswith(".endc"):
                found.append("\n".join(block))
                block = None
            continue
        if text.lower().startswith(("*#", "*ng_")):
            found.append(text)
            continue
        if text.startswith("*") or not text:        # a comment may stand between a line and its continuation
            continue
        if text.startswith("+") and joined:
            joined[-1] += " " + text[1:]
        else:
            joined.append(text)
    if block:                                       # never closed: ngspice runs it all the same
        found.append("\n".join(block))
    for line in joined:
        lower = line.lower()
        if lower.startswith("."):
            if lower.split()[0] not in _DIRECTIVES or (lower.startswith(".model") and _FILE_MODELS.search(lower)) \
                    or _FILE_ARGUMENT.search(lower):
                found.append(line)
        elif not lower[0].isalpha() or _FILE_ARGUMENT.search(lower):
            found.append(line)
    return found


def unsafe_deck_line(deck: str) -> str:
    """The first line of a SPICE deck that could do more than describe a circuit, or an empty string."""
    return next(iter(unsafe_deck_lines(deck)), "")


def without_scripts(circuit: CircuitGraph) -> CircuitGraph:
    """A copy whose Python parts drive every pin low, so that writing its netlist runs no script."""
    if not any(c.kind == K.PYBOARD for c in circuit.components.values()):
        return circuit
    copy = CircuitGraph()
    copy.load_dict(circuit.to_dict())
    for comp in copy.components.values():
        if comp.kind == K.PYBOARD:
            comp.params["pins_mask"] = "0"
    return copy


def network_files(project: dict) -> list[str]:
    """What the data of a project names on other computers, also on its further sheets. Nothing is opened to find out."""
    found = []
    sheets = [project, *(s.get("circuit", s) for s in project.get("sheets", []) if isinstance(s, dict))]
    for sheet in sheets:
        for comp in sheet.get("components", []):
            for value in comp.get("params", {}).values():
                if isinstance(value, str) and value.strip().replace("/", "\\").startswith("\\\\"):
                    found.append(value.strip())
    return found


def program_code(circuit: CircuitGraph) -> dict[str, str]:
    """Every piece of program code in the circuit, with a short description for a question to the user."""
    code = {str(c.params.get("script", "")): f"{c.ref}: Python script" for c in circuit.components.values()
            if c.kind == K.PYBOARD}
    from .analysis import check_compiles
    try:
        text = check_compiles(circuit)
    except Exception:                               # an unfinished circuit; what stands in it can still be judged
        text = "\n".join(str(c.params.get(key, "")).replace("\\n", "\n") for c in circuit.components.values()
                         if c.kind == K.SPICE_SUBCKT for key in ("definition", "subckt_name"))
    # The models of drawn devices too: a part placed later takes its text from there.
    from ..model.user_devices import definition
    text += "".join("\n" + definition(key)["model"].get("text", "") for key in {c.device for c in circuit.components.values() if c.device})
    for entry in unsafe_deck_lines(text):
        shown = "; ".join(ln for ln in entry.splitlines() if ln and not ln.lower().startswith((".control", ".endc")))
        code[entry] = f"SPICE command: {(shown or entry)[:200]}"
    # An element line holds reference and node names, which change when a subcircuit sheet is used once more or the
    # wiring changes. So a text that names a file is also remembered as it stands in the part.
    for comp in circuit.components.values():
        for key, value in comp.params.items():
            if key != "script" and isinstance(value, str) and _FILE_ARGUMENT.search(value.lower()):
                code[value] = f"{comp.ref}: SPICE text that names a file: {' '.join(value.split())[:200]}"
    return code

__all__ = ["network_files", "program_code", "unsafe_deck_line", "unsafe_deck_lines", "without_scripts"]
