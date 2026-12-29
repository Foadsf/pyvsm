"""The live simulation in its own process: protocol, pacing, edits, serial data and failures."""
from __future__ import annotations

import time

import numpy as np
import pytest

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import LiveClient, LiveStore
from pyvsm.live.client import _Ring
from pyvsm.live.uart import UartDecoder
from pyvsm.model import CircuitGraph
from pyvsm.model.demos import rc_switch, voltage_divider
from pyvsm.model.types import ComponentKind as K

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def uart_wave(data: bytes, baud: float, points_per_bit: int = 7):
    levels = [1, 1]
    for byte in data:
        levels += [0, *((byte >> k) & 1 for k in range(8)), 1]
    levels += [1, 1]
    v = np.repeat(np.array(levels) * 5.0, points_per_bit)
    return np.arange(len(v)) / (baud * points_per_bit), v


@pytest.mark.parametrize("piece", [1, 3, 10, 64, 100000])
def test_uart_decoder_does_not_depend_on_the_pieces(piece):
    data = bytes(range(256)) + b"\x00\x00\xff\xffU"
    t, v = uart_wave(data, 9600)
    decoder, out = UartDecoder(9600), b""
    for k in range(0, len(t), piece):
        out += decoder.feed(t[k:k + piece], v[k:k + piece])
    assert out == data and decoder.framing_errors == 0


def test_uart_decoder_reports_a_wrong_baud_rate():
    t, v = uart_wave(b"\x00" * 20, 1200)
    decoder = UartDecoder(9600)
    decoder.feed(t, v)
    assert decoder.framing_errors


def test_ring_keeps_the_latest_values():
    ring, everything = _Ring(100), []
    for k in range(60):
        block = np.arange(k * 1000, k * 1000 + (k * 7) % 130, dtype=float)
        ring.extend(block)
        everything += list(block)
        assert list(ring.view()) == everything[-100:]


@pytest.fixture
def client():
    clients = []

    def start(circuit, *args, **kwargs):
        clients.append(LiveClient(circuit, *args, **kwargs))
        return clients[-1]
    yield start
    for item in clients:
        item.close()
        assert item._process.poll() is not None


def frames(messages):
    assert [m for m in messages if m[0] in ("error", "rejected")] == []
    return [m[1] for m in messages if m[0] == "frame"]


@needs_ngspice
def test_steps_are_exact_and_wait_for_the_command(client):
    c = client(voltage_divider(), run=False)
    c.step(1e-3)
    c.step(1e-3)
    frame = frames(c.wait_frame(steps=2))[-1]
    assert frame["time"] == pytest.approx(2e-3, abs=1e-9) and not frame["running"]
    assert frame["volts"][frame["extracted"].pin_to_node["R1.B"]] == pytest.approx(2.5, rel=1e-3)


@needs_ngspice
def test_run_keeps_real_time_and_pause_stops_it(client):
    c = client(rc_switch())
    store = LiveStore()
    first = frames(c.wait_frame())[-1]
    begin, wall = first["time"], time.monotonic()
    while time.monotonic() - wall < 1.5:
        for frame in frames(c.poll(0.02)):
            store.add(frame)
    assert store.time - begin == pytest.approx(time.monotonic() - wall, abs=0.35)
    assert store.rate == pytest.approx(1.0, abs=0.25)
    c.pause()
    time.sleep(0.2)
    c.poll()
    c.step(1e-3)
    held = frames(c.wait_frame(steps=1))[-1]["time"]
    time.sleep(0.2)
    assert all(f["time"] == held for f in frames(c.poll()))
    t = store.times()
    assert np.all(np.diff(t) > 0) and all(len(y) == len(t) for y in store.series("v").values())


@needs_ngspice
def test_edits_reach_the_running_circuit_and_bad_ones_are_rejected(client):
    circuit = rc_switch()
    c = client(circuit, run=False)
    cap = frames(c.wait_frame())[-1]["extracted"].pin_to_node["C1.A"]
    circuit.set_param("SW1", "closed", True)
    c.update(circuit)
    c.step(0.5)
    assert frames(c.wait_frame(steps=1))[-1]["volts"][cap] > 4.9
    broken = CircuitGraph()
    broken.add_component(K.PIC12F629, (10, 10))
    c.update(broken)
    c.step(1e-3)
    messages = c.wait_frame(steps=2)
    assert [m[0] for m in messages].count("rejected") == 1 and c.error is None
    assert messages[-1][1]["volts"][cap] > 4.9


