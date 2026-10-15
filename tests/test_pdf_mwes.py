"""Native measurements and falsifiers for the five PDF circuit adaptations."""
import math
import os
from pathlib import Path
import statistics
import subprocess

import pytest

from pyvsm.model.pdf_mwes import (PDF_MWES, timer_astable, bridge_rectifier, biased_741_amplifier,
                                  counter_0_99, generator_oscilloscope, pic16f84a_led_blinker, write_examples)
from pyvsm.model.io import load_project
from pyvsm.netlist import NetlistCompiler


def capture(engine, circuit, duration=None, step=None):
    from pyvsm.engine.capture import TransientRunner
    assert "fallback" not in engine.name.lower(), "These tests require real native ngspice"
    settings = circuit.simulation
    return TransientRunner(engine).run(
        circuit, duration_s=duration or settings["duration_s"],
        max_step_s=step or settings["max_step_s"], uic=settings["uic"])


def volts(run, pin):
    node = run.extracted.pin_to_node[pin]
    return ([0.0] * len(run.simulation.time_s) if node == "0"
            else run.simulation.node_voltages[node.lower()])


def difference(a, b):
    return [x-y for x, y in zip(a, b)]


def resistor_current(run, ref, value):
    return [v/value for v in difference(volts(run, ref+".A"), volts(run, ref+".B"))]


def tail(run, values, after):
    return [v for t, v in zip(run.simulation.time_s, values) if t >= after]


def crossings(run, values, threshold, after=0.0):
    result = []
    times = run.simulation.time_s
    for i in range(1, len(times)):
        if times[i-1] >= after and values[i-1] < threshold <= values[i]:
            result.append(times[i-1] + (times[i]-times[i-1]) *
                          (threshold-values[i-1])/(values[i]-values[i-1]))
    return result


def test_six_editable_projects(tmp_path):
    paths = write_examples(tmp_path)
    assert len(PDF_MWES) == len(paths) == 6
    for builder, path in zip(PDF_MWES.values(), paths):
        original = builder()
        restored = load_project(path)
        assert restored.to_dict() == original.to_dict()
        assert len(restored.components) >= 5
        assert len(restored.probes) + len(restored.current_probes) >= 2
        assert not NetlistCompiler().extract(restored).has_errors


def test_generator_oscilloscope_divider_and_falsifier(engine):
    circuit = generator_oscilloscope()
    run = capture(engine, circuit)
    a, b = volts(run, "OSC1.A"), volts(run, "OSC1.B")
    assert max(a) - min(a) == pytest.approx(2.0, rel=.01)
    ratio = (max(b) - min(b)) / (max(a) - min(a))
    assert ratio == pytest.approx(2 / 12, rel=1e-3)
    rising = crossings(run, a, 0.0)
    assert statistics.mean(y - x for x, y in zip(rising, rising[1:])) == pytest.approx(1e-3, rel=.01)
    # The scope inputs must not load the divider: B stays the unloaded 2k/12k fraction at every sample.
    assert max(abs(y - x / 6) for x, y in zip(a, b)) < 1e-6
    circuit.set_param("R2", "value", "10k")
    changed = capture(engine, circuit)
    a2, b2 = volts(changed, "OSC1.A"), volts(changed, "OSC1.B")
    changed_ratio = (max(b2) - min(b2)) / (max(a2) - min(a2))
    assert changed_ratio == pytest.approx(.5, rel=1e-3)
    print(f"MEASUREMENT {engine.name} generator Vpp={max(a) - min(a):.6g} divider ratio={ratio:.7g}")
    print(f"NEGATIVE CONTROL {engine.name} R2=10k ratio={changed_ratio:.7g}")


@pytest.mark.skipif(os.environ.get("RUN_MCU_INTEGRATION") != "1",
                    reason="needs gpsim through WSL; set RUN_MCU_INTEGRATION=1")
