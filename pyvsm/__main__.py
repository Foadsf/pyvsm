"""Entry point: `python -m pyvsm [project.json]`."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path
import os

from . import __version__


def _pairs(items, parser) -> dict:
    out = {}
    for item in items or []:
        name, sign, value = item.partition("=")
        if not sign:
            parser.error(f"write {item!r} as NAME=VALUE")
        out[name] = {"true": True, "false": False}.get(value.lower(), value)
    return out


def _reference(args, parser) -> int:
    import json
    from .engine.base import SimulationError
    from .model import reference
    try:
        if args.check_reference:
            report = reference.check_reference(args.project)
            print(json.dumps(report, indent=2) if args.json else reference.report_text(report))
            return 0 if report["passed"] else 1
        settings = _pairs(args.setting, parser)
        if args.duration is not None:
            settings["duration_s"] = args.duration
        if args.max_step is not None:
            settings["max_step_s"] = args.max_step
        analysis = None
        if args.analysis or settings:
            old = (reference.stored(args.project) or {}).get("analysis", {})
            kind = args.analysis or old.get("type")
            analysis = {**(old if old.get("type") == kind else {}), **settings}
            if kind:
                analysis["type"] = kind
        saved = reference.save_reference(args.project, analysis, args.signal, _pairs(args.tolerance, parser), args.register)
        summary = {"analysis": saved["analysis"], "signals": [s["name"] for s in saved["signals"]],
                   "digital": sorted(saved.get("digital", {})), "tolerance": saved["tolerance"]}
        print(json.dumps(summary, indent=2) if args.json else
              f"Reference saved in {args.project}: {saved['analysis']['type']} analysis, "
              f"{', '.join(summary['signals']) or 'no waveforms'}")
        return 0
    except (SimulationError, ValueError, OSError, KeyError, TypeError, RuntimeError) as exc:
        print(f"Reference failed: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    for stream in (sys.stdout, sys.stderr):
        # Into a file or a pipe Windows writes its old code page, which has no Ω and ends the program.
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    if argv == ["--live-worker"]:              # started by the window, talks a binary protocol
        from .live.worker import main as live_worker
        return live_worker()
    parser = argparse.ArgumentParser(prog="pyvsm", description="PyVSM circuit simulation MVP")
    parser.add_argument("project", nargs="?", help="JSON schematic to open")
    parser.add_argument("--version", action="version", version=f"PyVSM {__version__}")
    parser.add_argument("--check-backends", action="store_true", help="report ngspice availability")
    parser.add_argument("--simulate", action="store_true", help="capture a firmware schematic without Qt")
    parser.add_argument("--duration", type=float, default=None, help="capture duration in seconds (defaults to project settings)")
    parser.add_argument("--max-step", type=float, default=None, help="maximum native timestep / GPIO coupling interval in seconds")
    parser.add_argument("--output", help="write capture JSON to this path")
    parser.add_argument("--create-mcu-examples", metavar="DIRECTORY", help="build editable three-target GPIO examples")
    parser.add_argument("--hil-server", action="store_true", help="run continuous interactive HIL co-simulation server (libsimavr + ngspice)")
    parser.add_argument("--gdb", action="append", metavar="REF:PORT",
                        help="run the circuit without a window and offer a GDB port for a controller, e.g. U1:3333 (repeatable; port 0: any free)")
    parser.add_argument("--gdb-nowait", action="store_true", help="with --gdb: run at once instead of waiting for a debugger")
    parser.add_argument("--host", default="127.0.0.1", help="HIL or GDB server bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=19102, help="HIL TCP JSON-line port (default 19102)")
    parser.add_argument("--http-port", type=int, default=19103, help="HIL HTTP telemetry port (0 to disable, default 19103)")
    parser.add_argument("--uart-port", type=int, help="offer the UART of the board as a raw TCP port (0: any free port)")
    parser.add_argument("--firmware", help="run this HEX or ELF file instead of the one named in the plant")
    parser.add_argument("--step", type=float, help="simulated seconds per exchange between controller and circuit")
    parser.add_argument("--speed", type=float, default=1.0, help="limit relative to real time (default 1, 0: no limit)")
    parser.add_argument("--paused", action="store_true", help="do not run until a client asks for it")
    parser.add_argument("--exit-with-stdin", action="store_true", help="stop the server when standard input closes")
    parser.add_argument("--describe", action="store_true", help="print the board and the signals of a plant as JSON")
    parser.add_argument("--inspect-pdsprj", metavar="FILE", help="inspect a .pdsprj project container and emit a JSON report")
    parser.add_argument("--convert-pdsprj", metavar="FILE", help="convert a .pdsprj project into a PyVSM JSON schematic")
    parser.add_argument("--mcp", action="store_true", help="serve the Model Context Protocol on standard input and output")
    parser.add_argument("--workspace", default=".", help="folder that the MCP server may read and write (default: current folder)")
    parser.add_argument("--allow-scripts", action="store_true",
                        help="let the MCP server run circuits that carry program code (Python script parts, SPICE commands)")
    parser.add_argument("--save-reference", action="store_true", help="record reference results in the project")
    parser.add_argument("--check-reference", action="store_true", help="compare with the reference results; exit code 1 on deviation")
    parser.add_argument("--analysis", choices=("tran", "live", "op", "ac", "dc"), help="analysis to record (default: by circuit)")
    parser.add_argument("--signal", action="append", help="signal to record: probe, net label, R1.A or I(R1); repeatable")
    parser.add_argument("--setting", action="append", metavar="NAME=VALUE",
                        help="analysis setting such as source=V1, start=0, f_stop=1Meg, uic=true; repeatable")
    parser.add_argument("--tolerance", action="append", metavar="NAME=VALUE",
                        help="rel, abs_v, abs_a, time_s, abs_db or abs_deg; repeatable")
    parser.add_argument("--register", action="append", metavar="REF.NAME", help="controller register to record (live); repeatable")
    parser.add_argument("--json", action="store_true", help="print the reference report as JSON")
    args = parser.parse_args(argv)
    if args.mcp:
        from .mcp import serve
        return serve(args.workspace, allow_scripts=args.allow_scripts)
    if args.save_reference or args.check_reference:
        if not args.project:
            parser.error("--save-reference and --check-reference require a project JSON")
        if args.save_reference and args.check_reference:
            parser.error("choose one of --save-reference and --check-reference")
        return _reference(args, parser)
    if args.inspect_pdsprj:
        from .pdsprj.cli.main import main as pdsprj_main
        cli_args = ["inspect", "--project", args.inspect_pdsprj]
        if args.output:
            cli_args += ["--output", args.output]
        return pdsprj_main(cli_args)
    if args.convert_pdsprj:
        from .pdsprj.errors import PyvsmError
        from .pdsprj.importer import convert_pdsprj_to_json
        if not args.output:
            parser.error("--convert-pdsprj requires --output FILE")
        try:
            convert_pdsprj_to_json(args.convert_pdsprj, args.output)
            return 0
        except (PyvsmError, ValueError, OSError) as exc:
            print(f"Cannot convert .pdsprj: {exc}", file=sys.stderr)
            return 1
    if args.gdb:
        from .debug.gdb_server import serve_project
        from .engine.base import SimulationError
        if not args.project:
            parser.error("--gdb requires a project JSON")
        try:
            serve_project(args.project, args.gdb, host=args.host, speed=args.speed, wait=not args.gdb_nowait,
                          firmware=args.firmware, exit_with_stdin=args.exit_with_stdin)
        except (SimulationError, RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
            print(f"GDB server failed: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.hil_server:
        from .engine.base import SimulationError
        from .mcu.hil_server import serve_hil
        project = args.project or str(
            Path(__file__).resolve().parent / "mcu" / "examples" / "ATMEGA328P" / "chc102_hmi" / "chc102_hmi_plant.json"
        )
        try:
            return serve_hil(project, host=args.host, port=args.port, http_port=args.http_port or None,
                             uart_port=args.uart_port, firmware=args.firmware, step_s=args.step, speed=args.speed,
                             paused=args.paused, exit_with_stdin=args.exit_with_stdin)
        except (SimulationError, ValueError, OSError) as exc:
            print(f"HIL server failed: {exc}", file=sys.stderr)
            return 2
    if args.describe:
        import json
        from .engine.base import SimulationError
        from .link import LinkSimulation
        if not args.project:
            parser.error("--describe requires a project JSON")
        try:
            with LinkSimulation(args.project, firmware=args.firmware, step_s=args.step) as simulation:
                print(json.dumps(simulation.describe(), indent=2))
            return 0
        except (SimulationError, ValueError, OSError) as exc:
            print(f"Cannot describe the plant: {exc}", file=sys.stderr)
            return 2
    if args.simulate or args.create_mcu_examples:
        from .engine.base import SimulationError
        from .mcu.cli import create_examples, simulate
        try:
            if args.create_mcu_examples:
                print("\n".join(create_examples(args.create_mcu_examples)))
                return 0
            if not args.project:
                parser.error("--simulate requires a project JSON")
            return simulate(args.project, args.duration, args.max_step, args.output)
        except (SimulationError, ValueError, OSError) as exc:
            print(f"Capture failed: {exc}", file=sys.stderr)
            return 2
    if args.check_backends:
        import json
        from .engine import available_engines
        engines = available_engines()
        from .silicon import native
        print(json.dumps({"ngspice": [e.name for e in engines], "edit_only": not engines,
                          "processor_cores": native.description()}, indent=2))
        return 0 if engines else 1
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from .ui.errors import ErrorReport
    from .ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv[:1])
    # Some Windows offscreen/isolated sessions cannot enumerate native fonts.
    # Load local fonts only in that measured failure case, so the actual launch
    # stays readable in the same environment used for visual acceptance.
    from PySide6.QtGui import QFont, QFontDatabase
    if sys.platform == "win32" and not QFontDatabase.families():
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("segoeui.ttf", "consola.ttf"):
            if (fonts / name).is_file():
                QFontDatabase.addApplicationFont(str(fonts / name))
        if "Segoe UI" in QFontDatabase.families():
            app.setFont(QFont("Segoe UI", 10))
    app.setApplicationName("PyVSM")
    from .ui.icons import app_icon
    app.setWindowIcon(app_icon())
    if sys.platform == "win32":                     # else the taskbar shows the icon of Python
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Foadsf.PyVSM")
    window = MainWindow()
    ErrorReport(window).install()
    window.restore_preferences()            # before a project is opened, which belongs into the list of recent ones
    if args.project:
        try:
            window.open_project(args.project)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            print(f"Cannot open project: {exc}", file=sys.stderr)
            return 2
    window.show()
    if not args.project:
        QTimer.singleShot(0, window.show_home)
    if window.engine is not None:
        QTimer.singleShot(500, window.live.keep_warm)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
