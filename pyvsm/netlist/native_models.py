"""Resolve locally installed device models without redistributing third-party data."""

from __future__ import annotations

import os
from pathlib import Path
import re


def _library_source(filename: str, model_file: str = "") -> Path:
    candidates = [Path(model_file).expanduser()] if model_file else []
    if not model_file:
        if os.environ.get("QUCSS_LIBRARY_DIR"):
            candidates.append(Path(os.environ["QUCSS_LIBRARY_DIR"]) / filename)
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(variable):
                candidates.append(Path(os.environ[variable]) / "Qucs-S/share/qucs-s/library" / filename)
        candidates.extend(Path(root) / "qucs-s/library" / filename
                          for root in ("/usr/share", "/usr/local/share"))
    source = next((path for path in candidates if path.is_file()), None)
    if source is None:
        raise ValueError(f"External model missing: {filename}; install Qucs-S or set model_file / "
                         "QUCSS_LIBRARY_DIR; no substitute model is used")
    return source


def ne555_model(model_file: str = "") -> str:
    """Extract the installed Qucs-S bipolar NE555 subcircuit, retaining its comments.

    QUCSS_LIBRARY_DIR can point to a platform-specific Qucs-S library directory.
    An explicit model_file is authoritative and never silently replaced.
    """
    source = _library_source("555_timer.lib", model_file)
    text = source.read_text(encoding="utf-8-sig")
    match = re.search(r"(?im)^\s*\.subckt\s+NE555\s+1\s+2\s+3\s+4\s+5\s+6\s+7\s+8\s*\n.*?^\s*\.ends(?:\s+NE555)?\s*$",
                      text, re.DOTALL)
    if match is None:
        raise ValueError(f"{source}: NE555 eight-pin bipolar SPICE subcircuit NOT FOUND")
    return "* External installed Qucs-S NE555_bipolar model; see docs/MWE_MODELS.md\n" + match.group(0).strip()


def tlc555_model(model_file: str = "") -> str:
    """Read the installed TI TLC555ng CMOS model and all its dependencies verbatim."""
    source = _library_source("555_timer.lib", model_file)
    text = source.read_text(encoding="utf-8-sig")
    match = re.search(r"(?s)<Component TLC555ng>.*?<Spice>(.*?)</Spice>", text)
    if match is None or ".SUBCKT TLC555 THRES CONT TRIG RESET OUT DISC VCC GND" not in match.group(1):
        raise ValueError(f"{source}: installed TLC555ng model and dependencies NOT FOUND")
    return match.group(1).strip()


def lm741_model(model_file: str = "") -> str:
    """Translate only the installed Mike Brinson (2007) Qucs ua741 Boyle network.

    This is a dynamic UA741-family educational macro model, not manufacturer
    qualification of an LM741. Reject changed/unsupported element syntax.
    Qucs controlled-source terminals are control+, output+, output-, control-.
    Qucs Idc positive current flows from terminal 2 to terminal 1.
    """
    source = _library_source("OpAmps.lib", model_file)
    text = source.read_text(encoding="utf-8-sig")
    match = re.search(r"(?ms)^\.Def:ua741_boyle_cir ([^\n]+)\n(.*?)^\.Def:End", text)
    if match is None:
        raise ValueError(f"{source}: installed ua741_boyle_cir NOT FOUND")
    pins = match.group(1).split()
    if len(pins) != 6:
        raise ValueError("ua741 Boyle model: expected six terminals")
    # Original order: IN+, IN-, OUT, VEE, VCC, reference.
    lines = ["* Qucs-S ua741(boyle), Mike Brinson 2007; translated at runtime",
             ".subckt PYVSM_LM741 " + " ".join([*pins[:3], pins[4], pins[3]])]
    for line in match.group(2).splitlines():
        if not line.strip():
            continue
        head, attributes = line.strip().split(' ', 1)
        kind, name = head.split(":")
        nodes_text, _, _ = attributes.partition('=')
        nodes = nodes_text.split()[:-1]
        nodes = ["0" if node == pins[5] else node for node in nodes]
        values = dict(re.findall(r'(\w+)="([^"\n]+)"', attributes))
        if kind in ("R", "C", "Vdc", "Idc"):
            key, prefix = {"R": ("R", "R"), "C": ("C", "C"),
                           "Vdc": ("U", "V"), "Idc": ("I", "I")}[kind]
            if kind == "Idc":
                nodes.reverse()
            if len(nodes) != 2 or set(values) != {key}:
                raise ValueError(f"unsupported ua741 element: {head}")
            lines.append(prefix + name.lstrip(prefix) + " " + " ".join(nodes) + " " + values[key])
        elif kind == "VCCS":
            if len(nodes) != 4 or set(values) != {"G"}:
                raise ValueError(f"unsupported ua741 element: {head}")
            lines.append("G" + name.lstrip("G") + " " + " ".join(nodes[i] for i in (1, 2, 0, 3)) + " " + values["G"])
        elif kind == "Diode":
            if len(nodes) != 2 or set(values) != {"Is", "N", "M", "Cj0", "Vj"}:
                raise ValueError(f"unsupported ua741 element: {head}")
            model = "MD_" + name
            # Qucs Diode ports are cathode, anode (see upstream diode.cpp).
            nodes.reverse()
            lines.append(name + " " + " ".join(nodes) + " " + model)
            lines.append(f".model {model} D(IS={values['Is']} N={values['N']} M={values['M']} CJO={values['Cj0']} VJ={values['Vj']})")
        elif kind == "BJT":
            if len(nodes) != 4 or values.pop("Type", "") != "npn" or values.pop("Vtf", "") != "0":
                raise ValueError(f"unsupported ua741 transistor: {head}")
            model = "MQ_" + name
            # Qucs BJT order is B,C,E,substrate; SPICE is C,B,E,substrate.
            lines.append(name + " " + " ".join(nodes[i] for i in (1, 0, 2, 3)) + " " + model)
            lines.append(f".model {model} NPN(" + " ".join(f"{key}={value}" for key, value in values.items()) + ")")
        else:
            raise ValueError(f"unsupported ua741 element: {head}")
    return "\n".join(lines + [".ends PYVSM_LM741"])
