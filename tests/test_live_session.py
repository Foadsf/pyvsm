"""The continuous live session: state survives edits, and controllers see their circuit."""
from __future__ import annotations

import math
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest
from avr_asm import assemble, intel_hex

from pyvsm.engine import ngspice_lib
from pyvsm.engine.base import SimulationError
from pyvsm.engine.ngspice_lib import LibNgspiceEngine, _only_the_time_step
from pyvsm.live import LiveError, LiveSession
from pyvsm.live import session as live_session
from pyvsm.live.cores import LOW
from pyvsm.mcu.common import MCUError
from pyvsm.model import CircuitGraph
from pyvsm.model.demos import DEMOS, INSTRUMENT_DEMOS, pot_led, rc_switch, voltage_divider
from pyvsm.model.pdf_mwes import PDF_MWES
from pyvsm.model.types import ComponentKind as K
from pyvsm.netlist import NetlistCompiler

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


def test_a_logic_part_can_be_added_to_a_running_circuit():
    """Its model library is loaded only then, when ngspice already has a circuit. Once per process, so in a new one."""
    code = """
from pyvsm.engine.ngspice_lib import LibNgspiceEngine as Engine
from pyvsm.live import LiveSession
from pyvsm.model.types import ComponentKind as K
from test_live_session import node, rc_loop
circuit = rc_loop()
with LiveSession(circuit) as s:
    s.advance(1e-3)
    known, before = len(Engine._models_to_load), node(s, "C1.A")
    assert not Engine._code_models
    for x in (40, 60, 80):
        circuit.add_component(K.NAND2, (x, 6))
        s.update(circuit)
        s.advance(1e-5)
        assert abs(node(s, "C1.A") - before) < 0.1
    assert len(Engine._code_models) == known and not Engine._models_to_load
    s.advance(5e-3)
    assert abs(node(s, "C1.A") - 5) < 0.05
print("good")
"""
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=100,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])})
    assert "good" in done.stdout, done.stderr[-1500:]


def test_which_decks_load_the_model_libraries():
    need = ngspice_lib._MAY_NEED_MODELS.search
    for deck in ("t\nA1 [a] [b] m", "t\n a1 a b m", "t\n.include x.lib", "t\nE1 1 0 POLY(2) 1 0 2 0 0 1", "t\nE1 1 0 TABLE {V(1)} = (0,0)"):
        assert need(deck), deck
    for circuit in (rc_switch(), pot_led(), voltage_divider()):
        assert not need(NetlistCompiler().to_spice(circuit))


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


@pytest.mark.parametrize("capacitor, step, restarts", [("500u", 5e-4, 150), ("5000u", 5e-4, 60), ("5000u", 2e-5, 60)])
def test_a_rectifier_goes_on_after_a_restart_while_its_diodes_block(capacitor, step, restarts):
    """Hardly any current flows then, and rounding in the charge of the capacitor stopped about one start in ten.

    The short step stands for a controller, whose next event leaves no room for a longer first step."""
    circuit = PDF_MWES["PDF: Bridge Rectifier (PROTEUS-d pp5-8)"]()
    next(c for c in circuit.components.values() if c.kind == K.CAPACITOR).params["value"] = capacitor
    with LiveSession(circuit) as s:
        s.advance(0.0475)
        for k in range(restarts):
            blocked = 0.0077 + 0.002 * (k * 0.618 % 1)              # after the crest of a half wave
            s.advance(0.01 + (blocked - s.time) % 0.01)
            before, out = s.time, node(s, "C1.A") - node(s, "C1.B")
            s._restart()
            s.advance(step)
            assert s.time == pytest.approx(before + step, abs=1e-9)
            assert node(s, "C1.A") - node(s, "C1.B") == pytest.approx(out, abs=0.5)


@pytest.mark.parametrize("set_to, repeats", [(1e-15, True), (1e-6, False)])
def test_a_repeated_start_respects_the_tolerance_of_the_project(set_to, repeats, monkeypatch):
    """A stricter one gives way when a start fails, or this circuit would stop. A looser one stays and needs no second try."""
    circuit = PDF_MWES["PDF: Bridge Rectifier (PROTEUS-d pp5-8)"]()
    next(c for c in circuit.components.values() if c.kind == K.CAPACITOR).params["value"] = "5000u"     # a longer step is not enough
    circuit.simulation["abstol"] = set_to
    tried = []
    real = LiveSession._start
    monkeypatch.setattr(LiveSession, "_start", lambda self, initial, tolerance=0.0: (tried.append(tolerance), real(self, initial, tolerance))[1])
    with LiveSession(circuit) as s:
        s.advance(0.0475)
        tried.clear()
        for k in range(60):
            s.advance(0.01 + (0.0077 + 0.002 * (k * 0.618 % 1) - s.time) % 0.01)
            s._restart()
            s.advance(2e-5)
    assert (len(tried) > 60 and max(tried) >= 1e-10) if repeats else tried == [0.0] * 60


