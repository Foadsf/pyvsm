"""Protocol tests of the Board Link server. They need neither ngspice nor simavr."""
import base64
import json
from pathlib import Path
import socket
import time
from types import SimpleNamespace

import pytest

from pyvsm.link import mapping
from pyvsm.link.profile import Profile, Signal, SignalError
from pyvsm.link.server import LinkServer, SimulationRunner
from pyvsm.link.simulation import LinkSimulation

CASES = json.loads((Path(mapping.__file__).with_name("spec") / "conformance.json").read_text(encoding="utf-8"))


class Loopback:
    """The board of the conformance cases: outputs repeat the inputs of the same name."""

    step_s = 0.01

    def __init__(self):
        signals = [Signal(s["name"], s["direction"], s["type"], s.get("unit", ""), s.get("min"), s.get("max"),
                          s.get("initial"), choices=s.get("choices")) for s in CASES["description"]["signals"]]
        self.profile = Profile(SimpleNamespace(capabilities=[]), signals)
        self._inputs, self._outputs = self.profile.inputs(), self.profile.outputs()
        self.fail = None
        self.closed = False
        self.reset()

    check = LinkSimulation.check

    def reset(self):
        self.sim_time_s = 0.0
        self.uart_tx = bytearray()
        self.values = {n: s.initial for n, s in self._outputs.items() if s.type != "bytes"}

    def write(self, values):
        for name, value in values.items():
            if name == "serial":
                self.uart_tx.extend(base64.b64decode(value))
            else:
                self.values[name] = value

    def queue_uart(self, data):
        self.uart_tx.extend(data)

    def step(self, dt_s=None):
        if self.fail:
            raise RuntimeError(self.fail)
        self.sim_time_s += dt_s or self.step_s
        self.values["steps"] += 1

    def describe(self):
        return CASES["description"]

    def close(self):
        self.closed = True


@pytest.fixture
def board():
    runner = SimulationRunner(Loopback(), paused=True)
    server = LinkServer(runner, uart_port=0)
    runner.start()
    server.start()
    yield SimpleNamespace(runner=runner, server=server, sim=runner.sim)
    server.stop()
    runner.stop()


class Client:
    def __init__(self, port, greet=True):
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.reader = self.socket.makefile("rb")
        if greet:
            assert self.ask(op="hello", protocol="board-link", version="1.0")["ok"]

    def raw(self, data):
        self.socket.sendall(data)
        line = self.reader.readline()
        return json.loads(line) if line else None

    def ask(self, **request):
        return self.raw(json.dumps(request).encode() + b"\n")

    def close(self):
        self.reader.close()
        self.socket.close()


@pytest.mark.parametrize("session", CASES["sessions"], ids=lambda s: s["name"])
def test_conformance_session(board, session):
    client = Client(board.server.port, greet=False)
    for number, case in enumerate(session["exchanges"]):
        reply, expected = client.ask(**case["send"]), dict(case["reply"])
        if expected.get("description") == "$description":
            expected["description"] = CASES["description"]
        for item in (reply, expected):
            item.pop("server", None)
            if "time" in item:
                item["time"] = {k: v for k, v in item["time"].items() if k != "realtime_factor"}
        if session["name"] == "run and pause":  # the clock runs meanwhile
            for item in (reply, expected):
                item.get("time", {}).pop("sim_s", None)
        assert reply == expected, number
    if session["closes"]:
        assert client.reader.readline() == b""
    else:
        assert client.ask(op="hello", protocol="board-link", version="1.0")["ok"]
    client.close()


@pytest.mark.parametrize("case", CASES["commands"], ids=lambda c: repr(c["template"]))
def test_conformance_command(case):
    arguments = case["template"], case["value"], case.get("values", {}), case.get("scale", 1.0)
    if case["expect"] is None:
        with pytest.raises(mapping.MappingError):
            mapping.format_command(*arguments)
    else:
        assert mapping.format_command(*arguments) == case["expect"]


@pytest.mark.parametrize("case", CASES["fields"], ids=lambda c: f"{c['raw']}-{c['field']['type']}")
def test_conformance_field(case):
    if case["expect"] is None:
        with pytest.raises(ValueError):
            mapping.parse_field(case["raw"], case["field"])
    else:
        result = mapping.parse_field(case["raw"], case["field"])
        assert result == case["expect"] and type(result) is type(case["expect"])


