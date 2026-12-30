"""Changing a placed part into another one: values that belong together, and the wires at its pins."""
from __future__ import annotations

import pytest

from pyvsm.engine import best_engine
from pyvsm.model import CircuitGraph, ComponentKind as K, user_devices
from pyvsm.model.catalog import pins_of
from pyvsm.model.drawing import clean_shape
from pyvsm.model.engineering_tools import generate_bom
from pyvsm.netlist import NetlistCompiler, extract_netlist
from pyvsm.ui.edit_tools import assign


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def place(kind, pins, **params) -> tuple[CircuitGraph, str]:
    """A part with a wire and a named net at each of `pins`."""
    c = CircuitGraph()
    ref = c.add_component(kind, (20, 20), params=params)
    for name in pins:
        x, y = c.components[ref].pin_world(name)
        out = (x - 6 if x < 20 else x + 6, y)
        c.add_wire_path([(x, y), out])
        c.add_component(K.NET_LABEL, out, params={"label": f"N_{name.replace('/', 'n').replace('+', 'p')}"})
    return c, ref


def nets(c, ref) -> dict[str, str]:
    """The label at each connected pin of the part."""
    nodes = extract_netlist(c).pin_to_node
    labels = {nodes[f"{x.ref}.P"]: x.params["label"] for x in c.components.values() if x.kind == K.NET_LABEL}
    return {p.name: labels[nodes[f"{ref}.{p.name}"]] for p in c.components[ref].pins if nodes[f"{ref}.{p.name}"] in labels}


def fill(dialog, **values) -> None:
    """Type or choose values in the property dialog."""
    from PySide6.QtWidgets import QComboBox, QFormLayout
    names = list(dialog._getters)
    for name, value in values.items():
        widget = dialog.layout().itemAt(names.index(name), QFormLayout.FieldRole).widget()
        widget.setCurrentText(value) if isinstance(widget, QComboBox) else widget.setText(value)


def test_wires_follow_the_pins_by_name():
    c, ref = place(K.DRIVER_ARRAY, ("IN1", "IN7", "OUT1", "COM", "GND"), part="ULN2003A")
    before = nets(c, ref)
    c.set_param(ref, "part", "ULN2803A")
    assert nets(c, ref) == before and len(before) == 5
    c.undo()
    assert c.components[ref].params["part"] == "ULN2003A" and nets(c, ref) == before


@pytest.mark.parametrize("kind, key, old, new, pins, word", [
    (K.RELAY, "part", "SRD-05VDC", "G5V-2-5V", ("COIL+", "COM", "NO"), "COM, NO"),
    (K.LOGIC_IC, "device", "74HC00", "74HC04", ("1A", "1B", "1Y"), "1B")])
def test_a_change_that_would_cut_a_wire_is_refused(kind, key, old, new, pins, word):
    c, ref = place(kind, pins, **{key: old})
    saved, steps = c.to_dict(), len(c._undo)
    with pytest.raises(ValueError, match=word):
        c.set_param(ref, key, new)
    assert c.to_dict() == saved and len(c._undo) == steps
    free = CircuitGraph()
    other = free.add_component(kind, (20, 20), params={key: old})
    free.set_param(other, key, new)                        # nothing is connected
    assert free.components[other].params[key] == new


def test_a_net_label_on_a_pin_is_not_left_on_another_one():
    c = CircuitGraph()
    ref = c.add_component(K.DRIVER_ARRAY, (20, 20), params={"part": "ULN2003A"})
    c.add_component(K.NET_LABEL, c.components[ref].pin_world("IN2"), params={"label": "X"})
    with pytest.raises(ValueError, match="wires"):
        c.set_param(ref, "part", "ULN2803A")
    assert nets(c, ref) == {"IN2": "X"}


def test_supply_and_part_are_checked_together_and_the_project_still_opens():
    c = CircuitGraph()
    ref = c.add_component(K.LOGIC_IC, (0, 0), params={"device": "CD4011", "vcc": "12"})
    for change in ({"device": "74HC00"}, {"vcc": "30"}):
        with pytest.raises(ValueError, match="supply"):
            c.set_params(ref, change)
    c.set_params(ref, {"device": "74HC00", "vcc": "5"})
    assert len(c._undo) == 2                               # one step for both
    CircuitGraph().load_dict(c.to_dict())
    c.undo()
    assert c.components[ref].params["device"] == "CD4011"
    pulse = c.add_component(K.V_SOURCE, (20, 0), params={"waveform": "PULSE"})
    with pytest.raises(ValueError, match="PULSE"):
        c.set_param(pulse, "width", "1000")
    CircuitGraph().load_dict(c.to_dict())


def test_assigning_a_value_changes_all_parts_or_none():
    c = CircuitGraph()
    c.add_component(K.LOGIC_IC, (0, 0), params={"device": "CD4011", "vcc": "5"})
    c.add_component(K.LOGIC_IC, (20, 0), params={"device": "74HC00", "vcc": "5"})
    before, steps = c.to_dict(), len(c._undo)
    with pytest.raises(ValueError, match="U2"):
        assign(c, ["U1", "U2"], "vcc", "12")
    assert c.to_dict() == before and len(c._undo) == steps


