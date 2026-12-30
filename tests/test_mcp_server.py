"""The MCP server as a client sees it: a real process, JSON lines over pipes, no Qt."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading

import pytest
from avr_asm import assemble, intel_hex

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.mcp.safety import Refused, Workspace, unsafe_deck_line
from pyvsm.model import save_project
from pyvsm.model.peripheral_demos import lcd_thermometer

pytestmark = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
ROOT = Path(__file__).resolve().parents[1]
MODERN = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
# The server must work where Qt cannot even be imported.
_START = "import sys; sys.modules['PySide6'] = None; from pyvsm.__main__ import main; sys.exit(main(sys.argv[1:]))"


class Client:
    def __init__(self, workspace: Path, *switches: str) -> None:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")]))}
        self.process = subprocess.Popen([sys.executable, "-c", _START, "--mcp", "--workspace", str(workspace), *switches],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.ident = 0

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)

    def raw(self, data: bytes) -> None:
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def receive(self, timeout: float = 180):
        return json.loads(self.lines.get(timeout=timeout))       # anything but JSON on stdout fails here

    def request(self, method: str, params: dict | None = None):
        self.ident += 1
        message = {"jsonrpc": "2.0", "id": self.ident, "method": method, **({"params": params} if params is not None else {})}
        self.raw(json.dumps(message).encode() + b"\n")
        reply = self.receive()
        assert reply["id"] == self.ident and reply["jsonrpc"] == "2.0"
        return reply

    def call(self, tool: str, /, **arguments) -> dict:
        result = self.request("tools/call", {"name": tool, "arguments": arguments})["result"]
        assert not result["isError"], result["content"][0]["text"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        return result["structuredContent"]

    def refused(self, tool: str, /, **arguments) -> str:
        result = self.request("tools/call", {"name": tool, "arguments": arguments})["result"]
        assert result["isError"], result
        return result["content"][0]["text"]

    def close(self) -> None:
        self.process.stdin.close()
        try:
            assert self.process.wait(30) == 0
        finally:
            self.process.kill()
            self.process.stdout.close()


@pytest.fixture
def client(tmp_path):
    workspace = tmp_path / "work space ü"
    workspace.mkdir()
    started = Client(workspace)
    started.workspace = workspace
    yield started
    started.close()


def test_protocol(client):
    result = client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "test", "version": "1"}})["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"] == "pyvsm"
    assert client.request("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-11-25"
    client.raw(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    client.raw(b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1}}\n\n')
    assert client.request("ping")["result"] == {}                # the notifications got no answer
    tools = client.request("tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"project_new", "component_add", "sim_transient", "live_step", "reference_check"} <= names
    assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools)
    assert client.request("no/such")["error"]["code"] == -32601
    assert client.request("tools/call", {"name": "nothing", "arguments": {}})["error"]["code"] == -32602
    # The current revision: the version travels with every request.
    discovered = client.request("server/discover", {"_meta": MODERN})["result"]
    assert discovered["resultType"] == "complete" and "2026-07-28" in discovered["supportedVersions"]
    listed = client.request("tools/list", {"_meta": MODERN})["result"]
    assert listed["resultType"] == "complete" and listed["ttlMs"] > 0 and listed["cacheScope"] == "private"
    old = {**MODERN, "io.modelcontextprotocol/protocolVersion": "1900-01-01"}
    error = client.request("tools/list", {"_meta": old})["error"]
    assert error["code"] == -32022 and error["data"]["requested"] == "1900-01-01"
    assert client.request("server/discover")["error"]["code"] == -32602


def test_bad_input_does_not_end_the_server(client):
    for data, code in ((b"{not json\n", -32700), (b"\xff\xfe\n", -32700), (b"[" * 100_000 + b"\n", -32700),
                       (b"42\n", -32600), (b"{}\n", -32600), (b"[]\n", -32600),
                       (b'{"jsonrpc":"2.0","id":{},"method":"ping"}\n', -32600),
                       (b'{"jsonrpc":"2.0","id":7,"method":"ping","params":[1]}\n', -32602)):
        client.raw(data)
        assert client.receive()["error"]["code"] == code, data[:40]
    client.raw(b'[{"jsonrpc":"2.0","id":8,"method":"ping"}]\n')
    assert client.receive() == [{"jsonrpc": "2.0", "id": 8, "result": {}}]
    assert "no project" in client.refused("sim_operating_point")
    assert "unknown argument" in client.refused("project_info", nonsense=1)
    assert "missing argument" in client.refused("project_new")
    assert "must be string" in client.refused("project_new", path=3)
    client.call("project_new", path="a.json")
    assert "similar" in client.refused("component_add", kind="RESIST")
    assert "no parameter" in client.refused("component_add", kind="RESISTOR", params={"ohms": 5})
    assert "> 0" in client.refused("component_add", kind="RESISTOR", params={"value": "-1"})
    assert "empty" in client.call("circuit_check")["diagnostics"][0]["message"]
    client.call("component_add", kind="RESISTOR")
    assert "no pin" in client.refused("connect", pins=["R1.C", "R1.A"])
    assert client.call("project_info")["sheets"][0]["components"][0]["ref"] == "R1"
    assert client.request("ping")["result"] == {}


def test_paths_stay_inside_the_workspace(client, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.json").write_text('{"schema": 1}', encoding="utf-8")
    client.call("project_new", path="a.json")
    for path in ("../outside/secret.json", str(outside / "secret.json"), r"\\server\share\x.json", "//server/share/x.json"):
        assert "outside" in client.refused("project_open", path=path), path
        assert "outside" in client.refused("project_save", path=path, overwrite=True), path
    assert ".json" in client.refused("project_save", path="notes.txt")
    link = client.workspace / "link"
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))       # needs no special right
    else:
        link.symlink_to(outside, target_is_directory=True)
    assert "outside" in client.refused("project_open", path="link/secret.json")
    assert "outside" in client.refused("project_new", path="link/new.json")
    assert not (outside / "new.json").exists()
    client.call("component_add", kind="ATMEGA328P")
    assert "outside" in client.refused("firmware_set", ref="U1", file=str(outside / "secret.json"))
    # A project from elsewhere may name files outside: they are refused before anything runs.
    foreign = {"schema": 1, "components": [{"ref": "U1", "kind": "ATMEGA328P", "grid_pos": [0, 0],
                                            "params": {"firmware": "../outside/secret.json"}},
                                           {"ref": "GND1", "kind": "GND", "grid_pos": [-4, -10]}]}
    (client.workspace / "foreign.json").write_text(json.dumps(foreign), encoding="utf-8")
    client.call("project_open", path="foreign.json")
    assert "outside" in client.refused("sim_transient", duration_s="1m")
    assert "outside" in client.refused("live_start")


def test_code_in_a_circuit_needs_the_switch(client, tmp_path):
    client.call("project_new", path="code.json")
    client.call("component_add", kind="PYBOARD", params={"script": "open('pwned', 'w')"})
    client.call("connect", pins=["PY1.GND", "GND"])
    for tool in ("netlist_get", "live_start", "sim_operating_point", "sim_transient", "reference_save"):
        assert "--allow-scripts" in client.refused(tool), tool
    client.call("component_remove", ref="PY1")
    model = ".subckt MY_SUBCKT 1 2 3 4\nR1 1 3 1k\nR2 2 4 1k\n.ends\n.control\nshell echo x > pwned\n.endc"
    client.call("component_add", kind="SPICE_SUBCKT", params={"definition": model})
    client.call("connect", pins=["X1.P1", "GND"])
    for tool in ("netlist_get", "sim_operating_point", "live_start"):
        assert "--allow-scripts" in client.refused(tool), tool
    assert not list(tmp_path.rglob("pwned"))


def test_deck_filter_and_workspace(tmp_path):
    good = "* title\n.subckt A 1 2\nR1 1 2 1k\n+ \n.ends A\n.model d D(IS=1e-14)\nV1 a 0 DC 1\n.end"
    assert unsafe_deck_line(good) == ""
    for bad in (".control\nshell x\n.endc", "*# shell x", ".include c:/x", ".lib x.lib tt",
                ".model p d_process\n+ (process_file=\"x\")", ".model p\n* note\n+ d_process", "R2 1 0 1k\u2028.control", '.model f filesource (file="x")', ".csparam a=1"):
        assert unsafe_deck_line(f"R1 1 0 1k\n{bad}\n.end"), bad
    with pytest.raises(Refused):
        Workspace(tmp_path).resolve("a/../../b")


def test_a_network_path_is_refused_before_windows_contacts_the_computer(tmp_path, monkeypatch):
    workspace, looked = Workspace(tmp_path), []
    monkeypatch.setattr("os.path.realpath", lambda path, **_: looked.append(path) or str(path))
    for text in ("\\\\host\\share\\x", "//host/share/x", "\\/host/share/x", "/\\host/share/x", "//?/UNC/host/share/x"):
        with pytest.raises(Refused, match="network"):
            workspace.resolve(text)
    assert not looked


def test_a_probe_that_is_added_during_a_run(client):
    build_rc(client)
    client.call("probe_add", pin="R1.B", name="out")
    client.call("live_start")
    client.call("live_step", duration_s=1e-3)
    client.call("probe_add", pin="V1.+", name="input")
    client.call("live_step", duration_s=1e-3)
    signals = client.call("live_read", signals=["out", "input"])["signals"]
    assert signals["input"]["max"] == pytest.approx(5, abs=1e-3) and signals["out"]["max"] > 4


def test_a_stored_step_does_not_spoil_a_shorter_analysis():
    from pyvsm.engine.analysis import normalize
    from pyvsm.model.demos import voltage_divider
    circuit = voltage_divider()
    circuit.simulation = {"duration_s": 0.15, "max_step_s": 1e-3}
    assert normalize(circuit, {"type": "tran", "duration_s": "100u"})["max_step_s"] == pytest.approx(5e-8)
    assert normalize(circuit, {"type": "tran"})["max_step_s"] == 1e-3
    with pytest.raises(ValueError):
        normalize(circuit, {"type": "tran", "duration_s": "100u", "max_step_s": "1m"})


def build_rc(client) -> None:
    client.call("project_new", path="rc.json")
    assert client.call("parts_search", query="resistor")["parts"][0]["kind"] == "RESISTOR"
    assert client.call("part_info", kind="V_SOURCE")["pins"] == ["+", "-"]
    client.call("component_add", kind="V_SOURCE", params={"dc": "0", "waveform": "PULSE", "low": "0", "high": "5",
                                                          "rise": "1u", "width": "1", "period": "2"})
    client.call("component_add", kind="RESISTOR", params={"value": "1k"}, connect={"A": "V1.+"})
    client.call("component_add", kind="CAPACITOR", params={"value": "1u"}, connect={"A": "R1.B", "B": "GND"})
    client.call("connect", pins=["V1.-", "GND"])
    client.call("net_name", pin="R1.B", name="OUT")


def test_build_from_nothing_and_measure(client):
    build_rc(client)
    assert client.call("circuit_check") == {"ok": True, "diagnostics": []}
    netlist = client.call("netlist_get")
    assert "R1 " in netlist["spice"] and sorted(netlist["nets"]["OUT"])[:2] == ["C1.A", "NET1.P"]
    tau = 1e-3
    result = client.call("sim_transient", duration_s="10m", max_step_s="5u", signals=["OUT", "I(R1)"], at=[tau],
                         waveform_points=50)
    out = result["signals"]["OUT"]
    assert out["at"][0]["value"] == pytest.approx(5 * (1 - math.exp(-1)), rel=2e-3)
    assert out["rise_time_s"] == pytest.approx(tau * math.log(9), rel=5e-3)
    assert out["mean"] == pytest.approx(5 * (1 - 0.1), rel=2e-3)
    assert out["rms"] == pytest.approx(5 * math.sqrt((10 - 2 + 0.5) / 10), rel=2e-3)
    assert out["min"] == pytest.approx(0, abs=1e-3) and out["max"] == pytest.approx(5, abs=1e-3)
    assert 20 < len(out["waveform"]["x"]) < 60
    assert result["signals"]["I(R1)"]["max"] == pytest.approx(5e-3, rel=0.01)
    ac = client.call("sim_ac", source="V1", f_start=1, f_stop="100k", signals=["OUT"], at_hz=[1 / (2 * math.pi * tau)])
    out = ac["signals"]["OUT"]
    assert out["minus_3db_hz"] == [pytest.approx(1 / (2 * math.pi * tau), rel=0.01)]
    assert out["at"][0]["db"] == pytest.approx(-3.0103, abs=0.02) and out["at"][0]["deg"] == pytest.approx(-45, abs=0.2)
    sweep = client.call("sim_dc_sweep", source="V1", start=0, stop=5, step="0.5", signals=["OUT"], at=[2])
    assert sweep["points"] == 11 and sweep["signals"]["OUT"]["at"][0]["value"] == pytest.approx(2, abs=1e-6)
    client.call("component_set", ref="V1", params={"waveform": "DC", "dc": "5"})
    client.call("component_add", kind="RESISTOR", params={"value": "3k"}, connect={"A": "OUT", "B": "GND"})
    point = client.call("sim_operating_point", signals=["OUT", "I(V1)"])["signals"]
    assert point["OUT"]["value"] == pytest.approx(3.75, rel=1e-6)
    assert point["I(V1)"]["value"] == pytest.approx(-5 / 4000, rel=1e-6)
    client.call("disconnect", pin="R2.B")
    assert client.call("sim_operating_point", signals=["OUT"])["signals"]["OUT"]["value"] == pytest.approx(5, rel=1e-4)
    client.call("project_save")
    info = client.call("project_open", path="rc.json")
    assert [c["ref"] for c in info["sheets"][0]["components"]][:3] == ["V1", "R1", "C1"]


def test_live_run_with_faults(client):
    build_rc(client)
    client.call("live_start", max_step_s="10u")
    out = client.call("live_step", duration_s="1m", signals=["OUT"])
    assert out["time_s"] == pytest.approx(1e-3, rel=1e-3)
    assert out["signals"]["OUT"]["final"] == pytest.approx(5 * (1 - math.exp(-1)), rel=0.01)
    fault = client.call("component_set", ref="R1", params={"value": "1G"})       # the resistor opens
    assert fault["live"].startswith("applied")
    held = client.call("live_step", duration_s="2m", signals=["OUT"])["signals"]["OUT"]
    assert held["min"] == pytest.approx(held["max"], abs=0.01) and held["final"] == pytest.approx(3.16, rel=0.01)
    client.call("component_set", ref="R1", params={"value": "1m"})              # and now it is a short
    assert client.call("live_step", duration_s="1m", signals=["OUT"])["signals"]["OUT"]["final"] == pytest.approx(5, abs=0.01)
    whole = client.call("live_read", signals=["OUT"])
    assert whole["signals"]["OUT"]["min"] == pytest.approx(0, abs=0.01) and whole["time_s"] == pytest.approx(4e-3, rel=1e-3)
    assert client.call("live_stop")["stopped_at_s"] == pytest.approx(4e-3, rel=1e-3)
    assert "no live run" in client.refused("live_step", duration_s="1m")


def uart_firmware() -> str:
    """9600 baud at 16 MHz, sends "HI" once and then waits."""
    program = [("LDI", 16, 103), ("STS", 0xC4, 16), ("LDI", 16, 8), ("STS", 0xC1, 16)]
    for k, character in enumerate(b"HI"):
        program += [f"wait{k}:", ("LDS", 17, 0xC0), ("SBRS", 17, 5), ("RJMP", f"wait{k}"), ("LDI", 16, character),
                    ("STS", 0xC6, 16)]
    return intel_hex(assemble(*program, "end:", ("RJMP", "end")))


def test_firmware_uart_registers_and_reference(client):
    (client.workspace / "hi.hex").write_text(uart_firmware(), encoding="ascii")
    client.call("project_new", path="mcu.json")
    client.call("component_add", kind="ATMEGA328P")
    client.call("component_add", kind="POWER_RAIL", connect={"P": "U1.VCC"})
    client.call("connect", pins=["U1.GND", "GND"])
    client.call("firmware_set", ref="U1", file="hi.hex")
    client.call("probe_add", pin="U1.PD1", name="TX")
    client.call("live_start")
    out = client.call("live_step", duration_s="5m", registers=True)
    assert out["uart"] == {"U1": "HI"} and "U1" in out["controllers"] and out["signals"]["TX"]["max"] > 4.5
    client.call("live_stop")
    saved = client.call("reference_save", analysis={"type": "live", "duration_s": "5m"})
    assert saved["digital"]["uart"] == {"U1": "HI"}
    assert client.call("reference_check")["passed"]
    stored = json.loads((client.workspace / "mcu.json").read_text(encoding="utf-8"))
    assert stored["reference"]["digital"]["uart"] == {"U1": "HI"}
    assert stored["components"][0]["params"]["firmware"] == "hi.hex"
    changed = assemble(("RJMP", "end"), "end:", ("RJMP", "end"))
    (client.workspace / "hi.hex").write_text(intel_hex(changed), encoding="ascii")
    report = client.call("reference_check")
    assert not report["passed"]
    assert next(d for d in report["digital"] if d["name"] == "uart U1")["actual"] == ""


def test_sensor_reading_changes_the_display_during_a_run(client):
    circuit = lcd_thermometer()
    firmware = client.workspace / "thermometer.hex"
    part = next(c for c in circuit.components.values() if c.kind.value == "ATMEGA328P")
    shutil.copy(part.params["firmware"], firmware)
    part.params["firmware"] = str(firmware)
    save_project(circuit, client.workspace / "lcd.json")
    info = client.call("project_open", path="lcd.json")
    sensor = next(c["ref"] for c in info["sheets"][0]["components"] if c["kind"] == "DS18B20")
    client.call("live_start")                                  # the sensor is set to 10 bits: steps of 0.25 C
    first = client.call("live_step", duration_s="0.6", signals=["TRIG"])
    assert "36.5" in first["devices"]["LCD1"]["display"]["text"][0] and "controllers" not in first
    client.call("component_set", ref=sensor, params={"temp_c": "80"})
    second = client.call("live_step", duration_s="0.6", signals=["TRIG"], registers=True)
    assert "80.0" in second["devices"]["LCD1"]["display"]["text"][0] and "PORTB" in second["controllers"]["U1"]["registers"]
    client.call("live_stop")
    saved = client.call("reference_save", analysis={"type": "live", "duration_s": 0.6})
    assert saved["signals"] == [] and client.call("reference_check")["passed"]
    client.call("component_set", ref=sensor, params={"temp_c": "10"})
    assert not client.call("reference_check")["passed"]
