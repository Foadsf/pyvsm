"""Board Link server: one simulation, any number of TCP clients (docs/BOARD_LINK.md).

One thread owns the simulation and advances it. Clients leave their inputs in a queue and
read a snapshot of the last step, so a slow client never delays the simulation.
"""
from __future__ import annotations

import base64
from collections import deque
import json
import queue
import re
import socket
import socketserver
import threading
import time
from typing import Any, Callable

from .profile import SignalError

PROTOCOL = "board-link"
VERSION = "1.0"
MAX_REQUEST = 1 << 20
MAX_UART_BACKLOG = 1 << 16
_REQUEST_TIMEOUT_S = 30.0


def server_version() -> str:
    from .. import __version__
    return __version__


class LinkError(Exception):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.payload = {"code": code, "message": message, **details}


class SimulationRunner:
    """Runs a simulation in its own thread, at most as fast as `speed` times real time."""

    def __init__(self, simulation, tick_s: float | None = None, speed: float = 1.0, paused: bool = False):
        self.sim = simulation
        self.tick_s = tick_s if tick_s is not None else (simulation.step_s / speed if speed > 0 else 0.0)
        self._calls: queue.SimpleQueue = queue.SimpleQueue()
        self._condition = threading.Condition()
        self._pending: list[dict[str, Any]] = []
        self._requested = self._applied = 0
        self._stop = False
        self._wake = threading.Event()
        self.state = "paused" if paused else "running"
        self.error = ""
        self._history: deque[tuple[float, float]] = deque(maxlen=4096)
        self._uart_sinks: list[Callable[[bytes], None]] = []
        profile = getattr(simulation, "profile", None)
        self._watchdog_s: float | None = getattr(profile, "watchdog_s", None)
        self._safe_values: dict[str, Any] = profile.safe_values() if profile and hasattr(profile, "safe_values") else {}
        self._writers: dict[int, float] = {}
        self._publish()
        self._thread = threading.Thread(target=self._run, name="board-link-simulation", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()
        with self._condition:
            self._condition.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout=20)
        self.sim.close()

    # ---------------------------------------------------------- simulation thread
    def _run(self) -> None:
        deadline = time.monotonic()
        while not self._stop:
            self._execute_calls()
            if self.state != "running":
                self._wake.wait(0.05)
                self._wake.clear()
                deadline = time.monotonic()
                continue
            self._advance(None)
            deadline += self.tick_s
            now = time.monotonic()
            if deadline < now:  # slower than requested: do not try to catch up
                deadline = now
            while not self._stop and (left := deadline - time.monotonic()) > 0:
                self._wake.wait(left)
                if self._wake.is_set():
                    self._wake.clear()
                    self._execute_calls()

    def _execute_calls(self) -> None:
        while True:
            try:
                function, reply = self._calls.get_nowait()
            except queue.Empty:
                return
            try:
                reply.put((function(), None))
            except Exception as exc:  # delivered to the caller
                reply.put((None, exc))

    def _advance(self, dt_s: float | None) -> None:
        with self._condition:
            self._expire_writers_locked()
            pending, self._pending, sequence = self._pending, [], self._requested
        try:
            for values in pending:
                self.sim.write(values)
            self.sim.step(dt_s)
        except Exception as exc:
            self.state, self.error = "failed", str(exc)
        self._history.append((time.monotonic(), self.sim.sim_time_s))
        data = bytes(self.sim.uart_tx)
        self.sim.uart_tx.clear()
        with self._condition:
            self._applied = sequence
            self._publish()
            sinks = list(self._uart_sinks) if data else ()
            self._condition.notify_all()
        for sink in sinks:
            sink(data)

    def _publish(self) -> None:
        self._snapshot = dict(self.sim.values)
        self._aux_snapshot = dict(getattr(self.sim, "auxiliary_values", {}))
        self._sim_time = self.sim.sim_time_s

    def _expire_writers_locked(self) -> None:
        if self._watchdog_s is None or not self._safe_values or not self._writers:
            return
        now = time.monotonic()
        expired = [sid for sid, last_seen in self._writers.items() if now - last_seen > self._watchdog_s]
        if expired:
            for sid in expired:
                self._writers.pop(sid, None)
            self._pending.append(dict(self._safe_values))
            self._requested += 1

    def touch_writer(self, session_id: int) -> None:
        with self._condition:
            if session_id in self._writers:
                self._writers[session_id] = time.monotonic()

    def disconnect_writer(self, session_id: int) -> None:
        with self._condition:
            was_writer = self._writers.pop(session_id, None) is not None
            if was_writer and self._safe_values:
                self._pending.append(dict(self._safe_values))
                self._requested += 1
                self._wake.set()

    def call(self, function: Callable[[], Any]) -> Any:
        """Execute a function in the simulation thread, between two steps."""
        reply: queue.SimpleQueue = queue.SimpleQueue()
        self._calls.put((function, reply))
        self._wake.set()
        try:
            result, error = reply.get(timeout=_REQUEST_TIMEOUT_S)
        except queue.Empty:
            raise LinkError("simulation_failed", "the simulation does not respond") from None
        if error is not None:
            raise error
        return result

    # ------------------------------------------------------------- client threads
    def add_uart_sink(self, sink: Callable[[bytes], None]) -> None:
        with self._condition:
            self._uart_sinks.append(sink)

    def remove_uart_sink(self, sink: Callable[[bytes], None]) -> None:
        with self._condition:
            if sink in self._uart_sinks:
                self._uart_sinks.remove(sink)

    def exchange(self, values: dict[str, Any], sync: bool,
                 writer_id: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        regular, _aux, now = self.exchange_with_aux(values, sync, writer_id=writer_id)
        return regular, now

    def exchange_with_aux(self, values: dict[str, Any], sync: bool,
                          writer_id: int | None = None) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        checked = self.sim.check(values)
        with self._condition:
            if checked:
                self._pending.append(checked)
                if writer_id is not None:
                    self._writers[writer_id] = time.monotonic()
            if checked or sync:
                self._requested += 1
            wanted = self._requested
            if sync:
                end = time.monotonic() + _REQUEST_TIMEOUT_S
                while self._applied < wanted and self.state == "running" and not self._stop:
                    if not self._condition.wait(max(0.0, end - time.monotonic())):
                        raise LinkError("simulation_failed", "the simulation does not advance")
            if self.state == "failed":
                raise LinkError("simulation_failed", self.error)
            return dict(self._snapshot), dict(self._aux_snapshot), self.time()

    def send_uart(self, data: bytes) -> None:
        self.call(lambda: self.sim.queue_uart(data))

    def time(self) -> dict[str, Any]:
        now = time.monotonic()
        recent = [(wall, sim) for wall, sim in list(self._history) if now - wall <= 2.0]
        factor = None
        if len(recent) > 1 and recent[-1][0] > recent[0][0]:
            factor = round((recent[-1][1] - recent[0][1]) / (recent[-1][0] - recent[0][0]), 3)
        return {"sim_s": round(self._sim_time, 6), "step_s": self.sim.step_s, "state": self.state,
                "realtime_factor": factor if self.state == "running" else None}

    def control(self, action: str, duration_s: float | None = None) -> None:
        if action == "run" and self.state == "failed":
            raise LinkError("simulation_failed", self.error + " (reset the board first)")
        if action not in ("run", "pause", "reset", "step"):
            raise LinkError("bad_request", f"unknown action {action!r}")
        self.call(lambda: self._control(action, duration_s))

    def _control(self, action: str, duration_s: float | None) -> None:
        if action == "run":
            self.state = "running"
        elif action == "pause":
            if self.state == "running":
                self.state = "paused"
        elif action == "reset":
            try:
                self.sim.reset()
            except Exception as exc:
                self.state, self.error = "failed", str(exc)
                raise LinkError("simulation_failed", self.error) from exc
            if self.state == "failed":
                self.state = "paused"
            self.error = ""
            self._history.clear()
            with self._condition:
                self._pending.clear()
                self._applied = self._requested
                self._publish()
                self._condition.notify_all()
        elif action == "step":
            if self.state != "paused":
                raise LinkError("not_paused", "single steps need a paused simulation")
            remaining = self.sim.step_s if duration_s is None else duration_s
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)) or not 0 < remaining <= 10:
                raise LinkError("bad_request", "duration_s must be within 0..10")
            while remaining > 1e-9 and self.state != "failed":
                dt = min(self.sim.step_s, remaining)
                self._advance(dt)
                remaining -= dt
            if self.state == "failed":
                raise LinkError("simulation_failed", self.error)
        with self._condition:
            self._condition.notify_all()


