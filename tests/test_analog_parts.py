"""Analog parts chosen by part number: what ngspice computes against what their data sheets state."""

import math

import pytest

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.model import CircuitGraph, ComponentKind as K
from pyvsm.model.part_numbers import TABLES, parts_of
from pyvsm.netlist.spice_writer import NetlistCompiler

ENGINE = LibNgspiceEngine()


class Sheet:
    """A circuit from (kind, params, {pin: net}); "0" is ground. `v("net")` reads the last analysis."""

    def __init__(self, *parts):
        self.circuit, self.at, self.refs = CircuitGraph(), {}, []
        for index, (kind, params, nets) in enumerate(parts):
            ref = self.circuit.add_component(kind, (index * 30, 0), params={k: str(v) for k, v in params.items()})
            self.refs.append(ref)
            comp = self.circuit.components[ref]
            for pin, net in nets.items():
                if net == "0":
                    self.circuit.add_component(K.GND, comp.pin_world(pin))
                else:
                    self.circuit.add_component(K.NET_LABEL, comp.pin_world(pin), params={"label": net})
                    self.at[net] = f"{ref}.{pin}"
        compiler = NetlistCompiler()
        self.extracted = compiler.extract(self.circuit)
        assert not self.extracted.has_errors, [d.message for d in self.extracted.diagnostics]
        self.deck = compiler.to_spice(self.circuit, self.extracted)

    def op(self):
        self.result = ENGINE.run_dc_op(self.deck)
        return self

    def tran(self, step, stop):
        self.result = ENGINE.run_transient(self.deck, step, stop, uic=False)
        return self

    def node(self, net):
        return self.extracted.pin_to_node[self.at[net]]

    def v(self, net, index=-1):
        return self.result.v(self.node(net), index)

    def wave(self, net):
        return self.result.node_voltages[self.node(net)]

    def crossings(self, net, level, rising=True):
        volts, time = self.wave(net), self.result.time_s
        return [time[i] for i in range(1, len(volts)) if (volts[i] > level) != (volts[i - 1] > level) and (volts[i] > level) == rising]

    def at_time(self, net, when):
        return next(v for t, v in zip(self.result.time_s, self.wave(net)) if t >= when)


def R(value, a, b):
    return K.RESISTOR, {"value": value}, {"A": a, "B": b}


def V(volts, plus, minus="0"):
    return K.V_SOURCE, {"dc": volts}, {"+": plus, "-": minus}


def I(amps, into, out_of="0"):  # noqa: E743
    return K.I_SOURCE, {"dc": amps}, {"+": out_of, "-": into}


def pulse(node, low, high, delay, width, period, edge="1n"):
    return (K.V_SOURCE, {"waveform": "PULSE", "low": low, "high": high, "delay": delay, "width": width, "period": period,
                         "rise": edge, "fall": edge}, {"+": node, "-": "0"})


def chosen(kind):
    """The part numbers of a kind that have their own model; the default name stands for the model of earlier versions."""
    return [part for part in parts_of(kind) if part != TABLES[kind][1]]


@pytest.mark.parametrize("kind,part", [(k, p) for k in (K.DIODE, K.SCHOTTKY) for p in parts_of(k.value)])
def test_diode_forward_voltage(kind, part):
    row = parts_of(kind.value)[part]
    for amps, volts in ((row["i1"], row["v1"]), (row["i2"], row["v2"])):
        sheet = Sheet((kind, {"part": part}, {"A": "a", "K": "0"}), I(amps, "a")).op()
        assert sheet.v("a") == pytest.approx(volts, abs=0.04), amps


@pytest.mark.parametrize("part", list(parts_of("ZENER")))
def test_zener_voltage_at_its_test_current(part):
    row = parts_of("ZENER")[part]
    sheet = Sheet((K.ZENER, {"part": part}, {"A": "0", "K": "k"}), I(row["iz"], "k")).op()
    assert sheet.v("k") == pytest.approx(row["vz"], rel=0.02)


@pytest.mark.parametrize("part", chosen("LED"))
def test_led_voltage_by_colour(part):
    sheet = Sheet((K.LED, {"part": part}, {"A": "a", "K": "0"}), I(0.02, "a")).op()
    assert sheet.v("a") == pytest.approx(parts_of("LED")[part]["vf"], abs=0.05)