def test_pic16f84a_runs_pdf_led_asm_and_falsifiers(tmp_path):
    from pyvsm.mcu.circuit_runner import CircuitFirmwareRunner

    def blink(circuit, duration=2.0):
        run = CircuitFirmwareRunner(temp_root=tmp_path).run(circuit, duration_s=duration, max_step_s=.002)
        rb0 = volts(run, "U1.RB0")
        times = run.simulation.time_s
        edges = [t for t, v0, v1 in zip(times[1:], rb0, rb0[1:]) if (v0 > 2.5) != (v1 > 2.5)]
        return run, rb0, edges

    run, rb0, edges = blink(pic16f84a_led_blinker())
    assert "gpsim p16f84" in run.backend
    # Three nested decfsz loops (256 x 256 x 3, three cycles each) = 592k cycles per half period at 1 MIPS.
    assert len(edges) == 3 and all(b - a == pytest.approx(.592, abs=.004) for a, b in zip(edges, edges[1:]))
    led = run.simulation.branch_currents["i(vsense_d1)"]
    on = [i for v, i in zip(rb0, led) if v > 2.5]
    off = [i for v, i in zip(rb0, led) if v < .5]
    assert min(on) > .002 and max(off) < 1e-6
    # Falsifier 1: the same firmware with a shorter outer delay must blink faster (real HEX is executed).
    from pyvsm.backends.examples import gpasm_path
    source = Path(pic16f84a_led_blinker().components["U1"].params["firmware"]).with_suffix(".asm")
    edited = tmp_path / "LED.asm"
    assert source.read_text().count("HALF_PERIOD_COUNT equ d'3'") == 1
    edited.write_text(source.read_text().replace("HALF_PERIOD_COUNT equ d'3'", "HALF_PERIOD_COUNT equ d'1'"))
    assert subprocess.run([gpasm_path(), str(edited)], cwd=tmp_path, capture_output=True).returncode == 0
    faster = pic16f84a_led_blinker()
    faster.set_param("U1", "firmware", str(edited.with_suffix(".hex")))
    _, _, fast_edges = blink(faster, 1.0)
    assert all(b - a == pytest.approx(.592 / 3, abs=.004) for a, b in zip(fast_edges, fast_edges[1:]))
    # Falsifier 2: cut the RB0-R2 wire; RB0 still toggles but the LED carries no current.
    cut = pic16f84a_led_blinker()
    for key, wire in list(cut.wires.items()):
        if (wire.start, wire.end) == ((30, 15), (30, 17)):
            cut.remove_wire(key)
    dark, dark_rb0, dark_edges = blink(cut, 1.0)
    assert len(dark_edges) == 1 and max(dark.simulation.branch_currents["i(vsense_d1)"]) < 1e-9
    print(f"MEASUREMENT gpsim PIC16F84A edges={[round(e, 4) for e in edges]} LED on={min(on):.4g}A")
    print(f"NEGATIVE CONTROL HALF_PERIOD_COUNT=1 edges={[round(e, 4) for e in fast_edges]}; cut RB0 wire LED max="
          f"{max(dark.simulation.branch_currents['i(vsense_d1)']):.3g}A")


