"""Window side of a live simulation: starts the worker process and collects its frames."""

from __future__ import annotations

import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .worker import read_message, write_message


def worker_command() -> list[str]:
    if getattr(sys, "frozen", False):               # the single-file application starts itself
        return [sys.executable, "--live-worker"]
    isolated = ["-I"] if sys.flags.isolated else []  # the portable bundle ignores the user's Python
    # Not `-m`: that looks in the current folder first and would run a folder `pyvsm` that happens to lie there.
    # The worker takes the package that this process has, wherever it was found.
    package = str(Path(__file__).resolve().parents[2])
    code = (f"import sys; sys.path = [{package!r}] + [p for p in sys.path if p]; import pyvsm; del sys.path[0]; "
            "from pyvsm.live.worker import main; raise SystemExit(main())")
    return [sys.executable, *isolated, "-c", code]


def _spawn() -> subprocess.Popen:
    return subprocess.Popen(
        worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class LiveClient:
    _spare: subprocess.Popen | None = None

    @classmethod
    def prewarm(cls) -> None:
        """Start the next worker in advance: Run then answers at once instead of after its imports.

        It waits for a command and ends by itself with this process."""
        if cls._spare is None or cls._spare.poll() is not None:
            cls._spare = _spawn()

    def __init__(self, circuit, base_dir=".", run: bool = True, speed: float = 1.0,
                 max_step: float | None = None, breakpoints: tuple = ((), ()), source: bool = False,
                 only_connected: bool = False, gdb: bool = False, contact_s: float = 0.0) -> None:
        """`contact_s`: shortest simulated time that a button or key stays in a position, for clicks of a hand."""
        self.error: str | None = None
        self.details = ""
        self._extracted = None
        self.closed = False
        self._messages: queue.Queue = queue.Queue()
        self._stderr = bytearray()
        spare, LiveClient._spare = LiveClient._spare, None
        self._process = spare if spare is not None and spare.poll() is None else _spawn()
        for target in (self._read, self._read_errors):
            threading.Thread(target=target, daemon=True).start()
        self._send("start", circuit.to_dict(), str(base_dir), {
            "run": run, "speed": speed, "max_step": max_step, "source": source, "only_connected": only_connected, "gdb": gdb, "contact_s": contact_s,
            "breakpoints": (list(breakpoints[0]), list(breakpoints[1]))})

    # ---------------------------------------------------------------- transport
    def _read(self) -> None:
        try:
            while (message := read_message(self._process.stdout)) is not None:
                self._messages.put(message)
        except (OSError, ValueError):
            pass
        self._messages.put(("gone",))

    def _read_errors(self) -> None:
        try:
            while chunk := self._process.stderr.read1(4096):
                self._stderr += chunk
                del self._stderr[:-8000]
        except (OSError, ValueError):
            pass

    def _send(self, *message) -> None:
        if self.closed or self.error is not None:
            return
        try:
            write_message(self._process.stdin, message)
        except (OSError, ValueError):
            pass                                    # `gone` reports it

    # ----------------------------------------------------------------- commands
    def update(self, circuit) -> None:
        self._send("update", circuit.to_dict())

    def run(self) -> None:
        self._send("run")

    def pause(self) -> None:
        self._send("pause")

    def step(self, dt_s: float) -> None:
        self._send("step", dt_s)

    def set_breakpoints(self, lines, conditions) -> None:
        """Replace all: (controller, source file, line) and (net or pin, kind, value, label), see `NetCondition`.

        A breakpoint pauses the simulation; the next frame has the reason in `halt`."""
        self._send("breakpoints", list(lines), list(conditions))

    def source_step(self, ref: str, kind: str) -> None:
        """Run to the next source line of a controller: "into", "over" or "out"."""
        self._send("source_step", ref, kind)

    def set_gdb(self, on: bool) -> None:
        """Open or close a port for GDB or LLDB for every controller; the message ("gdb", {ref: port}) names them."""
        self._send("gdb", on)

    def set_speed(self, speed: float) -> None:
        """Simulated seconds per second; 0 runs as fast as the computer allows."""
        self._send("speed", speed)

    def send_uart(self, ref: str | None, data: bytes) -> None:
        self._send("uart", ref, data)

    # ------------------------------------------------------------------ results
    def poll(self, timeout: float = 0.0) -> list[tuple]:
        """Messages since the last call: ("frame", dict), ("rejected", text), ("notice", text), ("gdb", ports), ("resumed",) by another
        debugger, ("error", text)."""
        out = []
        while True:
            try:
                message = self._messages.get(timeout=timeout) if timeout and not out else self._messages.get_nowait()
            except queue.Empty:
                return out
            if message[0] == "frame":
                self._send("ack")
                # The connectivity is sent only when it changed.
                self._extracted = message[1]["extracted"] or self._extracted
                message[1]["extracted"] = self._extracted
            elif message[0] == "error":
                self.error, self.details = message[1], message[2]
            elif message[0] == "gone":
                if self.closed or self.error is not None:
                    continue
                self._process.wait()
                self.details = self._stderr.decode(errors="replace")
                self.error = (f"the simulation process ended unexpectedly (exit code {self._process.returncode}). "
                              + self.details.strip()[-400:])
                message = ("error", self.error)
            out.append(message)

    def wait_frame(self, steps: int | None = None, timeout: float = 30.0) -> list[tuple]:
        """Block until a frame arrives, or the frame that contains the given number of steps."""
        out, end = [], time.monotonic() + timeout
        while time.monotonic() < end:
            for message in self.poll(0.05):
                out.append(message)
                if message[0] == "error" or message[0] == "frame" and (steps is None or message[1]["steps"] >= steps):
                    return out
        raise TimeoutError("the simulation process did not answer")

    def close(self, wait: bool = True) -> None:
        if self.closed:
            return
        self._send("close")
        self.closed = True
        try:
            self._process.stdin.close()
        except OSError:
            pass
        reaper = threading.Thread(target=self._reap)
        reaper.start()
        if wait:
            reaper.join()

    def _reap(self) -> None:
        # A solver in the middle of a step cannot listen; it holds nothing worth waiting for.
        try:
            self._process.wait(0.5)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        for stream in (self._process.stdout, self._process.stderr):
            stream.close()

class _Ring:
    """Append-only array with a bounded, contiguous view of its latest values."""

    def __init__(self, capacity: int) -> None:
        self.data = np.empty(2 * capacity)
        self.capacity, self.end, self.start = capacity, 0, 0

    def extend(self, values: np.ndarray) -> None:
        values = values[-self.capacity:]
        if self.end + len(values) > len(self.data):
            keep = self.view()[-(self.capacity - len(values)):] if len(values) < self.capacity else self.data[:0]
            self.data = np.empty(2 * self.capacity)     # plots may still hold views of the old one
            self.data[:len(keep)] = keep
            self.start, self.end = 0, len(keep)
        self.data[self.end:self.end + len(values)] = values
        self.end += len(values)
        self.start = max(self.start, self.end - self.capacity)

    def view(self) -> np.ndarray:
        return self.data[self.start:self.end]


class LiveStore:
    """Rolling history of a live run. All traces have the same length as the time axis."""

    MAX_VALUES, MIN_POINTS, MAX_POINTS = 6_000_000, 20_000, 300_000

    def __init__(self) -> None:
        self.time = 0.0
        self.rate: float | None = None
        self.extracted = None
        self.volts: dict[str, float] = {}
        self.currents: dict[str, float] = {}
        self.shown_currents: dict[str, float] = {}
        self._rings: dict[str, _Ring] = {}
        self._names: tuple = ()

    def add(self, frame: dict) -> None:
        self.time, self.rate, self.extracted = frame["time"], frame["rate"], frame["extracted"]
        self.volts, self.currents = frame["volts"], frame["currents"]
        t = frame["t"]
        # Eyes and meters see the average over a frame, not the instant at its end: PWM dims an LED.
        self.shown_currents = dict(self.currents)
        if len(t) > 1 and t[-1] > t[0]:
            weights = np.diff(t) / (t[-1] - t[0])
            for name, y in frame["i"].items():
                if name.startswith("i(vsense_"):
                    self.shown_currents[name] = float(np.dot(weights, y[1:] + y[:-1]) / 2)
        if not len(t):
            return
        traces = {"t": t, **{f"v:{n}": y for n, y in frame["v"].items()}, **{f"i:{n}": y for n, y in frame["i"].items()}}
        if tuple(traces) != self._names:            # an edit changed the nets: older traces have no meaning now
            self._names = tuple(traces)
            capacity = max(self.MIN_POINTS, min(self.MAX_POINTS, self.MAX_VALUES // len(traces)))
            self._rings = {name: _Ring(capacity) for name in traces}
        for name, y in traces.items():
            self._rings[name].extend(y)

    def times(self) -> np.ndarray:
        return self._rings["t"].view() if self._rings else np.empty(0)

    def series(self, prefix: str) -> dict[str, np.ndarray]:
        return {name[2:]: ring.view() for name, ring in self._rings.items() if name.startswith(prefix + ":")}


__all__ = ["LiveClient", "LiveStore", "worker_command"]
