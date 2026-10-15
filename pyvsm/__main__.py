"""Entry point: `python -m pyvsm [project.json]`."""

from __future__ import annotations

import sys
import argparse
from pathlib import Path
import os


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="PyVSM circuit simulation MVP")
    parser.add_argument("project", nargs="?", help="JSON schematic to open")
    parser.add_argument("--version", action="version", version="PyVSM 0.1.0")
    parser.add_argument("--check-backends", action="store_true", help="report ngspice availability")
    parser.add_argument("--simulate", action="store_true", help="capture a firmware schematic without Qt")
    parser.add_argument("--duration", type=float, default=None, help="capture duration in seconds (defaults to project settings)")
    parser.add_argument("--max-step", type=float, default=None, help="maximum native timestep / GPIO coupling interval in seconds")
    parser.add_argument("--output", help="write capture JSON to this path")
    parser.add_argument("--create-mcu-examples", metavar="DIRECTORY", help="build editable three-target GPIO examples")
    args = parser.parse_args(argv)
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
        print(json.dumps({"ngspice": [e.name for e in engines], "edit_only": not engines}, indent=2))
        return 0 if engines else 1
    from PySide6.QtWidgets import QApplication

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
    window = MainWindow()
    if args.project:
        try:
            window.open_project(args.project)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            print(f"Cannot open project: {exc}", file=sys.stderr)
            return 2
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