def test_timer_native_period_duty_and_leds(engine):
    run = capture(engine, timer_astable())
    out = volts(run, "U1.OUT")
    rising = crossings(run, out, 2.5, after=1.0)
    period = statistics.mean(b-a for a, b in zip(rising, rising[1:]))
    prediction = math.log(2) * (39_000 + 2*68_000) * 10e-6
    assert period == pytest.approx(prediction, rel=0.06)
    lo, hi = rising[-2:]
    chosen = [(t, v) for t, v in zip(run.simulation.time_s, out) if lo <= t <= hi]
    high_time = sum(t2-t1 for (t1, v1), (t2, _) in zip(chosen, chosen[1:]) if v1 > 2.5)
    duty = high_time/(hi-lo)
    assert duty == pytest.approx(107/175, abs=0.025)
    sink = resistor_current(run, "R3", 220)
    source = resistor_current(run, "R4", 220)
    high = [i for t, v, i in zip(run.simulation.time_s, out, source) if t > 1 and v > 3]
    low = [i for t, v, i in zip(run.simulation.time_s, out, sink) if t > 1 and v < 1]
    assert statistics.median(high) > 0.001
    assert statistics.median(low) > 0.001
    # During finite analog transitions both LEDs can conduct. Compare the stable
    # plateaus instead of incorrectly requiring zero overlap at every instant.
    opposite_high = [i for t, v, i in zip(run.simulation.time_s, out, sink) if t > 1 and v > 3]
    opposite_low = [i for t, v, i in zip(run.simulation.time_s, out, source) if t > 1 and v < 1]
    assert statistics.median(opposite_high) < .1*statistics.median(high)
    assert statistics.median(opposite_low) < .1*statistics.median(low)
    timing = tail(run, volts(run, "U1.THR"), 1)
    assert min(timing) == pytest.approx(5/3, abs=0.15)
    assert max(timing) == pytest.approx(10/3, abs=0.15)
    print(f"MEASUREMENT {engine.name} timer period={period:.7g}s predicted={prediction:.7g}s duty={duty:.5f}; LED currents opposed")


def test_timer_falsifiers(engine):
    circuit = timer_astable()
    circuit.set_param("C1", "value", "20u")
    doubled = capture(engine, circuit, duration=10)
    edges = crossings(doubled, volts(doubled, "U1.OUT"), 2.5, after=2)
    period = statistics.mean(b-a for a, b in zip(edges, edges[1:]))
    assert period == pytest.approx(2*math.log(2)*175_000*10e-6, rel=0.06)
    # Halving C must halve the period with no spurious OUT pulses: a coarse max step
    # (2 ms) let the macro's latch chatter here, giving ~1 ms "periods".
    circuit = timer_astable()
    circuit.set_param("C1", "value", "5u")
    halved = capture(engine, circuit)
    out = volts(halved, "U1.OUT")
    edges = crossings(halved, out, 2.5, after=1) + crossings(halved, [-v for v in out], -2.5, after=1)
    assert min(b - a for a, b in zip(sorted(edges), sorted(edges)[1:])) > .1
    rising = crossings(halved, out, 2.5, after=1)
    half_period = statistics.mean(b-a for a, b in zip(rising, rising[1:]))
    assert half_period == pytest.approx(math.log(2)*175_000*5e-6, rel=0.06)
    circuit = timer_astable()
    # Detach reset's existing supply lead, then explicitly ground RESET.
    for key, wire in list(circuit.wires.items()):
        if (22, 14) in (wire.start, wire.end) or (22, 12) in (wire.start, wire.end):
            circuit.remove_wire(key)
    circuit.add_wire_path([(22, 14), (22, 36)])
    held = capture(engine, circuit, duration=2)
    values = tail(held, volts(held, "U1.OUT"), 0.1)
    assert max(values) < 0.5
    assert not crossings(held, volts(held, "U1.OUT"), 2.5, after=.1)
    print(f"NEGATIVE CONTROL {engine.name} double-C period={period:.7g}s; half-C period={half_period:.7g}s; "
          f"RESET-low maxOUT={max(values):.7g}V")


def bridge_output(run):
    return difference(volts(run, "RLOAD.A"), volts(run, "RLOAD.B"))


def test_bridge_native_and_falsifiers(engine):
    circuit = bridge_rectifier()
    smooth = capture(engine, circuit)
    filtered = bridge_output(smooth)
    assert min(tail(smooth, filtered, .08)) > -0.01
    assert max(tail(smooth, filtered, .08)) > 9
    peaks = crossings(smooth, filtered, 9, .08)
    assert statistics.mean(b-a for a, b in zip(peaks, peaks[1:])) == pytest.approx(.01, abs=.0005)
    ripple = max(tail(smooth, filtered, .08))-min(tail(smooth, filtered, .08))
    circuit.remove_component("C1")
    bare = capture(engine, circuit)
    bare_values = tail(bare, bridge_output(bare), .08)
    bare_ripple = max(bare_values)-min(bare_values)
    assert ripple < 0.85*bare_ripple
    circuit = bridge_rectifier()
    circuit.remove_component("D1")
    half = capture(engine, circuit)
    half_peaks = crossings(half, bridge_output(half), 9, .08)
    assert statistics.mean(b-a for a, b in zip(half_peaks, half_peaks[1:])) == pytest.approx(.02, abs=.0005)
    print(f"MEASUREMENT {engine.name} bridge ripple filtered={ripple:.7g}V bare={bare_ripple:.7g}V; charging=100Hz")
    print(f"NEGATIVE CONTROL {engine.name} opened-D1 charging=50Hz; removed-C1 ripple increased")


