"""libngspice adapter via ctypes (shared-library API: ngSpice_Init / _Circ / _Command / _Vector).

Runs in-process, so no per-slice process spawn. A global lock serialises use because libngspice is a
singleton. Honest limitation: slices are fresh runs seeded with IC= values, not a paused background run."""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import glob
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from .base import (ACResult, DCSweepResult, NoiseResult, SimulationEngine, SimulationError,
                   SimulationResult, ac_card, build_ac_result, build_dc_sweep_result,
                   build_noise_result, build_result, dc_card, noise_card, tran_card, with_analysis)

_LOCK = threading.RLock()
_TYPE_NAMES = {1: "time", 2: "frequency", 3: "voltage", 4: "current"}


class _NgComplex(ctypes.Structure):
    _fields_ = [("cx_real", ctypes.c_double), ("cx_imag", ctypes.c_double)]


class _VectorInfo(ctypes.Structure):
    _fields_ = [("v_name", ctypes.c_char_p), ("v_type", ctypes.c_int), ("v_flags", ctypes.c_short),
                ("v_realdata", ctypes.POINTER(ctypes.c_double)), ("v_compdata", ctypes.POINTER(_NgComplex)),
                ("v_length", ctypes.c_int)]


_SendChar = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
_SendStat = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p)
_Exit = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_bool, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)
_SendData = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
_SendInit = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
_BgRunning = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_bool, ctypes.c_int, ctypes.c_void_p)


def find_library_path() -> str | None:
    """Search order: NGSPICE_LIBRARY_PATH, PATH, Conda, Scoop, KiCad, Linux, macOS."""
    env = os.environ.get("NGSPICE_LIBRARY_PATH")
    if env:
        p = Path(env)
        if p.is_file():
            return str(p)
        for name in ("ngspice.dll", "libngspice.so.0", "libngspice.so", "libngspice.dylib"):
            if (p / name).exists():
                return str(p / name)
    if sys.platform == "win32":
        for d in os.environ.get("PATH", "").split(os.pathsep):
            if d and (Path(d) / "ngspice.dll").exists():
                return str(Path(d) / "ngspice.dll")
        pats = [os.path.join(os.environ.get("CONDA_PREFIX", ""), "Library", "bin", "ngspice.dll"),
                os.path.expanduser(r"~\scoop\apps\ngspice\current\Spice64\bin\ngspice.dll"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\KiCad\*\bin\ngspice.dll"),
                r"C:\Program Files\KiCad\*\bin\ngspice.dll", r"C:\Program Files\Spice64\bin\ngspice.dll"]
    elif sys.platform == "darwin":
        pats = ["/opt/homebrew/lib/libngspice.dylib", "/usr/local/lib/libngspice.dylib"]
    else:
        found = ctypes.util.find_library("ngspice")
        if found:
            return found
        pats = ["/usr/lib/x86_64-linux-gnu/libngspice.so*", "/usr/lib64/libngspice.so*", "/usr/lib/libngspice.so*"]
    for pat in pats:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return None


def _short_name(path: str) -> str:
    """The 8.3 name of a file or folder; the same name where the drive has none, as many a second drive or USB stick."""
    short = ctypes.create_unicode_buffer(32768)
    return short.value if ctypes.windll.kernel32.GetShortPathNameW(path, short, len(short)) else path


def _private_copy(path: Path) -> str:
    """The file in a new folder that only this user can change. It stays in use until the program ends, so old ones go later."""
    folder = _short_name(tempfile.gettempdir())
    for old in Path(folder).glob("pyvsm-models-*"):
        with contextlib.suppress(OSError):              # another program may remove it at the same time
            if time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old, ignore_errors=True)
    return shutil.copy2(path, tempfile.mkdtemp(prefix="pyvsm-models-", dir=folder))