def test_a_circuit_without_a_solution_is_still_reported(monkeypatch):
    starts = []
    real = LiveSession._start
    monkeypatch.setattr(LiveSession, "_start", lambda self, *a: (starts.append(a), real(self, *a))[1])
    monkeypatch.setattr(LiveSession, "_resume", lambda self, until: (_ for _ in ()).throw(LiveError("Timestep too small; cause unrecorded")))
    with LiveSession(rc_loop()) as s:
        with pytest.raises(LiveError, match="too small"):
            s.advance(0.01)
        assert len(starts) == len(live_session.STARTS) and s.time == 0


def test_errors_are_reported():
    with pytest.raises(LiveError):
        LiveSession(CircuitGraph())
    pic = CircuitGraph()
    pic.add_component(K.PIC12F629, (10, 10))
    with pytest.raises(MCUError, match="firmware"):
        LiveSession(pic)


def test_mcs51_pin_timing_reaches_the_analog_side(tmp_path):
    # loop: CPL P1.0 ; MOV R7,#248 ; DJNZ R7,$ ; SJMP loop  -> 1 + 1 + 496 + 2 = 500 cycles
    (tmp_path / "blink.hex").write_text(intel_hex(bytes([0xB2, 0x90, 0x7F, 0xF8, 0xDF, 0xFE, 0x80, 0xF8])))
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


# ------------------------------------------------------------------- ATmega328P
def avr_circuit(folder, program, **params) -> CircuitGraph:
    """An ATmega328P on 5 V with PB1 (OC1A) through 1 kOhm into 100 nF."""
    (folder / "avr.hex").write_text(intel_hex(assemble(*program)))
    c = CircuitGraph()
    c.add_component(K.ATMEGA328P, (30, 30), params={"firmware": "avr.hex", **params})
    c.add_component(K.POWER_RAIL, c.components["U1"].pin_world("VCC"), params={"drive_dc": True, "voltage": "5"})
    c.add_component(K.GND, c.components["U1"].pin_world("GND"))
    c.add_component(K.RESISTOR, (60, 10), params={"value": "1k"})
    c.add_component(K.CAPACITOR, (70, 14), 90, {"value": "100n"})
    c.add_component(K.GND, c.components["C1"].pin_world("B"))
    c.add_wire_path([c.components["U1"].pin_world("PB1"), c.components["R1"].pin_world("A")])
    c.add_wire_path([c.components["R1"].pin_world("B"), c.components["C1"].pin_world("A")])
    return c


# The mode comes first: ICR1 cannot be written before. Timer 1, fast PWM with ICR1 = 1999 and OCR1A = 499 on PB1: 8 kHz, a quarter of the time high
PWM = [("SBI", 0x24, 1)] + [item for address, value in ((0x80, 0x82), (0x81, 0x19), (0x87, 1999 >> 8), (0x86, 1999 & 255),
                                                        (0x89, 499 >> 8), (0x88, 499 & 255)) for item in (("LDI", 16, value), ("STS", address, 16))]


def test_avr_pwm_edges_are_exact_in_the_circuit(tmp_path):
    with LiveSession(avr_circuit(tmp_path, [*PWM, "end:", ("RJMP", "end")]), tmp_path) as s:
        t, v = run(s, 0.004, 0.0007)
        out, cap = v[s.ext.pin_to_node["U1.PB1"]], v[s.ext.pin_to_node["C1.A"]]
    high = out > 2.5
    at = np.flatnonzero(high[1:] != high[:-1])
    edges, rises = t[at + 1], high[at + 1]
    assert np.diff(edges[rises])[1:] == pytest.approx(125e-6, abs=3e-8)
    assert (edges[2::2] - edges[1:-1:2])[1:] == pytest.approx(31.25e-6 if rises[1] else 93.75e-6, abs=3e-8)
    late = t > 0.002
    assert np.trapezoid(cap[late], t[late]) / np.ptp(t[late]) == pytest.approx(1.25, abs=0.03)
    assert np.ptp(cap[late]) == pytest.approx(5 * 0.25 * 0.75 * 125e-6 / 100e-6, rel=0.1)        # the ripple of the filter


def test_the_averaged_avr_pwm_gives_the_same_mean_voltage(tmp_path):
    means, points = [], []
    for mode in ("exact", "average"):
        with LiveSession(avr_circuit(tmp_path, [*PWM, "end:", ("RJMP", "end")], pwm=mode), tmp_path) as s:
            t, v = run(s, 0.004, 0.0007)
            late, cap = t > 0.002, v[s.ext.pin_to_node["C1.A"]]
            means.append(np.trapezoid(cap[late], t[late]) / np.ptp(t[late]))
            points.append(len(t))
    assert means[1] == pytest.approx(means[0], abs=0.02)
    assert points[1] < points[0] / 2