# Standard seven-segment digits 0..9 as an SN7448 lights them (its 6 has no top bar and its 9
# no bottom bar). Written out here, independently of the model's decoder table.
DIGITS = {frozenset(p): n for n, p in enumerate(
    ("abcdef", "bc", "abdeg", "abcdg", "bcfg", "acdfg", "cdefg", "abc", "abcdefg", "abcfg"))}


def shown(run, display, index):
    com = volts(run, f"{display}.COM")[index]
    lit = frozenset(s for s in "abcdefg" if volts(run, f"{display}.{s.upper()}")[index] - com > 1.0)
    return DIGITS.get(lit)


def counter_reading(run):
    """Settled two-digit readings with their start times.

    A sample taken during the decoder's ~100 ns propagation can show a hazard pattern, and the
    sample after it may be up to one analog step later, so readings held under 5 ms are dropped.
    """
    readings = []
    times = run.simulation.time_s
    for i, t in enumerate(times):
        tens, units = shown(run, "DS1", i), shown(run, "DS2", i)
        value = None if tens is None or units is None else 10 * tens + units
        if not readings or readings[-1][1] != value:
            readings.append((t, value))
    ends = [t for t, _ in readings[1:]] + [times[-1] + 1]
    return [(t, value) for (t, value), end in zip(readings, ends) if end - t > 5e-3]


def test_counter_0_99_counts_wraps_and_falsifiers(engine):
    circuit = counter_0_99()
    run = capture(engine, circuit)
    readings = counter_reading(run)
    # DCLOCK 10 Hz, first rising edge at T/2: the k-th edge (k >= 1) is at (k - 0.5) / 10 s.
    assert [v for _, v in readings] == [k % 100 for k in range(106)]
    # Each new reading appears at its clock edge, or at the next sample (<= 1 ms) after a hazard sample.
    assert all(0 <= t - (k - .5) / 10 < 2e-3 for k, (t, _) in enumerate(readings) if k)
    wrap = readings[100][0]
    assert 9.95 <= wrap < 9.952
    # The carry is Q1's collector: it rises once per decade, exactly when the units fall 9 -> 0.
    carry = crossings(run, volts(run, "U1_B.CLK"), 2.5)
    assert carry == pytest.approx([k + .95 for k in range(10)], abs=1e-3)
    # Falsifier 1: doubling the clock frequency halves the time to the wrap.
    fast = counter_0_99()
    fast.set_param("CLK", "frequency", "20")
    fast_readings = counter_reading(capture(engine, fast, duration=5.5, step=.005))
    assert [v for _, v in fast_readings] == [k % 100 for k in range(111)]
    fast_wrap = fast_readings[100][0]
    assert 4.975 <= fast_wrap < 4.977
    # Falsifier 2: cut the Q1 collector -> tens CLK wire; the tens stay 0 and the units repeat 0..9.
    cut = counter_0_99()
    for key, wire in list(cut.wires.items()):
        if (wire.start, wire.end) == ((2, 7), (26, 7)):
            cut.remove_wire(key)
    cut_readings = counter_reading(capture(engine, cut, duration=3))
    assert [v for _, v in cut_readings] == [k % 10 for k in range(31)]
    # Falsifier 3: lamp test (LT) of the tens decoder grounded -> DS1 shows 8 at every instant.
    lamp = counter_0_99()
    lamp.add_wire_path([(42, 19), (40, 19), (40, 24), (58, 24)])
    lamp_run = capture(engine, lamp, duration=1.5)
    assert {shown(lamp_run, "DS1", i) for i in range(len(lamp_run.simulation.time_s))} == {8}
    assert [v for _, v in counter_reading(lamp_run)] == [80 + k % 10 for k in range(16)]
    print(f"MEASUREMENT {engine.name} counter 00..99 then 00..05; wrap at {wrap:.6g}s; carry edges "
          f"{[round(t, 4) for t in carry]}")
    print(f"NEGATIVE CONTROL {engine.name} 20 Hz wrap at {fast_wrap:.6g}s; cut carry -> units only "
          f"{[v for _, v in cut_readings][:12]}...; LT low -> tens shows 8")


