"""The continuous live session: state survives edits, and controllers see their circuit."""
from __future__ import annotations

import math

import numpy as np
import pytest

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import LiveError, LiveSession
from pyvsm.live import session as live_session
from pyvsm.model import CircuitGraph
from pyvsm.model.demos import DEMOS, INSTRUMENT_DEMOS, pot_led, rc_switch, voltage_divider
from pyvsm.model.pdf_mwes import PDF_MWES
from pyvsm.model.types import ComponentKind as K

pytestmark = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def node(session: LiveSession, name: str) -> float:
    return session.voltages()[session.ext.pin_to_node[name]]


def run(session: LiveSession, seconds: float, step: float = 0.01):
    parts = []
    end = session.time + seconds
    while end - session.time > 1e-9:
        session.advance(min(step, end - session.time))
        parts.append(session.samples())
    t = np.concatenate([p[0] for p in parts])
    return t, {n: np.concatenate([p[1][n] for p in parts]) for n in parts[-1][1]}


def rc_loop(waveform: dict | None = None) -> CircuitGraph:
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (4, 9), params=waveform or {"dc": "5"})
    c.add_component(K.RESISTOR, (12, 6), 90, {"value": "1k"})
    c.add_component(K.CAPACITOR, (12, 12), 90, {"value": "1u"})
    c.add_component(K.GND, (12, 16))
    c.add_wire_path([(4, 7), (4, 4), (12, 4)])
    c.add_wire_path([(12, 8), (12, 10)])
    c.add_wire_path([(12, 14), (12, 16)])
    c.add_wire_path([(4, 11), (4, 16), (12, 16)])
    return c


def test_sine_is_one_continuous_waveform_over_many_slices():
    circuit = rc_loop({"waveform": "SIN", "dc": "0", "amplitude": "2", "frequency": "100"})
    with LiveSession(circuit) as s:
        t, v = run(s, 0.1, 0.0007)
        source = v[s.ext.pin_to_node["V1.+"]]
    assert t[-1] == pytest.approx(0.1, abs=1e-7)
    assert np.all(np.diff(t) > 0) and np.diff(t).max() < 0.0004
    assert source == pytest.approx(2 * np.sin(2 * math.pi * 100 * t), abs=2e-3)


def test_switch_edit_keeps_time_and_charge():
    circuit = rc_switch()
    with LiveSession(circuit) as s:
        s.advance(0.05)
        cap = s.ext.pin_to_node["C1.A"]
        assert abs(s.voltages()[cap]) < 0.01
        circuit.set_param("SW1", "closed", True)
        assert s.update(circuit) is False and s.rebuilds == 0
        begin = s.time
        s.advance(0.1)
        expected = 5 * (1 - math.exp(-(s.time - begin) / 0.1))
        assert s.voltages()[cap] == pytest.approx(expected, rel=0.01)
        held = s.voltages()[cap]
        circuit.set_param("SW1", "closed", False)
        s.update(circuit)
        s.advance(0.05)
        assert s.voltages()[cap] == pytest.approx(held, rel=0.02)


def test_topology_edit_restarts_from_the_present_state():
    circuit = rc_loop()
    with LiveSession(circuit) as s:
        s.advance(1e-3)
        cap = s.ext.pin_to_node["C1.A"]
        before, at = s.voltages()[cap], s.time
        circuit.add_component(K.RESISTOR, (30, 6), 90, {"value": "1k"})
        circuit.add_wire_path([(30, 8), (30, 16), (12, 16)])
        circuit.add_wire_path([(30, 4), (12, 4)])
        assert s.update(circuit) is True
        s.advance(1e-6)
        assert s.time > at
        assert s.voltages()[s.ext.pin_to_node["C1.A"]] == pytest.approx(before, abs=0.02)


def test_potentiometer_is_altered_in_place():
    circuit = pot_led()
    with LiveSession(circuit) as s:
        s.advance(0.01)
        low = s.currents()["i(vsense_led1)"]
        circuit.set_param("POT1", "alpha", 0.05)
        assert s.update(circuit) is False
        s.advance(0.01)
        assert s.currents()["i(vsense_led1)"] != pytest.approx(low, rel=0.05)


@pytest.mark.parametrize("name", [n for n in {**DEMOS, **INSTRUMENT_DEMOS}])
def test_demo_circuits_run_live(name):
    with LiveSession({**DEMOS, **INSTRUMENT_DEMOS}[name]()) as s:
        s.advance(0.02)
        assert s.time == pytest.approx(0.02, abs=1e-6)
        assert all(math.isfinite(v) for v in s.voltages().values())


def test_timer_and_counter_keep_their_state():
    make = next(v for n, v in PDF_MWES.items() if "0-99 Counter" in n)
    with LiveSession(make()) as s:
        run(s, 1.0, 0.03)
        assert s.rebuilds == 0 and s.time == pytest.approx(1.0, abs=1e-6)