@needs_ngspice
def test_a_crash_of_the_worker_is_an_error_message(client):
    c = client(voltage_divider())
    c.wait_frame()
    c._process.kill()
    end = time.monotonic() + 10
    while c.error is None and time.monotonic() < end:
        c.poll(0.05)
    assert "ended unexpectedly" in c.error


def test_an_impossible_circuit_is_an_error_message(client):
    c = client(CircuitGraph())
    assert c.wait_frame(timeout=20)[-1][0] == "error" and c.error


@needs_ngspice
def test_serial_text_travels_over_the_net_in_both_directions(client, tmp_path):
    from avr_asm import intel_hex
    from test_mcs51_core import uart_echo
    (tmp_path / "echo.hex").write_text(intel_hex(bytes(uart_echo())))
    circuit = CircuitGraph()
    circuit.add_component(K.AT89C51, (30, 20), params={"clock_hz": "11.0592e6", "firmware": "echo.hex"})
    cpu = circuit.components["U1"]
    circuit.add_component(K.POWER_RAIL, cpu.pin_world("VCC"), params={"drive_dc": True, "voltage": "5"})
    circuit.add_component(K.GND, cpu.pin_world("GND"))
    circuit.add_component(K.VIRTUAL_TERMINAL, (90, 20), params={"baud": "9600"})
    term = next(x for x in circuit.components.values() if x.kind == K.VIRTUAL_TERMINAL)
    for name, own, other in (("RXNET", "TX", "P3_0"), ("TXNET", "RX", "P3_1")):
        for point in (term.pin_world(own), cpu.pin_world(other)):
            circuit.add_component(K.NET_LABEL, point, params={"label": name})
    c = client(circuit, tmp_path, run=False)
    c.step(5e-3)
    c.send_uart(term.ref, b"Hello")
    c.step(20e-3)
    received = b"".join(f["serial"].get(term.ref, b"") for f in frames(c.wait_frame(steps=2)))
    assert received == b"Ifmmp"          # the firmware adds one


@needs_ngspice
def test_command_line_capture_runs_a_built_in_controller(tmp_path):
    """The controller used to be a constant voltage in batch captures."""
    import json
    from avr_asm import intel_hex
    from pyvsm.mcu.cli import simulate
    from pyvsm.model import save_project
    # 500 machine cycles per half period, as in test_live_session
    (tmp_path / "blink.hex").write_text(intel_hex(bytes([0xB2, 0x90, 0x7F, 0xF8, 0xDF, 0xFE, 0x80, 0xF8])))
    circuit = CircuitGraph()
    cpu = circuit.components[circuit.add_component(K.AT89C51, (30, 20), params={"clock_hz": "12e6",
                                                                               "firmware": str(tmp_path / "blink.hex")})]
    circuit.add_component(K.POWER_RAIL, cpu.pin_world("VCC"), params={"drive_dc": True, "voltage": "5"})
    circuit.add_component(K.GND, cpu.pin_world("GND"))
    circuit.add_probe(cpu.pin_world("P1_0"), "OUT")
    save_project(circuit, tmp_path / "p.json")
    assert simulate(tmp_path / "p.json", 0.01, None, tmp_path / "out.json") == 0
    data = json.loads((tmp_path / "out.json").read_text())
    high = np.array(data["voltage_probes"]["OUT"]) > 2.5
    assert np.count_nonzero(high[1:] != high[:-1]) in (19, 20)
    assert data["time_s"][-1] == pytest.approx(0.01, abs=1e-9)


@pytest.mark.parametrize("bits, parity", [(7, None), (7, 0), (8, None), (8, 1), (9, None)])
def test_uart_decoder_reads_other_formats(bits, parity):
    """A frame whose last bit is 0 used to be taken for one without a stop bit."""
    sent = [value & (1 << bits) - 1 for value in b"Hello" + bytes([0, 255])] + [(1 << bits) - 1]
    raw = [v if parity is None else v | (v.bit_count() + parity & 1) << bits for v in sent]
    count = bits + (parity is not None)
    levels = [1, 1]
    for value in raw:
        levels += [0, *(value >> k & 1 for k in range(count)), 1]
    levels += [1, 1]
    bit = 1 / 9600
    t = np.arange(0, len(levels) * bit, bit / 20) + bit / 40
    v = 5.0 * np.array([levels[min(int(x / bit), len(levels) - 1)] for x in t])
    decoder = UartDecoder(9600)
    decoder.bits = count
    got = [value for k in range(0, len(t), 333) for value in decoder.frames(t[k:k + 333], v[k:k + 333])]
    assert got == raw and not decoder.framing_errors
