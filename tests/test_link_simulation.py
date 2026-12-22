"""Board Link with real firmware on the native simulators and ngspice.

Skipped, with the reason, if ngspice or the simulator of the controller is not installed.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

import pytest

from pyvsm.engine import best_engine
from pyvsm.link import LinkSimulation
from pyvsm.mcu.common import MCUError

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "pyvsm/mcu/examples"
UNO = EXAMPLES / "ATMEGA328P/uno_io/uno_io.json"
FIRMATA = EXAMPLES / "ATMEGA328P/firmata/StandardFirmata.hex"
OTHER_FIRMWARE = EXAMPLES / "ATMEGA328P/normal/avr_feedback.elf"


@pytest.fixture(scope="session")
def avr(tmp_path_factory):
    if best_engine() is None:
        pytest.skip("ngspice is not installed")
    from pyvsm.backends.common import BackendError
    from pyvsm.mcu.avr_build import build_avr_bridge
    try:
        build_avr_bridge(tmp_path_factory.mktemp("bridge"))
    except BackendError as exc:
        pytest.skip(f"simavr is not installed: {exc}")


@pytest.fixture(scope="session")
def gpsim():
    from pyvsm.backends.common import WslRuntime
    if best_engine() is None:
        pytest.skip("ngspice is not installed")
    try:
        runtime = WslRuntime()
        found = runtime.run(["test", "-x", runtime.simulator("PIC18")]).returncode == 0 if os.name == "nt" \
            else shutil.which(runtime.simulator("PIC18"))
    except Exception as exc:
        pytest.skip(f"gpsim is not installed: {exc}")
    if not found:
        pytest.skip("gpsim is not installed")


def advance(sim, seconds, **values):
    if values:
        sim.write(sim.check(values))
    for _ in range(round(seconds / sim.step_s)):
        sim.step()
    return sim.values


def led_follows_button(sim) -> bool:
    """The end-to-end check: a value goes through circuit, firmware and back in both states."""
    return advance(sim, .03, button=True)["led"] is True and advance(sim, .03, button=False)["led"] is False


def test_button_led_and_wrong_firmware(avr):
    with LinkSimulation(UNO) as sim:
        assert led_follows_button(sim)
    with LinkSimulation(UNO, firmware=OTHER_FIRMWARE) as sim:
        assert not led_follows_button(sim)  # the check notices another firmware


def test_analog_pwm_and_uart(avr):
    with LinkSimulation(UNO) as sim:
        values = advance(sim, .2, knob=0.25)
        assert values["knob_v"] == pytest.approx(1.25, abs=.01)
        assert values["adc"] == pytest.approx(256, abs=2)
        assert values["duty"] == pytest.approx(.25, abs=.003)
        assert values["filtered_v"] == pytest.approx(1.25, abs=.03)  # 20 time constants of the filter
        assert values["line"].startswith("B=0,A=25")
        assert not values["led"]
        assert advance(sim, .05, force_led=True)["led"]
        assert not advance(sim, .05, force_led=False)["led"]
        count = values["count"]
        assert count > 3
        assert advance(sim, .03, reset_count=True)["count"] <= 1
        sim.uart_tx.clear()
        advance(sim, .1, **{"uart.rx": base64.b64encode(b"L1").decode()})
        assert sim.values["led"] and b"L=1" in sim.uart_tx


def test_simulated_time_is_the_time_of_the_controller(avr):
    with LinkSimulation(UNO) as sim:
        advance(sim, .5)
        assert sim.sim_time_s == pytest.approx(.5)
        assert sim.cycles == pytest.approx(8_000_000, abs=5)


def test_reset_is_a_power_cycle(avr):
    with LinkSimulation(UNO) as sim:
        advance(sim, .1, knob=1.0, force_led=True)
        sim.reset()
        assert (sim.sim_time_s, sim.cycles, sim.values["led"]) == (0.0, 0, False)
        assert advance(sim, .1)["adc"] == pytest.approx(512, abs=2)


def test_plant_without_profile_describes_its_parts(avr, tmp_path):
    for name in ("uno_io.json", "uno_io.elf"):
        shutil.copy(UNO.with_name(name), tmp_path)
    with LinkSimulation(tmp_path / "uno_io.json") as sim:
        description = sim.describe()
        signals = {(s["direction"], s["name"]): s for s in description["signals"]}
        assert set(signals) == {("out", "D2"), ("out", "D9"), ("out", "D13"), ("out", "A0"), ("in", "SW1"),
                                ("in", "POT1"), ("out", "FILTERED"), ("out", "uart.tx"), ("in", "uart.rx")}
        assert description["board"]["id"] == "arduino-uno"
        assert signals["in", "POT1"]["max"] == 1
        assert advance(sim, .03, SW1=True)["D13"] is True


def test_invalid_plants_are_explained(avr, tmp_path):
    data = json.loads(UNO.read_text(encoding="utf-8"))
    shutil.copy(UNO.with_name("uno_io.elf"), tmp_path)
    plant, profile = tmp_path / "plant.json", tmp_path / "plant.link.json"

    def message(change=None, link=None):
        copy = json.loads(json.dumps(data))
        if change:
            change({c["ref"]: c for c in copy["components"]}, copy)
        plant.write_text(json.dumps(copy), encoding="utf-8")
        if link:
            profile.write_text(json.dumps(link), encoding="utf-8")
        with pytest.raises(MCUError) as info:
            LinkSimulation(plant).close()
        return str(info.value)

    assert "firmware file not found" in message(lambda c, d: c["U1"]["params"].update(firmware="no.hex"))
    assert "VREF" in message(lambda c, d: c["VREF"]["params"].update(waveform="SIN"))
    assert "exactly one" in message(lambda c, d: d["components"].remove(c["U1"]))
    base = {"format": "board-link-profile/1", "board": "arduino-uno"}
    signal = {"name": "x", "direction": "out", "type": "bool"}
    assert "D99" in message(link={**base, "signals": [{**signal, "source": {"pin": "D99"}}]})
    assert "no probe" in message(link={**base, "signals": [{**signal, "source": {"probe": "NO"}}]})
    assert "SW9.closed" in message(link={**base, "signals": [{**signal, "direction": "in", "sink": {"param": "SW9.closed"}}]})
    assert "unknown board" in message(link={**base, "board": "no-board", "signals": []})
    assert "PIC18F452" in message(link={**base, "board": "pic18f452", "signals": []})


def test_board_added_by_a_json_file_only(gpsim):
    """The PIC18F452 needed a board file and no code; its demo has no profile."""
    with LinkSimulation(EXAMPLES / "PIC18F452/high.json") as sim:
        names = {s["name"] for s in sim.describe()["signals"]}
        assert {"RB0", "RB1", "GPIO"} <= names and "uart.tx" not in names
        assert sim.describe()["capabilities"] == ["gpio", "time", "control"]
        values = advance(sim, .02)
        assert values["RB1"] is True and values["RB0"] is True


# ------------------------------------------------------------------ server process
class ServerProcess:
    def __init__(self, *arguments):
        self.process = subprocess.Popen(
            [sys.executable, "-m", "pyvsm", *map(str, arguments), "--hil-server", "--port", "0", "--http-port", "0",
             "--exit-with-stdin"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.ready = None
        for line in self.process.stdout:
            if line.startswith("{"):
                self.ready = json.loads(line)
                break

    def connect(self, port="port"):
        return socket.create_connection(("127.0.0.1", self.ready[port]), timeout=10)

    def close(self):
        self.process.stdin.close()
        try:
            return self.process.wait(timeout=20)
        finally:
            if self.process.poll() is None:
                self.process.kill()
            self.process.stdout.close()
            self.process.stderr.close()


def ask(connection, **request):
    connection.sendall(json.dumps(request).encode() + b"\n")
    data = b""
    while not data.endswith(b"\n"):
        block = connection.recv(65536)
        assert block, "the server closed the connection"
        data += block
    return json.loads(data)


def test_server_process_end_to_end_and_old_protocol(avr):
    server = ServerProcess(UNO)
    try:
        assert server.ready["protocol"] == "board-link" and server.ready["http_port"] is None
        with server.connect() as link:
            assert ask(link, op="hello", protocol="board-link", version="1.0")["description"]["title"] == "Arduino Uno I/O"
            for pressed in (True, False, True):
                ask(link, op="exchange", set={"button": pressed}, sync=True)
                for _ in range(3):
                    reply = ask(link, op="exchange", sync=True)
                assert reply["values"]["led"] is pressed
            # The old protocol works on the same port with the names of the profile.
            assert ask(link, cmd="update", button=False)["ok"]
            for _ in range(3):  # the firmware answers in a later step
                state = ask(link, cmd="step", dt_s=0.02)
            assert state["ok"] and state["led"] is False and "libsimavr" in state["backend"]
    finally:
        assert server.close() == 0
    with pytest.raises(OSError):
        server.connect()


def test_server_process_reports_a_missing_firmware():
    result = subprocess.run([sys.executable, "-m", "pyvsm", str(UNO), "--hil-server", "--port", "0", "--firmware",
                             "missing.hex"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    if "ngspice engine is required" in result.stderr:
        pytest.skip("ngspice is not installed")
    assert result.returncode == 2 and "firmware file not found" in result.stderr


def test_standard_firmata_over_the_raw_uart_port(avr):
    """The bytes are those of a real Uno: digital output and input, analog input."""
    server = ServerProcess(UNO, "--firmware", FIRMATA, "--uart-port", "0", "--speed", "0")
    try:
        with server.connect("uart_port") as uart, server.connect() as link:
            ask(link, op="hello", protocol="board-link", version="1.0")
            uart.settimeout(40)
            received = b""

            def wait_for(data):
                nonlocal received
                end = time.monotonic() + 40
                while data not in received:
                    assert time.monotonic() < end, received[-60:].hex()
                    received += uart.recv(4096)
                received = received[received.index(data) + len(data):]

            wait_for(bytes((0xF9, 2, 5)))                      # protocol version 2.5
            uart.sendall(bytes((0xF4, 13, 1, 0x91, 0x20, 0)))  # D13 output, high
            end = time.monotonic() + 30
            while not ask(link, op="exchange", sync=True)["values"]["led"]:
                assert time.monotonic() < end
            uart.sendall(bytes((0xF4, 2, 11, 0xD0, 1)))        # D2 with pull-up, report port 0
            wait_for(bytes((0x90, 4, 0)))
            ask(link, op="exchange", set={"button": True})
            wait_for(bytes((0x90, 0, 0)))
            uart.sendall(bytes((0xF4, 14, 2, 0xC0, 1)))        # A0
            wait_for(bytes((0xE0, 0x7F, 3)))                   # 511: 2.5 V of 5 V, one step below the ideal value
    finally:
        server.close()
