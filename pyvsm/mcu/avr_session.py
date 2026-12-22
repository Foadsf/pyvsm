"""Persistent ATmega328P execution and GPIO injection through libsimavr."""
from __future__ import annotations

from collections import deque
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import threading

from ..backends.common import BackendError as LegacyBackendError, firmware_path, to_wsl
from .avr_build import build_avr_bridge
from .common import Drive, Snapshot, MCUError as BackendError


def _validate_image(path: Path) -> None:
    if path.suffix.lower() == ".elf":
        with path.open("rb") as image:
            header = image.read(20)
        if len(header) < 20 or header[:7] != b"\x7fELF\x01\x01\x01" or int.from_bytes(header[18:20], "little") != 83:
            raise BackendError("ELF must be a 32-bit little-endian AVR image")
        return
    if path.suffix.lower() != ".hex":
        raise BackendError("ATmega328P requires a HEX or ELF image")
    try:
        base, total, eof = 0, 0, False
        for lineno, line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
            if not line.strip():
                continue
            if eof or not line.startswith(":"):
                raise ValueError(f"record after EOF or missing colon at line {lineno}")
            record = bytes.fromhex(line[1:])
            if len(record) < 5 or len(record) != record[0] + 5 or sum(record) % 256:
                raise ValueError(f"bad record length/checksum at line {lineno}")
            count, address, kind = record[0], int.from_bytes(record[1:3], "big"), record[3]
            if kind == 0:
                if base + address + count > 32768:
                    raise ValueError("program exceeds 32768-byte ATmega328P flash")
                total += count
            elif kind == 1 and count == 0 and address == 0:
                eof = True
            elif kind in (2, 4) and count == 2 and address == 0:
                base = int.from_bytes(record[4:6], "big") << (4 if kind == 2 else 16)
            elif not (kind in (3, 5) and count == 4 and address == 0):
                raise ValueError(f"unsupported HEX record at line {lineno}")
        if not eof or not total:
            raise ValueError("missing EOF or empty flash program")
    except (ValueError, UnicodeError, OSError) as exc:
        raise BackendError(f"invalid AVR HEX image: {exc}") from exc


