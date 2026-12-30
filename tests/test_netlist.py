import pytest

from pyvsm.model import MCU_KINDS, CircuitGraph, ComponentKind as K
from pyvsm.model.demos import DEMOS, voltage_divider
from pyvsm.netlist import NetlistCompiler, extract_netlist


def test_divider_nodes_and_deck():
    g = voltage_divider()
    ext = extract_netlist(g)
    assert ext.diagnostics == []
    assert ext.pin_to_node["V1.-"] == "0" and ext.pin_to_node["R2.B"] == "0"
    assert ext.pin_to_node["V1.+"] == ext.pin_to_node["R1.A"]
    assert ext.pin_to_node["R1.B"] == ext.pin_to_node["R2.A"]
    assert sorted(set(ext.pin_to_node.values())) == ["0", "n1", "n2"]
    deck = NetlistCompiler().to_spice(g, ext)
    assert "V1 n1 0 DC 5" in deck and deck.rstrip().endswith(".end")
    # probe at the interior of the middle wire resolves to the mid node
    assert ext.point_to_node[g.probes["P1"].grid_pos] == ext.pin_to_node["R1.B"]


def test_t_junction_connects_probe_to_wire_interior():
    g = CircuitGraph()
    g.add_wire((0, 0), (10, 0))
    g.add_wire((5, 0), (5, 5))      # endpoint lands inside the first wire
    ext = extract_netlist(g)
    assert ext.wire_to_node["W1"] == ext.wire_to_node["W2"]


def test_crossing_wires_do_not_connect():
    g = CircuitGraph()
    g.add_wire((0, 5), (10, 5))
    g.add_wire((5, 0), (5, 10))
    ext = extract_netlist(g)
    assert ext.wire_to_node["W1"] != ext.wire_to_node["W2"]


def test_probe_at_crossing_cannot_short_the_wires():
    g = CircuitGraph()
    g.add_wire((0, 5), (10, 5))
    g.add_wire((5, 0), (5, 10))
    g.add_probe((5, 5))
    ext = extract_netlist(g)
    assert ext.wire_to_node["W1"] != ext.wire_to_node["W2"]
    assert (5, 5) not in ext.point_to_node
    assert "ERC_AMBIGUOUS_PROBE" in ext.codes()


def test_unicode_micro_is_emitted_as_spice_ascii():
    g = CircuitGraph()
    g.add_component(K.CAPACITOR, (4, 4), params={"value": "1µ"})
    assert " 1u\n" in NetlistCompiler().to_spice(g)


def test_erc_no_ground():
    g = CircuitGraph()
    g.add_component(K.RESISTOR, (4, 4))
    assert "ERC_NO_GROUND" in extract_netlist(g).codes()


def test_erc_floating_pin():
    g = voltage_divider()
    g.remove_wire("W2")  # disconnect R1.B / R2.A
    ext = extract_netlist(g)
    assert "ERC_FLOATING_PIN" in ext.codes()


def test_erc_voltage_short():
    g = CircuitGraph()
    g.add_component(K.V_SOURCE, (4, 4))
    g.add_component(K.GND, (4, 8))
    g.add_wire((4, 2), (4, 8)) if False else None
    g.add_wire_path([(4, 2), (0, 2), (0, 8), (4, 8)])   # + to ground
    g.add_wire_path([(4, 6), (4, 8)])                   # - to ground
    ext = extract_netlist(g)
    assert ext.has_fatal_short and ext.has_errors


def test_all_demos_are_erc_clean():
    for name, build in DEMOS.items():
        ext = extract_netlist(build())
        assert not ext.diagnostics, (name, [d.message for d in ext.diagnostics])


def test_opamp_demo_output_not_shorted():
    ext = extract_netlist(DEMOS["Op-Amp Amplifier"]())
    assert ext.pin_to_node["U1.OUT"] != "0"
    assert ext.pin_to_node["U1.OUT"] == ext.pin_to_node["R2.B"]


def test_every_static_part_emits_spice():
    g = CircuitGraph()
    for i, kind in enumerate(K):
        if kind not in MCU_KINDS:
            g.add_component(kind, (i * 8, 0))
    deck = NetlistCompiler().to_spice(g)
    for token in ("D1N4148", "DLED", "Q2N2222", "OPAMP_741", "Vsense_LED1", "RPOT1_top", "RSW1", "RMCU1_PA0"):
        assert token in deck


@pytest.mark.parametrize("kind", sorted(MCU_KINDS, key=str))
def test_firmware_part_rejects_static_export_without_cpu_runner(kind):
    g = CircuitGraph()
    g.add_component(kind, (0, 0))
    with pytest.raises(ValueError, match="static SPICE export cannot execute it"):
        NetlistCompiler().to_spice(g)


def test_mcu_static_level_drives_pin():
    g = CircuitGraph()
    ref = g.add_component(K.MCU_PLACEHOLDER, (4, 4))
    g.set_param(ref, "PA0", "5")
    deck = NetlistCompiler().to_spice(g)
    assert "VMCU1_PA0 MCU1_PA0_drv 0 DC 5" in deck


def test_the_index_of_points_finds_what_a_comparison_with_every_point_finds():
    import random

    from pyvsm.netlist.extractor import _PointIndex, _strictly_inside
    rng = random.Random(4)
    points = {(rng.randrange(12), rng.randrange(12)) for _ in range(60)}
    index, found = _PointIndex(points), 0
    for _ in range(2000):
        a = rng.randrange(12), rng.randrange(12)
        b = rng.choice(((a[0], rng.randrange(12)), (rng.randrange(12), a[1]), (rng.randrange(12), rng.randrange(12)), a))
        expected = sorted(p for p in points if _strictly_inside(p, a, b))
        assert sorted(index.inside(a, b)) == expected
        found += len(expected)
    assert found > 1000