def _file_name(path: Path) -> bytes:
    """A path as ngspice can open it. On Windows it takes the code page of the system, not UTF-8 (C:\\Users\\Jörg)."""
    path = path.resolve()
    if sys.platform != "win32":
        return os.fsencode(path.as_posix())
    for name in (str, lambda p: _short_name(str(p)), _private_copy):    # the last two for letters of another alphabet
        try:
            return name(path).replace("\\", "/").encode("mbcs", "strict")
        except UnicodeEncodeError:
            pass
    raise SimulationError(f"ngspice cannot open {path}; set NGSPICE_CODE_MODEL_DIR to a folder with a plain name")


# A part of ngspice's own event-driven kind ("A..."), or something that ngspice turns into one or reads from a file.
_MAY_NEED_MODELS = re.compile(r"^\s*(a|\*#|\.inc|\.lib|\.control)|\b(poly|table|laplace|freq|cheby\w*)\b", re.I | re.M)


def _only_the_time_step(log: str) -> bool:
    """Whether the time step is all that ngspice complains about. Version 46 calls the last one 0, version 42 -1e-19."""
    return len(re.findall("timestep too small", log, re.I)) == 1 and not re.search("fatal error|error on line", log, re.I)


class LibNgspiceEngine(SimulationEngine):
    name = "libngspice"
    _lib: ctypes.CDLL | None = None
    _callbacks: list = []
    _log: list[str] = []
    _has_step_callback = False      # set by a live session, for the rest of the process
    _library_path: str | None = None
    _dll_directory = None
    _code_models: list[str] = []            # loaded
    _models_to_load: list[Path] = []        # known, but no circuit needed them yet

    def __init__(self, path: str | None = None) -> None:
        self.path = path or find_library_path()
        self._load_error = ""

    def is_available(self) -> bool:
        if not self.path:
            return False
        try:
            self._ensure_loaded()
            return True
        except Exception as exc:  # missing dependency DLL, bad architecture, ...
            self._load_error = str(exc)
            return False

    def _ensure_loaded(self) -> ctypes.CDLL:
        with _LOCK:
            if LibNgspiceEngine._lib is not None:
                if self.path != LibNgspiceEngine._library_path:
                    raise SimulationError("a different libngspice is already loaded in this process")
                return LibNgspiceEngine._lib
            if not self.path:
                raise SimulationError("libngspice not found")
            if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
                LibNgspiceEngine._dll_directory = os.add_dll_directory(str(Path(self.path).parent))
            lib = ctypes.CDLL(self.path)
            lib.ngSpice_Init.argtypes = [_SendChar, _SendStat, _Exit, _SendData, _SendInit, _BgRunning, ctypes.c_void_p]
            lib.ngSpice_Init.restype = ctypes.c_int
            lib.ngSpice_Command.argtypes = [ctypes.c_char_p]
            lib.ngSpice_Command.restype = ctypes.c_int
            lib.ngSpice_Circ.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
            lib.ngSpice_Circ.restype = ctypes.c_int
            lib.ngSpice_CurPlot.restype = ctypes.c_char_p
            lib.ngSpice_AllVecs.argtypes = [ctypes.c_char_p]
            lib.ngSpice_AllVecs.restype = ctypes.POINTER(ctypes.c_char_p)
            lib.ngGet_Vec_Info.argtypes = [ctypes.c_char_p]
            lib.ngGet_Vec_Info.restype = ctypes.POINTER(_VectorInfo)

            def on_char(msg, _id, _ud):
                LibNgspiceEngine._log.append((msg or b"").decode(errors="replace"))
                return 0

            cbs = [_SendChar(on_char), _SendStat(lambda m, i, u: 0), _Exit(lambda *a: 0),
                   # No per-sample callback: it would enter Python at every time point and nobody reads it.
                   _SendData(), _SendInit(lambda *a: 0), _BgRunning(lambda *a: 0)]
            if lib.ngSpice_Init(*cbs, None) != 0:
                raise SimulationError("ngSpice_Init failed")
            LibNgspiceEngine._callbacks = cbs  # keep alive for the process lifetime
            # Shared-library initialization does not read the installation's spinit, so its XSPICE models
            # (aswitch in device macros, the logic parts) are loaded here, by `_use_models`.
            configured = os.environ.get("NGSPICE_CODE_MODEL_DIR")
            directories = [Path(configured)] if configured else [
                Path(self.path).parent.parent / "lib/ngspice",
                Path(self.path).parent / "ngspice",
                Path(self.path).parent,
            ]
            analog = next((d / "analog.cm" for d in directories if (d / "analog.cm").is_file()), None)
            if configured and analog is None:
                raise SimulationError("NGSPICE_CODE_MODEL_DIR does not contain analog.cm")
            code_models = [analog] if analog is not None else []
            # digital.cm provides the XSPICE gates, flip-flops and A/D bridges of the logic parts.
            for extra in ("digital.cm", "xtradev.cm"):
                if analog is not None and analog.with_name(extra).is_file():
                    code_models.append(analog.with_name(extra))
            LibNgspiceEngine._code_models, LibNgspiceEngine._models_to_load = [], code_models
            LibNgspiceEngine._lib = lib
            LibNgspiceEngine._library_path = self.path
            return lib

    def load_models(self) -> None:
        """Load the XSPICE models now. Every simulation does this itself when its circuit has such parts."""
        with _LOCK:
            self._use_models(self._ensure_loaded(), "A")

    @staticmethod
    def _use_models(lib, deck: str) -> None:
        """Load the XSPICE models if this deck may need them. Call it before the deck is given to ngspice.

        At every time step ngspice walks through all types of parts it knows, in the circuit or not. The
        types of the three libraries make that a quarter slower, so they stay out until a circuit has one.
        """
        if not LibNgspiceEngine._models_to_load or not _MAY_NEED_MODELS.search(deck):
            return
        log = LibNgspiceEngine._log
        for _ in range(1000):                       # a circuit has a table with one place per known type
            log.clear()
            lib.ngSpice_Command(b"remcirc")
            if log:                                 # "there is no circuit loaded"
                break
        while LibNgspiceEngine._models_to_load:
            model = LibNgspiceEngine._models_to_load[0]
            log.clear()
            # `codemodel` splits its argument at spaces and keeps quotes as part of the name,
            # but the value of a variable stays one word.
            lib.ngSpice_Command(b'set pyvsm_model="' + _file_name(model) + b'"')
            code = lib.ngSpice_Command(b"codemodel $pyvsm_model")
            # It can also return 0 after an actual load error.
            output = "\n".join(log).lower()
            if code != 0 or any(t in output for t in ("error opening", "not found", "failed", "unable", "could not")):
                raise SimulationError(f"ngspice could not load {model.name} code models: " + output)
            LibNgspiceEngine._code_models.append(str(model))
            LibNgspiceEngine._models_to_load.pop(0)
        log.clear()

    @staticmethod
    def _samples_to_the_end(lib, plot: bytes, deck: str) -> int:
        """Samples of a transient up to the first one at its stop time, or 0 if it did not get there.

        A live session installs a step callback, which ngspice cannot remove again. From then on every
        transient in this process approaches its end in ever smaller steps, and often ends with the
        complaint that a time step became zero, although nothing is missing.
        """
        cards = [line.split() for line in deck.splitlines() if line.lower().startswith(".tran")]
        time = lib.ngGet_Vec_Info(plot + b".time") if cards else None
        if not time or not time.contents.v_realdata:
            return 0
        step, stop = float(cards[-1][1]), float(cards[-1][2])       # the card is written by `tran_card`
        values, count = time.contents.v_realdata, time.contents.v_length
        reached = next((k + 1 for k in range(count) if values[k] >= stop * (1 - 1e-9)), 0)
        # Diodes have stopped it 0.003 steps before the end.
        return reached or (count if count and values[count - 1] >= stop - 0.01 * step else 0)

    def _run(self, deck: str) -> SimulationResult:
        # Guard against degenerate all-ground decks that have no non-ground nodes (libngspice null matrix crash).
        if not any(ln.strip() and not ln.strip().startswith(("*", ".")) and
                   any(tok not in ("0", "gnd") for tok in ln.split()[1:3])
                   for ln in deck.splitlines()):
            raise SimulationError("circuit has no non-ground nodes to solve")
        lib = self._ensure_loaded()
        with _LOCK:
            LibNgspiceEngine._log.clear()
            lines = [ln for ln in deck.splitlines() if ln.strip()]
            arr = (ctypes.c_char_p * (len(lines) + 1))(*[ln.encode() for ln in lines], None)
            lib.ngSpice_Command(b"destroy all")
            self._use_models(lib, deck)
            if lib.ngSpice_Circ(arr) != 0:
                raise SimulationError("ngSpice_Circ rejected the deck:\n" + "".join(LibNgspiceEngine._log)[-1500:])
            if lib.ngSpice_Command(b"run") != 0:
                raise SimulationError("ngspice run failed:\n" + "".join(LibNgspiceEngine._log)[-1500:])
            plot = lib.ngSpice_CurPlot()
            log = "\n".join(LibNgspiceEngine._log)
            failed = any(term in log.lower() for term in (
                "run simulation(s) aborted", "timestep too small", "fatal error", "error on line"))
            samples = 0
            if LibNgspiceEngine._has_step_callback and plot and plot != b"const":
                samples = self._samples_to_the_end(lib, plot, deck)
                if samples and _only_the_time_step(log):
                    failed = False
            if not plot or plot == b"const" or failed:
                raise SimulationError("ngspice analysis failed:\n" + log[-1500:])
            names = lib.ngSpice_AllVecs(plot)
            vectors: list[tuple[str, str, list[float]]] = []
            k = 0
            while names and names[k]:
                nm = names[k].decode()
                k += 1
                vec = lib.ngGet_Vec_Info(f"{plot.decode()}.{nm}".encode())
                if not vec:
                    continue
                info = vec.contents
                if not info.v_realdata:
                    continue
                vectors.append((nm, _TYPE_NAMES.get(info.v_type, "other"),
                                [info.v_realdata[j] for j in range(samples or info.v_length)]))
            log = "".join(LibNgspiceEngine._log)
            lib.ngSpice_Command(b"remcirc")
            if not vectors:
                raise SimulationError("ngspice returned no vectors:\n" + log[-1500:])
            return build_result(vectors, log)

    def run_dc_op(self, spice_deck: str) -> SimulationResult:
        return self._run(with_analysis(spice_deck, ".op"))

    def run_transient(self, spice_deck: str, t_step: float, t_stop: float,
                      uic: bool | None = None) -> SimulationResult:
        use_ic = (" ic=" in spice_deck.lower() or ".ic " in spice_deck.lower()) if uic is None else uic
        return self._run(with_analysis(spice_deck, tran_card(t_step, t_stop, use_ic)))

    def run_ac(self, spice_deck: str, sweep_mode: str, points: int,
               f_start: float, f_stop: float) -> ACResult:
        deck = with_analysis(spice_deck, ac_card(sweep_mode, points, f_start, f_stop))
        lib = self._ensure_loaded()
        with _LOCK:
            LibNgspiceEngine._log.clear()
            lines = [ln for ln in deck.splitlines() if ln.strip()]
            arr = (ctypes.c_char_p * (len(lines) + 1))(*[ln.encode() for ln in lines], None)
            lib.ngSpice_Command(b"destroy all")
            self._use_models(lib, deck)
            if lib.ngSpice_Circ(arr) != 0:
                raise SimulationError("ngSpice_Circ rejected the deck:\n" + "".join(LibNgspiceEngine._log)[-1500:])
            if lib.ngSpice_Command(b"run") != 0:
                raise SimulationError("ngspice AC run failed:\n" + "".join(LibNgspiceEngine._log)[-1500:])
            plot = lib.ngSpice_CurPlot()
            log = "\n".join(LibNgspiceEngine._log)
            if not plot or plot == b"const" or any(term in log.lower() for term in (
                    "run simulation(s) aborted", "fatal error", "error on line")):
                raise SimulationError("ngspice AC analysis failed:\n" + log[-1500:])
            names = lib.ngSpice_AllVecs(plot)
            vectors: list[tuple[str, str, list[complex]]] = []
            k = 0
            while names and names[k]:
                nm = names[k].decode()
                k += 1
                vec = lib.ngGet_Vec_Info(f"{plot.decode()}.{nm}".encode())
                if not vec:
                    continue
                info = vec.contents
                vtype = _TYPE_NAMES.get(info.v_type, "other")
                if info.v_compdata:
                    samples = [complex(info.v_compdata[j].cx_real, info.v_compdata[j].cx_imag)
                               for j in range(info.v_length)]
                    vectors.append((nm, vtype, samples))
                elif info.v_realdata:
                    samples = [complex(info.v_realdata[j], 0.0) for j in range(info.v_length)]
                    vectors.append((nm, vtype, samples))
            log = "".join(LibNgspiceEngine._log)
            lib.ngSpice_Command(b"remcirc")
            if not vectors:
                raise SimulationError("ngspice AC returned no vectors:\n" + log[-1500:])
            return build_ac_result(vectors, log)

    def _run_real_vectors(self, deck: str, select_plot: bytes | None = None) -> tuple[list[tuple[str, str, list[float]]], str]:
        lib = self._ensure_loaded()
        with _LOCK:
            LibNgspiceEngine._log.clear()
            lines = [ln for ln in deck.splitlines() if ln.strip()]
            arr = (ctypes.c_char_p * (len(lines) + 1))(*[ln.encode() for ln in lines], None)
            lib.ngSpice_Command(b"destroy all")
            self._use_models(lib, deck)
            if lib.ngSpice_Circ(arr) != 0:
                raise SimulationError("ngSpice_Circ rejected the deck:\n" + "".join(LibNgspiceEngine._log)[-1500:])
            if lib.ngSpice_Command(b"run") != 0:
                raise SimulationError("ngspice run failed:\n" + "".join(LibNgspiceEngine._log)[-1500:])
            if select_plot is not None:
                lib.ngSpice_Command(b"setplot " + select_plot)
            plot = lib.ngSpice_CurPlot()
            log = "\n".join(LibNgspiceEngine._log)
            if not plot or plot == b"const" or any(term in log.lower() for term in (
                    "run simulation(s) aborted", "fatal error", "error on line")):
                raise SimulationError("ngspice analysis failed:\n" + log[-1500:])
            names = lib.ngSpice_AllVecs(plot)
            vectors: list[tuple[str, str, list[float]]] = []
            k = 0
            while names and names[k]:
                nm = names[k].decode()
                k += 1
                vec = lib.ngGet_Vec_Info(f"{plot.decode()}.{nm}".encode())
                if not vec:
                    continue
                info = vec.contents
                if not info.v_realdata:
                    continue
                vectors.append((nm, _TYPE_NAMES.get(info.v_type, "other"),
                                [info.v_realdata[j] for j in range(info.v_length)]))
            log = "".join(LibNgspiceEngine._log)
            lib.ngSpice_Command(b"remcirc")
            if not vectors:
                raise SimulationError("ngspice returned no vectors:\n" + log[-1500:])
            return vectors, log

    def run_dc_sweep(self, spice_deck: str, source: str,
                     v_start: float, v_stop: float, v_step: float) -> DCSweepResult:
        deck = with_analysis(spice_deck, dc_card(source, v_start, v_stop, v_step))
        vectors, log = self._run_real_vectors(deck)
        return build_dc_sweep_result(vectors, log)

    def run_noise(self, spice_deck: str, out_node: str, source: str,
                  sweep_mode: str, points: int, f_start: float, f_stop: float) -> NoiseResult:
        deck = with_analysis(spice_deck, noise_card(out_node, source, sweep_mode, points, f_start, f_stop))
        vectors, log = self._run_real_vectors(deck, select_plot=b"noise1")
        return build_noise_result(vectors, log)
