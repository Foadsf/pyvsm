"""Persistent gpsim PIC CPUs (PIC18F452, PIC16F84A) with real electrical input nodes.

Node/pullup syntax follows gpsim's shipped instructions_12bit/netlist.stc;
the CPU/include convention follows instructions_16bit/instructions_16bit.asm.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time

from ..backends.common import BackendError, WslRuntime, firmware_path, to_wsl
from ..backends.gpsim_hex import gpsim_image
from .common import Drive, MCUError, Snapshot


def _pin_symbols(ports):
    return {f"P{port}{bit}": f"port{port.lower()}{bit}"
            for port, width in ports for bit in range(width)}


class GpsimSession:
    """One native gpsim CPU, retained between calls; clock_hz is oscillator frequency.

    ``advance`` requests additional instruction cycles. gpsim finishes the
    current instruction at a cycle breakpoint, so snapshots expose the actual
    native cycle counter (occasionally one extra cycle), never a nominal count.
    ``advance(0, inputs)`` applies inputs and measures without executing code.
    Subclasses describe one processor: gpsim name, ports, SFRs and pull-ups.
    """
    LABEL = "PIC"
    PROCESSOR = ""
    PIN_SYMBOLS: dict[str, str] = {}
    REGISTERS: tuple[str, ...] = ()
    keep_log = True  # a continuous run would grow without limit

    def _weak_pullup(self, pin: str, direction: str, registers: dict[str, int]) -> bool:
        return False

    def __init__(self, firmware: Path, clock_hz: int, workdir: Path,
                 supply_v: float = 5.0):
        self._process = None
        self._reader = None
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._pending = b""
        self._serial = 0
        self._sources: dict[str, float] = {}
        self.cycles = 0
        self.registers: dict[str, int] = {}
        self.raw_log = ""
        self.timeout_s = 15.0
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.workdir / f"{self.PROCESSOR}_session.log"
        if not isinstance(clock_hz, int) or isinstance(clock_hz, bool) or clock_hz <= 0:
            raise MCUError(f"{self.LABEL} oscillator clock must be a positive integer")
        if not math.isfinite(supply_v) or not 1.0 <= supply_v <= 5.5:
            raise MCUError(f"{self.LABEL} supply must be finite and within 1..5.5 V")
        self.clock_hz, self.supply_v = clock_hz, supply_v
        try:
            image = firmware_path(firmware)
            if image.suffix.lower() not in (".hex", ".cod"):
                raise MCUError(f"{self.LABEL} requires HEX or COD firmware")
            runtime = WslRuntime()
            with gpsim_image(image) as loaded:
                command = runtime.command(runtime.simulator(self.LABEL),
                    ["-i", "-p", self.PROCESSOR, to_wsl(loaded)])
                # Binary LF-only stdin matters on Windows. CRLF feeds gpsim an empty
                # second line, which repeats the previous command (including run).
                self._process = subprocess.Popen(command, stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    env={**os.environ, "WSL_UTF8": "1"},
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self._reader = threading.Thread(target=self._pump, daemon=True,
                                                name=f"pyvsm-{self.PROCESSOR}-output")
                self._reader.start()
                # The answer shows that gpsim has loaded the image.
                self._exchange([f"frequency {clock_hz}", f"{self.PROCESSOR}.Vdd = {supply_v:.12g}",
                                "module library libgpsim_modules"])
            self.advance(0, {})
        except (OSError, BackendError, MCUError) as exc:
            self.close()
            raise MCUError(f"{self.LABEL} native session could not start: {exc}") from exc

    def _pump(self):
        process = self._process
        try:
            while data := os.read(process.stdout.fileno(), 65536):
                self._queue.put(data)
        except (OSError, ValueError):
            pass
        finally:
            self._queue.put(None)

    def _exchange(self, commands: list[str]) -> str:
        if self._process is None or self._process.poll() is not None:
            raise MCUError(f"{self.LABEL} native session is closed")
        self._serial += 1
        # gpsim Integer display prints the low 16 bits even for larger values.
        marker = 0xA000 + self._serial % 0x5000
        assignment = "symbol " if self._serial == 1 else ""
        commands = commands + [f"{assignment}pyvsm_sync = {marker}", "pyvsm_sync"]
        try:
            self._process.stdin.write(("\n".join(commands) + "\n").encode("ascii"))
            self._process.stdin.flush()
        except (OSError, BrokenPipeError) as exc:
            raise MCUError(f"{self.LABEL} command pipe failed: {exc}") from exc
        sentinel = re.compile(rb"\$" + f"{marker:x}".encode() + rb"\r?\n", re.I)
        end = time.monotonic() + self.timeout_s
        while not (match := sentinel.search(self._pending)):
            try:
                chunk = self._queue.get(timeout=max(0.001, end - time.monotonic()))
            except queue.Empty:
                self.close()
                raise MCUError(f"{self.LABEL} native command timed out after {self.timeout_s:g}s")
            if chunk is None:
                text = self._pending.decode("utf-8", errors="replace")
                self.close()
                raise MCUError(f"{self.LABEL} simulator exited before measurement:\n" + text)
            self._pending += chunk
        data, self._pending = self._pending[:match.end()], self._pending[match.end():]
        text = data.decode("utf-8", errors="replace")
        if self.keep_log:
            self.raw_log += text
            with self.log_path.open("a", encoding="utf-8") as log:
                log.write(text)
        if re.search(r"\*\*\*ERROR|syntax error|failed to|unable to open|unknown processor|not found"
                     r"|not a valid processor|no cpu has been selected", text, re.I):
            raise MCUError(f"{self.LABEL} simulator rejected a command:\n" + text)
        return text

    def advance(self, cycles: int, inputs: dict[str, float]) -> Snapshot:
        if not isinstance(cycles, int) or isinstance(cycles, bool) or not 0 <= cycles <= 10_000_000:
            raise MCUError(f"{self.LABEL} additional cycle budget must be 0..10000000")
        commands: list[str] = []
        for pin, voltage in inputs.items():
            if pin not in self.PIN_SYMBOLS:
                raise MCUError(f"unsupported {self.LABEL} pin: {pin}")
            if not math.isfinite(voltage):
                raise MCUError(f"{self.LABEL} external voltage is not finite: {pin}")
            source = f"pyvsm_ext_{pin.lower()}"
            if pin not in self._sources:
                commands += [f"module load pullup {source}", f"{source}.capacitance = 0",
                    f"node pyvsm_node_{pin.lower()}",
                    f"attach pyvsm_node_{pin.lower()} {self.PIN_SYMBOLS[pin]} {source}.pin"]
            commands += [f"{source}.resistance = 1000", f"{source}.voltage = {voltage:.12g}"]
        for pin in self._sources.keys() - inputs.keys():
            # The circuit disconnected this input: release its previous source.
            commands.append(f"pyvsm_ext_{pin.lower()}.resistance = 1e15")
        self._sources.update(inputs)
        previous = self.cycles
        if cycles:
            # A breakpoint at the current cycle is ignored by gpsim. For a
            # one-cycle request, execute exactly one native instruction instead.
            commands += (["step 1"] if cycles == 1 else
                         [f"break c {previous + cycles - 1}", "run"])
        commands += ["cycles", *self.REGISTERS, *self.PIN_SYMBOLS.values()]
        text = self._exchange(commands)
        counts = re.findall(r"(?:^|\n)(\d+) = 0x[0-9a-f]+", text, re.I)
        registers = {name.lower(): int(value, 16) for name, value in
                     re.findall(r"\b(" + "|".join(self.REGISTERS) + r") = 0x([0-9a-f]+)", text, re.I)}
        if not counts or set(registers) != set(self.REGISTERS):
            raise MCUError(f"{self.LABEL} did not measure all native counters/SFRs:\n" + text)
        measured = int(counts[-1])
        if cycles and ((cycles > 1 and "cycle break:" not in text)
                       or not previous + cycles <= measured <= previous + cycles + 1):
            raise MCUError(f"{self.LABEL} cycle stop mismatch: requested {previous + cycles}, measured {measured}\n" + text)
        if not cycles and measured != previous:
            raise MCUError(f"{self.LABEL} advanced during a zero-cycle measurement: {previous} -> {measured}")
        pins: dict[str, Drive] = {}
        for pin, symbol in self.PIN_SYMBOLS.items():
            # Read actual native pin direction: it includes peripheral overrides
            # and analog input modes that TRIS/LAT alone cannot describe.
            pattern = re.escape(symbol) + r"\s*\n\s*stimulus[^\n]*\n[^\n]*\n\s*Driving=(IN|OUT) drivingState=(\d+) drivenState=(\d+) bitState=(\S+)"
            matches = re.findall(pattern, text)
            if not matches:
                raise MCUError(f"{self.LABEL} native pin state missing for {pin}:\n{text}")
            direction, driving, _, state = matches[-1]
            level = int(driving) if direction == "OUT" else None
            if pin == "PA4" and level == 1:  # Native open-collector RA4 releases high.
                level = None
            pins[pin] = Drive(level, pullup=self._weak_pullup(pin, direction, registers))
        self.cycles, self.registers = measured, registers
        return Snapshot(measured, registers["pc"], pins)

    def close(self):
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    process.stdin.write(b"quit\n")
                    process.stdin.flush()
                    process.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    process.terminate()
                    process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
        finally:
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Pic18Session(GpsimSession):
    LABEL = "PIC18"  # message prefix kept from the original PIC18-only session
    PROCESSOR = "p18f452"
    PIN_SYMBOLS = _pin_symbols((("A", 7), ("B", 8), ("C", 8), ("D", 8), ("E", 3)))
    REGISTERS = tuple(f"{kind}{port}" for port in "abcde" for kind in ("port", "lat", "tris")) + ("intcon2", "pc")

    def _weak_pullup(self, pin, direction, registers):
        # INTCON2.RBPU (bit 7) is active low.
        return pin.startswith("PB") and direction == "IN" and not registers["intcon2"] & 0x80


class Pic16F84Session(GpsimSession):
    """gpsim ships a PIC16F84 core but no separate 16F84A; the two share the
    instruction set, SFR map, 68-byte RAM and port structure used here."""
    LABEL = "PIC16F84A"
    PROCESSOR = "p16f84"
    PIN_SYMBOLS = _pin_symbols((("A", 5), ("B", 8)))
    REGISTERS = ("porta", "portb", "trisa", "trisb", "option_reg", "pc")

    def _weak_pullup(self, pin, direction, registers):
        # OPTION_REG.RBPU (bit 7) is active low.
        return pin.startswith("PB") and direction == "IN" and not registers["option_reg"] & 0x80


# Backwards-compatible module constants for the PIC18 profile.
PIN_SYMBOLS = Pic18Session.PIN_SYMBOLS
REGISTERS = Pic18Session.REGISTERS
