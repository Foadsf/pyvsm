"""Real HEX execution using the existing external PIC14 XSPICE core.

This is a fixed 3 V reference testbench, separate from editor MCU placeholders.
Native files are copied into a private run directory, never changed in place.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Callable

from ..engine.ngspice_cli import find_ngspice_exe, parse_ascii_raw
from ..tempdirs import TemporaryDirectory


class FirmwareError(RuntimeError):
    """Missing runtime, invalid firmware, or failed native simulation."""


@dataclass(frozen=True)
class PinStimulus:
    """Input through 1 kohm; optional transition at a specified simulation time."""
    high: bool = False
    transition_s: float | None = None

    def spice(self) -> str:
        start = 3.0 if self.high else 0.0
        if self.transition_s is None:
            return f"DC {start:g}"
        end = 0.0 if self.high else 3.0
        return f"PWL(0 {start:g} {self.transition_s:g} {start:g} {self.transition_s + 1e-6:g} {end:g})"


@dataclass(frozen=True)
class FirmwareSettings:
    duration_s: float = 0.15
    max_step_s: float = 10e-6
    led_resistance_ohm: float = 330.0
    gp3: PinStimulus = field(default_factory=lambda: PinStimulus(True))
    gp4: PinStimulus = field(default_factory=lambda: PinStimulus(True))
    gp5: PinStimulus = field(default_factory=PinStimulus)

    def validate(self) -> None:
        for name, value, low, high in (
            ("duration", self.duration_s, 1e-6, 2.0),
            ("maximum step", self.max_step_s, 1e-8, 1e-3),
            ("LED ballast", self.led_resistance_ohm, 10.0, 1e6),
        ):
            if not math.isfinite(value) or not low <= value <= high:
                raise FirmwareError(f"{name} must be between {low:g} and {high:g}")
        if self.max_step_s > self.duration_s:
            raise FirmwareError("maximum step must not exceed duration")
        for pin in (self.gp3, self.gp4, self.gp5):
            if pin.transition_s is not None and (
                not math.isfinite(pin.transition_s) or not 0 < pin.transition_s < self.duration_s
            ):
                raise FirmwareError("input transition must lie inside the simulation duration")


@dataclass(frozen=True)
class TraceEvent:
    time_s: float
    pc: int
    cycles: int
    latch: int
    drive: int
    pullup: int
    pins: int


@dataclass
class FirmwareResult:
    source_hex: str
    firmware_sha256: str
    runtime_dll: str
    runtime_sha256: str
    time_s: list[float]
    voltages: dict[str, list[float]]
    led_currents_a: dict[str, list[float]]
    events: list[TraceEvent]
    trace_text: str
    engine_log: str
    deck: str


def _runtime_home() -> Path:
    override = os.environ.get("PIC14_COSIM_HOME")
    if override:
        return Path(override)
    # Windows-only installed reference; other platforms need an explicit runtime.
    return Path("C:/dev/scripts/ngspice_cosim") if os.name == "nt" else Path.home() / "dev/scripts/ngspice_cosim"


def find_pic_runtime() -> Path | None:
    override = os.environ.get("PIC14_COSIM_DLL")
    if override:
        candidate = Path(override)
        return candidate if candidate.is_file() else None
    for candidate in (_runtime_home() / "build/pic14_cosim.dll", _runtime_home() / "prebuilt/pic14_cosim.dll"):
        if candidate.is_file():
            return candidate
    return None


def sample_firmware() -> Path | None:
    for candidate in (_runtime_home() / "build/tester.hex", _runtime_home() / "prebuilt/tester.hex"):
        if candidate.is_file():
            return candidate
    return None


def validate_hex(data: bytes) -> int:
    """Strict checksum/extent check before handing records to the native reader.

    The core supports little-endian word records and linear address records only.
    Return the explicit config word; external oscillator configurations are refused.
    """
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError as exc:
        raise FirmwareError("firmware must be ASCII Intel HEX") from exc
    base = 0
    memory: dict[int, int] = {}
    ended = False
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if ended or not line.startswith(":") or not re.fullmatch(r":[0-9a-fA-F]+", line):
            raise FirmwareError(f"malformed Intel HEX at line {number}")
        try:
            record = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise FirmwareError(f"malformed Intel HEX at line {number}") from exc
        if len(record) < 5 or len(record) != record[0] + 5 or sum(record) & 255:
            raise FirmwareError(f"Intel HEX length/checksum failure at line {number}")
        size, kind = record[0], record[3]
        address = int.from_bytes(record[1:3], "big")
        payload = record[4:-1]
        if kind == 1 and size == 0 and address == 0:
            ended = True
        elif kind == 4 and size == 2 and address == 0:
            base = int.from_bytes(payload, "big") << 16
        elif kind == 0 and size > 0 and not (size & 1 or address & 1):
            for i, value in enumerate(payload):
                absolute = base + address + i
                if not (0 <= absolute < 0x800 or 0x4000 <= absolute < 0x4008 or
                        0x400e <= absolute < 0x4010 or 0x4200 <= absolute < 0x4300):
                    raise FirmwareError("HEX contains addresses outside PIC12F629 memory")
                if absolute in memory:
                    raise FirmwareError("HEX contains overlapping data records")
                memory[absolute] = value
        else:
            raise FirmwareError(f"unsupported Intel HEX record at line {number}")
    if not ended or 0 not in memory:
        raise FirmwareError("HEX needs program data at reset address and an EOF record")
    if 0x400e not in memory or 0x400f not in memory:
        raise FirmwareError("HEX must contain a PIC12F629 config word (internal oscillator)")
    config = (memory[0x400e] | memory[0x400f] << 8) & 0x3fff
    if config & 7 not in (4, 5):
        raise FirmwareError("external oscillator firmware is unsupported by this workbench")
    return config


_EVENT = re.compile(r"^t=([\d.eE+-]+) pc=0x([\dA-Fa-f]+) cycles=(\d+) "
                    r"latch=0x([\dA-Fa-f]+) drive=0x([\dA-Fa-f]+) "
                    r"pullup=0x([\dA-Fa-f]+) pins=0x([\dA-Fa-f]+)$", re.M)


class FirmwareRunner:
    """A single batch transient run; raises on unavailable/failed native execution."""

    def __init__(self, *, exe: str | Path | None = None, dll: str | Path | None = None,
                 pin_model: str | Path | None = None, digital_cm: str | Path | None = None,
                 temp_root: str | Path | None = None, timeout_s: float = 45.0):
        self.exe = Path(exe) if exe is not None else None
        self.dll = Path(dll) if dll is not None else None
        self.pin_model = Path(pin_model) if pin_model is not None else None
        self.digital_cm = Path(digital_cm) if digital_cm is not None else None
        self.temp_root = temp_root
        self.timeout_s = timeout_s

    @staticmethod
    def _deck(settings: FirmwareSettings) -> str:
        lines = ["PIC12F629 3V fixed reference workbench (adapted mcu_poc_circuit.inc)",
                 ".include pin_model.lib", ".model pic_fw d_cosim simulation=\"firmware.dll\"",
                 "VBAT vdd 0 DC 3", "XU1 vdd gp5 gp4 gp3 gp2 gp1 gp0 0 PIC12F629"]
        for pin in range(3):
            lines += [f"D{pin} gp{pin} k{pin} LED_GENERIC",
                      f"RLED{pin} k{pin} 0 {settings.led_resistance_ohm:g}"]
        for number, stimulus in ((3, settings.gp3), (4, settings.gp4), (5, settings.gp5)):
            lines += [f"VINPUT{number} input{number} 0 {stimulus.spice()}",
                      f"RINPUT{number} input{number} gp{number} 1k"]
        lines += [".MODEL LED_GENERIC D (IS=93.1P RS=42M N=4.61 BV=4 IBV=10U CJO=2.97P VJ=.75 M=.333 TT=4.32U)",
                  ".options reltol=1e-6", ".control",
                  "set filetype=ascii", "set noaskquit",
                  f"tran {settings.max_step_s:g} {settings.duration_s:g} 0 {settings.max_step_s:g}",
                  "write out.raw v(gp0) v(gp1) v(gp2) v(gp3) v(gp4) v(gp5) v(k0) v(k1) v(k2)",
                  "quit", ".endc", ".end"]
        return "\n".join(lines) + "\n"

    def run(self, source_hex: str | Path, settings: FirmwareSettings | None = None,
            progress: Callable[[str], None] | None = None) -> FirmwareResult:
        settings = settings or FirmwareSettings()
        settings.validate()
        update = progress or (lambda _: None)
        source = Path(source_hex).resolve()
        try:
            data = source.read_bytes()
        except OSError as exc:
            raise FirmwareError(f"cannot read HEX: {exc}") from exc
        validate_hex(data)
        exe = self.exe or (Path(found) if (found := find_ngspice_exe()) else None)
        dll = self.dll or find_pic_runtime()
        if exe is None or not exe.is_file():
            raise FirmwareError("ngspice executable unavailable; set NGSPICE_EXE")
        if dll is None or not dll.is_file():
            raise FirmwareError("PIC14 runtime DLL unavailable; set PIC14_COSIM_DLL")
        model = self.pin_model or Path(os.environ.get("PIC14_PIN_MODEL", str(dll.parent.parent / "pic12f629.lib")))
        digital = self.digital_cm or Path(os.environ.get("NGSPICE_DIGITAL_CM", str(exe.parent.parent / "lib/ngspice/digital.cm")))
        for label, path in (("PIC pin model", model), ("XSPICE digital.cm", digital)):
            if not path.is_file():
                raise FirmwareError(f"{label} unavailable: {path}")
        update("Staging private firmware and native runtime")
        with TemporaryDirectory(prefix="pyvsm_pic_", dir=self.temp_root) as temporary:
            staging = Path(temporary)
            try:
                shutil.copyfile(dll, staging / "firmware.dll")
                shutil.copyfile(model, staging / "pin_model.lib")
                (staging / "firmware.hex").write_bytes(data)
                cfg = staging / "firmware.cfg"
                cfg.write_text("hex=firmware.hex\nfosc=4e6\npwrt=0.072\ntrace=events.log\n", encoding="ascii")
                deck = self._deck(settings)
                cir = staging / "deck.cir"
                cir.write_text(deck, encoding="utf-8")
                env = os.environ.copy()
                env["PIC14_COSIM_CFG"] = str(cfg)
                update("Executing real PIC HEX in ngspice transient")
                proc = subprocess.run([str(exe), "-b", "-n", str(cir)], cwd=staging,
                                      capture_output=True, text=True, errors="replace", env=env,
                                      timeout=self.timeout_s,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except subprocess.TimeoutExpired as exc:
                raise FirmwareError(f"firmware run timed out after {self.timeout_s:g} s") from exc
            except OSError as exc:
                raise FirmwareError(f"cannot execute firmware run: {exc}") from exc
            log = (proc.stdout or "") + (proc.stderr or "")
            if proc.returncode:
                raise FirmwareError(f"ngspice exited {proc.returncode}:\n{log[-2000:]}")
            # ngspice 46 emits this contradictory Windows loader diagnostic after a
            # successful d_cosim run. Preserve it verbatim in the returned log.
            checked_log = log.lower().replace(
                "error unloading co-simulation: the operation completed successfully.", "")
            if any(word in checked_log for word in ("no firmware", "error", "aborted", "timestep too small")):
                raise FirmwareError(f"firmware analysis failed:\n{log[-2000:]}")
            raw = staging / "out.raw"
            trace_path = staging / "events.log"
            if not raw.is_file() or not trace_path.is_file():
                raise FirmwareError(f"native run produced no waveform or trace:\n{log[-2000:]}")
            trace = trace_path.read_text(errors="replace")
            if ("loaded cfg=" not in trace or "NO FIRMWARE" in trace or
                re.search(r"error=(?!none\b)", trace)):
                raise FirmwareError(f"native firmware trace does not confirm successful HEX load:\n{trace[-1200:]}")
            events = [TraceEvent(float(m[1]), int(m[2], 16), int(m[3]),
                                 *(int(m[i], 16) for i in range(4, 8))) for m in _EVENT.finditer(trace)]
            if not events:
                raise FirmwareError("native run produced no GPIO event trace")
            try:
                vectors = {name.lower(): values for name, _, values in parse_ascii_raw(raw.read_text(errors="replace"))}
            except Exception as exc:
                raise FirmwareError(f"invalid native waveform: {exc}") from exc
            times = vectors.get("time", [])
            required = [f"v(gp{i})" for i in range(6)] + [f"v(k{i})" for i in range(3)]
            if (not times or times[-1] < settings.duration_s * (1 - 1e-6) or
                any(name not in vectors or len(vectors[name]) != len(times) for name in required) or
                any(not math.isfinite(v) for values in vectors.values() for v in values)):
                raise FirmwareError("native waveforms missing, nonfinite, or truncated")
            voltages = {f"GP{i}": vectors[f"v(gp{i})"] for i in range(6)}
            currents = {f"LED_GP{i}": [v / settings.led_resistance_ohm for v in vectors[f"v(k{i})"]]
                        for i in range(3)}
            update(f"Complete: {len(times)} samples, {len(events)} GPIO events")
            return FirmwareResult(str(source), hashlib.sha256(data).hexdigest(), str(dll.resolve()),
                                  hashlib.sha256((staging / "firmware.dll").read_bytes()).hexdigest(),
                                  times, voltages, currents, events, trace, log, deck)
