"""Builds circuits from a list of nets, for the tests of the peripheral parts."""
from pathlib import Path
import time

from pyvsm.live.session import LiveSession
from pyvsm.model import CircuitGraph, ComponentKind as K

FIRMWARE = Path(__file__).parent / "fixtures" / "parts"


class Bench:
    """`part` places a part and joins its pins to named nets; GND and a supply are nets like any other."""

    def __init__(self) -> None:
        self.circuit = CircuitGraph()
        self.x = 0

    def part(self, kind: K, nets: dict[str, str], **params) -> str:
        ref = self.circuit.add_component(kind, (self.x, 0), params=params)
        self.x += 40
        pins = self.circuit.components[ref].world_pins()
        for pin, net in nets.items():
            if net == "GND":
                self.circuit.add_component(K.GND, pins[pin])
            else:
                self.circuit.add_component(K.NET_LABEL, pins[pin], params={"label": net})
        return ref

    def supply(self, volts: float, net: str = "VCC") -> str:
        return self.part(K.V_SOURCE, {"+": net, "-": "GND"}, dc=str(volts))

    def resistor(self, a: str, b: str, value: str) -> str:
        return self.part(K.RESISTOR, {"A": a, "B": b}, value=value)

    def session(self, **options) -> LiveSession:
        return LiveSession(self.circuit, FIRMWARE, **options)


def run_until(session: LiveSession, ref: str, word: bytes, limit_s: float, step: float = 5e-3, wall_s: float = 60) -> str:
    """Advance until the controller has sent `word`, or a limit is reached; returns everything it sent."""
    core = session.cores[ref]
    end, stop = session.time + limit_s, time.monotonic() + wall_s
    while word not in core.uart_out and session.time < end and time.monotonic() < stop:
        session.advance(step)
    return core.uart_out.decode("latin-1")