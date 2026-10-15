import itertools

import pytest

from pyvsm.model import (SPECS, CircuitGraph, ComponentKind, load_project, parse_spice_value,
                         rotate_point, save_project, validate_param)


def test_all_palette_parts_including_native_mcus_instantiate():
    assert len(SPECS) == 23 and set(SPECS) == set(ComponentKind)
    g = CircuitGraph()
    for i, kind in enumerate(ComponentKind):
        ref = g.add_component(kind, (i * 10, 0))
        comp = g.components[ref]
        assert len(comp.world_pins()) == len(SPECS[kind].pins)


@pytest.mark.parametrize("deg,expected", [(0, (2, 1)), (90, (-1, 2)), (180, (-2, -1)), (270, (1, -2))])
def test_rotation_exact(deg, expected):
    assert rotate_point((2, 1), deg) == expected


def test_pin_world_positions_follow_rotation():
    g = CircuitGraph()
    ref = g.add_component(ComponentKind.RESISTOR, (10, 10))
    comp = g.components[ref]
    assert comp.world_pins() == {"A": (8, 10), "B": (12, 10)}
    for deg, (a, b) in {90: ((10, 8), (10, 12)), 180: ((12, 10), (8, 10)), 270: ((10, 12), (10, 8))}.items():
        g.rotate_component(ref, 90)
        assert comp.rotation_deg == deg
        assert comp.world_pins() == {"A": a, "B": b}


def test_undo_redo_five_cycles_bit_exact():
    g = CircuitGraph()
    states = [g.to_dict()]
    r = g.add_component(ComponentKind.RESISTOR, (4, 4)); states.append(g.to_dict())
    g.move_component(r, (8, 4)); states.append(g.to_dict())
    g.rotate_component(r); states.append(g.to_dict())
    g.add_wire((0, 0), (4, 0)); states.append(g.to_dict())
    g.set_param(r, "value", "2.2k"); states.append(g.to_dict())
    g.remove_component(r); states.append(g.to_dict())
    for _ in range(5):
        for expected in reversed(states[:-1]):
            assert g.undo()
            assert g.to_dict() == expected
        assert not g.undo()
        for expected in states[1:]:
            assert g.redo()
            assert g.to_dict() == expected
        assert not g.redo()


def test_new_edit_clears_redo():
    g = CircuitGraph()
    g.add_component(ComponentKind.GND, (0, 0))
    g.undo()
    g.add_component(ComponentKind.GND, (2, 2))
    assert not g.can_redo


def test_move_drags_attached_wires():
    g = CircuitGraph()
    r = g.add_component(ComponentKind.RESISTOR, (10, 10))
    g.add_wire((4, 10), (8, 10))
    g.move_component(r, (10, 14))
    assert g.wires["W1"].end == (8, 14)


def test_json_round_trip_zero_loss(tmp_path):
    g = CircuitGraph()
    v = g.add_component(ComponentKind.V_SOURCE, (2, 6), params={"dc": "12"})
    p = g.add_component(ComponentKind.POTENTIOMETER, (8, 6), 90, {"alpha": 0.25})
    g.add_wire_path([(2, 4), (2, 0), (8, 0)])
    g.add_probe((5, 0), "VIN")
    path = tmp_path / "c.json"
    save_project(g, path)
    h = load_project(path)
    assert h.to_dict() == g.to_dict()
    assert h.components[p].params["alpha"] == 0.25 and h.components[v].params["dc"] == "12"


def test_bad_schema_rejected(tmp_path):
    (tmp_path / "x.json").write_text('{"schema": 99}')
    with pytest.raises(ValueError):
        load_project(tmp_path / "x.json")


@pytest.mark.parametrize("text,val", [("1k", 1e3), ("4.7K", 4.7e3), ("1Meg", 1e6), ("10u", 1e-5),
                                      ("2m", 2e-3), ("1e-3", 1e-3), ("5", 5.0), ("100n", 1e-7)])
def test_spice_units(text, val):
    assert parse_spice_value(text) == pytest.approx(val)


@pytest.mark.parametrize("bad", ["10kOhm", "", "abc", "1.2.3k"])
def test_spice_units_reject(bad):
    with pytest.raises(ValueError):
        parse_spice_value(bad)


def test_validate_rejects_zero_resistance():
    spec = SPECS[ComponentKind.RESISTOR].params[0]
    with pytest.raises(ValueError):
        validate_param(spec, "0")
    assert validate_param(spec, "2.2k") == "2.2k"


@pytest.mark.parametrize("value", [float("inf"), float("nan"), "1e999", "-1", "0", "1\n.end"])
def test_creation_rejects_invalid_passive_values(value):
    graph = CircuitGraph()
    with pytest.raises(ValueError):
        graph.add_component(ComponentKind.RESISTOR, (0, 0), params={"value": value})
    assert not graph.components and not graph.can_undo


def test_duplicate_loaded_refs_and_bad_params_rejected_atomically():
    graph = CircuitGraph()
    graph.add_component(ComponentKind.RESISTOR, (0, 0))
    state = graph.to_dict()
    duplicate = {**state, "components": state["components"] * 2}
    with pytest.raises(ValueError, match="duplicate"):
        graph.load_dict(duplicate)
    assert graph.to_dict() == state
    invalid = graph.to_dict()
    invalid["components"][0]["params"]["value"] = "0"
    with pytest.raises(ValueError):
        graph.load_dict(invalid)
    assert graph.to_dict() == state