@pytest.mark.parametrize("part", [p for kind in ("NPN", "PNP") for p in parts_of(kind)])
def test_bipolar_gain_and_saturation(part):
    kind = K.NPN if part in parts_of("NPN") else K.PNP
    row, sign = parts_of(kind.value)[part], 1 if kind == K.NPN else -1
    ic = row["ic"]
    device = (kind, {"part": part}, {"C": "c", "B": "b", "E": "0"})
    active = Sheet(device, V(sign * 5, "c"), I(sign * ic / row["hfe"], "b")).op()
    current = abs(active.result.i("v" + active.refs[1].lower().removeprefix("v")))
    assert current == pytest.approx(ic, rel=0.35), "collector current at Ib = Ic / hFE"
    forced = 10 if "cob" in row else 250                       # the base current of the data sheet
    saturated = Sheet(device, V(sign * 12, "s"), R(12 / ic, "s", "c"), I(sign * ic / forced, "b")).op()
    assert abs(saturated.v("c")) == pytest.approx(row["vcesat"], abs=max(0.12, 0.35 * row["vcesat"]))


@pytest.mark.parametrize("part", chosen("NMOS") + chosen("PMOS"))
def test_mosfet_on_resistance_and_threshold(part):
    kind = K.NMOS if part in parts_of("NMOS") else K.PMOS
    row, sign = parts_of(kind.value)[part], 1 if kind == K.NMOS else -1
    amps = min(0.1, 0.5 / row["rds"])
    device = (kind, {"part": part}, {"D": "d", "G": "g", "S": "0"})
    on = Sheet(device, V(sign * row["vgs"], "g"), I(sign * amps, "d")).op()
    assert abs(on.v("d")) / amps == pytest.approx(row["rds"], rel=0.12)
    off = Sheet(device, V(sign * (abs(row["vth"]) - 0.3), "g"), V(sign * 10, "s"), R(1000, "s", "d")).op()
    assert abs(off.v("d")) > 9.9


@pytest.mark.parametrize("part", chosen("NJFET") + chosen("PJFET"))
def test_jfet_idss_and_pinch_off(part):
    kind = K.NJFET if part in parts_of("NJFET") else K.PJFET
    row, sign = parts_of(kind.value)[part], 1 if kind == K.NJFET else -1
    device = (kind, {"part": part}, {"D": "d", "G": "g", "S": "0"})
    for gate, expected in ((0, row["idss"]), (-sign * (row["vp"] + 0.1), 0)):
        sheet = Sheet(device, V(gate, "g"), V(sign * 10, "d")).op()
        current = abs(sheet.result.i(sheet.refs[2]))
        assert current == pytest.approx(expected, rel=0.08, abs=1e-6)


@pytest.mark.parametrize("part", list(parts_of("IGBT")))
def test_igbt_saturation_voltage(part):
    row = parts_of("IGBT")[part]
    device = (K.IGBT, {"part": part}, {"C": "c", "G": "g", "E": "0"})
    on = Sheet(device, V(15, "g"), V(300, "s"), R(300 / row["ic"], "s", "c")).op()
    assert on.v("c") == pytest.approx(row["vcesat"], rel=0.15)
    off = Sheet(device, V(0, "g"), V(300, "s"), R(300 / row["ic"], "s", "c")).op()
    assert off.v("c") > 299


@pytest.mark.parametrize("part", list(parts_of("SCR")))
def test_thyristor_fires_holds_and_releases(part):
    row = parts_of("SCR")[part]
    supply, load = 24, 24 / row["it"]
    # The gate gets a pulse; later a second switch takes the load current below the holding current.
    sheet = Sheet((K.SCR, {"part": part}, {"A": "a", "K": "0", "G": "g"}),
                  pulse("s", supply, row["ih"] * load * 0.3, "3m", "10m", "20m", "1u"), R(load, "s", "a"),
                  pulse("p", 0, 5, "1m", "0.2m", "20m"), R(4 / (3 * row["igt"]) if row["igt"] > 1e-4 else 20e3, "p", "g")).tran(5e-6, 5e-3)
    assert sheet.at_time("a", 0.9e-3) > 0.9 * supply, "off without a gate current"
    assert sheet.at_time("a", 2.5e-3) == pytest.approx(row["vt"], abs=0.25), "stays on after the pulse"
    assert sheet.at_time("a", 4.5e-3) == pytest.approx(row["ih"] * load * 0.3, rel=0.1), "released below the holding current"


