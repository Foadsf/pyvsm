"""Values as people write them: 2k2 must not reach ngspice, which would read it as 2k."""
from __future__ import annotations

import pytest

from pyvsm.model import CircuitGraph
from pyvsm.model import ComponentKind as K
from pyvsm.model.units import parse_spice_value, plain_value
from pyvsm.netlist.extractor import extract_netlist


@pytest.mark.parametrize("typed, stored", [
    ("2k2", "2.2k"), ("4R7", "4.7"), ("4r7", "4.7"), ("R47", "0.47"), ("10R", "10"), ("0R", "0"), ("4n7", "4.7n"),
    ("2u2", "2.2u"), ("1meg5", "1.5meg"), ("1m5", "1.5m"), ("-2k2", "-2.2k"), ("100k", "100k"), ("4.7k", "4.7k"),
    ("1e3", "1e3"), ("1Meg", "1Meg"), ("1M", "1M"), (" 10u ", "10u"), (47, "47")])
def test_printed_values_become_plain_ones(typed, stored):
    assert plain_value(typed) == stored
    assert parse_spice_value(stored) is not None
    assert plain_value(stored) == stored


@pytest.mark.parametrize("typed", ["abc", "", "R", "k", "2k2k", "10kOhm", "2k-2", "4,7k"])
def test_other_texts_stay_errors(typed):
    with pytest.raises(ValueError, match="not a valid SPICE value"):
        parse_spice_value(plain_value(typed))


def test_a_capital_m_between_digits_is_not_guessed():
    with pytest.raises(ValueError, match="1.5Meg or 1.5m"):
        plain_value("1M5")


def test_the_circuit_keeps_the_plain_value():
    circuit = CircuitGraph()
    ref = circuit.add_component(K.RESISTOR, (4, 4), params={"value": "4k7"})
    assert circuit.components[ref].params["value"] == "4.7k"
    circuit.set_params(ref, {"value": "2k2"})
    assert circuit.components[ref].params["value"] == "2.2k"


def test_a_resistor_of_one_capital_m_gets_a_message():
    circuit = CircuitGraph()
    ref = circuit.add_component(K.RESISTOR, (4, 4), params={"value": "1M"})
    found = [d for d in extract_netlist(circuit).diagnostics if d.code == "ERC_MILLI"]
    assert [d.involved_refs for d in found] == [[ref]] and "1Meg" in found[0].message and found[0].severity == "warning"
    circuit.set_params(ref, {"value": "1Meg"})
    assert not [d for d in extract_netlist(circuit).diagnostics if d.code == "ERC_MILLI"]