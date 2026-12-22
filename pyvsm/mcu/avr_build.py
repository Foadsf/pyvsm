"""Build the editable libsimavr harness locally; no package installation."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import uuid

from ..backends.common import BackendError, WslRuntime, execute, to_wsl


def _cached_bridge(source: Path, command: list[str]) -> Path:
    """Compiled bridges are kept per user; source and compiler command are part of the name."""
    root = os.environ.get("PYVSM_BRIDGE_CACHE")
    if not root:
        base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME")
        root = Path(base or Path.home() / ".cache") / "pyvsm" / "bridge"
    digest = hashlib.sha256(source.read_bytes() + "\0".join(command).encode("utf-8")).hexdigest()
    return Path(root) / f"avr-bridge-{digest[:20]}"


def _compile(source: Path, workdir: Path, command, env=None) -> Path:
    cached = _cached_bridge(source, command("OUTPUT"))
    if cached.is_file():
        return cached
    # Concurrent sessions may compile at the same time; never overwrite a running file.
    output = workdir / ("pyvsm-avr-bridge-" + uuid.uuid4().hex)
    result = execute(command(str(output)), 60, env=env)
    if result.returncode:
        raise BackendError("libsimavr bridge compilation failed: " + result.stdout + result.stderr)
    try:
        cached.parent.mkdir(parents=True, exist_ok=True)
        temporary = cached.with_name(output.name)
        shutil.copy2(output, temporary)
        os.replace(temporary, cached)
    except OSError:
        return output  # an unwritable cache only costs the time to compile
    return cached


def build_avr_bridge(workdir: Path) -> tuple[list[str], dict[str, str]]:
    source = Path(__file__).with_name("native") / "avr_bridge.c"
    workdir = Path(workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    environment = {**os.environ, "WSL_UTF8": "1"}
    configured = os.environ.get("PYVSM_AVR_BRIDGE")
    if os.name == "nt":
        runtime = WslRuntime()
        root = to_wsl(runtime.root)
        library = root + "/usr/lib/x86_64-linux-gnu"
        if not configured:
            configured = _compile(source, workdir, lambda output: runtime.prefix() + ["gcc", "-std=c11",
                "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra", "-I" + root + "/usr/include/simavr",
                to_wsl(source), "-L" + library, "-Wl,-rpath," + library,
                "-l:libsimavr.so.2", "-o", to_wsl(output)], environment)
        return runtime.command(to_wsl(configured), []), environment
    if not configured:
        compiler = shutil.which("cc")
        if not compiler:
            raise BackendError("native AVR bridge needs a C compiler and libsimavr development headers")
        configured = _compile(source, workdir, lambda output: [compiler, "-std=c11", "-D_POSIX_C_SOURCE=200809L",
            "-O2", "-Wall", "-Wextra", "-I/usr/include/simavr", str(source), "-lsimavr", "-o", output])
    return [str(configured)], environment
