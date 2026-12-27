"""ngspice batch adapter: `ngspice -b` subprocess + ASCII raw-file parser."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..tempdirs import TemporaryDirectory
from .base import (ACResult, DCSweepResult, NoiseResult, SimulationEngine, SimulationError,
                   SimulationResult, ac_card, build_ac_result, build_dc_sweep_result,
                   build_noise_result, build_result, dc_card, noise_card, tran_card, with_analysis)


def find_ngspice_exe() -> str | None:
    env = os.environ.get("NGSPICE_EXE")
    if env and Path(env).exists():
        return env
    for cand in ("ngspice_con", "ngspice"):
        found = shutil.which(cand)
        if found:
            return found
    patterns: list[str] = []
    if sys.platform == "win32":
        patterns = [r"C:\Program Files\Qucs-S\bin\ngspice_con.exe",
                    r"C:\Program Files\Spice64\bin\ngspice_con.exe",
                    os.path.expanduser(r"~\scoop\apps\ngspice\current\Spice64\bin\ngspice_con.exe"),
                    r"C:\Program Files\ngspice*\bin\ngspice_con.exe"]
    else:
        patterns = ["/usr/bin/ngspice", "/usr/local/bin/ngspice", "/opt/homebrew/bin/ngspice"]
    for pat in patterns:
        for hit in glob.glob(pat):
            return hit
    return None


def parse_ascii_raw(text: str) -> list[tuple[str, str, list[float]]]:
    try:
        return _parse_ascii_raw(text)
    except (ValueError, IndexError) as exc:
        raise SimulationError("invalid or truncated ngspice rawfile") from exc


def _parse_ascii_raw(text: str) -> list[tuple[str, str, list[float]]]:
    """Parse an ngspice ASCII rawfile (first plot) into (name, type, samples) vectors."""
    lines = text.splitlines()
    n_vars = n_points = 0
    var_defs: list[tuple[str, str]] = []
    i = 0
    complex_data = False
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("Flags:") and "complex" in ln:
            complex_data = True
        elif ln.startswith("No. Variables:"):
            n_vars = int(ln.split(":")[1])
        elif ln.startswith("No. Points:"):
            n_points = int(ln.split(":")[1])
        elif ln.startswith("Variables:"):
            for j in range(n_vars):
                parts = lines[i + 1 + j].split()
                var_defs.append((parts[1], parts[2]))
            i += n_vars
        elif ln.startswith("Values:"):
            i += 1
            break
        i += 1
    if complex_data or not var_defs or n_points <= 0:
        raise SimulationError("unsupported or empty rawfile")
    data: list[list[float]] = [[] for _ in var_defs]
    tokens = [ln for ln in lines[i:] if ln.strip()]
    pos = 0
    try:
        for point in range(n_points):
            first = tokens[pos].split()
            pos += 1
            if int(first[0]) != point:
                raise ValueError("invalid point index")
            data[0].append(float(first[1]))
            for k in range(1, n_vars):
                data[k].append(float(tokens[pos].split()[0]))
                pos += 1
    except (ValueError, IndexError) as exc:
        raise SimulationError("invalid or truncated ngspice rawfile") from exc
    return [(name, vtype, data[k]) for k, (name, vtype) in enumerate(var_defs)]


def parse_ascii_raw_complex(text: str) -> list[tuple[str, str, list[complex]]]:
    try:
        return _parse_ascii_raw_complex(text)
    except (ValueError, IndexError) as exc:
        raise SimulationError("invalid or truncated ngspice complex rawfile") from exc


def _parse_complex_token(tok: str) -> complex:
    if "," in tok:
        re_s, im_s = tok.split(",", 1)
        return complex(float(re_s), float(im_s))
    return complex(float(tok), 0.0)


def _parse_ascii_raw_complex(text: str) -> list[tuple[str, str, list[complex]]]:
    lines = text.splitlines()
    n_vars = n_points = 0
    var_defs: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("No. Variables:"):
            n_vars = int(ln.split(":")[1])
        elif ln.startswith("No. Points:"):
            n_points = int(ln.split(":")[1])
        elif ln.startswith("Variables:"):
            for j in range(n_vars):
                parts = lines[i + 1 + j].split()
                var_defs.append((parts[1], parts[2]))
            i += n_vars
        elif ln.startswith("Values:"):
            i += 1
            break
        i += 1
    if not var_defs or n_points <= 0:
        raise SimulationError("unsupported or empty AC rawfile")
    data: list[list[complex]] = [[] for _ in var_defs]
    tokens = [ln for ln in lines[i:] if ln.strip()]
    pos = 0
    for point in range(n_points):
        first = tokens[pos].split()
        pos += 1
        if int(first[0]) != point:
            raise ValueError("invalid point index")
        data[0].append(_parse_complex_token(first[1]))
        for k in range(1, n_vars):
            data[k].append(_parse_complex_token(tokens[pos].split()[0]))
            pos += 1
    return [(name, vtype, data[k]) for k, (name, vtype) in enumerate(var_defs)]


class CliNgspiceEngine(SimulationEngine):
    name = "ngspice-cli"

    def __init__(self, exe: str | None = None, timeout_s: float = 60.0) -> None:
        self.exe = exe or find_ngspice_exe()
        self.timeout_s = timeout_s

    def is_available(self) -> bool:
        return bool(self.exe and Path(self.exe).is_file())

    def _run_raw(self, deck: str, pre_write: list[str] | None = None) -> tuple[str, str]:
        if not self.exe:
            raise SimulationError("ngspice executable not found")
        with TemporaryDirectory(prefix="pyvsm_") as tmp:
            raw = Path(tmp) / "out.raw"
            body = [ln for ln in deck.splitlines() if ln.strip().lower() != ".end"]
            body += [".control", "set filetype=ascii", "set noaskquit", "run",
                     *(pre_write or []), 'write out.raw', "quit", ".endc", ".end"]
            cir = Path(tmp) / "deck.cir"
            cir.write_text("\n".join(body) + "\n", encoding="utf-8")
            try:
                proc = subprocess.run([self.exe, "-b", "-n", str(cir)], capture_output=True, text=True,
                                      timeout=self.timeout_s, cwd=tmp,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise SimulationError(f"ngspice timed out after {self.timeout_s}s") from exc
            except OSError as exc:
                raise SimulationError(f"cannot launch ngspice: {exc}") from exc
            log = (proc.stdout or "") + (proc.stderr or "")
            if proc.returncode != 0:
                raise SimulationError(f"ngspice exited {proc.returncode}:\n" + log[-1500:])
            if any(term in log.lower() for term in ("run simulation(s) aborted", "timestep too small", "fatal error", "error on line")):
                raise SimulationError("ngspice analysis failed:\n" + log[-1500:])
            if not raw.exists():
                raise SimulationError("ngspice produced no output:\n" + log[-1500:])
            return raw.read_text(errors="replace"), log

    def _run(self, deck: str) -> SimulationResult:
        raw_text, log = self._run_raw(deck)
        return build_result(parse_ascii_raw(raw_text), log)

    def run_dc_op(self, spice_deck: str) -> SimulationResult:
        return self._run(with_analysis(spice_deck, ".op"))

    def run_transient(self, spice_deck: str, t_step: float, t_stop: float,
                      uic: bool | None = None) -> SimulationResult:
        use_ic = (" ic=" in spice_deck.lower() or ".ic " in spice_deck.lower()) if uic is None else uic
        return self._run(with_analysis(spice_deck, tran_card(t_step, t_stop, use_ic)))

    def run_ac(self, spice_deck: str, sweep_mode: str, points: int,
               f_start: float, f_stop: float) -> ACResult:
        raw_text, log = self._run_raw(with_analysis(spice_deck, ac_card(sweep_mode, points, f_start, f_stop)))
        return build_ac_result(parse_ascii_raw_complex(raw_text), log)

    def run_dc_sweep(self, spice_deck: str, source: str,
                     v_start: float, v_stop: float, v_step: float) -> DCSweepResult:
        raw_text, log = self._run_raw(with_analysis(spice_deck, dc_card(source, v_start, v_stop, v_step)))
        return build_dc_sweep_result(parse_ascii_raw(raw_text), log)

    def run_noise(self, spice_deck: str, out_node: str, source: str,
                  sweep_mode: str, points: int, f_start: float, f_stop: float) -> NoiseResult:
        deck = with_analysis(spice_deck, noise_card(out_node, source, sweep_mode, points, f_start, f_stop))
        raw_text, log = self._run_raw(deck, pre_write=["setplot noise1"])
        return build_noise_result(parse_ascii_raw(raw_text), log)