def test_memory_budget_restarts_analog_circuits_without_a_gap(monkeypatch):
    monkeypatch.setattr(live_session, "MAX_DOUBLES", 8000)
    circuit = rc_loop({"waveform": "SIN", "dc": "0", "amplitude": "2", "frequency": "100"})
    with LiveSession(circuit) as s:
        t, v = run(s, 1.0, 0.004)
        cap = v[s.ext.pin_to_node["C1.A"]]
        src = v[s.ext.pin_to_node["V1.+"]]
    assert t[-1] == pytest.approx(1.0, abs=1e-6)
    assert np.all(np.diff(t) > 0) and np.diff(t).max() < 0.0006
    assert src == pytest.approx(2 * np.sin(2 * math.pi * 100 * t), abs=5e-3)
    # settled amplitude of an RC low pass
    gain = 1 / math.hypot(1, 2 * math.pi * 100 * 1e-3)
    assert np.abs(cap[t > 0.1]).max() == pytest.approx(2 * gain, rel=0.01)


def test_errors_are_reported():
    with pytest.raises(LiveError):
        LiveSession(CircuitGraph())
    pic = CircuitGraph()
    pic.add_component(K.PIC12F629, (10, 10))
    with pytest.raises(LiveError, match="batch"):
        LiveSession(pic)


def _hex(code: bytes) -> str:
    lines = []
    for at in range(0, len(code), 16):
        block = code[at:at + 16]
        record = bytes([len(block), at >> 8, at & 0xFF, 0]) + block
        lines.append(":" + (record + bytes([-sum(record) & 0xFF])).hex().upper())
    return "\n".join([*lines, ":00000001FF"])


def test_mcs51_pin_timing_reaches_the_analog_side(tmp_path):
    # loop: CPL P1.0 ; MOV R7,#248 ; DJNZ R7,$ ; SJMP loop  -> 1 + 1 + 496 + 2 = 500 cycles
    (tmp_path / "blink.hex").write_text(_hex(bytes([0xB2, 0x90, 0x7F, 0xF8, 0xDF, 0xFE, 0x80, 0xF8])))
    c = CircuitGraph()
    c.add_component(K.AT89C51, (30, 20), params={"clock_hz": "12e6", "firmware": "blink.hex"})
    c.add_component(K.POWER_RAIL, c.components["U1"].pin_world("VCC"), params={"drive_dc": True, "voltage": "5"})
    c.add_component(K.GND, c.components["U1"].pin_world("GND"))
    with LiveSession(c, tmp_path) as s:
        t, v = run(s, 0.02, 0.003)
        out = v[s.ext.pin_to_node["U1.P1_0"]]
    high = out > 2.5
    edges = t[1:][high[1:] != high[:-1]]
    assert len(edges) == 40 or len(edges) == 39
    assert np.diff(edges)[1:] == pytest.approx(500e-6, abs=1e-7)


def test_divider_value():
    with LiveSession(voltage_divider()) as s:
        s.advance(0.01)
        assert node(s, "R1.B") == pytest.approx(2.5, rel=1e-3)


@pytest.mark.parametrize("kind,params", [
    (K.SIGNAL_GEN, {"waveform": w, "frequency": "100"}) for w in ("SINE", "SQUARE", "TRIANGLE", "SAWTOOTH", "EXP")] + [
    (K.SIGNAL_GEN, {"waveform": "SFFM", "frequency": "100", "mod_freq": "20"}),
    (K.PATTERN_GEN, {"frequency": "100", "pattern": "1,0,1,1,0"}), (K.DCLOCK, {"frequency": "100"})])
def test_generators_repeat_and_keep_their_phase_over_a_restart(kind, params, monkeypatch):
    def sample(budget):
        monkeypatch.setattr(live_session, "MAX_DOUBLES", budget)
        c = CircuitGraph()
        gen = c.add_component(kind, (10, 10), params=params)
        ref = getattr(gen, "ref", gen)
        out = {K.SIGNAL_GEN: "+", K.PATTERN_GEN: "D0", K.DCLOCK: "OUT"}[kind]
        if kind == K.SIGNAL_GEN:
            c.add_component(K.GND, c.components[ref].pin_world("-"))
        else:
            c.add_component(K.GND, (40, 40))
        x, y = c.components[ref].pin_world(out)
        load = c.add_component(K.RESISTOR, (x + 10, y))
        load = c.components[getattr(load, "ref", load)]
        c.add_wire_path([(x, y), load.pin_world("A")])
        c.add_component(K.GND, load.pin_world("B"))
        with LiveSession(c) as s:
            t, v = run(s, 0.4, 0.01)
            return np.interp(np.arange(0.0113, 0.39, 0.00137), t, v[s.ext.pin_to_node[f"{ref}.{out}"]])

    whole, pieces = sample(10_000_000), sample(3000)
    assert np.ptp(whole[-60:]) > 0.9 * np.ptp(whole)            # still running at the end
    assert pieces == pytest.approx(whole, abs=0.02 * np.ptp(whole))
