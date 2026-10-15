"""Real native transient qualification of source cards and installed model adaptations."""

import math
from types import SimpleNamespace

import numpy as np
import pytest

from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.model.catalog import create_component
from pyvsm.netlist import NetlistCompiler
from pyvsm.netlist.native_models import ne555_model, lm741_model, tlc555_model


def _source_deck(**params):
    graph = CircuitGraph()
    graph.add_component(K.V_SOURCE, (0, 0), params=params)
    graph.add_component(K.RESISTOR, (5, 0), params={"value": "10k"})
    pins = {"V1.+": "sig", "V1.-": "0", "R1.A": "sig", "R1.B": "0"}
    return NetlistCompiler().to_spice(graph, SimpleNamespace(pin_to_node=pins))


def test_dc_compatibility_and_source_cards():
    assert "V1 sig 0 DC 5\n" in _source_deck()
    assert "DC 5 SIN(1 2 1k 0 0 90)" in _source_deck(waveform="SIN", offset="1", amplitude="2", phase="90")
    assert "PULSE(0 5 0 1u 1u 0.5m 1m)" in _source_deck(waveform="PULSE")


@pytest.mark.parametrize("params", [
    {"waveform": "SINE"}, {"amplitude": "nan"}, {"frequency": "0"},
    {"frequency": "inf"}, {"phase": float("nan")}, {"delay": "-1u"},
    {"amplitude": "-1"}, {"rise": "0"}, {"fall": "-1n"},
    {"width": "0"}, {"period": "0"}, {"waveform": "PULSE", "width": "1m"},
    {"high": "1e999"}, {"offset": "1;quit"},
])
def test_invalid_source_rejected(params):
    with pytest.raises(ValueError):
        create_component(K.V_SOURCE, "V1", (0, 0), params=params)


def test_direct_param_mutation_revalidated():
    graph = CircuitGraph()
    source = graph.add_component(K.V_SOURCE, (0, 0))
    # Graph.add_component returns a reference; direct plain-data edits must still fail.
    graph.components[source].params["frequency"] = "0"
    with pytest.raises(ValueError):
        NetlistCompiler().to_spice(graph, SimpleNamespace(pin_to_node={"V1.+": "sig", "V1.-": "0"}))


def test_external_model_missing_and_bad_controls(tmp_path):
    for resolver in (ne555_model, lm741_model, tlc555_model):
        with pytest.raises(ValueError, match="External model missing"):
            resolver(str(tmp_path / "absent.lib"))
    bad = tmp_path / "bad.lib"
    bad.write_text(".subckt FAKE 1 2\nR1 1 2 1k\n.ends\n")
    with pytest.raises(ValueError, match="NOT FOUND"):
        ne555_model(str(bad))
    with pytest.raises(ValueError, match="NOT FOUND"):
        lm741_model(str(bad))
    with pytest.raises(ValueError, match="NOT FOUND"):
        tlc555_model(str(bad))
    assert "Q32" in ne555_model()
    assert "C2" in lm741_model()


def test_device_compiler_named_pin_order_and_serialization():
    graph = CircuitGraph()
    graph.add_component(K.LM741, (0, 0))
    pins = {f"U1.{key}": value for key, value in
            (("IN+", "inp"), ("IN-", "inn"), ("OUT", "out"), ("V+", "vp"), ("V-", "vn"))}
    deck = NetlistCompiler().to_spice(graph, SimpleNamespace(pin_to_node=pins))
    assert "XU1 inp inn out vp vn PYVSM_LM741" in deck
    assert "OPAMP_741" not in deck
    original = create_component(K.NE555, "U2", (10, 10), 90)
    restored = type(original).from_dict(original.to_dict())
    assert restored.world_pins() == original.world_pins()
    assert tuple(restored.world_pins()) == ("GND", "TRIG", "OUT", "RESET", "CTRL", "THR", "DIS", "VCC")
    assert restored.pin_world("RESET") == (14, 8)
    assert restored.params["model_variant"] == "TLC555ng"


def test_boyle_translation_terminal_controls():
    translated = lm741_model()
    assert "D3 _netN_OUT _net15 MD_D3" in translated
    assert "GC 0 _net14 _netN_OUT 0 4096.63" in translated
    assert "IEE _net1 _netN_VEE 2.026e-05" in translated
    assert "Q2 _net9 _netN_INP _net11 0 MQ_Q2" in translated


@pytest.mark.ngspice
def test_native_sin_peaks_phase_and_delay(engine):
    result = engine.run_transient(_source_deck(waveform="SIN", dc="0", offset="1", amplitude="2",
                                             frequency="1k", phase="90", delay="0.2m"), 1e-6, 2e-3, uic=False)
    times, volts = np.array(result.time_s), np.array(result.node_voltages["sig"])
    mask = times >= 0.2e-3
    expected = 1 + 2 * np.cos(2 * np.pi * 1000 * (times[mask] - 0.2e-3))
    error = float(np.max(np.abs(volts[mask] - expected)))
    assert error < 1e-7
    assert max(volts) == pytest.approx(3, abs=1e-3)
    assert min(volts) == pytest.approx(-1, abs=1e-3)
    wrong_phase = 1 + 2 * np.sin(2 * np.pi * 1000 * (times[mask] - 0.2e-3))
    assert np.max(np.abs(volts[mask] - wrong_phase)) > 2
    print(f"SIN {engine.name}: samples={len(times)}, max_error={error:.3g} V; wrong-phase control rejected")


