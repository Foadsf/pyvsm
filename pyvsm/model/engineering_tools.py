"""Clean-room engineering workbench utilities: grouped BOM export (CSV/HTML/Markdown),
semantic schematic diff, 2D CAD DXF R12 export, ERC report export, and .ptn pattern scripts."""

from __future__ import annotations

import csv
import difflib
import html
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import packages, user_devices
from .catalog import SPECS
from . import hierarchy
from .circuit import CircuitGraph
from .drawing import outline, sheet_frame
from .library_index import entry_of
from .types import ComponentKind


def _natural_ref_key(ref: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z_]+)(\d+)(.*)$", ref)
    if m:
        return (m.group(1), int(m.group(2)), m.group(3))
    return (ref, 0, "")


@dataclass(frozen=True)
class BomRow:
    qty: int
    refs: tuple[str, ...]
    kind: str
    part_title: str
    category: str
    value: str
    params_summary: str


def generate_bom(circuit: CircuitGraph) -> list[BomRow]:
    """Group schematic components into a clean Bill of Materials sorted by category & designator."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    meta: dict[tuple[str, str, str], tuple[str, str]] = {}
    skip_kinds = {ComponentKind.GND, ComponentKind.NET_LABEL, ComponentKind.POWER_RAIL, ComponentKind.SHEET_SYMBOL}
    counted: set[str] = set()           # a package is one part, however many of its units are placed
    for comp in circuit.components.values():
        base = packages.base_of(comp.ref)
        if comp.kind in skip_kinds or base in counted or not comp.listed:
            continue
        counted.add(base)
        spec = SPECS[comp.kind]
        number = entry_of(comp.kind, comp.params)
        primary_val = str(
            comp.params.get("value")
            or (next(iter(number.params.values())) if number else "")
            or comp.params.get("dc")
            or comp.params.get("frequency")
            or comp.params.get("model")
            or comp.params.get("subckt_name")
            or ""
        ).strip()
        summary = ", ".join(f"{k}={v}" for k, v in sorted(comp.params.items()) if str(v).strip())
        title, category = spec.title, spec.category
        if comp.device:                 # a drawn device is listed by its own name, value and package
            made = user_devices.definition(comp.device)
            title, category = made["name"], "My Devices"
            primary_val = made["value"] if made["model"]["type"] != "kind" else primary_val or made["value"]
            summary = f"package={made['package']}" if made["package"] else ""
        key = (f"{comp.kind.value} {comp.device}".strip(), primary_val, summary)
        groups.setdefault(key, []).append(base)
        meta[key] = (title, category)

    rows: list[BomRow] = []
    for key, refs in groups.items():
        kind_s, val_s, summary = key
        title, cat = meta[key]
        sorted_refs = tuple(sorted(refs, key=_natural_ref_key))
        rows.append(BomRow(
            qty=len(sorted_refs),
            refs=sorted_refs,
            kind=kind_s.split(" ")[0],
            part_title=title,
            category=cat,
            value=val_s,
            params_summary=summary,
        ))
    rows.sort(key=lambda r: (r.category, _natural_ref_key(r.refs[0])))
    return rows


def export_bom_csv(circuit: CircuitGraph, path: str | Path) -> Path:
    out = Path(path)
    rows = generate_bom(circuit)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Qty", "Designators", "Kind", "Part", "Category", "Value", "Parameters"])
    for r in rows:
        w.writerow([r.qty, ", ".join(r.refs), r.kind, r.part_title, r.category, r.value, r.params_summary])
    out.write_text(buf.getvalue(), encoding="utf-8")
    return out


def export_bom_markdown(circuit: CircuitGraph, project_name: str = "Untitled") -> str:
    rows = generate_bom(circuit)
    total_parts = sum(r.qty for r in rows)
    lines = [
        f"# Bill of Materials: {project_name}",
        "",
        f"Total line items: **{len(rows)}** | Total components: **{total_parts}**",
        "",
        "| Qty | Designators | Part | Category | Value | Parameters |",
        "|---:|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r.qty} | {', '.join(r.refs)} | {r.part_title} | {r.category} | "
            f"{r.value or '-'} | {r.params_summary or '-'} |"
        )
    return "\n".join(lines) + "\n"


def export_bom_html(circuit: CircuitGraph, path: str | Path, project_name: str = "Untitled") -> Path:
    out = Path(path)
    rows = generate_bom(circuit)
    total_parts = sum(r.qty for r in rows)
    tr_html = []
    for r in rows:
        tr_html.append(
            "<tr>"
            f"<td class='num'>{r.qty}</td>"
            f"<td class='mono'>{html.escape(', '.join(r.refs))}</td>"
            f"<td>{html.escape(r.part_title)}</td>"
            f"<td>{html.escape(r.category)}</td>"
            f"<td class='mono'>{html.escape(r.value or '-')}</td>"
            f"<td class='mono small'>{html.escape(r.params_summary or '-')}</td>"
            "</tr>"
        )
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>BOM - {html.escape(project_name)}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;margin:28px;color:#1b2836;background:#f8fafc;}}
h1{{margin:0 0 6px;color:#123a63;font-size:22px;}}
.meta{{color:#5b6e82;margin-bottom:18px;font-size:13px;}}
table{{border-collapse:collapse;width:100%;background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.08);}}
th,td{{border:1px solid #d5dfe8;padding:8px 10px;text-align:left;vertical-align:top;}}
th{{background:#123a63;color:#fff;font-size:12px;text-transform:uppercase;letter-spacing:.04em;}}
tr:nth-child(even){{background:#f3f7fa;}}
.num{{text-align:right;font-weight:600;}}
.mono{{font-family:Consolas,monospace;}}
.small{{font-size:11.5px;color:#415466;}}
</style></head><body>
<h1>Bill of Materials: {html.escape(project_name)}</h1>
<div class="meta">Line items: {len(rows)} &bull; Total components: {total_parts}</div>
<table><thead><tr><th>Qty</th><th>Designators</th><th>Part</th><th>Category</th><th>Value</th><th>Parameters</th></tr></thead>
<tbody>{''.join(tr_html)}</tbody></table></body></html>
"""
    out.write_text(doc, encoding="utf-8")
    return out


