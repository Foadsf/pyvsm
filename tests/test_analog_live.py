"""Parts with a time behaviour of their own in the live simulation, and how the sheet shows them."""

import pytest

from pyvsm.live.session import LiveSession
from pyvsm.model import CircuitGraph, ComponentKind as K


def wired(*parts):
    """A sheet from (kind, params, {pin: net}); "0" is ground. Returns it and the references."""
    circuit, refs = CircuitGraph(), []
    for index, (kind, params, nets) in enumerate(parts):
        refs.append(circuit.add_component(kind, (index * 30, 0), params=params))
        comp = circuit.components[refs[-1]]
        for pin, net in nets.items():
            if net == "0":
                circuit.add_component(K.GND, comp.pin_world(pin))
            else:
                circuit.add_component(K.NET_LABEL, comp.pin_world(pin), params={"label": net})
    return circuit, refs


def node(session, ref, pin):
    return session.voltages()[session.ext.pin_to_node[f"{ref}.{pin}"]]


def run(session, duration, step=1e-3):
    end = session.time + duration
    while session.time < end - 1e-9:
        session.advance(min(step, end - session.time))


def test_fuse_blows_lamp_heats_and_relay_pulls_in():
    circuit, (_source, fuse, lamp, relay, _sense) = wired(
        (K.V_SOURCE, {"dc": "12"}, {"+": "v", "-": "0"}),
        (K.FUSE, {"part": "F100mA"}, {"A": "v", "B": "f"}),
        (K.LAMP, {"part": "12V-5W"}, {"A": "f", "B": "0"}),                 # 0.42 A rated, far more when cold
        (K.RELAY, {"part": "SRD-12VDC"}, {"COIL+": "v", "COIL-": "0", "COM": "v", "NO": "no"}),
        (K.RESISTOR, {"value": "1k"}, {"A": "no", "B": "0"}))
    with LiveSession(circuit) as session:
        run(session, 0.15)
        volts = session.voltages()
        assert volts[f"{fuse.lower()}_lat"] > 0.5, "the fuse has blown"
        assert node(session, lamp, "A") < 0.5
        assert volts[f"{relay.lower()}_d"] > 9 and node(session, relay, "NO") == pytest.approx(12, abs=0.1)


def test_555_oscillates_live():
    circuit, refs = wired(
        (K.V_SOURCE, {"dc": "9"}, {"+": "vcc", "-": "0"}),
        (K.TIMER555, {"part": "NE555"}, {"GND": "0", "TRIG": "t", "OUT": "o", "RESET": "vcc", "THR": "t", "DIS": "d", "VCC": "vcc"}),
        (K.RESISTOR, {"value": "10k"}, {"A": "vcc", "B": "d"}), (K.RESISTOR, {"value": "47k"}, {"A": "d", "B": "t"}),
        (K.CAPACITOR, {"value": "100n"}, {"A": "t", "B": "0"}))
    with LiveSession(circuit) as session:
        levels = []
        for _ in range(400):
            session.advance(1e-4)
            levels.append(node(session, refs[1], "OUT") > 4)
    rises = [i for i in range(1, len(levels)) if levels[i] and not levels[i - 1]]
    assert (rises[-1] - rises[-2]) * 1e-4 == pytest.approx(0.693 * (10e3 + 2 * 47e3) * 100e-9, rel=0.08)


def test_thyristor_latches_live_until_the_supply_goes():
    circuit, refs = wired(
        (K.V_SOURCE, {"dc": "12"}, {"+": "v", "-": "0"}),
        (K.RESISTOR, {"value": "100"}, {"A": "v", "B": "a"}),
        (K.SCR, {"part": "2N5064"}, {"A": "a", "K": "0", "G": "g"}),
        (K.PUSHBUTTON, {}, {"A": "v", "B": "p"}), (K.RESISTOR, {"value": "10k"}, {"A": "p", "B": "g"}))
    with LiveSession(circuit) as session:
        run(session, 2e-3, 1e-4)
        assert node(session, refs[2], "A") > 11
        circuit.set_param(refs[3], "pressed", True)
        session.update(circuit)
        run(session, 2e-3, 1e-4)
        circuit.set_param(refs[3], "pressed", False)
        session.update(circuit)
        run(session, 2e-3, 1e-4)
        assert node(session, refs[2], "A") < 1.5