class LinkSession:
    """The protocol state of one client."""

    def __init__(self, runner: SimulationRunner, legacy: Callable[[dict], dict] | None = None):
        self.runner = runner
        self.legacy = legacy
        self.greeted = False
        self.closing = False
        self._uart = bytearray()
        self._uart_lost = False
        self._lock = threading.Lock()
        self._uart_names = [s.name for s in getattr(runner.sim, "profile").outputs().values() if s.type == "bytes"]
        if self._uart_names:
            runner.add_uart_sink(self._on_uart)

    def close(self) -> None:
        self.runner.disconnect_writer(id(self))
        self.runner.remove_uart_sink(self._on_uart)

    def _on_uart(self, data: bytes) -> None:
        with self._lock:
            self._uart.extend(data)
            if len(self._uart) > MAX_UART_BACKLOG:
                del self._uart[:-MAX_UART_BACKLOG]
                self._uart_lost = True

    def handle_line(self, line: bytes) -> dict[str, Any]:
        try:
            request = json.loads(line.decode("utf-8"))
        except ValueError:
            return _failure(LinkError("bad_request", "a request is one JSON object per line").payload)
        if not isinstance(request, dict):
            return _failure(LinkError("bad_request", "a request is one JSON object per line").payload)
        if "op" not in request and self.legacy is not None:
            return self.legacy(request)
        try:
            reply = {"ok": True, **self._handle(request)}
        except LinkError as exc:
            reply = _failure(exc.payload)
        except SignalError as exc:
            reply = _failure({"code": exc.code, "message": str(exc), "signal": exc.signal})
        except Exception as exc:
            reply = _failure({"code": "simulation_failed", "message": str(exc)})
        if "id" in request:
            reply["id"] = request["id"]
        return reply

    def _handle(self, request: dict[str, Any]) -> dict[str, Any]:
        self.runner.touch_writer(id(self))
        op = request.get("op")
        if op == "hello":
            return self._hello(request)
        if not self.greeted:
            raise LinkError("hello_required", "the first request must be `hello`")
        if op == "exchange":
            return self._exchange(request)
        if op == "control":
            self.runner.control(request.get("action"), request.get("duration_s"))
            return {"time": self.runner.time()}
        if op == "ping":
            return {}
        if op == "bye":
            self.closing = True
            return {}
        raise LinkError("unknown_op", f"unknown operation {op!r}")

    def _hello(self, request: dict[str, Any]) -> dict[str, Any]:
        if request.get("protocol") != PROTOCOL:
            self.closing = True
            raise LinkError("bad_request", f"protocol must be {PROTOCOL!r}")
        match = re.fullmatch(r"(\d+)\.(\d+)", str(request.get("version")))
        if match is None or match[1] != VERSION.split(".")[0]:
            self.closing = True
            raise LinkError("version_mismatch",
                            f"this server speaks {PROTOCOL} {VERSION}, the client {request.get('version')}",
                            supported=VERSION)
        self.greeted = True
        return {"protocol": PROTOCOL, "version": VERSION, "server": {"name": "PyVSM", "version": server_version()},
                "description": self.runner.sim.describe(), "time": self.runner.time()}

    def _exchange(self, request: dict[str, Any]) -> dict[str, Any]:
        values = request.get("set", {})
        names = request.get("get")
        if not isinstance(values, dict) or not (names is None or isinstance(names, list)):
            raise LinkError("bad_request", "`set` is an object, `get` a list of names")
        profile = self.runner.sim.profile
        outputs = profile.outputs()
        aux_outputs = profile.auxiliary_outputs() if hasattr(profile, "auxiliary_outputs") else {}
        for name in names or ():
            if name not in outputs and name not in aux_outputs:
                raise SignalError("unknown_signal", f"there is no output {name!r}", str(name))
        result, aux_result, now = self.runner.exchange_with_aux(values, bool(request.get("sync", False)), writer_id=id(self))
        reply: dict[str, Any] = {"time": now}
        for name in self._uart_names:
            if names is None or name in names:
                with self._lock:
                    result[name] = base64.b64encode(bytes(self._uart)).decode("ascii")
                    self._uart.clear()
                    if self._uart_lost:
                        reply["uart_overflow"] = True
                        self._uart_lost = False
        if names is None:
            reply["values"] = result
        else:
            combined = {**aux_result, **result}
            reply["values"] = {name: combined[name] for name in names}
        return reply


