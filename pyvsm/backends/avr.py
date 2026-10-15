"""simavr GDB-stub execution of ATmega328P firmware; register/address debugging."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import threading
import time

from .common import BackendError, DigitalResult, WslRuntime, execute, firmware_path, to_wsl, tool

_LOCK = threading.Lock()
REGISTERS = {"PINB": 0x800023, "DDRB": 0x800024, "PORTB": 0x800025,
             "PINC": 0x800026, "DDRC": 0x800027, "PORTC": 0x800028,
             "PIND": 0x800029, "DDRD": 0x80002A, "PORTD": 0x80002B}


def run_avr(firmware: str | Path, breakpoint: int = 10, timeout_s: float = 15,
            frequency_hz: int = 16_000_000) -> DigitalResult:
    path = firmware_path(firmware)
    if path.suffix.lower() not in (".hex", ".elf"):
        raise BackendError("ATmega328P requires a HEX or ELF image")
    if not 0 <= breakpoint < 0x8000 or breakpoint % 2:
        raise BackendError("AVR breakpoint must be an even flash byte address below 0x8000")
    if not 1 <= timeout_s <= 60 or not 1 <= frequency_hz <= 20_000_000:
        raise BackendError("timeout must be 1..60s and clock 1..20000000Hz")
    debugger = tool("avr-gdb", "PYVSM_AVR_GDB")
    if not debugger:
        raise BackendError("avr-gdb not found; set PYVSM_AVR_GDB")
    runtime = WslRuntime()
    simulator = runtime.simulator("ATmega328P")
    linux_fw = to_wsl(path)
    with _LOCK:
        with socket.socket() as port:
            port.settimeout(0.2)
            if port.connect_ex(("127.0.0.1", 1234)) == 0:
                raise BackendError("simavr GDB port 1234 is already in use")
        invocation = ["env", "LD_LIBRARY_PATH=" + runtime.ld_path, "stdbuf", "-oL", "timeout",
                      f"{timeout_s:g}s", simulator, "-g", "-m", "atmega328p",
                      "-f", str(frequency_hz), linux_fw]
        # Capture the Linux wrapper PID so cleanup targets only this launched process.
        script = "printf 'PYVSM_PID=%s\\n' \"$$\"; exec " + shlex.join(invocation)
        proc = subprocess.Popen(runtime.prefix() + ["bash", "-lc", script], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env={**os.environ, "WSL_UTF8": "1"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lines = []
        reader = threading.Thread(target=lambda: lines.extend(iter(proc.stdout.readline, "")), daemon=True)
        reader.start()
        debug_log = ""
        try:
            deadline = time.monotonic() + min(timeout_s, 10)
            while time.monotonic() < deadline:
                if "listening" in "".join(lines).lower() and "1234" in "".join(lines):
                    break
                if proc.poll() is not None:
                    raise BackendError("simavr exited before debugger startup: " + "".join(lines))
                time.sleep(0.05)
            else:
                raise BackendError("simavr debugger did not become reachable: " + "".join(lines))
            args = [debugger, "-q", "-nx", "-batch"]
            if path.suffix.lower() == ".elf":
                args += [str(path)]
            commands = ["set pagination off", "set confirm off", "target remote 127.0.0.1:1234",
                        f"break *0x{breakpoint:x}", "continue", "info registers pc"]
            commands += [f'printf "PYVSM_{name}=%u\\n", *(unsigned char*)0x{address:x}'
                         for name, address in REGISTERS.items()]
            # simavr does not implement the RSP detach packet. Disconnect locally, then stop
            # our own Linux wrapper in finally; never report a detach failure as success.
            commands += ["disconnect"]
            for command in commands:
                args += ["-ex", command]
            result = execute(args, timeout_s)
            debug_log = result.stdout + result.stderr
            if result.returncode or "Breakpoint 1," not in debug_log:
                raise BackendError("AVR breakpoint stop was not observed:\n" + debug_log)
            registers = {name: int(value) for name, value in re.findall(r"PYVSM_(\w+)=(\d+)", debug_log)}
            if set(registers) != set(REGISTERS):
                raise BackendError("AVR debugger did not report all requested registers:\n" + debug_log)
            return DigitalResult("ATmega328P", str(path), registers, debug_log + "\n" + "".join(lines),
                                 "Breakpoint 1 at" in debug_log, True)
        finally:
            pid = re.search(r"PYVSM_PID=(\d+)", "".join(lines))
            if pid:
                runtime.run(["kill", "-TERM", pid[1]], 5)
            if proc.poll() is None:
                try:
                    proc.communicate(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
            reader.join(timeout=1)