def test_avr_reads_its_own_circuit_and_survives_edits(tmp_path):
    # copy ADC0 (left adjusted) to r20 for ever; PB1 is a constant high output that charges the capacitor
    adc = [("SBI", 0x24, 1), ("SBI", 0x25, 1)] + [item for address, value in ((0x7C, 0x60), (0x7A, 0x87)) for item in
                                                  (("LDI", 16, value), ("STS", address, 16))]
    adc += ["again:", ("LDI", 16, 0xC7), ("STS", 0x7A, 16), "wait:", ("LDS", 17, 0x7A), ("SBRC", 17, 6), ("RJMP", "wait"),
            ("LDS", 20, 0x79), ("RJMP", "again")]
    circuit = avr_circuit(tmp_path, adc)
    circuit.add_wire_path([circuit.components["U1"].pin_world("PC0"), circuit.components["C1"].pin_world("A")])
    with LiveSession(circuit, tmp_path, only_connected=True) as s:
        s.advance(0.01)
        cpu = s.cores["U1"].cpu
        assert cpu.mem[20] == 255
        x, y = circuit.components["C1"].pin_world("A")
        circuit.add_component(K.RESISTOR, (x + 10, y + 2), 90, {"value": "1k"})         # now a divider
        circuit.add_wire_path([(x, y), circuit.components["R2"].pin_world("A")])
        circuit.add_component(K.GND, circuit.components["R2"].pin_world("B"))
        cycles = cpu.cycles
        assert s.update(circuit) is True
        s.advance(0.01)
        assert s.cores["U1"].cpu is cpu and cpu.cycles == pytest.approx(cycles + 160_000, abs=20)
        assert cpu.mem[20] == pytest.approx(256 / 2.1, abs=1.5)    # 1k and 1k behind the 100 ohm of the pin
        assert s.voltages()[s.ext.pin_to_node["U1.PD7"]] == pytest.approx(0, abs=0.06)   # not solved, still reported
        assert s.ext.pin_to_node["U1.PD7"] not in s.samples()[1]


def test_pins_without_a_wire_do_not_change_the_result(tmp_path):
    results = []
    for only_connected in (False, True):
        with LiveSession(avr_circuit(tmp_path, [*PWM, "end:", ("RJMP", "end")]), tmp_path, only_connected=only_connected) as s:
            s.advance(0.00305)
            results.append([node(s, "C1.A"), *(node(s, f"U1.{pin}") for pin in s.cores["U1"].io_pins)])
    assert results[1] == pytest.approx(results[0], abs=2e-3)


def test_a_lost_session_does_not_disturb_the_next_analysis(tmp_path):
    session = LiveSession(avr_circuit(tmp_path, [*PWM, "end:", ("RJMP", "end")]), tmp_path)
    session.advance(0.0005)
    session._edges.append((session.time + 1e-4, "U1", {"PB1": LOW}))        # left behind, and the session is not closed
    with LiveSession(rc_loop({"waveform": "SIN", "dc": "0", "amplitude": "2", "frequency": "100"})) as s:
        t, v = run(s, 0.02, 0.003)
        assert v[s.ext.pin_to_node["V1.+"]] == pytest.approx(2 * np.sin(2 * math.pi * 100 * t), abs=2e-3)
    assert len(session._edges) == 1


def test_an_ordinary_analysis_works_after_a_live_one(tmp_path):
    engine, deck = LibNgspiceEngine(), "rc\nV1 1 0 SIN(0 2 100)\nR1 1 2 1k\nC1 2 0 1u\n.end"
    with LiveSession(avr_circuit(tmp_path, [*PWM, "end:", ("RJMP", "end")]), tmp_path) as s:
        s.advance(0.0005)
    for step, stop in ((1e-5, 1e-3), (1e-6, 0.002), (1e-4, 0.05)):
        result = engine.run_transient(deck, step, stop)
        assert result.time_s[-1] == pytest.approx(stop, rel=1e-8)
        assert np.all(np.diff(result.time_s) > 0) and len(result.time_s) < 1.2 * stop / step + 100
    with pytest.raises(SimulationError):        # a real failure is still one
        engine.run_transient("bad\nV1 1 0 1\nV2 1 0 2\n.end", 1e-5, 1e-3)


@pytest.mark.parametrize("log,harmless", [
    ("stderr doAnalyses: TRAN:  Timestep too small; time = 0.001, timestep = 0: cause unrecorded.", True),             # ngspice 46
    ("stderr doAnalyses: TRAN:  Timestep too small; time = 0.001, timestep = -1.23799e-19: cause unrecorded.", True),  # ngspice 42
    ("Error on line 3\nTimestep too small; time = 0.001, timestep = 0: cause unrecorded.", False),
    ("run simulation(s) aborted", False)])