def test_7448_blanking_controls(engine):
    def tens_lit(pin):
        circuit = counter_0_99()
        circuit.add_wire_path([(42, pin), (40, pin), (40, 24), (58, 24)])  # U4 control pin to ground
        run = capture(engine, circuit, duration=1.5)
        times = run.simulation.time_s
        return [(t, any(volts(run, f"DS1.{s}")[i] > 1.0 for s in "ABCDEFG"), shown(run, "DS1", i))
                for i, t in enumerate(times)]
    # RBI low blanks a zero (leading-zero suppression): dark while the tens are 0, "1" after 0.95 s.
    rbi = tens_lit(17)
    assert not any(lit for t, lit, _ in rbi if t < .95)
    assert {digit for t, _, digit in rbi if t > .96} == {1}
    # BI low blanks every digit.
    assert not any(lit for _, lit, _ in tens_lit(15))
    print(f"CONTROL {engine.name} 7448 RBI low blanks tens 0 then shows 1; BI low blanks all")


def pulse_plateaus(run, values):
    high, low = [], []
    for t, value in zip(run.simulation.time_s, values):
        if t < .001:
            continue
        phase = t % .0001
        if .00004 < phase < .000055:
            high.append(value)
        if .000085 < phase < .000098:
            low.append(value)
    return statistics.mean(high), statistics.mean(low)


def test_741_native_gain_and_falsifiers(engine):
    circuit = biased_741_amplifier()
    run = capture(engine, circuit)
    out = volts(run, "U1.OUT")
    in_high, in_low = pulse_plateaus(run, volts(run, "VIN.+"))
    out_high, out_low = pulse_plateaus(run, out)
    gain = (out_high-out_low)/(in_high-in_low)
    assert 9.0 < gain < 12.5
    bias = statistics.mean(tail(run, volts(run, "U1.IN+"), .001))
    assert 1.7 < bias < 3.1  # finite input bias current through the 235k divider
    assert min(tail(run, out, .001)) > .8
    assert max(tail(run, out, .001)) < 4.2
    current_high, current_low = pulse_plateaus(run, resistor_current(run, "R4", 10_000))
    current_step = abs(current_high-current_low)
    assert 8e-6 < current_step < 12e-6
    circuit.set_param("VIN", "high", "0")
    zero = capture(engine, circuit)
    zero_values = tail(zero, volts(zero, "U1.OUT"), .001)
    assert max(zero_values)-min(zero_values) < .001
    circuit = biased_741_amplifier()
    circuit.set_param("R4", "value", "4.7k")
    changed = capture(engine, circuit)
    changed_high, changed_low = pulse_plateaus(changed, volts(changed, "U1.OUT"))
    altered_gain = (changed_high-changed_low)/(in_high-in_low)
    assert 4.5 < altered_gain < 6.5
    assert altered_gain < .7*gain
    print(f"MEASUREMENT {engine.name} 741 gain={gain:.7g} bias={bias:.7g}V feedback-step={current_step:.7g}A")
    print(f"NEGATIVE CONTROL {engine.name} zero-input ripple={max(zero_values)-min(zero_values):.7g}V changed-feedback gain={altered_gain:.7g}")