@pytest.mark.parametrize("part", list(parts_of("TRIAC")))
def test_triac_conducts_both_ways(part):
    row = parts_of("TRIAC")[part]
    load = 24 / row["it"]
    for sign in (1, -1):
        sheet = Sheet((K.TRIAC, {"part": part}, {"MT2": "a", "MT1": "0", "G": "g"}), V(sign * 24, "s"), R(load, "s", "a"),
                      pulse("p", 0, sign * 5, "1m", "0.2m", "20m"), R(3 / (2 * row["igt"]), "p", "g")).tran(5e-6, 2.5e-3)
        assert abs(sheet.at_time("a", 0.9e-3)) > 22
        assert sheet.at_time("a", 2e-3) == pytest.approx(sign * row["vt"], abs=0.3)


@pytest.mark.parametrize("part", list(parts_of("DIAC")))
def test_diac_breakover(part):
    row = parts_of("DIAC")[part]
    for sign in (1, -1):
        sheet = Sheet((K.DIAC, {"part": part}, {"A": "a", "B": "0"}),
                      (K.V_SOURCE, {"waveform": "PULSE", "low": 0, "high": sign * 50, "rise": "10m", "fall": "1m",
                                    "width": "1m", "period": "30m"}, {"+": "s", "-": "0"}), R("1k", "s", "a")).tran(2e-5, 10e-3)
        volts = [sign * v for v in sheet.wave("a")]
        assert max(volts) == pytest.approx(row["vbo"], rel=0.04)
        assert volts[-1] == pytest.approx(row["von"], abs=1.5)


@pytest.mark.parametrize("part", list(parts_of("BRIDGE")))
def test_bridge_rectifier_drops_two_diodes(part):
    row = parts_of("BRIDGE")[part]
    for sign in (1, -1):
        sheet = Sheet((K.BRIDGE, {"part": part}, {"AC1": "x", "AC2": "0", "+": "p", "-": "m"}), V(sign * 20, "x"),
                      R(20 / row["i1"], "p", "m"), R("10meg", "m", "0")).op()
        assert sheet.v("p") - sheet.v("m") == pytest.approx(20 - 2 * row["v1"], abs=0.15)


@pytest.mark.parametrize("part", [p for p, row in parts_of("REGULATOR").items() if row["kind"] in ("pos", "neg")])
def test_fixed_regulators(part):
    row = parts_of("REGULATOR")[part]
    sign, out = (1 if row["kind"] == "pos" else -1), row["vout"]

    def run(vin, load):
        sheet = Sheet((K.REGULATOR, {"part": part}, {"IN": "i", "COM": "0", "OUT": "o"}), V(sign * vin, "i"), R(load, "o", "0")).op()
        return sign * sheet.v("o")

    assert run(out + 5, out / (row["ilim"] / 5)) == pytest.approx(out, rel=0.02)
    low = out + row["dropout"] / 2
    assert run(low, out / (row["ilim"] / 20)) == pytest.approx(low - row["dropout"], abs=0.1), "drops out below its dropout voltage"
    assert run(out + 5, out / (3 * row["ilim"])) == pytest.approx(out / 3, rel=0.06), "limits its current"


def test_adjustable_regulators_and_shunt_reference():
    # LM317: Vout = 1.25 (1 + R2/R1) + Iadj R2 (data sheet); LM337 the same with negative signs.
    for part, sign in (("LM317", 1), ("LM317L", 1), ("LM337", -1)):
        sheet = Sheet((K.REGULATOR, {"part": part}, {"IN": "i", "COM": "a", "OUT": "o"}), V(sign * 15, "i"),
                      R("240", "o", "a"), R("720", "a", "0")).op()
        assert sign * sheet.v("o") == pytest.approx(1.25 * 4 + parts_of("REGULATOR")[part]["iq"] * 720, rel=0.02), part
    for part in parts_of("SHUNT_REF"):
        vref = parts_of("SHUNT_REF")[part]["vref"]
        sheet = Sheet((K.SHUNT_REF, {"part": part}, {"K": "k", "A": "0", "REF": "r"}), V(12, "s"), R("1k", "s", "k"),
                      R("10k", "k", "r"), R("10k", "r", "0")).tran(1e-6, 2e-4)
        assert sheet.v("k") == pytest.approx(2 * vref, rel=0.01), part


