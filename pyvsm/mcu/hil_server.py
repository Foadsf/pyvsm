"""Continuous interactive Hardware-in-the-Loop (HIL) co-simulation server.

Couples a live persistent ATmega328P CPU (libsimavr, real GPIO + ADC0..5 + UART0)
with a real ngspice analog transient circuit, exposing:
  1. A low-latency localhost TCP JSON-line server for external HMIs (e.g. MyLibreLab).
  2. An optional HTTP JSON + status server (/api/state, /api/command, /) for web/CLI inspection.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import socket
import socketserver
import tempfile
import threading
import time
from typing import Any

from ..engine import best_engine
from ..model import ComponentKind as K, parse_spice_value
from ..model.io import load_project
from ..netlist import element_name
from .avr_session import AvrSession
from .common import MCUError
from .networks import extract_circuit, gpio_inputs, stamp_gpio


def _parse_chc102_telemetry(line: str) -> dict[str, Any] | None:
    """Parse ASCII telemetry emitted by chc102_controller.c over ATmega328P UART0."""
    line = line.strip()
    if not line or not line.startswith("T="):
        return None
    kv: dict[str, str] = {}
    for part in line.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            kv[k.strip()] = v.strip()
    try:
        temp_f = int(kv["T"]) / 10.0
        setup_f = int(kv["S"]) / 10.0
        heater_on = kv["H"] == "1"
        mode = kv["M"]
        p_bits = kv.get("P", "00")
        p30 = len(p_bits) > 0 and p_bits[0] == "1"
        p31 = len(p_bits) > 1 and p_bits[1] == "1"
        out34_pct = int(kv.get("A", "0"))
        out35_pct = int(kv.get("B", "0"))
        d_bits = kv.get("D", "00")
        out34_on = len(d_bits) > 0 and d_bits[0] == "1"
        out35_on = len(d_bits) > 1 and d_bits[1] == "1"
        timer_ticks = int(kv.get("C", "0"))
        adc_raw = int(kv.get("E", "0"))
    except (KeyError, ValueError):
        return None
    return {
        "temp_f": round(temp_f, 1),
        "setup_temp_f": round(setup_f, 1),
        "heater_on": heater_on,
        "mode": mode,
        "p30": p30,
        "p31": p31,
        "out34_pct": out34_pct,
        "out35_pct": out35_pct,
        "out34_on": out34_on,
        "out35_on": out35_on,
        "timer_ticks": timer_ticks,
        "adc_raw": adc_raw,
        "uart_line": line,
    }


def _parse_cha102_telemetry(line: str) -> dict[str, Any] | None:
    """Parse ASCII telemetry emitted by cha102_controller.c over ATmega328P UART0."""
    line = line.strip()
    if not line or not line.startswith("R="):
        return None
    kv: dict[str, str] = {}
    for part in line.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            kv[k.strip()] = v.strip()
    try:
        running = kv["R"] == "1"
        mode_high = kv["M"] == "H"
        inputs_mask = int(kv.get("IN", "0"), 16)
        outputs_mask = int(kv.get("OUT", "0"), 16)
        ok_count = int(kv["OK"])
        ng_count = int(kv["NG"])
        total_count = int(kv["TOT"])
        time_limit_pct = int(kv["TL"]) / 10.0
        high_limit_pct = int(kv["HL"]) / 10.0
        process_pct = int(kv["PV"]) / 10.0
        alarm = kv.get("AL", "0") == "1"
        adc_raw = int(kv.get("E", "0"))
    except (KeyError, ValueError):
        return None
    return {
        "profile": "cha102",
        "running": running,
        "mode_high": mode_high,
        "mode": "HIGH" if mode_high else "LOW",
        "inputs_mask": inputs_mask,
        "outputs_mask": outputs_mask,
        "ok_count": ok_count,
        "ng_count": ng_count,
        "total_count": total_count,
        "time_limit_pct": round(time_limit_pct, 1),
        "high_limit_pct": round(high_limit_pct, 1),
        "process_pct": round(process_pct, 1),
        "alarm": alarm,
        "adc_raw": adc_raw,
        "uart_line": line,
    }


def _status_text(telemetry: dict[str, Any]) -> str:
    if telemetry.get("profile") == "cha102":
        if telemetry.get("alarm"):
            return "ALARM - High Limit Exceeded"
        if telemetry.get("running"):
            return "Running (High Mode)" if telemetry.get("mode_high", True) else "Running (Low Mode)"
        return "Stopped - Ready"
    mode = telemetry.get("mode", "MAN")
    heater = telemetry.get("heater_on", False)
    if mode == "RUN":
        return "Running - Heating" if heater else "Running - At Target"
    if mode == "TMR":
        ticks = int(telemetry.get("timer_ticks", 0))
        return f"Timer Active ({ticks}s)" if ticks > 0 else "Timer Complete"
    if mode == "RST":
        return "Reset Complete"
    return "Manual - Heating" if heater else "Manual Mode"


class HilSimulation:
    """Interactive persistent libsimavr + ngspice co-simulation engine."""

    def __init__(self, circuit_path: str | Path, engine=None, step_dt_s: float = 0.05):
        self.circuit_path = Path(circuit_path).resolve()
        self.circuit = load_project(self.circuit_path)
        self.engine = engine or best_engine()
        if self.engine is None:
            raise MCUError("a real ngspice engine is required for HIL simulation")
        self.step_dt_s = float(step_dt_s)
        mcus = [c for c in self.circuit.components.values() if c.kind == K.ATMEGA328P]
        if len(mcus) != 1:
            raise MCUError("HIL server requires exactly one ATmega328P component in the schematic")
        self.comp = mcus[0]
        fw_raw = self.comp.params.get("firmware", "")
        fw = Path(fw_raw).expanduser()
        if not fw.is_absolute():
            fw = (self.circuit_path.parent / fw).resolve()
        if not fw.is_file():
            # Fallback beside the schematic JSON
            alt = self.circuit_path.parent / Path(fw_raw).name
            if alt.is_file():
                fw = alt
        if not fw.is_file():
            raise MCUError(f"firmware file not found: {fw}")
        self.firmware = fw
        self.clock_hz = int(parse_spice_value(self.comp.params["clock_hz"]))

        self.compiler, self.ext = extract_circuit(self.circuit)
        self._lock = threading.Lock()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="pyvsm_hil_")
        self._workdir = Path(self._tmpdir.name)

        # Measure real DC operating point for supply and initial thermal capacitor state
        dc_init = self.engine.run_dc_op(self._deck({}, {}))
        vdd_node = self.ext.pin_to_node[f"{self.comp.ref}.VCC"]
        vss_node = self.ext.pin_to_node[f"{self.comp.ref}.GND"]
        self.supply_v = dc_init.v(vdd_node) - dc_init.v(vss_node)
        if not math.isfinite(self.supply_v) or not 1.0 <= self.supply_v <= 5.5:
            raise MCUError(f"invalid ATmega328P supply voltage: {self.supply_v}")

        self._reactive = [c for c in self.circuit.components.values() if c.kind in (K.CAPACITOR, K.INDUCTOR)]
        self._state: dict[str, float] = {}
        for c in self._reactive:
            if c.kind == K.CAPACITOR:
                self._state[c.ref] = dc_init.v(self.ext.pin_to_node[f"{c.ref}.A"]) - dc_init.v(
                    self.ext.pin_to_node[f"{c.ref}.B"]
                )
            else:
                self._state[c.ref] = dc_init.i(element_name(c.kind, c.ref))

        self._electrical = dc_init
        self._external_pins: dict[str, float] = {"PD2": 0.0, "PD3": 0.0}
        self._pending_uart_rx = bytearray()
        self._uart_tx_buf = ""
        self.sim_time_s = 0.0
        self.cpu_cycles = 0
        self.profile = (
            "cha102"
            if ("cha102" in self.circuit_path.stem.lower() or "cha102" in self.firmware.stem.lower())
            else "chc102"
        )
        if self.profile == "cha102":
            self.last_telemetry = {
                "profile": "cha102",
                "running": False,
                "mode_high": True,
                "mode": "HIGH",
                "inputs_mask": 0,
                "outputs_mask": 0x10,
                "ok_count": 4000,
                "ng_count": 4000,
                "total_count": 3645,
                "time_limit_pct": 8.0,
                "high_limit_pct": 5.1,
                "process_pct": 2.0,
                "alarm": False,
                "adc_raw": 102,
                "uart_line": "",
            }
        else:
            self.last_telemetry = {
                "temp_f": 74.5,
                "setup_temp_f": 78.0,
                "heater_on": False,
                "mode": "MAN",
                "p30": False,
                "p31": False,
                "out34_pct": 30,
                "out35_pct": 30,
                "out34_on": False,
                "out35_on": False,
                "timer_ticks": 0,
                "adc_raw": 434,
                "uart_line": "",
            }
        self._closed = False

        # Start persistent native ATmega328P CPU and run past startup init
        self._avr = AvrSession(self.firmware, self.clock_hz, self._workdir, supply_v=self.supply_v)
        self._avr.set_adc_voltages(self._adc_map(self._electrical))
        init_snap = self._avr.advance(40_000, self._pin_inputs(self._electrical))
        self.cpu_cycles = init_snap.cycles
        # Query initial telemetry from real ATmega328P firmware
        self.step(dt_s=0.005, query=True)

    def _deck(self, drives, external_pins: dict[str, float], state=None) -> str:
        lines = list(stamp_gpio(self.comp, self.ext, drives))
        for pin_name, volts in external_pins.items():
            key = f"{self.comp.ref}.{pin_name}"
            node = self.ext.pin_to_node.get(key)
            if node and node != "0":
                lines.append(f"Vhil_{pin_name} {node} 0 DC {volts:.4f}")
        return self.compiler.to_spice(self.circuit, self.ext, initial_conditions=state, mcu_lines={self.comp.ref: lines})

    def _pin_inputs(self, electrical) -> dict[str, float]:
        vals = gpio_inputs(self.comp, self.ext, electrical)
        vals.update(self._external_pins)
        return vals

    def _adc_map(self, electrical) -> dict[int, float]:
        raw = gpio_inputs(self.comp, self.ext, electrical)
        return {ch: raw[f"PC{ch}"] for ch in range(6) if f"PC{ch}" in raw}

    def queue_uart(self, data: bytes | str) -> None:
        raw = data.encode("ascii") if isinstance(data, str) else bytes(data)
        with self._lock:
            self._pending_uart_rx.extend(raw)

    def apply_hmi_update(self, msg: dict[str, Any]) -> None:
        """Translate high-level HMI control events into real AVR UART0 commands + PD2/PD3 pin voltages."""
        cmds: list[str] = []
        with self._lock:
            if self.profile == "cha102":
                if "running" in msg:
                    cmds.append("G\n" if bool(msg["running"]) else "P\n")
                if "mode_high" in msg:
                    cmds.append("H\n" if bool(msg["mode_high"]) else "L\n")
                if "time_limit_pct" in msg:
                    tenths = max(0, min(999, round(float(msg["time_limit_pct"]) * 10.0)))
                    cmds.append(f"T{tenths}\n")
                if "high_limit_pct" in msg:
                    tenths = max(0, min(999, round(float(msg["high_limit_pct"]) * 10.0)))
                    cmds.append(f"K{tenths}\n")
                if "inputs_mask" in msg:
                    mask = int(msg["inputs_mask"]) & 0x7F
                    self._external_pins["PD2"] = self.supply_v if (mask & 0x01) else 0.0
                    self._external_pins["PD3"] = self.supply_v if (mask & 0x02) else 0.0
                    cmds.append(f"I{mask:02X}\n")
                if msg.get("reset_counters"):
                    cmds.append("Z\n")
                if msg.get("ack_alarm"):
                    cmds.append("A\n")
                for c in cmds:
                    self._pending_uart_rx.extend(c.encode("ascii"))
                return
            if "p30" in msg:
                self._external_pins["PD2"] = self.supply_v if bool(msg["p30"]) else 0.0
            if "p31" in msg:
                self._external_pins["PD3"] = self.supply_v if bool(msg["p31"]) else 0.0
            if "setup_temp_f" in msg:
                tenths = max(320, min(1300, round(float(msg["setup_temp_f"]) * 10.0)))
                cmds.append(f"S{tenths}\n")
            if "temp_offset_f" in msg:
                tenths = max(-500, min(500, round(float(msg["temp_offset_f"]) * 10.0)))
                cmds.append(f"O{tenths}\n")
            if "out34" in msg:
                pct = max(0, min(100, round(float(msg["out34"]))))
                cmds.append(f"A{pct}\n")
            if "out35" in msg:
                pct = max(0, min(100, round(float(msg["out35"]))))
                cmds.append(f"B{pct}\n")
            mode = str(msg.get("mode", "")).upper()
            if mode == "MANUAL" or mode == "MAN":
                cmds.append("M\n")
            elif mode == "RUN":
                cmds.append("R\n")
            elif mode == "TIMER" or mode == "TMR":
                ticks = int(msg.get("timer_ticks", 60))
                cmds.append(f"T{max(1, min(999, ticks))}\n")
            elif mode == "RESET" or mode == "RST":
                cmds.append("X\n")
                self._external_pins["PD2"] = 0.0
                self._external_pins["PD3"] = 0.0
            for c in cmds:
                self._pending_uart_rx.extend(c.encode("ascii"))

    def step(self, dt_s: float | None = None, query: bool = True) -> dict[str, Any]:
        """Advance one coupled ATmega328P (libsimavr) + analog circuit (ngspice) step."""
        dt = self.step_dt_s if dt_s is None else float(dt_s)
        with self._lock:
            if self._closed:
                raise MCUError("HIL simulation is closed")
            # 1. Feed live ngspice PC0..PC5 voltages into ATmega328P ADC0..ADC5
            self._avr.set_adc_voltages(self._adc_map(self._electrical))

            # 2. Send any queued UART0 RX bytes + optional telemetry query
            tx_to_mcu = bytes(self._pending_uart_rx)
            self._pending_uart_rx.clear()
            if query:
                tx_to_mcu += b"Q\n"
            if tx_to_mcu:
                self._avr.send_uart(tx_to_mcu)

            # 3. Advance native ATmega328P enough cycles for full UART RX/TX + ADC + control loop
            # At 38400 baud, ~4170 cycles/byte; allow >= 500k cycles (~120 bytes RX+TX) per step.
            cycles = max(500_000, min(2_000_000, int(round(dt * self.clock_hz))))
            snap = self._avr.advance(cycles, self._pin_inputs(self._electrical))
            self.cpu_cycles = snap.cycles

            # 4. Parse real UART0 TX telemetry lines emitted by ATmega328P firmware
            if snap.uart_tx:
                self._uart_tx_buf += snap.uart_tx.decode("ascii", errors="replace")
                while "\n" in self._uart_tx_buf:
                    line, self._uart_tx_buf = self._uart_tx_buf.split("\n", 1)
                    parsed = (
                        _parse_cha102_telemetry(line)
                        if self.profile == "cha102"
                        else _parse_chc102_telemetry(line)
                    )
                    if parsed is not None:
                        self.last_telemetry = parsed

            # 5. Run real ngspice transient slice with ATmega328P pin drives & external switches
            deck = self._deck(snap.pins, self._external_pins, self._state if self._reactive else None)
            if self._reactive:
                self._electrical = self.engine.run_transient(deck, dt / 10.0, dt, uic=True)
                for c in self._reactive:
                    if c.kind == K.CAPACITOR:
                        self._state[c.ref] = self._electrical.v(
                            self.ext.pin_to_node[f"{c.ref}.A"]
                        ) - self._electrical.v(self.ext.pin_to_node[f"{c.ref}.B"])
                    else:
                        self._state[c.ref] = self._electrical.i(element_name(c.kind, c.ref))
            else:
                self._electrical = self.engine.run_dc_op(deck)
            self.sim_time_s += dt
            return self._state_payload_locked()

    def _node_v(self, pin_name: str) -> float:
        node = self.ext.pin_to_node.get(f"{self.comp.ref}.{pin_name}")
        if not node or node == "0":
            return 0.0
        return round(float(self._electrical.v(node)), 4)

    def _state_payload_locked(self) -> dict[str, Any]:
        t = dict(self.last_telemetry)
        if self.profile == "cha102":
            t.update(
                {
                    "ok": True,
                    "status_text": _status_text(t),
                    "backend": f"libsimavr + {self.engine.name}",
                    "sim_time_s": round(self.sim_time_s, 3),
                    "cpu_cycles": self.cpu_cycles,
                    "proc_v": self._node_v("PC0"),
                    "out1_v": self._node_v("PB0"),
                    "out2_v": self._node_v("PB1"),
                    "out3_v": self._node_v("PB2"),
                    "out4_v": self._node_v("PB3"),
                    "in1_v": self._node_v("PD2"),
                    "in2_v": self._node_v("PD3"),
                }
            )
            return t
        t.update(
            {
                "ok": True,
                "status_text": _status_text(t),
                "backend": f"libsimavr + {self.engine.name}",
                "sim_time_s": round(self.sim_time_s, 3),
                "cpu_cycles": self.cpu_cycles,
                "temp_v": self._node_v("PC0"),
                "heater_v": self._node_v("PB0"),
                "out34_v": self._node_v("PB1"),
                "out35_v": self._node_v("PB2"),
                "p30_v": self._node_v("PD2"),
                "p31_v": self._node_v("PD3"),
            }
        )
        return t

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._state_payload_locked()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._avr.close()
            self._tmpdir.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class HilServerRuntime:
    """Runs HilSimulation continuously alongside TCP JSON-line and optional HTTP API servers."""

    def __init__(
        self,
        circuit_path: str | Path,
        host: str = "127.0.0.1",
        port: int = 19102,
        http_port: int | None = 19103,
        tick_s: float = 0.12,
        step_dt_s: float = 0.08,
    ):
        self.sim = HilSimulation(circuit_path, step_dt_s=step_dt_s)
        self.host = host
        self.port = port
        self.http_port = http_port
        self.tick_s = tick_s
        self._stop = threading.Event()
        self._tcp_server: socketserver.ThreadingTCPServer | None = None
        self._http_server: ThreadingHTTPServer | None = None
        self._threads: list[threading.Thread] = []

    def handle_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        cmd = str(payload.get("cmd", "state")).lower()
        if cmd == "update":
            self.sim.apply_hmi_update(payload)
            return self.sim.step(dt_s=float(payload.get("dt_s", 0.02)), query=True)
        if cmd == "uart":
            self.sim.queue_uart(str(payload.get("data", "")))
            return self.sim.step(dt_s=float(payload.get("dt_s", 0.02)), query=True)
        if cmd == "step":
            return self.sim.step(dt_s=float(payload.get("dt_s", self.sim.step_dt_s)), query=True)
        if cmd == "ping":
            return {"ok": True, "pong": True, "backend": self.sim.get_state()["backend"]}
        return self.sim.get_state()

    def start(self) -> None:
        runtime = self

        class TcpHandler(socketserver.StreamRequestHandler):
            def handle(self):
                for raw in self.rfile:
                    text = raw.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    try:
                        req = json.loads(text)
                        resp = runtime.handle_request(req if isinstance(req, dict) else {})
                    except Exception as exc:
                        resp = {"ok": False, "error": str(exc)}
                    self.wfile.write((json.dumps(resp) + "\n").encode("utf-8"))
                    self.wfile.flush()

        class ReusableTcpServer(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._tcp_server = ReusableTcpServer((self.host, self.port), TcpHandler)
        self.port = self._tcp_server.server_address[1]

        t_tcp = threading.Thread(target=self._tcp_server.serve_forever, daemon=True)
        t_tcp.start()
        self._threads.append(t_tcp)

        if self.http_port is not None:
            class HttpHandler(BaseHTTPRequestHandler):
                def log_message(self, fmt, *args):
                    pass

                def _send_json(self, code: int, obj: dict[str, Any]):
                    body = json.dumps(obj).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def do_GET(self):
                    if self.path == "/api/state":
                        self._send_json(200, runtime.sim.get_state())
                        return
                    if self.path == "/":
                        st = runtime.sim.get_state()
                        html = (
                            "<!doctype html><html><head><title>PyVSM CHC-102WR HIL Telemetry</title></head>"
                            f"<body><h1>PyVSM CHC-102WR HIL ({st['backend']})</h1>"
                            f"<pre>{json.dumps(st, indent=2)}</pre></body></html>"
                        ).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "text/html; charset=utf-8")
                        self.send_header("Content-Length", str(len(html)))
                        self.end_headers()
                        self.wfile.write(html)
                        return
                    self._send_json(404, {"ok": False, "error": "not found"})

                def do_POST(self):
                    if self.path != "/api/command":
                        self._send_json(404, {"ok": False, "error": "not found"})
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    body = self.rfile.read(length) if length > 0 else b"{}"
                    try:
                        req = json.loads(body.decode("utf-8"))
                        resp = runtime.handle_request(req if isinstance(req, dict) else {})
                        self._send_json(200, resp)
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})

            self._http_server = ThreadingHTTPServer((self.host, self.http_port), HttpHandler)
            self.http_port = self._http_server.server_address[1]
            t_http = threading.Thread(target=self._http_server.serve_forever, daemon=True)
            t_http.start()
            self._threads.append(t_http)

        def sim_loop():
            while not self._stop.is_set():
                try:
                    self.sim.step(query=True)
                except Exception:
                    if self._stop.is_set():
                        break
                self._stop.wait(self.tick_s)

        t_sim = threading.Thread(target=sim_loop, daemon=True)
        t_sim.start()
        self._threads.append(t_sim)

    def stop(self) -> None:
        self._stop.set()
        if self._tcp_server is not None:
            self._tcp_server.shutdown()
            self._tcp_server.server_close()
            self._tcp_server = None
        if self._http_server is not None:
            self._http_server.shutdown()
            self._http_server.server_close()
            self._http_server = None
        for t in self._threads:
            t.join(timeout=1.5)
        self.sim.close()


def serve_hil(circuit_path: str | Path, host: str = "127.0.0.1", port: int = 19102, http_port: int | None = 19103) -> int:
    rt = HilServerRuntime(circuit_path, host=host, port=port, http_port=http_port)
    rt.start()
    print(
        f"PyVSM HIL server running: tcp://{rt.host}:{rt.port}"
        + (f" http://{rt.host}:{rt.http_port}/api/state" if rt.http_port else ""),
        flush=True,
    )
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        rt.stop()
