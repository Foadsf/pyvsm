"""Measure how fast a simulated board answers over Board Link on this computer.

    python scripts/measure_link.py [PLANT INPUT OUTPUT] [--seconds 8]

INPUT is a bool input whose change makes the firmware change the bool OUTPUT. The default is the
button and the LED of the Uno example. The numbers depend on the computer and its load.
"""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
UNO = ROOT / "pyvsm/mcu/examples/ATMEGA328P/uno_io/uno_io.json"


class Client:
    def __init__(self, port: int):
        self.socket = socket.create_connection(("127.0.0.1", port), 10)
        self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.file = self.socket.makefile("r", encoding="utf-8")
        self.request(op="hello", protocol="board-link", version="1.0")

    def request(self, **message) -> dict:
        self.socket.sendall((json.dumps(message) + "\n").encode())
        reply = json.loads(self.file.readline())
        if not reply["ok"]:
            raise SystemExit(reply["error"]["message"])
        return reply


def summary(name: str, seconds: list[float]) -> str:
    values = sorted(1000 * s for s in seconds)
    pick = [values[min(len(values) - 1, int(len(values) * q))] for q in (0.5, 0.95, 0.99)]
    return f"{name:34} n={len(values):5}  median {pick[0]:7.2f}  95% {pick[1]:7.2f}  99% {pick[2]:7.2f}  max {values[-1]:7.2f} ms"


def timed(client: Client, seconds: float, **message) -> list[float]:
    result = []
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        start = time.perf_counter()
        client.request(**message)
        result.append(time.perf_counter() - start)
    return result


def reactions(client: Client, seconds: float, source: str, target: str) -> tuple[list[float], list[float]]:
    elapsed, simulated, value = [], [], True
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        start = time.perf_counter()
        first = client.request(op="exchange", set={source: value}, get=[target])
        reply = first
        while reply["values"][target] != value:
            if time.perf_counter() - start > 10:
                raise SystemExit(f"{target} does not follow {source}")
            reply = client.request(op="exchange", get=[target], sync=True)
        elapsed.append(time.perf_counter() - start)
        simulated.append(reply["time"]["sim_s"] - first["time"]["sim_s"])
        value = not value
    return elapsed, simulated


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("plant", nargs="?", default=str(UNO))
    parser.add_argument("input", nargs="?", default="button")
    parser.add_argument("output", nargs="?", default="led")
    parser.add_argument("--seconds", type=float, default=8, help="time for each of the four measurements")
    args = parser.parse_args()
    server = subprocess.Popen([sys.executable, "-m", "pyvsm", args.plant, "--hil-server", "--port", "0",
                               "--http-port", "0", "--exit-with-stdin"],
                              cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        for line in server.stdout:
            if line.startswith("{"):
                break
        else:
            raise SystemExit("PyVSM did not start")
        client = Client(json.loads(line)["port"])
        begin = client.request(op="exchange")["time"]
        started = time.perf_counter()
        print(summary("ping", timed(client, args.seconds, op="ping")))
        print(summary("read all outputs", timed(client, args.seconds, op="exchange")))
        print(summary("write and wait for the step (sync)", timed(client, args.seconds, op="exchange", sync=True)))
        elapsed, simulated = reactions(client, args.seconds, args.input, args.output)
        print(summary(f"{args.input} -> {args.output}", elapsed))
        print(summary("  the same in simulated time", simulated))
        end = client.request(op="exchange")["time"]
        factor = (end["sim_s"] - begin["sim_s"]) / (time.perf_counter() - started)
        print(f"simulated time / elapsed time: {factor:.2f} (step {end['step_s'] * 1000:g} ms)")
    finally:
        server.stdin.close()
        try:
            server.wait(15)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    main()