@pytest.mark.ngspice
def test_native_pulse_samples(engine):
    result = engine.run_transient(_source_deck(waveform="PULSE", low="-1", high="3", delay="0.1m",
                                             rise="10u", fall="10u", width="0.3m", period="1m"), 1e-6, 2e-3, uic=False)
    times, volts = np.array(result.time_s), np.array(result.node_voltages["sig"])
    for time, expected in ((0.05e-3, -1), (0.2e-3, 3), (0.7e-3, -1), (1.2e-3, 3)):
        measured = float(np.interp(time, times, volts))
        assert measured == pytest.approx(expected, abs=1e-6)
    assert np.interp(0.2e-3, times, volts) != pytest.approx(-1, abs=1e-6)
    print(f"PULSE {engine.name}: low/high=-1/3 V, two periods sampled; inverted-level control rejected")


def _555_deck(cap="10n", variant="NE555_bipolar", ra="1k", rb="10k", reset="vcc"):
    graph = CircuitGraph()
    graph.add_component(K.NE555, (0, 0), params={"model_variant": variant})
    pins = dict(zip((f"U1.{pin}" for pin in ("GND", "TRIG", "OUT", "RESET", "CTRL", "THR", "DIS", "VCC")),
                    ("0", "thr", "out", reset, "ctl", "thr", "dis", "vcc")))
    deck = NetlistCompiler().to_spice(graph, SimpleNamespace(pin_to_node=pins))
    parts = f"VCC vcc 0 5\nRA vcc dis {ra}\nRB dis thr {rb}\nC1 thr 0 {cap}\nC2 ctl 0 10n\nRL out 0 10k\n"
    return deck.replace("\n.end\n", "\n" + parts + ".end\n")


def _period(result):
    times, volts = np.array(result.time_s), np.array(result.node_voltages["out"])
    crossings = []
    for index in np.flatnonzero((volts[:-1] < 2.5) & (volts[1:] >= 2.5)):
        crossings.append(times[index] + (2.5 - volts[index]) / (volts[index + 1] - volts[index]) * (times[index + 1] - times[index]))
    assert len(crossings) >= 3
    return float(np.mean(np.diff(crossings[1:])))


@pytest.mark.ngspice
def test_native_555_period_and_changed_capacitor_control(engine):
    expected = math.log(2) * (1000 + 2 * 10000) * 10e-9
    measured = _period(engine.run_transient(_555_deck(), 0.1e-6, 2e-3, uic=False))
    changed = _period(engine.run_transient(_555_deck("20n"), 0.1e-6, 2e-3, uic=False))
    assert measured == pytest.approx(expected, rel=0.06)
    assert changed != pytest.approx(expected, rel=0.06)
    assert changed / measured == pytest.approx(2, rel=0.02)
    print(f"NE555 {engine.name}: period={measured:.9g} s, ln2(Ra+2Rb)C={expected:.9g} s; changed-C={changed:.9g} s fails baseline criterion")


@pytest.mark.ngspice
def test_native_cmos_555_period_and_reset_controls(engine):
    options = {"variant": "TLC555ng", "ra": "39k", "rb": "68k"}
    expected = math.log(2) * (39000 + 2 * 68000) * 10e-6
    baseline = engine.run_transient(_555_deck("10u", **options), 0.001, 6, uic=True)
    measured = _period(baseline)
    assert measured == pytest.approx(expected, rel=0.03)
    changed = _period(engine.run_transient(_555_deck("20u", **options), 0.001, 12, uic=True))
    assert changed != pytest.approx(expected, rel=0.03)
    assert changed / measured == pytest.approx(2, rel=0.02)
    held = engine.run_transient(_555_deck("10u", reset="0", **options), 0.001, 2, uic=True)
    tail = [value for time, value in zip(held.time_s, held.node_voltages["out"]) if time > 0.2]
    assert max(tail) < 0.5
    assert max(baseline.node_voltages["out"]) > 4
    print(f"TLC555ng {engine.name}: period={measured:.9g}s expected={expected:.9g}s changedC={changed:.9g}s; reset-low maximum={max(tail):.6g}V")


@pytest.mark.ngspice
def test_native_741_dynamic_gain_and_bandwidth(engine):
    def capture(frequency):
        deck = "* native installed UA741 Boyle\n" + lm741_model() + f"\nVP vp 0 15\nVN vn 0 -15\nVIN inp 0 SIN(0 0.1 {frequency})\nRG inn 0 1k\nRF out inn 10k\nRL out 0 10k\nX1 inp inn out vp vn PYVSM_LM741\n.end\n"
        stop = 8 / frequency
        result = engine.run_transient(deck, 1 / frequency / 200, stop, uic=False)
        t = np.array(result.time_s)
        mask = t > stop * 0.5
        volts = np.array(result.node_voltages["out"])[mask]
        return (float(np.max(volts)) - float(np.min(volts))) / 0.2
    low, high = capture(1000), capture(1e6)
    assert low == pytest.approx(11, rel=0.04)
    assert high < low * 0.2
    assert high != pytest.approx(11, rel=0.04)
    print(f"UA741 Boyle {engine.name}: gain1kHz={low:.6g}, gain1MHz={high:.6g}; static-gain control rejected")