@dataclass
class CircuitDiff:
    identical: bool
    added_components: list[str] = field(default_factory=list)
    removed_components: list[str] = field(default_factory=list)
    modified_components: dict[str, dict[str, tuple[str, str]]] = field(default_factory=dict)
    moved_components: dict[str, tuple[tuple[int, int], tuple[int, int]]] = field(default_factory=dict)
    added_wires: int = 0
    removed_wires: int = 0
    added_probes: list[str] = field(default_factory=list)
    removed_probes: list[str] = field(default_factory=list)
    unified_json_diff: str = ""


def diff_circuits(before: CircuitGraph, after: CircuitGraph,
                  before_name: str = "before.json", after_name: str = "after.json") -> CircuitDiff:
    """Semantically compare two PyVSM circuits (components, parameters, positions, wires, probes)."""
    b_refs = set(before.components.keys())
    a_refs = set(after.components.keys())
    added = sorted(a_refs - b_refs, key=_natural_ref_key)
    removed = sorted(b_refs - a_refs, key=_natural_ref_key)

    modified: dict[str, dict[str, tuple[str, str]]] = {}
    moved: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {}
    for ref in sorted(b_refs & a_refs, key=_natural_ref_key):
        bc, ac = before.components[ref], after.components[ref]
        if bc.grid_pos != ac.grid_pos:
            moved[ref] = (bc.grid_pos, ac.grid_pos)
        changes: dict[str, tuple[str, str]] = {}
        if bc.kind != ac.kind:
            changes["kind"] = (bc.kind.value, ac.kind.value)
        if bc.rotation_deg != ac.rotation_deg:
            changes["rotation_deg"] = (str(bc.rotation_deg), str(ac.rotation_deg))
        for k in ("simulated", "listed"):
            if getattr(bc, k) != getattr(ac, k):
                changes[k] = (str(getattr(bc, k)), str(getattr(ac, k)))
        for k in sorted(set(bc.params) | set(ac.params)):
            bv, av = str(bc.params.get(k, "")), str(ac.params.get(k, ""))
            if bv != av:
                changes[k] = (bv, av)
        if changes:
            modified[ref] = changes

    b_wires = {tuple(sorted((w.start, w.end))) for w in (*before.wires.values(), *before.buses.values())}
    a_wires = {tuple(sorted((w.start, w.end))) for w in (*after.wires.values(), *after.buses.values())}
    b_probes = {p.label for p in before.probes.values()}
    a_probes = {p.label for p in after.probes.values()}

    b_txt = json.dumps(before.to_dict(), indent=2, sort_keys=True).splitlines(keepends=True)
    a_txt = json.dumps(after.to_dict(), indent=2, sort_keys=True).splitlines(keepends=True)
    udiff = "".join(difflib.unified_diff(b_txt, a_txt, fromfile=before_name, tofile=after_name))

    identical = (
        not added and not removed and not modified and not moved
        and len(a_wires - b_wires) == 0 and len(b_wires - a_wires) == 0
        and len(a_probes - b_probes) == 0 and len(b_probes - a_probes) == 0
    )
    return CircuitDiff(
        identical=identical,
        added_components=added,
        removed_components=removed,
        modified_components=modified,
        moved_components=moved,
        added_wires=len(a_wires - b_wires),
        removed_wires=len(b_wires - a_wires),
        added_probes=sorted(a_probes - b_probes),
        removed_probes=sorted(b_probes - a_probes),
        unified_json_diff=udiff,
    )


