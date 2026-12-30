"""`python -m pyvsm.selftest`: does this installation simulate? The portable program runs it as `--self-test`."""

from __future__ import annotations

import sys
import time
from pathlib import Path


def check_library() -> str:
    from .engine.ngspice_lib import LibNgspiceEngine
    engine = LibNgspiceEngine()
    engine.load_models()
    mid = engine.run_dc_op("* self-test\nV1 in 0 DC 5\nR1 in mid 1k\nR2 mid 0 1k\n").v("mid")
    if abs(mid - 2.5) > 1e-3:
        raise RuntimeError(f"a divider of 5 V gave {mid} V instead of 2.5 V")
    return f"libngspice={engine.path} v_mid={mid:.4f}V codemodels={len(engine._code_models)}"


def check_live(circuit, until_s: float, timeout_s: float = 60.0) -> float:
    """Run a circuit in the worker process, as the Run button does. Returns the simulated time reached."""
    from .live.client import LiveClient
    client, end, reached = LiveClient(circuit, speed=0), time.monotonic() + timeout_s, 0.0
    try:
        while reached < until_s:
            if time.monotonic() > end:
                raise TimeoutError(f"reached only {reached} s of {until_s} s in {timeout_s:g} s")
            for kind, *rest in client.wait_frame(timeout=timeout_s):
                if kind == "error":
                    raise RuntimeError(rest[0])
                if kind == "frame":
                    reached = rest[0]["time"]
    finally:
        client.close()
    return reached


def main() -> int:
    import numpy  # noqa: F401
    import pyqtgraph  # noqa: F401
    from PySide6 import QtWidgets  # noqa: F401

    from .model.demos import INSTRUMENT_DEMOS, stm32_source_debugging
    from .model.io import load_complete_circuit
    uno = Path(__file__).with_name("mcu") / "examples" / "ATMEGA328P" / "uno_io" / "uno_io.json"
    if hasattr(sys.stdout, "reconfigure"):      # a file or pipe may not know the letters of the folder
        sys.stdout.reconfigure(errors="backslashreplace")
    from .silicon import native
    lines = [check_library(), native.description()]
    for name, circuit in (("analog", next(iter(INSTRUMENT_DEMOS.values()))()), ("STM32F407", stm32_source_debugging()),
                          ("ATmega328P", load_complete_circuit(uno))):
        begin = time.monotonic()
        lines.append(f"live {name}: {check_live(circuit, 0.02) * 1000:.0f} ms simulated in {time.monotonic() - begin:.1f} s")
    print("SELF-TEST OK: " + "\n  ".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