def test_what_ngspice_says_at_the_end_of_a_complete_transient(log, harmless):
    assert _only_the_time_step(log) is harmless


# ------------------------------------------------------ net breakpoints and the ATmega328P
CPU_START = 1e-5        # the controller starts after the first 1 % of the longest time step, see `_run_analog`


def test_a_net_breakpoint_takes_the_avr_back_to_the_crossing(tmp_path):
    # r20 counts for ever while PB1 charges the capacitor through 1.1 kOhm in all: 2.5 V after 76 us
    program = [("SBI", 0x24, 1), ("SBI", 0x25, 1), "again:", ("INC", 20), ("RJMP", "again")]
    with LiveSession(avr_circuit(tmp_path, program), tmp_path, only_connected=True) as s:
        assert s.set_breakpoints([], [("C1.A", "above", 2.5, "cap")]) == []
        s.advance(0.01)
        cpu = s.cores["U1"].cpu
        assert s.halt["reason"] == "net" and s.time - CPU_START == pytest.approx(4 / 16e6 + 1.1e3 * 100e-9 * math.log(2), rel=0.02)
        assert cpu.cycles == pytest.approx((s.time - CPU_START) * 16e6, abs=4)     # it had run ahead to 1 ms
        at, count = cpu.cycles, cpu.mem[20]
        assert count == pytest.approx((at - 6) // 3 % 256, abs=1)
        s.advance(0.0002)
        assert s.halt is None and cpu.cycles == pytest.approx(at + 3200, abs=4)
        assert (cpu.mem[20] - count) % 256 == pytest.approx(3200 // 3 % 256, abs=2)


def test_an_avr_with_timers_goes_on_the_same_after_a_net_breakpoint(tmp_path):
    results = []
    for conditions in ([], [("C1.A", "above", 1.0, "")]):
        with LiveSession(avr_circuit(tmp_path, [*PWM, "end:", ("RJMP", "end")]), tmp_path) as s:
            s.set_breakpoints([], conditions)
            halts = 0
            while s.time < 0.001 - 1e-9:
                s.advance(0.001 - s.time)
                halts += s.halt is not None
            cpu = s.cores["U1"].cpu
            assert (halts > 0) == bool(conditions)
            results.append((cpu.cycles, cpu.timers[1].read(cpu.cycles), cpu.pin_codes, node(s, "C1.A")))
    (cycles, counter, pins, volts), (cycles2, counter2, pins2, volts2) = results
    assert pins == pins2 and volts2 == pytest.approx(volts, abs=0.02)
    assert cycles2 == pytest.approx(cycles, abs=4) and (counter2 - counter) == cycles2 - cycles


def test_a_breakpoint_on_a_pin_without_a_wire(tmp_path):
    program = [("SBI", 0x2A, 7), *[("NOP",)] * 50, ("SBI", 0x2B, 7), "end:", ("RJMP", "end")]
    with LiveSession(avr_circuit(tmp_path, program), tmp_path, only_connected=True) as s:
        assert s.ext.pin_to_node["U1.PD7"] not in s._wanted
        s.set_breakpoints([], [("U1.PD7", "rising", 5, "")])
        s.advance(0.001)
        assert s.halt["reason"] == "net" and s.time - CPU_START == pytest.approx(54 / 16e6, abs=1e-7)


def test_too_little_memory_is_said_in_plain_words():
    circuit = CircuitGraph()
    circuit.add_component(K.V_SOURCE, (0, 0), ref="V1")
    circuit.add_component(K.GND, (0, 2))
    with LiveSession(circuit) as s:
        class Refuses:
            def ngSpice_Command(self, _text):
                LibNgspiceEngine._log.append("stderr Error: memory required (3718232 Bytes)")
                LibNgspiceEngine._log.append("stderr is more than memory available (2883584 Bytes)!")
                return 1

        real, s._lib = s._lib, Refuses()
        try:
            with pytest.raises(LiveError, match="too little free memory"):
                s._command("run", runs=True)
        finally:
            s._lib, s._running = real, True


def test_a_capture_with_diodes_after_a_live_run_is_complete(monkeypatch):
    """ngspice then ends with a complaint about its last step, here up to 0.003 steps before the end."""
    engine = LibNgspiceEngine()
    if not engine.is_available():
        pytest.skip("libngspice not available")
    with LiveSession(rc_switch()) as session:
        session._connect()                          # as with a controller on the sheet
        session.advance(0.002)
    assert LibNgspiceEngine._has_step_callback
    deck = NetlistCompiler().to_spice(PDF_MWES["PDF: Bridge Rectifier (PROTEUS-d pp5-8)"]())
    for step in (1e-5, 5e-5):
        assert engine.run_transient(deck, step, 0.2).time_s[-1] == pytest.approx(0.2, abs=step)