def format_circuit_diff(diff: CircuitDiff) -> str:
    if diff.identical:
        return "Schematics are identical (0 structural or parameter differences)."
    lines = ["Semantic Schematic Diff Summary:"]
    if diff.added_components:
        lines.append(f"  + Added components ({len(diff.added_components)}): {', '.join(diff.added_components)}")
    if diff.removed_components:
        lines.append(f"  - Removed components ({len(diff.removed_components)}): {', '.join(diff.removed_components)}")
    for ref, ch in diff.modified_components.items():
        parts = ", ".join(f"{k}: {old!r} -> {new!r}" for k, (old, new) in ch.items())
        lines.append(f"  ~ Modified {ref}: {parts}")
    for ref, (p0, p1) in diff.moved_components.items():
        lines.append(f"  > Moved {ref}: {p0} -> {p1}")
    if diff.added_wires or diff.removed_wires:
        lines.append(f"  Wires: +{diff.added_wires} / -{diff.removed_wires}")
    if diff.added_probes or diff.removed_probes:
        lines.append(f"  Probes: +{diff.added_probes} / -{diff.removed_probes}")
    return "\n".join(lines)


def export_circuit_dxf(circuit: CircuitGraph, path: str | Path, scale_mm: float = 2.54) -> Path:
    """Export schematic wires, component boxes, labels, probes, and border as valid R12/AC1009 DXF."""
    out = Path(path)
    ents: list[str] = []

    def add_line(layer: str, x1: float, y1: float, x2: float, y2: float) -> None:
        ents.extend([
            "0", "LINE", "8", layer,
            "10", f"{x1:.4f}", "20", f"{-y1:.4f}", "30", "0.0",
            "11", f"{x2:.4f}", "21", f"{-y2:.4f}", "31", "0.0",
        ])

    def add_text(layer: str, x: float, y: float, height: float, text: str) -> None:
        clean = text.replace("\n", " ").replace("\r", " ")
        ents.extend([
            "0", "TEXT", "8", layer,
            "10", f"{x:.4f}", "20", f"{-y:.4f}", "30", "0.0",
            "40", f"{height:.4f}", "1", clean,
        ])

    def add_rect(layer: str, x0: float, y0: float, x1: float, y1: float) -> None:
        add_line(layer, x0, y0, x1, y0)
        add_line(layer, x1, y0, x1, y1)
        add_line(layer, x1, y1, x0, y1)
        add_line(layer, x0, y1, x0, y0)

    xs: list[float] = []
    ys: list[float] = []
    for w in circuit.wires.values():
        x1, y1 = w.start[0] * scale_mm, w.start[1] * scale_mm
        x2, y2 = w.end[0] * scale_mm, w.end[1] * scale_mm
        add_line("WIRES", x1, y1, x2, y2)
        xs.extend([x1, x2])
        ys.extend([y1, y2])

    def add_shape(layer: str, shape: dict) -> None:
        for line in outline(shape):
            for (ax, ay), (bx, by) in zip(line, line[1:]):
                add_line(layer, ax * scale_mm, ay * scale_mm, bx * scale_mm, by * scale_mm)
        for px, py in shape["pts"]:
            xs.append(px * scale_mm)
            ys.append(py * scale_mm)
        x, y = shape["pts"][0][0] * scale_mm, shape["pts"][0][1] * scale_mm
        if shape["type"] == "text":
            size = shape["size"] / 10 * scale_mm
            for row, line in enumerate(shape["text"].split("\n")):
                add_text(layer, x, y + row * size * 1.4 + size / 2, size, line)
        elif shape["type"] == "pin" and (shape["name"] or shape["number"]):
            add_text(layer, x, y - 0.4, 0.5 * scale_mm, shape["name"] or shape["number"])

    for shape in circuit.drawings.values():
        add_shape("GRAPHICS", shape)
    for w in circuit.buses.values():
        (x1, y1), (x2, y2) = ((p[0] * scale_mm, p[1] * scale_mm) for p in (w.start, w.end))
        add_line("BUSES", x1, y1, x2, y2)
        xs.extend([x1, x2])
        ys.extend([y1, y2])

    for comp in circuit.components.values():
        cx, cy = comp.grid_pos[0] * scale_mm, comp.grid_pos[1] * scale_mm
        if comp.device:
            for shape in user_devices.decomposed(comp):
                add_shape("COMPONENTS", shape)
            add_text("LABELS", cx, cy - 0.8, 1.8, comp.ref)
            continue
        half = 1.6 * scale_mm
        if comp.kind == ComponentKind.SHEET_SYMBOL:
            width, height = (n * scale_mm for n in hierarchy.size(comp.params))
            add_rect("COMPONENTS", cx, cy, cx + width, cy + height)
            add_text("LABELS", cx, cy - 0.8, 1.8, f"{comp.ref} {hierarchy.circuit_of(comp.params)}")
            for pin, (px, py) in comp.world_pins().items():
                add_text("LABELS", px * scale_mm, py * scale_mm, 1.4, pin)
            xs.extend([cx, cx + width])
            ys.extend([cy, cy + height])
            continue
        add_rect("COMPONENTS", cx - half, cy - half, cx + half, cy + half)
        val = str(comp.params.get("value") or comp.params.get("dc") or "")
        lbl = f"{comp.ref} {val}".strip()
        add_text("LABELS", cx - half, cy - half - 0.8, 1.8, lbl)
        xs.extend([cx - half, cx + half])
        ys.extend([cy - half, cy + half])

    for pr in circuit.probes.values():
        px, py = pr.grid_pos[0] * scale_mm, pr.grid_pos[1] * scale_mm
        add_line("PROBES", px - 1.5, py, px + 1.5, py)
        add_line("PROBES", px, py - 1.5, px, py + 1.5)
        add_text("PROBES", px + 1.8, py - 1.0, 1.6, pr.label)
        xs.append(px)
        ys.append(py)

    page = sheet_frame(circuit.sheet_info)
    if page or xs and ys:
        if page:
            x0, y0 = page[0] * scale_mm, page[1] * scale_mm
            x1, y1 = x0 + page[2] * scale_mm, y0 + page[3] * scale_mm
        else:
            pad = 6.0 * scale_mm
            x0, x1 = min(xs) - pad, max(xs) + pad
            y0, y1 = min(ys) - pad, max(ys) + pad
        add_rect("TITLEBLOCK", x0, y0, x1, y1)
        info = getattr(circuit, "sheet_info", None) or {}
        title = info.get("title") or "PyVSM Schematic"
        add_text("TITLEBLOCK", x0 + 3.0, y1 - 3.0, 2.5, f"{title} | Rev {info.get('rev', '1.0')}")

    dxf = "\n".join([
        "0", "SECTION", "2", "HEADER",
        "9", "$ACADVER", "1", "AC1009",
        "0", "ENDSEC",
        "0", "SECTION", "2", "ENTITIES",
        *ents,
        "0", "ENDSEC",
        "0", "EOF", "",
    ])
    out.write_text(dxf, encoding="ascii", errors="replace")
    return out


