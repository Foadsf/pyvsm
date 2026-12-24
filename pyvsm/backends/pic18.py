"""gpsim's shipped PIC18F452 core: batch execution, breakpoints and SFR reads."""
from __future__ import annotations

from pathlib import Path
import os
import re

from ..tempdirs import TemporaryDirectory
from .common import BackendError, DigitalResult, WslRuntime, execute, firmware_path, to_wsl
from .gpsim_hex import gpsim_image

REGISTERS = ("portb", "latb", "trisb", "pc", "W")


def run_pic18(firmware: str | Path, breakpoint: int = 10, timeout_s: float = 15,
              max_cycles: int = 10000) -> DigitalResult:
    path = firmware_path(firmware)
    if path.suffix.lower() not in (".hex", ".cod"):
        raise BackendError("PIC18F452 requires a HEX or COD image")
    if not 0 <= breakpoint < 0x8000 or breakpoint % 2:
        raise BackendError("PIC18 breakpoint must be an even flash byte address below 0x8000")
    if not 1 <= timeout_s <= 60 or not 1 <= max_cycles <= 10_000_000:
        raise BackendError("timeout must be 1..60s and cycle budget 1..10000000")
    runtime = WslRuntime()
    simulator = runtime.simulator("PIC18F452")
    with TemporaryDirectory(prefix="pyvsm_pic18_") as temporary, gpsim_image(path) as image:
        script = Path(temporary) / "run.stc"
        script.write_text("\n".join([f"break e 0x{breakpoint:x}", f"break c {max_cycles}",
                                    "run", *REGISTERS, "break", "quit", ""]), encoding="ascii")
        args = ["-i", "-E", "-p", "p18f452", to_wsl(image), "-c", to_wsl(script)]
        proc = execute(runtime.command(simulator, args), timeout_s,
                       env={**os.environ, "WSL_UTF8": "1"})
        log = proc.stdout + proc.stderr
        if proc.returncode or any(term in log.lower() for term in (
                "failed to", "unable to open", "syntax error", "unknown processor")):
            raise BackendError("gpsim execution failed:\n" + log)
        registers = {name.lower(): int(value, 16) for name, value in
                     re.findall(r"\b(portb|latb|trisb|pc|W)\s*=\s*0x([0-9a-fA-F]+)", log)}
        acknowledged = "execution at line_" in log.lower() or "breakpoint" in log.lower()
        stopped = "hit a breakpoint" in log.lower()
        if not stopped or set(registers) != {name.lower() for name in REGISTERS}:
            raise BackendError("gpsim did not report a stop and all SFR measurements:\n" + log)
        if registers["pc"] != breakpoint:
            raise BackendError("gpsim reached the cycle limit before the requested breakpoint:\n" + log)
        return DigitalResult("PIC18F452", str(path), registers, log, acknowledged, stopped)
