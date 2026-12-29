"""Bounded subprocess routes for real, standalone digital MCU backends."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import subprocess


class BackendError(RuntimeError):
    pass


@dataclass
class BackendStatus:
    target: str
    available: bool
    detail: str


@dataclass
class DigitalResult:
    target: str
    firmware: str
    registers: dict[str, int] = field(default_factory=dict)
    raw_log: str = ""
    breakpoint_acknowledged: bool = False
    stopped: bool = False
    scope: str = "Standalone digital firmware execution; no SPICE lockstep coupling"


def to_wsl(path: str | Path) -> str:
    text = str(path)
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", text)
    return f"/mnt/{match[1].lower()}/{match[2].replace(chr(92), '/')}" if match else text


def tool(name: str, env_key: str) -> str | None:
    configured = os.environ.get(env_key)
    if configured:
        return configured if Path(configured).is_file() else None
    candidate = shutil.which(name)
    if candidate and Path(candidate).is_file():
        return str(candidate)
    if os.name == "nt":
        candidate = Path.home() / "scoop/apps/avr-gcc/current/bin" / f"{name}.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def execute(args: list[str], timeout_s: float = 20, **kwargs) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout_s,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise BackendError(f"backend could not execute within {timeout_s:g}s: {exc}") from exc
    except OSError as exc:
        raise BackendError(f"backend could not start {args[0]}: {exc}") from exc


class WslRuntime:
    def __init__(self):
        self.wsl = os.environ.get("PYVSM_WSL_EXE") or shutil.which("wsl.exe")
        self.distro = os.environ.get("PYVSM_WSL_DISTRO", "Ubuntu")
        self.root = Path(os.environ.get("PYVSM_BACKEND_ROOT", str(
            Path(__file__).resolve().parents[2] / "_local/backends/root")))
        self._home = None

    def prefix(self) -> list[str]:
        if os.name != "nt":
            return []
        if not self.wsl:
            raise BackendError("WSL is unavailable; configure PYVSM_WSL_EXE")
        return [self.wsl, "-d", self.distro, "--"]

    def run(self, command: list[str], timeout_s: float = 20):
        env = {**os.environ, "WSL_UTF8": "1"} if os.name == "nt" else dict(os.environ)
        return execute(self.prefix() + command, timeout_s, env=env)

    @property
    def home(self):
        if self._home is None:
            if os.name != "nt":
                self._home = str(Path.home())
            else:
                proc = self.run(["printenv", "HOME"])
                self._home = proc.stdout.strip()
                if proc.returncode or not self._home.startswith("/"):
                    raise BackendError("could not resolve WSL home: " + proc.stderr.strip())
        return self._home

    @property
    def ld_path(self):
        root = to_wsl(self.root)
        parts = [root + suffix for suffix in (
            "/usr/lib/x86_64-linux-gnu", "/usr/lib", "/usr/lib/gpsim")] + [
            self.home + "/.local/usr/lib/x86_64-linux-gnu",
            self.home + "/.local/lib/x86_64-linux-gnu"]
        if os.name != "nt" and os.environ.get("LD_LIBRARY_PATH"):
            parts.append(os.environ["LD_LIBRARY_PATH"])
        return ":".join(parts)

    def command(self, executable: str, args: list[str]) -> list[str]:
        if os.name != "nt":
            return [executable, *args]
        return self.prefix() + ["env", "LD_LIBRARY_PATH=" + self.ld_path, executable, *args]

    def simulator(self, target: str) -> str:
        if target == "ATmega328P":
            configured = os.environ.get("PYVSM_SIMAVR_EXE")
            if configured:
                return to_wsl(configured) if os.name == "nt" else configured
            if os.name != "nt":
                native = shutil.which("simavr")
                if native:
                    return native
            staged = self.root / "usr/bin/simavr"
            return to_wsl(staged) if staged.is_file() else self.home + "/.local/usr/bin/simavr"
        configured = os.environ.get("PYVSM_GPSIM_EXE")
        if configured:
            return to_wsl(configured) if os.name == "nt" else configured
        if os.name != "nt":
            native = shutil.which("gpsim")
            if native:
                return native
        return to_wsl(str(self.root / "usr/bin/gpsim"))


def firmware_path(path: str | Path) -> Path:
    path = Path(path).resolve()
    if not path.is_file():
        raise BackendError(f"firmware file does not exist: {path}")
    if path.suffix.lower() not in (".hex", ".elf", ".cod"):
        raise BackendError("firmware must be HEX, ELF, or COD")
    return path