class AvrSession:
    """One native CPU per session. Each step stops at an instruction boundary.

    GPIO inputs use a supply/2 digital threshold, without hysteresis. The
    analog circuit is responsible for net voltages, contention and loading.
    """

    def __init__(self, firmware: Path, clock_hz: int, workdir: Path, supply_v: float = 5.0):
        self._proc = None
        self._lock = threading.Lock()
        if not isinstance(clock_hz, int) or isinstance(clock_hz, bool) or not 1 <= clock_hz <= 20_000_000:
            raise BackendError("AVR clock must be an integer in 1..20000000 Hz")
        if not math.isfinite(supply_v) or not 0 < supply_v <= 6:
            raise BackendError("AVR supply must be finite and in 0..6 V")
        self.supply_v = supply_v
        self.clock_hz = clock_hz
        self._cycles = 0
        try:
            self.firmware = firmware_path(firmware)
        except LegacyBackendError as exc:
            raise BackendError(str(exc)) from exc
        _validate_image(self.firmware)
        try:
            command, environment = build_avr_bridge(Path(workdir))
        except LegacyBackendError as exc:
            raise BackendError(str(exc)) from exc
        command += [to_wsl(self.firmware) if os.name == "nt" else str(self.firmware),
                    str(clock_hz), str(round(supply_v * 1000))]
        self._responses = queue.Queue()
        self._diagnostics = deque(maxlen=80)
        try:
            self._proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1,
                env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise BackendError(f"native AVR bridge could not start: {exc}") from exc
        self._readers = [threading.Thread(target=self._read_output, daemon=True),
                         threading.Thread(target=self._read_errors, daemon=True)]
        for reader in self._readers:
            reader.start()
        try:
            initial = self._response()
            if initial.get("frequency") != clock_hz:
                raise BackendError("native AVR clock did not match requested clock")
        except Exception:
            self.close()
            raise

    def _read_output(self):
        proc = self._proc
        try:
            for line in proc.stdout:
                if line.startswith("PYVSM "):
                    self._responses.put(line[6:])
                else:
                    self._diagnostics.append(line.rstrip())
        finally:
            self._responses.put(None)

    def _read_errors(self):
        proc = self._proc
        for line in proc.stderr:
            self._diagnostics.append(line.rstrip())

    def _response(self) -> dict:
        try:
            line = self._responses.get(timeout=15)
        except queue.Empty as exc:
            self.close()
            raise BackendError("native AVR bridge timed out after 15s") from exc
        if line is None:
            raise BackendError("native AVR bridge exited: " + "\n".join(self._diagnostics))
        try:
            payload = json.loads(line)
        except ValueError as exc:
            raise BackendError("native AVR bridge returned invalid JSON") from exc
        if not isinstance(payload, dict):
            raise BackendError("native AVR bridge returned a non-object response")
        if "error" in payload:
            raise BackendError("native AVR bridge: " + payload["error"])
        return payload

    def set_adc_voltages(self, voltages: dict[int, float]) -> None:
        """Feed live analog voltages (V) into ATmega328P ADC0..ADC5."""
        mv = [0] * 6
        for ch, volts in voltages.items():
            if not isinstance(ch, int) or isinstance(ch, bool) or not 0 <= ch <= 5:
                raise BackendError(f"invalid AVR ADC channel: {ch}")
            if not math.isfinite(volts):
                raise BackendError(f"non-finite ADC voltage on ADC{ch}")
            mv[ch] = max(0, min(6000, round(volts * 1000.0)))
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                raise BackendError("AVR session is closed or native bridge has exited")
            try:
                self._proc.stdin.write("ADC " + " ".join(str(x) for x in mv) + "\n")
                self._proc.stdin.flush()
                self._response()
            except (OSError, ValueError) as exc:
                self.close()
                raise BackendError(f"native AVR ADC update failed: {exc}") from exc

    def send_uart(self, data: bytes) -> int:
        """Queue bytes into ATmega328P UART0 RX (UDR0)."""
        if not data:
            return 0
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                raise BackendError("AVR session is closed or native bridge has exited")
            try:
                self._proc.stdin.write(f"UART_RX {data.hex()}\n")
                self._proc.stdin.flush()
                resp = self._response()
                return int(resp.get("uart_rx_queued", 0))
            except (OSError, ValueError, TypeError) as exc:
                self.close()
                raise BackendError(f"native AVR UART RX failed: {exc}") from exc

    def advance(self, cycles: int, inputs: dict[str, float]) -> Snapshot:
        if not isinstance(cycles, int) or isinstance(cycles, bool) or not 0 <= cycles <= 10_000_000:
            raise BackendError("AVR advance cycles must be an integer in 0..10000000")
        masks, values = [0, 0, 0], [0, 0, 0]
        for pin, voltage in inputs.items():
            if len(pin) != 3 or pin[:2] not in ("PB", "PC", "PD") or not pin[2].isdigit():
                raise BackendError(f"unknown AVR pin: {pin}")
            port, bit = ord(pin[1]) - ord("B"), int(pin[2])
            if bit >= (7 if port == 1 else 8) or not math.isfinite(voltage):
                raise BackendError(f"invalid AVR pin or voltage: {pin}")
            masks[port] |= 1 << bit
            values[port] |= int(voltage >= self.supply_v / 2) << bit
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                raise BackendError("AVR session is closed or native bridge has exited")
            try:
                self._proc.stdin.write(f"STEP {cycles} " + " ".join(
                    f"{masks[p]} {values[p]}" for p in range(3)) + "\n")
                self._proc.stdin.flush()
                data = self._response()
                pins = {}
                for port, (ddr, latch, physical) in zip("BCD", data["ports"]):
                    for bit in range(7 if port == "C" else 8):
                        mask = 1 << bit
                        pins[f"P{port}{bit}"] = Drive(
                            # Drive intent is the PORT latch, not a pad sample.
                            # A short can pull PIN low without changing PORT.
                            int(bool(latch & mask)) if ddr & mask else None,
                            bool(latch & mask) if not ddr & mask else False)
                uart_hex = data.get("uart_tx", "")
                uart_tx = bytes.fromhex(uart_hex) if uart_hex else b""
                elapsed, self._cycles = data["cycles"] - self._cycles, data["cycles"]
                high = {f"P{port}{bit}": min(1.0, count / elapsed)
                        for port, counts in zip("BCD", data.get("high", ()))
                        for bit, count in enumerate(counts)} if elapsed > 0 else {}
                return Snapshot(cycles=data["cycles"], pc=data["pc"], pins=pins, uart_tx=uart_tx, high=high)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.close()
                raise BackendError(f"native AVR exchange failed: {exc}") from exc

    def close(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.stdin.write("QUIT\n")
                proc.stdin.flush()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait(timeout=2)
        for reader in getattr(self, "_readers", ()):
            reader.join(timeout=0.5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                try:
                    stream.close()
                except OSError:
                    # A failed WSL exec can reject the buffered stdin flush.
                    # Preserve the meaningful startup/protocol error.
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