def amplifier(part, supply, gain_resistor, source, load="10k"):
    return (Sheet((K.OPAMP, {"part": part}, {"IN+": "p", "IN-": "n", "OUT": "o", "V+": "vp", "V-": "vn"}),
                  V(supply, "vp"), V(-supply, "vn"), source, R(gain_resistor, "o", "n"), R("1k", "n", "0"), R(load, "o", "0")))


@pytest.mark.parametrize("part", list(parts_of("OPAMP")))
def test_opamp_gain_bandwidth_slew_and_swing(part):
    row = parts_of("OPAMP")[part]
    supply = 2.5 if part.startswith(("MCP", "LMV", "TLV", "OPA340")) else 15
    step = 0.1 * supply
    # Gain 11 and offset.
    sheet = amplifier(part, supply, "10k", V(0.05, "p")).op()
    assert sheet.v("o") == pytest.approx(11 * (0.05 + row["vos"]), abs=0.03)
    # Output swing into 10 kohm with a large input.
    top = amplifier(part, supply, "100k", V(supply, "p")).op()
    divider = 1 + row["rout"] * (1 / 10e3 + 1 / 101e3)                  # the loaded output resistance
    assert top.v("o") == pytest.approx((supply - row["high"]) / divider, abs=0.06)
    # Bandwidth at gain 11: GBW / 11.
    ac = amplifier(part, supply, "10k", V(0, "p"))
    source = ac.refs[3]
    deck = NetlistCompiler().to_spice(ac.circuit, ac.extracted, ac_source=source)
    response = ENGINE.run_ac(deck, "dec", 40, 10, 1e8)
    levels = response.mag_db(ac.node("o"))
    corner = next(f for f, level in zip(response.freq_hz, levels) if level < levels[0] - 3)
    assert corner == pytest.approx(row["gbw"] / 11, rel=0.2)
    # Slew rate of a follower on a large step.
    width = max(20e-6, 4 * supply / row["sr"])
    follower = Sheet((K.OPAMP, {"part": part}, {"IN+": "p", "IN-": "o", "OUT": "o", "V+": "vp", "V-": "vn"}),
                     V(supply, "vp"), V(-supply, "vn"), pulse("p", -0.3 * supply, 0.3 * supply, f"{width / 4:.9g}", f"{width:.9g}", f"{4 * width:.9g}"),
                     R("10k", "o", "0")).tran(width / 2000, 1.2 * width)
    rise = follower.crossings("o", step)[0] - follower.crossings("o", -step)[0]
    measured = 2 * step / rise
    expected = min(row["sr"], 2 * math.pi * row["gbw"] * 0.3 * supply)        # a small step is limited by the bandwidth
    assert 0.55 * expected < measured < 1.25 * row["sr"], (measured, row["sr"])


@pytest.mark.parametrize("part", list(parts_of("COMPARATOR")))
def test_comparator_output_and_response(part):
    row = parts_of("COMPARATOR")[part]
    pins = {"IN+": "p", "IN-": "n", "OUT": "o", "V+": "vp", "V-": "0"}
    pull = [R("1225", "vp", "o")] if row["out"] == "oc" else [R("1meg", "o", "0")]
    for plus, high in ((2.6, True), (2.4, False)):
        sheet = Sheet((K.COMPARATOR, {"part": part}, pins), V(5, "vp"), V(2.5, "n"), V(plus, "p"), *pull).op()
        assert (sheet.v("o") > 4.5) if high else (sheet.v("o") <= row["vol"] + 0.05)
    step = max(row["tpd"] / 200, 1e-10)
    sheet = Sheet((K.COMPARATOR, {"part": part}, pins), V(5, "vp"), V(2.5, "n"),
                  pulse("p", 3, 2, f"{row['tpd']:.9g}", f"{10 * row['tpd']:.9g}", f"{30 * row['tpd']:.9g}"), *pull).tran(step, 5 * row["tpd"])
    fall = sheet.crossings("o", 2.5, rising=False)[0] - row["tpd"]
    assert fall == pytest.approx(row["tpd"], rel=0.3)


