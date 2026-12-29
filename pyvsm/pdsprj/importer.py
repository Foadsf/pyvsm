"""Clean-room converter from .pdsprj (ROOT.DSN + ROOT.CDB) into PyVSM CircuitGraph."""

from __future__ import annotations

from pathlib import Path
import re

from ..model import CircuitGraph, ComponentKind as K, save_project
from ..model.catalog import chip_part
from .container import open as open_container
from .schematic import CdbReader, DsnReader, PlacedComponent, Wire


def _map_pdsprj_kind(ref: str, value: str, cdb_type: str = "") -> tuple[K, dict]:
    token = f"{cdb_type} {value}".upper()
    pfx = (re.match(r"^[A-Za-z]+", ref or "") or re.match(r"", "")).group(0).upper()
    if "GND" in token or "GROUND" in token:
        return K.GND, {}
    if "LED" in token:
        return K.LED, {}
    if "POT" in token or pfx == "RV":
        return K.POTENTIOMETER, {"value": value or "10k"}
    if pfx == "R" or cdb_type.upper() == "R" or "RES" in token:
        val = value if value and value.upper() != "RES" else "1k"
        return K.RESISTOR, {"value": val}
    if pfx == "C" or cdb_type.upper() == "C" or "CAP" in token:
        val = value if value and value.upper() != "CAP" else "1u"
        return K.CAPACITOR, {"value": val}
    if pfx == "L" or cdb_type.upper() == "L" or "IND" in token:
        val = value if value and value.upper() != "IND" else "1m"
        return K.INDUCTOR, {"value": val}
    if pfx == "D" or "DIODE" in token:
        return K.DIODE, {}
    if pfx == "Q" or "NPN" in token:
        return K.NPN, {}
    if "SW" in pfx or "SWITCH" in token:
        return K.SWITCH, {}
    if pfx == "V" or "BATTERY" in token or "VSOURCE" in token:
        m = re.search(r"([+-]?\d+(?:\.\d+)?)", value or "5")
        return K.V_SOURCE, {"dc": m.group(1) if m else "5"}
    if "555" in token:
        return K.NE555, {}
    if "741" in token or "OPAMP" in token:
        return K.OPAMP, {}
    chip = chip_part(token)
    if chip:
        return chip
    if "PIC16F84" in token:
        return K.PIC16F84A, {}
    if "PIC18F452" in token:
        return K.PIC18F452, {}
    if "PIC12F629" in token:
        return K.PIC12F629, {}
    return K.RESISTOR, {"value": "1k"}


def load_pdsprj_to_circuit(path: str | Path) -> CircuitGraph:
    """Convert a .pdsprj container's ROOT.DSN / ROOT.CDB into a native PyVSM CircuitGraph."""
    proj = open_container(path)
    names = set(proj.entry_names())
    if "ROOT.DSN" not in names:
        raise ValueError(f"{path}: container has no ROOT.DSN schematic entry")
    dsn = DsnReader.read(proj.read_entry("ROOT.DSN"))
    cdb_map = {}
    if "ROOT.CDB" in names:
        for rec in CdbReader.read(proj.read_entry("ROOT.CDB")):
            cdb_map[rec.refdes] = rec

    circuit = CircuitGraph()
    for obj in dsn.objects:
        if isinstance(obj, PlacedComponent):
            rec = cdb_map.get(obj.refdes)
            val = rec.value if rec and rec.value else obj.value
            cdb_type = rec.type if rec else ""
            kind, params = _map_pdsprj_kind(obj.refdes, val, cdb_type)
            gx, gy = int(round(obj.placement.x)), int(round(obj.placement.y))
            rot = ((int(round(obj.placement.rotation)) + 45) // 90 * 90) % 360
            clean_ref = re.sub(r"[^A-Za-z0-9_]", "", obj.refdes)
            if not clean_ref or not clean_ref[0].isalpha() or clean_ref in circuit.components:
                clean_ref = circuit.next_ref(kind)
            try:
                circuit.add_component(kind, (gx, gy), rotation_deg=rot, params=params, ref=clean_ref)
            except ValueError:
                circuit.add_component(kind, (gx, gy), rotation_deg=rot, ref=circuit.next_ref(kind))
        elif isinstance(obj, Wire) and len(obj.vertices) >= 2:
            pts = [(int(round(v.x)), int(round(v.y))) for v in obj.vertices]
            for a, b in zip(pts, pts[1:]):
                if a != b:
                    circuit.add_wire_path([a, b])
    circuit.clear_history()
    return circuit


def convert_pdsprj_to_json(src_path: str | Path, out_path: str | Path) -> Path:
    circuit = load_pdsprj_to_circuit(src_path)
    out = Path(out_path)
    save_project(circuit, out)
    return out