def test_a_drawn_device_keeps_parts_with_its_connections():
    names = [p.name for p in pins_of(K.LOGIC_IC, {"device": "74HC00"})]
    shapes = [clean_shape({"type": "pin", "pts": [[0, 2 * i]], "name": n, "number": str(i + 1), "dir": 180, "length": 2})
              for i, n in enumerate(names)]
    model = {"type": "kind", "kind": "LOGIC_IC", "map": {n: n for n in names}, "params": {"device": "74HC00"}}
    key = user_devices.register(user_devices.make_definition("Gate", shapes, model))
    with pytest.raises(ValueError, match="connection"):
        user_devices.make_definition("Gate", shapes, {**model, "params": {"device": "74HC138"}})
    c = CircuitGraph()
    ref = c.add_component(K.LOGIC_IC, (0, 0), params={"@device": key})
    with pytest.raises(ValueError, match="same connections"):
        c.set_param(ref, "device", "74HC138")
    assert c.components[ref].params["device"] == "74HC00"


@pytest.mark.parametrize("part, volts", [("BZX55C2V4", 0.8), ("1N4728A", 0.8), ("BZX55C5V1", 0.8)])
def test_a_zener_conducts_forward_like_a_diode(part, volts):
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (0, 2), params={"dc": "5"})
    c.add_component(K.GND, (0, 4))
    c.add_component(K.RESISTOR, (10, 0), params={"value": "220"})
    c.add_component(K.ZENER, (30, 0), params={"part": part})
    z, r = c.components["D1"], c.components["R1"]
    for point, net in ((c.components["V1"].pin_world("+"), "P"), (r.pin_world("A"), "P"), (r.pin_world("B"), "Q"), (z.pin_world("A"), "Q")):
        c.add_component(K.NET_LABEL, point, params={"label": net})
    c.add_component(K.GND, z.pin_world("K"))
    compiler = NetlistCompiler()
    ext = compiler.extract(c)
    result = best_engine().run_dc_op(compiler.to_spice(c, ext, ".op"))
    voltages = getattr(result, "node_voltages", result)
    assert voltages[ext.pin_to_node["D1.A"]][-1] == pytest.approx(volts, abs=0.12)


def test_the_parts_list_has_the_part_number_as_value():
    c = CircuitGraph()
    c.add_component(K.LOGIC_IC, (0, 0), params={"device": "74HC138"})
    c.add_component(K.RELAY, (20, 0))
    assert {row.value for row in generate_bom(c)} == {"74HC138", "SRD-05VDC"}


@pytest.mark.parametrize("part, set_, reset", [("CD4013", "1S", "1R"), ("CD4027", "1S", "1R")])
def test_set_and_reset_together_make_both_outputs_high(part, set_, reset):
    from test_logic_families import Bench
    bench = Bench(part)
    both = bench.do({set_: 1, reset: 1, "1CLK": 0})
    released = bench.do({set_: 0})
    bench.run()
    assert bench.read(both, "1Q /1Q") == 0b11 and bench.read(released, "1Q /1Q") == 0b10


@pytest.mark.parametrize("suffix", ["", "_X1"])
def test_parts_on_a_child_sheet_show_their_state(app, suffix):
    from pyvsm.ui.canvas_scene import CircuitScene
    c = CircuitGraph()
    for x, (kind, ref) in enumerate(((K.LAMP, "LA1"), (K.FUSE, "F1"), (K.RELAY, "RL1"))):
        c.add_component(kind, (20 * x, 0), ref=ref)
    scene, ext = CircuitScene(c), extract_netlist(c)
    ext.suffix, low = suffix, suffix.lower()
    scene.apply_results(ext, {f"la1{low}_x": 1.0, f"f1{low}_lat": 1.0, f"rl1{low}_d": 5.0}, {})
    items = scene._items
    assert items["LA1"].led_level == 1.0 and items["F1"].relay_energized and items["RL1"].relay_energized


def test_the_property_dialog_changes_part_and_supply_in_one_step(app):
    from pyvsm.ui.palette_dock import PropertyDialog
    c = CircuitGraph()
    ref = c.add_component(K.LOGIC_IC, (0, 0), params={"device": "CD4011", "vcc": "12"})
    dialog = PropertyDialog(c, ref)
    fill(dialog, device="74HC00")
    dialog._accept()
    assert "supply" in dialog.error.text() and c.components[ref].params["device"] == "CD4011"
    fill(dialog, vcc="5")
    dialog._accept()
    assert c.components[ref].params["device"] == "74HC00" and len(c._undo) == 2


def test_the_device_maker_lists_the_pins_of_the_chosen_part(app):
    from pyvsm.ui.device_maker import DeviceMakerDialog
    pins = [clean_shape({"type": "pin", "pts": [[0, 2 * i]], "name": p.name, "number": str(i + 1), "dir": 180, "length": 2})
            for i, p in enumerate(pins_of(K.LOGIC_IC, {"device": "74HC138"}))]
    dialog = DeviceMakerDialog(pins, None)
    dialog.model.setCurrentIndex(dialog.model.findData("kind"))
    dialog.kind.setCurrentIndex(dialog.kind.findData("LOGIC_IC"))
    dialog._getters["device"][2].setCurrentText("74HC138")
    names = [dialog.map.item(row, 0).text() for row in range(dialog.map.rowCount())]
    assert names == [p.name for p in pins_of(K.LOGIC_IC, {"device": "74HC138"})]