@pytest.mark.parametrize("part", list(parts_of("INAMP")))
def test_instrumentation_amplifier_gain(part):
    row = parts_of("INAMP")[part]
    rg = row["factor"] / 99                     # G = g0 + factor / RG
    sheet = Sheet((K.INAMP, {"part": part}, {"IN+": "p", "IN-": "n", "RG1": "a", "RG2": "b", "REF": "r", "OUT": "o", "V+": "vp", "V-": "vn"}),
                  V(12, "vp"), V(-12, "vn"), V(1.02, "p"), V(1.0, "n"), V(0.5, "r"), R(rg, "a", "b"), R("10k", "o", "0")).op()
    assert sheet.v("o") == pytest.approx((row["g0"] + 99) * 0.02 + 0.5, rel=0.01)


@pytest.mark.parametrize("part", list(parts_of("MULTIPLIER")))
def test_analog_multiplier(part):
    for x, y, z in ((5, 4, 0), (-6, 5, 1), (8, -8, 0)):
        sheet = Sheet((K.MULTIPLIER, {"part": part}, {"X1": "x", "X2": "0", "Y1": "y", "Y2": "0", "Z": "z", "W": "w", "V+": "vp", "V-": "vn"}),
                      V(15, "vp"), V(-15, "vn"), V(x, "x"), V(y, "y"), V(z, "z"), R("10k", "w", "0")).op()
        assert sheet.v("w") == pytest.approx(x * y / 10 + z, rel=0.01)


@pytest.mark.parametrize("part", list(parts_of("TIMER555")))
def test_555_astable_and_monostable(part):
    row = parts_of("TIMER555")[part]
    pins = {"GND": "0", "TRIG": "t", "OUT": "o", "RESET": "vcc", "CTRL": "c", "THR": "t", "DIS": "d", "VCC": "vcc"}
    sheet = Sheet((K.TIMER555, {"part": part}, pins), V(9, "vcc"), R("10k", "vcc", "d"), R("47k", "d", "t"),
                  (K.CAPACITOR, {"value": "10n"}, {"A": "t", "B": "0"}), R("100k", "o", "0")).tran(2e-6, 6e-3)
    edges = sheet.crossings("o", 4)
    assert 1 / (edges[-1] - edges[-2]) == pytest.approx(1.44 / ((10e3 + 2 * 47e3) * 10e-9), rel=0.04)
    assert max(sheet.wave("o")) == pytest.approx(9 - row["drop"], abs=0.2)
    pins = {**pins, "TRIG": "g", "THR": "d", "DIS": "d"}
    sheet = Sheet((K.TIMER555, {"part": part}, pins), V(9, "vcc"), R("10k", "vcc", "d"),
                  (K.CAPACITOR, {"value": "100n"}, {"A": "d", "B": "0"}), pulse("g", 9, 0, "1m", "20u", "20m")).tran(2e-6, 4e-3)
    width = sheet.crossings("o", 4, rising=False)[-1] - sheet.crossings("o", 4)[-1]
    assert width == pytest.approx(1.1 * 10e3 * 100e-9, rel=0.04)


@pytest.mark.parametrize("part", list(parts_of("OPTOCOUPLER")))
def test_optocoupler_transfer_ratio(part):
    ctr = parts_of("OPTOCOUPLER")[part]["ctr"]
    sheet = Sheet((K.OPTOCOUPLER, {"part": part}, {"A": "a", "K": "0", "C": "c", "E": "0"}), I("2m", "a"), V(5, "c")).op()
    assert abs(sheet.result.i(sheet.refs[2])) == pytest.approx(ctr * 2e-3, rel=0.05)