@pytest.mark.parametrize("case", CASES["lines"], ids=lambda c: repr(c["text"]))
def test_conformance_line(case):
    assert mapping.LineParser(case["line"], case["fields"]).parse(case["text"]) == case["expect"]


@pytest.mark.parametrize("case", CASES["rules"], ids=lambda c: c["expect"])
def test_conformance_rule(case):
    assert mapping.apply_rules(case["rules"], case["values"]) == case["expect"]


def test_sync_exchange_contains_the_effect_of_its_values(board):
    client = Client(board.server.port)
    client.ask(op="control", action="run")
    for value in range(-10, 10):
        assert client.ask(op="exchange", set={"count": value}, sync=True)["values"]["count"] == value
    client.close()


def test_failed_simulation_is_reported_until_reset(board):
    client = Client(board.server.port)
    client.ask(op="control", action="run")
    board.sim.fail = "ngspice stopped"
    reply = client.ask(op="exchange", sync=True)
    assert reply["error"] == {"code": "simulation_failed", "message": "ngspice stopped"}
    assert client.ask(op="exchange")["error"]["code"] == "simulation_failed"
    assert client.ask(op="control", action="run")["error"]["code"] == "simulation_failed"
    board.sim.fail = None
    assert client.ask(op="control", action="reset")["ok"]
    assert client.ask(op="exchange")["ok"]
    client.close()


def test_broken_requests_do_not_end_the_connection(board):
    client = Client(board.server.port)
    for data in (b"{\n", b"[1]\n", b"\xff\xfe\n", b'{"op": "exchange", "set": 5}\n'):
        assert client.raw(data)["error"]["code"] == "bad_request"
    assert client.ask(op="ping", id="x") == {"ok": True, "id": "x"}
    client.close()


def test_http_requests_are_not_answered(board):
    """A web page must not control the simulator through a form or a fetch request."""
    client = Client(board.server.port, greet=False)
    body = b'{"op": "hello", "protocol": "board-link", "version": "1.0"}\n'
    assert client.raw(b"POST / HTTP/1.1\r\nContent-Length: 9\r\n\r\n" + body) is None
    client.close()


def test_every_client_gets_all_uart_bytes(board):
    first, second = Client(board.server.port), Client(board.server.port)
    first.ask(op="exchange", set={"serial": base64.b64encode(b"abc").decode()})
    first.ask(op="control", action="step")
    for client in (first, second):
        assert client.ask(op="exchange", get=["serial"])["values"] == {"serial": "YWJj"}
        assert client.ask(op="exchange", get=["serial"])["values"] == {"serial": ""}
        client.close()


def test_raw_uart_port_has_one_client(board):
    uart = socket.create_connection(("127.0.0.1", board.server.uart_port), timeout=5)
    uart.sendall(b"\xf0\x79\xf7")
    client = Client(board.server.port)
    end = time.monotonic() + 5
    while not board.sim.uart_tx and time.monotonic() < end:
        time.sleep(0.01)
    client.ask(op="control", action="step")
    assert uart.recv(100) == b"\xf0\x79\xf7"
    second = socket.create_connection(("127.0.0.1", board.server.uart_port), timeout=5)
    assert second.recv(1) == b""
    for item in (uart, second, client):
        item.close()


def test_slow_client_does_not_grow_the_backlog(board):
    client = Client(board.server.port)
    board.sim.uart_tx.extend(b"x" * 70000)
    client.ask(op="control", action="step")
    reply = client.ask(op="exchange", get=["serial"])
    assert reply["uart_overflow"] is True
    assert len(base64.b64decode(reply["values"]["serial"])) == 65536
    client.close()


def test_stop_closes_connections_and_simulation():
    runner = SimulationRunner(Loopback())
    server = LinkServer(runner)
    runner.start()
    server.start()
    client = Client(server.port)
    server.stop()
    runner.stop()
    assert client.reader.readline() == b""
    assert runner.sim.closed
    client.close()


def test_default_address_is_local(board):
    assert board.server._tcp.server_address[0] == "127.0.0.1"


def test_values_outside_the_range_are_limited():
    signal = Signal("x", "in", "float", minimum=0, maximum=5)
    assert signal.convert(9) == 5.0 and signal.convert(-1) == 0.0
    with pytest.raises(SignalError):
        signal.convert(float("nan"))


