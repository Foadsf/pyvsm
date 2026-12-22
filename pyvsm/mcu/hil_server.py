"""The server of `python -m pyvsm PLANT --hil-server`.

It speaks Board Link (docs/BOARD_LINK.md) and, on the same port, the protocol of PyVSM 0.1
(`{"cmd": "state"}`, `{"cmd": "update", ...}`), which knows neither versions nor a
description of the signals. The names of the old protocol are the signals of the profile next
to the plant, so there is no code for a certain machine here.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any

from ..link.server import PROTOCOL, VERSION, LinkServer, SimulationRunner
from ..link.simulation import LinkSimulation

_STARTUP_CYCLES = 40_000


class HilSimulation(LinkSimulation):
    """A simulation with the commands and the state of the old protocol."""

    def __init__(self, circuit_path: str | Path, engine=None, step_dt_s: float | None = None, firmware=None):
        self._lock = threading.RLock()
        super().__init__(circuit_path, engine, firmware, step_dt_s)

    def reset(self) -> None:
        super().reset()
        if self.profile.uart.get("poll"):
            # The firmware initialises its UART before the first query arrives.
            self._advance_cpu(_STARTUP_CYCLES)
            super().step(0.005)

    def step(self, dt_s: float | None = None, query: bool = True) -> dict[str, Any]:
        with self._lock:
            poll, self._poll = self._poll, self._poll if query else b""
            try:
                super().step(dt_s)
            finally:
                self._poll = poll
            return self.get_state()

    def apply_hmi_update(self, msg: dict[str, Any]) -> None:
        """Apply all inputs named in an `update`; unknown keys and modes are ignored as before."""
        values = {}
        for name, signal in self.profile.inputs().items():
            if name not in msg:
                continue
            value = msg[name]
            if signal.type == "bool":
                value = bool(value)
            elif signal.type in ("int", "float"):
                value = int(value) if signal.type == "int" else float(value)
            else:
                value = str(value)
                if signal.choices and value.lower() not in (c.lower() for c in signal.choices):
                    continue
            values[name] = signal.convert(value)
        with self._lock:
            self.write(values)
            for name in self.profile.legacy.get("arguments", ()):
                self.input_values[name] = self.profile.inputs()[name].initial

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {**self.values, **self.profile.legacy.get("constants", {}), "ok": True, "backend": self.backend,
                    "sim_time_s": round(self.sim_time_s, 3), "cpu_cycles": self.cycles}


class HilServerRuntime:
    """One simulation with TCP and optional HTTP and UART ports."""

    def __init__(self, circuit_path: str | Path, host: str = "127.0.0.1", port: int = 19102,
                 http_port: int | None = 19103, tick_s: float | None = None, step_dt_s: float | None = None,
                 uart_port: int | None = None, firmware: str | Path | None = None, speed: float = 1.0,
                 paused: bool = False):
        self.sim = HilSimulation(circuit_path, step_dt_s=step_dt_s, firmware=firmware)
        self.host = host
        if tick_s is None and step_dt_s is None:
            tick_s = self.sim.profile.tick_s
        try:
            self.runner = SimulationRunner(self.sim, tick_s, speed, paused)
            self._server = LinkServer(self.runner, host, port, uart_port, legacy=self._legacy_reply)
            self.port, self.uart_port = self._server.port, self._server.uart_port
            self._http_server = None
            self.http_port = None
            if http_port is not None:
                try:
                    self._http_server = ThreadingHTTPServer((host, http_port), self._http_handler())
                except OSError:
                    self._server._tcp.server_close()
                    raise
                self.http_port = self._http_server.server_address[1]
        except BaseException:
            self.sim.close()
            raise
        self._threads: list[threading.Thread] = []

    def _legacy_reply(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.handle_request(payload)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def handle_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """A request of the old protocol. Commands advance the simulation, as they always did."""
        cmd = str(payload.get("cmd", "state")).lower()

        def execute():
            sim = self.sim
            if self.runner.state == "failed":
                raise RuntimeError(self.runner.error)
            if cmd == "ping":
                return {"ok": True, "pong": True, "backend": sim.backend}
            if cmd in ("update", "uart", "step"):
                if cmd == "update":
                    sim.apply_hmi_update(payload)
                elif cmd == "uart":
                    sim.queue_uart(str(payload.get("data", "")).encode("ascii"))
                self.runner._advance(float(payload.get("dt_s", sim.step_s if cmd == "step" else 0.02)))
            return sim.get_state()
        return self.runner.call(execute)

    def _http_handler(self):
        runtime = self

        class HttpHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def _send(self, code: int, body: bytes, content_type: str):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_json(self, code: int, obj: dict[str, Any]):
                self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

            def do_GET(self):
                if self.path == "/api/state":
                    self._send_json(200, runtime._legacy_reply({"cmd": "state"}))
                elif self.path == "/api/description":
                    self._send_json(200, runtime.sim.describe())
                elif self.path == "/":
                    import html
                    title = html.escape(f"PyVSM: {runtime.sim.describe()['title']}")
                    state = html.escape(json.dumps(runtime._legacy_reply({"cmd": "state"}), indent=2))
                    self._send(200, (f"<!doctype html><html><head><title>{title}</title></head><body><h1>{title}</h1>"
                                     f"<pre>{state}</pre></body></html>").encode("utf-8"), "text/html; charset=utf-8")
                else:
                    self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                if self.path != "/api/command":
                    self._send_json(404, {"ok": False, "error": "not found"})
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}"
                try:
                    request = json.loads(body.decode("utf-8"))
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                reply = runtime._legacy_reply(request if isinstance(request, dict) else {})
                self._send_json(200 if reply.get("ok") else 400, reply)

        return HttpHandler

    def start(self) -> None:
        self.runner.start()
        self._server.start()
        if self._http_server is not None:
            thread = threading.Thread(target=self._http_server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        if self._threads:
            self._http_server.shutdown()
            self._http_server.server_close()
            self._threads.clear()
        self._server.stop()
        self.runner.stop()


def serve_hil(circuit_path: str | Path, host: str = "127.0.0.1", port: int = 19102, http_port: int | None = 19103,
              uart_port: int | None = None, firmware: str | Path | None = None, step_s: float | None = None,
              speed: float = 1.0, paused: bool = False, exit_with_stdin: bool = False) -> int:
    rt = HilServerRuntime(circuit_path, host=host, port=port, http_port=http_port, uart_port=uart_port,
                          firmware=firmware, step_dt_s=step_s, speed=speed, paused=paused)
    rt.start()
    print(f"PyVSM HIL server running: tcp://{rt.host}:{rt.port}"
          + (f" http://{rt.host}:{rt.http_port}/api/state" if rt.http_port else ""), flush=True)
    # One line for programs which start the server with port 0.
    print(json.dumps({"event": "ready", "protocol": PROTOCOL, "version": VERSION, "host": rt.host, "port": rt.port,
                      "uart_port": rt.uart_port, "http_port": rt.http_port, "pid": os.getpid()}), flush=True)
    done = threading.Event()
    if exit_with_stdin:
        def wait_for_parent():
            while sys.stdin.buffer.read(1024):
                pass
            done.set()
        threading.Thread(target=wait_for_parent, daemon=True).start()
    try:
        while not done.wait(0.5):
            pass
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        rt.stop()
