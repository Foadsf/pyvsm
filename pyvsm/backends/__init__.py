"""Digital MCU targets. Their output is not a general mixed-signal simulation."""
import os
from .common import BackendError, BackendStatus, DigitalResult, WslRuntime, execute, tool
from .avr import run_avr
from .pic18 import run_pic18

TARGETS = ("ATmega328P", "PIC18F452")


def backend_status(target: str) -> BackendStatus:
    if target not in TARGETS:
        return BackendStatus(target, False, "Unknown target")
    try:
        runtime = WslRuntime()
        executable = runtime.simulator(target)
        args = ["--list-cores"] if target == "ATmega328P" else ["--version"]
        proc = execute(runtime.command(executable, args), 10, env={**os.environ, "WSL_UTF8": "1"})
        text = (proc.stdout + proc.stderr).strip()
        if target == "ATmega328P":
            available = "atmega328p" in text.lower() and tool("avr-gdb", "PYVSM_AVR_GDB") is not None
            detail = "simavr lists atmega328p; avr-gdb found" if available else text
        else:
            available = proc.returncode == 0 and "gpsim-" in text.lower()
            detail = text
        return BackendStatus(target, available, detail)
    except BackendError as exc:
        return BackendStatus(target, False, str(exc))


def run_firmware(target: str, firmware, **kwargs) -> DigitalResult:
    if target == "ATmega328P":
        return run_avr(firmware, **kwargs)
    if target == "PIC18F452":
        return run_pic18(firmware, **kwargs)
    raise BackendError(f"unsupported digital target: {target}")