class OptionalLoopback:
    """Loopback board implementing the optional `safe` and `auxiliary` conformance profile."""

    def __init__(self):
        desc = CASES["optional"]["description"]
        self.step_s = desc["step_s"]
        signals = [
            Signal(s["name"], s["direction"], s["type"], s.get("unit", ""), s.get("min"), s.get("max"),
                   s.get("initial"), choices=s.get("choices"), safe=s.get("safe"))
            for s in desc["signals"]
        ]
        auxiliary = [
            Signal(s["name"], s["direction"], s["type"], s.get("unit", ""), s.get("min"), s.get("max"),
                   s.get("initial", [0.0] * s["size"] if "size" in s else 0.0), size=s.get("size"))
            for s in desc.get("auxiliary", [])
        ]
        self.profile = Profile(SimpleNamespace(capabilities=[]), signals,
                               step_s=self.step_s, watchdog_s=desc.get("watchdog_s"), auxiliary=auxiliary)
        self._inputs = self.profile.inputs()
        self._outputs = self.profile.outputs()
        self._aux_outputs = self.profile.auxiliary_outputs()
        self.closed = False
        self.reset()

    check = LinkSimulation.check

    def reset(self):
        self.sim_time_s = 0.0
        self.uart_tx = bytearray()
        self.values = {n: s.initial for n, s in self._outputs.items() if s.type != "bytes"}
        self.auxiliary_values = {n: s.initial for n, s in self._aux_outputs.items()}

    def write(self, values):
        for name, value in values.items():
            if name in self.values:
                self.values[name] = value

    def queue_uart(self, data):
        self.uart_tx.extend(data)

    def step(self, dt_s=None):
        self.sim_time_s += dt_s or self.step_s

    def describe(self):
        return CASES["optional"]["description"]

    def close(self):
        self.closed = True


@pytest.fixture
def optional_board():
    runner = SimulationRunner(OptionalLoopback(), paused=False)
    server = LinkServer(runner)
    runner.start()
    server.start()
    yield SimpleNamespace(runner=runner, server=server, sim=runner.sim)
    server.stop()
    runner.stop()


@pytest.mark.parametrize("session", CASES["optional"]["sessions"], ids=lambda s: s["name"])
def test_conformance_optional_session(optional_board, session):
    clients: dict[str, Client] = {}
    try:
        for step in session["exchanges"]:
            if "wait_s" in step:
                time.sleep(step["wait_s"])
                continue
            cid = step["client"]
            if step.get("close"):
                before = len(optional_board.server._connections)
                clients.pop(cid).close()
                deadline = time.monotonic() + 2.0
                while len(optional_board.server._connections) >= before and time.monotonic() < deadline:
                    time.sleep(0.005)
                continue
            if cid not in clients:
                clients[cid] = Client(optional_board.server.port)
            reply = clients[cid].ask(**step["send"])
            assert reply["ok"] is True
            assert reply["values"] == step["values"]
    finally:
        for client in clients.values():
            client.close()


def test_parse_profile_supports_safe_watchdog_and_auxiliary():
    from pyvsm.link.profile import parse_profile
    from pyvsm.model import CircuitGraph, ComponentKind as K

    circuit = CircuitGraph()
    mcu_ref = circuit.add_component(K.ATMEGA328P, (0, 0), ref="U1")
    sw_ref = circuit.add_component(K.SWITCH, (6, 0), ref="SW1")
    mcu = circuit.components[mcu_ref]
    circuit.add_probe((0, 0), label="VOUT")
    data = {
        "format": "board-link-profile/1",
        "timing": {"step_s": 0.01, "watchdog_s": 0.5},
        "signals": [
            {"name": "enable", "direction": "in", "type": "bool", "initial": False, "safe": False,
             "sink": {"param": f"{sw_ref}.closed"}},
            {"name": "vout", "direction": "out", "type": "float", "source": {"probe": "VOUT"}},
        ],
        "auxiliary": [
            {"name": "debug_v", "direction": "out", "type": "float", "unit": "V", "source": {"probe": "VOUT"}},
        ],
    }
    profile = parse_profile(data, circuit, mcu)
    assert profile.watchdog_s == 0.5
    assert profile.safe_values() == {"enable": False}
    assert list(profile.auxiliary_outputs()) == ["debug_v"]
    assert profile.inputs()["enable"].to_dict()["safe"] is False