def relay_sheet(part):
    row = parts_of("RELAY")[part]
    pins = {"COIL+": "c", "COIL-": "0"}
    contacts = []
    for pole in ("1", "2") if row["contacts"] == "DPDT" else ("",):
        for contact, sense in (("NO", "no"), ("NC", "nc")):
            if row["contacts"] not in ("SPST-NC" if contact == "NO" else "SPST-NO",):
                pins |= {"COM" + pole: "com" + pole, contact + pole: sense + pole}
                contacts.append((sense + pole, contact == "NO"))
    supply = 2 * row["pull"]
    ramp = (K.V_SOURCE, {"waveform": "PULSE", "low": 0, "high": supply, "rise": "1", "fall": "1", "width": "0.1", "period": "3"},
            {"+": "c", "-": "0"})
    sheet = Sheet((K.RELAY, {"part": part}, pins), ramp,
                  *[V(5, "com" + pole) for pole in (("1", "2") if row["contacts"] == "DPDT" else ("",))],
                  *[R("1k", net, "0") for net, _ in contacts])
    return row, sheet, contacts, supply


@pytest.mark.parametrize("part", list(parts_of("RELAY")))
def test_relay_pulls_in_and_drops_out(part):
    row, sheet, contacts, supply = relay_sheet(part)
    sheet.tran(1e-3, 2.1)
    for net, normally_open in contacts:
        first = sheet.crossings(net, 2.5, rising=normally_open)[0]           # contact makes (NO) or breaks (NC)
        back = sheet.crossings(net, 2.5, rising=not normally_open)[-1]
        assert first * supply == pytest.approx(row["pull"], rel=0.08), net
        assert (2.1 - back) * supply == pytest.approx(row["drop"], abs=0.08 * row["pull"]), net


@pytest.mark.parametrize("part", list(parts_of("LAMP")))
def test_lamp_is_cold_at_first_and_takes_its_rated_current(part):
    row = parts_of("LAMP")[part]
    sheet = Sheet((K.LAMP, {"part": part}, {"A": "a", "B": "0"}), V(row["volts"], "s"), R("1m", "s", "a")).tran(2e-3, 1.5)
    amps = sheet.result.i(sheet.refs[1])
    assert abs(amps) == pytest.approx(row["watts"] / row["volts"], rel=0.02)
    cold = Sheet((K.LAMP, {"part": part}, {"A": "a", "B": "0"}), I("1u", "a")).op()
    assert cold.v("a") / 1e-6 == pytest.approx(row["volts"] ** 2 / row["watts"] / 12, rel=0.01)


@pytest.mark.parametrize("part", list(parts_of("FUSE")))
def test_fuse_carries_its_rating_and_melts_on_overload(part):
    row = parts_of("FUSE")[part]
    amps = row["amps"]
    melt = row["i2t"] / ((4 * amps) ** 2 - (1.1 * amps) ** 2)
    for factor, blows in ((1.0, False), (4.0, True)):
        load = 12 / (factor * amps)
        sheet = Sheet((K.FUSE, {"part": part}, {"A": "s", "B": "o"}), V(12, "s"), R(load, "o", "0")).tran(melt / 100, 2.5 * melt)
        if blows:
            gone = sheet.crossings("o", 6, rising=False)[0]
            assert gone == pytest.approx(melt, rel=0.25) and sheet.v("o") < 0.1
        else:
            assert min(sheet.wave("o")) > 11.7


@pytest.mark.parametrize("part", list(parts_of("VARISTOR")))
def test_varistor_voltage_at_one_milliamp(part):
    volts = parts_of("VARISTOR")[part]["v1ma"]
    for sign in (1, -1):
        sheet = Sheet((K.VARISTOR, {"part": part}, {"A": "a", "B": "0"}), I(sign * 1e-3, "a")).op()
        assert sheet.v("a") == pytest.approx(sign * volts, rel=0.05)


def test_thermistors_follow_temperature():
    def ohms(kind, part, temp):
        return Sheet((kind, {"part": part, "temp_c": temp}, {"A": "a", "B": "0"}), I("1m", "a")).op().v("a") / 1e-3

    assert ohms(K.NTC, "NTC-10k", 25) == pytest.approx(10e3, rel=1e-3)
    assert ohms(K.NTC, "NTC-10k", 85) == pytest.approx(10e3 * math.exp(3950 * (1 / 358.15 - 1 / 298.15)), rel=1e-3)
    assert ohms(K.PTC, "PT100", 100) == pytest.approx(138.5, rel=2e-3)            # 100 ohm at 0 C, 0.385 %/K
    assert ohms(K.PTC, "PT1000", 0) == pytest.approx(1000, rel=1e-3) and ohms(K.PTC, "KTY81-110", 25) == pytest.approx(1000, rel=1e-3)
    assert ohms(K.PTC, "PTC-60", 90) > 100 * ohms(K.PTC, "PTC-60", 25)


