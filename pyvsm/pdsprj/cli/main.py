"""CLI entry point: ``pyvsm --project ...`` or ``pyvsm inspect --project ...``.

Exit codes: 0 success, 1 malformed input, 2 simulation failure.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..schematic.models import DsnDocument

from ..container.model import Project
from .runner import run


def _legacy_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pyvsm",
        description="Headless runner for pyvsm project containers.",
    )
    parser.add_argument("--project", required=True, help="path to .pdsprj container")
    parser.add_argument(
        "--duration", required=True, type=float, help="simulation duration in seconds (>= 0)"
    )
    parser.add_argument("--output", required=True, help="output waveform path")
    parser.add_argument(
        "--format",
        choices=["csv", "json"],
        default="csv",
        help="output format (default: csv)",
    )
    return parser


def _inspect_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pyvsm inspect",
        description="Inspect a project container and emit a JSON report.",
    )
    parser.add_argument("--project", required=True, help="path to .pdsprj container")
    parser.add_argument("--output", help="write JSON report to this path instead of stdout")
    return parser


def _entry(project: Project, name: str) -> bytes | None:
    try:
        return project.read_entry(name)
    except KeyError:
        return None


def _pin_index(dsn: DsnDocument) -> dict[tuple[str, int], tuple[float, float]]:
    from ..schematic import PlacedComponent
    from ..schematic.netlist_reader import pin_absolute_position

    index: dict[tuple[str, int], tuple[float, float]] = {}
    for obj in dsn.objects:
        if isinstance(obj, PlacedComponent):
            for pin in obj.pins:
                index[(obj.refdes, pin.num)] = pin_absolute_position(obj.placement, pin)
    return index


def _bounding_box(points: list[tuple[float, float]]) -> list[float]:
    if not points:
        return [0.0, 0.0, 0.0, 0.0]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def _inspect(argv: list[str]) -> int:
    parser = _inspect_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse exits 2 on usage errors; treat all usage errors as 1.
        return 1 if exc.code is None or exc.code != 0 else 0

    from ..container import open as open_container

    try:
        project = open_container(args.project)
    except Exception as exc:  # ContainerError / OSError / BadZipFile
        print(f"pyvsm inspect: malformed input: {exc}", file=sys.stderr, flush=True)
        return 1

    from ..schematic import DsnReader, PlacedComponent, Wire
    from ..schematic.errors import FormatError, NetlistError

    warnings: list[str] = []
    dsn_bytes = _entry(project, "ROOT.DSN")
    cdb_bytes = _entry(project, "ROOT.CDB")

    from ..schematic.models import CdbRecord

    dsn = None
    cdb: list[CdbRecord] = []
    try:
        if dsn_bytes is not None:
            dsn = DsnReader.read(dsn_bytes)
        if cdb_bytes is not None:
            from ..schematic import CdbReader

            cdb = CdbReader.read(cdb_bytes)
    except FormatError as exc:
        warnings.append(f"schematic: {exc}")
        dsn = None
        cdb = []

    netlist = None
    if dsn is not None:
        try:
            from ..schematic import SchematicNetlistReader

            netlist = SchematicNetlistReader.build(dsn, cdb)
        except NetlistError as exc:
            warnings.append(f"netlist: {exc}")
            netlist = None

    pin_positions: dict[tuple[str, int], tuple[float, float]] = {}
    if dsn is not None:
        pin_positions = _pin_index(dsn)

    net_of_pin: dict[tuple[str, int], str] = {}
    pin_owner: dict[tuple[str, int], str] = {}
    if netlist is not None:
        for component in netlist.components:
            for pin in component.pins:
                if pin.net is None:
                    # build() binds every pin to a net; a None net is invalid.
                    continue
                net_of_pin[(component.ref, pin.num)] = pin.net
                pin_owner[(component.ref, pin.num)] = component.ref

    points: list[tuple[float, float]] = []
    components_report: list[dict[str, object]] = []
    if dsn is not None:
        for obj in dsn.objects:
            if isinstance(obj, PlacedComponent):
                points.append((obj.placement.x, obj.placement.y))
                placement = [obj.placement.x, obj.placement.y, obj.placement.rotation]
                pins_report = []
                for pin_def in obj.pins:
                    x, y = pin_positions.get((obj.refdes, pin_def.num), (0.0, 0.0))
                    pins_report.append(
                        {
                            "num": pin_def.num,
                            "name": pin_def.name,
                            "x": x,
                            "y": y,
                            "net": net_of_pin.get((obj.refdes, pin_def.num)),
                        }
                    )
                components_report.append(
                    {
                        "refdes": obj.refdes,
                        "value": obj.value,
                        "placement": placement,
                        "bbox": [
                            obj.placement.x,
                            obj.placement.y,
                            obj.placement.x,
                            obj.placement.y,
                        ],
                        "pins": pins_report,
                    }
                )
        for obj in dsn.objects:
            if isinstance(obj, Wire):
                for vertex in obj.vertices:
                    points.append((vertex.x, vertex.y))

    nets_report: list[dict[str, object]] = []
    if netlist is not None:
        for net in netlist.nets:
            pins_report = []
            for pin in net.pins:
                owner_ref = pin_owner.get((net.name, pin.num), "")
                for component in netlist.components:
                    if any(p.num == pin.num for p in component.pins):
                        owner_ref = component.ref
                        break
                x, y = (
                    pin_positions.get((owner_ref, pin.num), (0.0, 0.0)) if owner_ref else (0.0, 0.0)
                )
                pins_report.append({"refdes": owner_ref, "num": pin.num, "x": x, "y": y})
            nets_report.append({"name": net.name, "pins": pins_report})

    report: dict[str, object] = {
        "project": {
            "title": project.title,
            "filever": project.timestamp.filever,
            "modified": project.timestamp.modified,
            "created": project.timestamp.created,
            "release": project.timestamp.release,
        },
        "entries": project.entry_names(),
        "sheets": [
            {
                "name": "Sheet 1",
                "objects": len(dsn.objects) if dsn is not None else 0,
                "bbox": _bounding_box(points),
            }
        ],
        "components": components_report,
        "nets": nets_report,
        "warnings": warnings,
    }

    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "inspect":
        return _inspect(argv[1:])
    parser = _legacy_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse exits 2 on usage errors; treat all usage/malformed input as 1.
        return 1 if exc.code is None or exc.code != 0 else 0

    if args.duration < 0:
        print("pyvsm: duration must be >= 0", file=sys.stderr, flush=True)
        return 1

    return run(
        project_path=args.project,
        duration=args.duration,
        output=args.output,
        fmt=args.format,
    )


def main_entry() -> None:
    """Console-script entry point."""
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