def format_erc_report(circuit: CircuitGraph, extracted, project_name: str = "Untitled") -> str:
    """Format a standalone .erc electrical rules check report."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    diags = list(getattr(extracted, "diagnostics", []) or [])
    errs = [d for d in diags if d.severity == "error"]
    warns = [d for d in diags if d.severity != "error"]
    lines = [
        "================================================================",
        "PyVSM Electrical Rules Check (ERC) Report",
        f"Project   : {project_name}",
        f"Generated : {ts}",
        f"Summary   : {len(circuit.components)} components, {len(circuit.wires)} wires, "
        f"{len(errs)} error(s), {len(warns)} warning(s)",
        "================================================================",
        "",
    ]
    if not diags:
        lines.append("PASS: No ERC errors or warnings detected.")
    else:
        for i, d in enumerate(diags, 1):
            refs = ", ".join(d.involved_refs) if getattr(d, "involved_refs", None) else "-"
            lines.append(f"{i:3d}. [{d.severity.upper():7s}] {d.code}: {d.message} (refs: {refs})")
    return "\n".join(lines) + "\n"


def parse_pattern_script(text: str) -> list[tuple[float, int]]:
    """Parse a clean-room .ptn timing vector script (`<time_us> <hex_or_bin>` per line)."""
    rows: list[tuple[float, int]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        t_us = float(parts[0])
        tok = parts[1].strip()
        val = int(tok, 2) if tok.lower().startswith("0b") else (
            int(tok, 16) if tok.lower().startswith("0x") else int(tok, 0)
        )
        rows.append((t_us, val & 0xFF))
    rows.sort(key=lambda r: r[0])
    return rows


def format_pattern_script(vectors: list[tuple[float, int]]) -> str:
    lines = ["# PyVSM Pattern Generator Script (.ptn): <time_us> <0xHEX>"]
    for t_us, val in vectors:
        lines.append(f"{t_us:g} 0x{val & 0xFF:02X}")
    return "\n".join(lines) + "\n"


__all__ = [
    "BomRow", "generate_bom", "export_bom_csv", "export_bom_html", "export_bom_markdown",
    "CircuitDiff", "diff_circuits", "format_circuit_diff",
    "export_circuit_dxf", "format_erc_report",
    "parse_pattern_script", "format_pattern_script",
]