def test_crystal_resonates_at_its_frequency():
    for part, row in parts_of("CRYSTAL").items():
        sheet = Sheet((K.CRYSTAL, {"part": part}, {"A": "s", "B": "o"}), V(0, "s"), R("50", "o", "0"))
        deck = NetlistCompiler().to_spice(sheet.circuit, sheet.extracted, ac_source=sheet.refs[1])
        response = ENGINE.run_ac(deck, "lin", 2001, row["freq"] * 0.999, row["freq"] * 1.001)
        levels = response.mag_db(sheet.node("o"))
        assert response.freq_hz[levels.index(max(levels))] == pytest.approx(row["freq"], rel=1e-4), part


def test_transmission_line_delays():
    sheet = Sheet((K.TLINE, {"z0": "75", "delay": "20n"}, {"A+": "a", "A-": "0", "B+": "b", "B-": "0"}),
                  pulse("s", 0, 2, "5n", "1u", "2u", "0.1n"), R("75", "s", "a"), R("75", "b", "0")).tran(0.2e-9, 80e-9)
    assert sheet.crossings("b", 0.5)[0] - sheet.crossings("a", 0.5)[0] == pytest.approx(20e-9, rel=0.02)
    assert sheet.v("b") == pytest.approx(1.0, abs=0.01)


def test_common_anode_display_lights_a_segment_pulled_low():
    sheet = Sheet((K.SEVEN_SEG_CA, {}, {"COM": "vcc", "A": "a", "B": "b"}), V(5, "vcc"), R("330", "a", "0"), R("1meg", "b", "vcc")).op()
    assert sheet.v("a") == pytest.approx(5 - 1.86, abs=0.15) and sheet.v("b") > 4.9


@pytest.mark.parametrize("name", [n for n in TABLES if n not in ("RELAY",)])
def test_every_part_number_is_accepted_by_ngspice(name):
    """Each part alone with a resistor on every pin."""
    kind = K(name)
    failed = []
    for part in parts_of(name):
        circuit = CircuitGraph()
        ref = circuit.add_component(kind, (0, 0), params={"part": part})
        comp = circuit.components[ref]
        parts = [(kind, {"part": part}, {pin.name: f"n{i}" for i, pin in enumerate(comp.pins)})]
        parts += [R("1meg", f"n{i}", "0") for i in range(len(comp.pins))]
        try:
            Sheet(*parts).op()
        except Exception as exc:
            failed.append((part, str(exc)[-300:]))
    assert not failed, failed[:3]


@pytest.mark.parametrize("part", list(parts_of("DRIVER_ARRAY")))
def test_darlington_array_sinks_its_load(part):
    """ULN2003A data sheet: VCE(sat) typically 0.9 V at 100 mA with 250 uA of base current, 1.3 V at 350 mA."""
    for amps, volts in ((0.1, 0.9), (0.35, 1.3)):
        sheet = Sheet((K.DRIVER_ARRAY, {"part": part}, {"IN1": "i", "OUT1": "o", "GND": "0", "COM": "v"}),
                      V(5, "i"), V(12, "v"), R(12 / amps, "v", "o")).op()
        assert sheet.v("o") == pytest.approx(volts, abs=0.25), amps
    off = Sheet((K.DRIVER_ARRAY, {"part": part}, {"IN1": "i", "OUT1": "o", "GND": "0", "COM": "v"}),
                V(0, "i"), V(12, "v"), R(120, "v", "o")).op()
    assert off.v("o") > 11.9


def test_lm35_gives_ten_millivolts_per_degree():
    for temp in (0, 25, 100):
        sheet = Sheet((K.LM35, {"temp_c": temp}, {"VCC": "v", "OUT": "o", "GND": "0"}), V(5, "v"), R("100k", "o", "0")).op()
        assert sheet.v("o") == pytest.approx(0.01 * temp, abs=1e-3)
