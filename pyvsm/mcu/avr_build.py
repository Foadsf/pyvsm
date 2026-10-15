"""Build the editable libsimavr harness locally; no package installation."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import uuid

from ..backends.common import BackendError, WslRuntime, execute, to_wsl


def build_avr_bridge(workdir: Path) -> tuple[list[str], dict[str, str]]:
    source = Path(__file__).with_name("native") / "avr_bridge.c"
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    # Concurrent sessions may share a workdir; never overwrite a running ELF.
    output = workdir / ("pyvsm-avr-bridge-" + uuid.uuid4().hex)
    environment = {**os.environ, "WSL_UTF8": "1"}
    configured = os.environ.get("PYVSM_AVR_BRIDGE")
    if os.name == "nt":
        runtime = WslRuntime()
        root = to_wsl(runtime.root)
        library = root + "/usr/lib/x86_64-linux-gnu"
        if not configured:
            command = runtime.prefix() + ["gcc", "-std=c11", "-D_POSIX_C_SOURCE=200809L",
                "-O2", "-Wall", "-Wextra", "-I" + root + "/usr/include/simavr",
                to_wsl(source), "-L" + library, "-Wl,-rpath," + library,
                "-l:libsimavr.so.2", "-o", to_wsl(output)]
            result = execute(command, 30, env=environment)
            if result.returncode:
                raise BackendError("libsimavr bridge compilation failed: " + result.stdout + result.stderr)
        return runtime.command(to_wsl(configured or output), []), environment
    if not configured:
        compiler = shutil.which("cc")
        if not compiler:
            raise BackendError("native AVR bridge needs a C compiler and libsimavr development headers")
        result = execute([compiler, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2",
            "-Wall", "-Wextra", "-I/usr/include/simavr", str(source), "-lsimavr",
            "-o", str(output)], 30)
        if result.returncode:
            raise BackendError("libsimavr bridge compilation failed: " + result.stdout + result.stderr)
    return [str(configured or output)], environment