def _failure(error: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False, "error": {key: value for key, value in error.items() if value is not None}}


class _TcpServer(socketserver.ThreadingTCPServer):
    # On Windows this option would let a second server take over the port.
    allow_reuse_address = __import__("os").name != "nt"
    daemon_threads = True


_HTTP = re.compile(rb"(GET|POST|PUT|HEAD|OPTIONS|DELETE|PATCH) ")


class LinkServer:
    """Accepts clients of the protocol and, on another port, one raw connection to the UART."""

    def __init__(self, runner: SimulationRunner, host: str = "127.0.0.1", port: int = 0,
                 uart_port: int | None = None, legacy: Callable[[dict], dict] | None = None):
        self.runner = runner
        server = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                session = LinkSession(runner, legacy)
                server._connections.add(self.request)
                try:
                    while not session.closing:
                        line = self.rfile.readline(MAX_REQUEST + 1)
                        if not line or _HTTP.match(line):  # a browser must not reach the simulator
                            return
                        if len(line) > MAX_REQUEST:
                            reply = _failure({"code": "bad_request", "message": "the request is too long"})
                            session.closing = True
                        elif not line.strip():
                            continue
                        else:
                            reply = session.handle_line(line)
                        self.wfile.write(json.dumps(reply).encode("utf-8") + b"\n")
                except OSError:
                    pass  # the client is gone
                finally:
                    server._connections.discard(self.request)
                    session.close()

        self._connections: set[socket.socket] = set()
        self._tcp = _TcpServer((host, port), Handler)
        self.port = self._tcp.server_address[1]
        self._uart = None
        self.uart_port = None
        if uart_port is not None:
            try:
                self._uart = _uart_server(runner, host, uart_port, self._connections)
            except OSError:
                self._tcp.server_close()
                raise
            self.uart_port = self._uart.server_address[1]
        self._threads = [threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
                         for s in (self._tcp, self._uart) if s]

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        for server in (self._tcp, self._uart):
            if server is not None:
                server.shutdown()
                server.server_close()
        for connection in list(self._connections):
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _uart_server(runner: SimulationRunner, host: str, port: int, connections: set) -> socketserver.BaseServer:
    busy = threading.Lock()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            if not busy.acquire(blocking=False):
                return  # like a serial port: one program at a time
            outgoing: queue.Queue = queue.Queue(maxsize=1024)

            def sink(data: bytes) -> None:
                try:
                    outgoing.put_nowait(data)
                except queue.Full:
                    pass  # a UART without flow control loses bytes as well

            def write() -> None:
                while (data := outgoing.get()) is not None:
                    try:
                        self.request.sendall(data)
                    except OSError:
                        return

            writer = threading.Thread(target=write, daemon=True)
            connections.add(self.request)
            runner.add_uart_sink(sink)
            writer.start()
            try:
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                while data := self.request.recv(4096):
                    runner.send_uart(data)
            except (OSError, LinkError, SignalError):
                pass
            finally:
                runner.remove_uart_sink(sink)
                connections.discard(self.request)
                try:
                    outgoing.put_nowait(None)
                except queue.Full:
                    pass
                busy.release()

    return _TcpServer((host, port), Handler)
