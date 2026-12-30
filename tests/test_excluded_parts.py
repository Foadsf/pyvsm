"""Parts that stay on the sheet while the simulation or the parts list leaves them out."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMenu

from pyvsm.engine import SimulationError, sweeps
from pyvsm.engine import analysis as runs
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.link.simulation import LinkSimulation
from pyvsm.live.session import LiveSession
from pyvsm.mcp import editing
from pyvsm.mcp.safety import Workspace
from pyvsm.mcp.tools import Tools
from pyvsm.mcu.common import MCUError
from pyvsm.model import CircuitGraph, load_project, save_project
from pyvsm.model.demos import voltage_divider
from pyvsm.model.engineering_tools import diff_circuits, generate_bom
from pyvsm.model.sheets import flatten
from pyvsm.model.types import ComponentKind as K
from pyvsm.netlist import NetlistCompiler, extract_netlist
from pyvsm.ui import canvas_scene
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.palette_dock import PropertyDialog

solver = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def loaded() -> CircuitGraph:
    """The divider of 5 V with a third resistor, a load of 1k at its middle: 1.667 V with it and 2.5 V without."""
    c = voltage_divider()
    c.add_component(K.RESISTOR, (18, 12), 90, ref="R3")
    c.add_wire_path([(12, 10), (18, 10)])
    c.add_wire_path([(18, 14), (12, 14)])
    return c


def test_the_netlist_leaves_the_part_out_and_keeps_the_wires_joined():
    c = loaded()
    before = extract_netlist(c)
    assert c.set_use(["R3"], simulated=False) == ["R3"] and c.set_use(["R3"], simulated=False) == []
    ext = extract_netlist(c)
    assert not any(pin.startswith("R3.") for pin in ext.pin_to_node)
    assert ext.pin_to_node["R1.B"] == ext.pin_to_node["R2.A"] and "RR3" not in NetlistCompiler().to_spice(c)
    c.undo()
    assert extract_netlist(c).pin_to_node == before.pin_to_node


@solver
def test_every_kind_of_run_leaves_it_out():
    c = loaded()
    for used, volts in ((True, 5 / 3), (False, 2.5)):
        c.set_use(["R3"], simulated=used)
        result = runs.run(c, {"type": "op"})
        assert float(result.signal("MID")[1][-1]) == pytest.approx(volts, rel=1e-6)
    with LiveSession(c) as live:
        live.advance(1e-3)
        node = live.ext.pin_to_node["R2.A"]
        assert live.voltages()[node] == pytest.approx(2.5, rel=1e-3)
        with_load = loaded()
        live.update(with_load)
        live.advance(1e-3)
        assert live.voltages()[live.ext.pin_to_node["R2.A"]] == pytest.approx(5 / 3, rel=1e-3)


def test_it_is_saved_copied_listed_and_compared(tmp_path):
    c = loaded()
    c.set_use(["R3"], simulated=False)
    c.set_use(["R2"], listed=False)
    save_project(c, tmp_path / "p.json")
    back = load_project(tmp_path / "p.json")
    assert not back.components["R3"].simulated and back.components["R3"].listed and not back.components["R2"].listed
    refs, _wires = back.paste_clipboard(back.copy_selection(["R3"], []), (30, 0))
    assert not back.components[refs[0]].simulated
    assert [r for row in generate_bom(c) for r in row.refs if r[0] == "R"] == ["R1", "R3"]
    assert not flatten([("ROOT", c.to_dict())]).components["R3"].simulated
    assert diff_circuits(loaded(), c, "a", "b").modified_components["R3"] == {"simulated": ("True", "False")}


def test_units_of_a_package_go_together_and_terminals_always_take_part():
    c = CircuitGraph()
    nand = {"device": "74HC00"}
    for k in range(2):
        c.add_component(K.LOGIC_IC, (0, 12 * k), params=dict(nand), ref=c.next_part_ref(K.LOGIC_IC, dict(nand)))
    c.add_component(K.GND, (30, 0), ref="GND1")
    assert sorted(c.set_use(["U1:B", "GND1"], simulated=False)) == ["U1:A", "U1:B"]
    assert c.components["GND1"].simulated


def test_the_window_shows_and_changes_it(monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(circuit=loaded())
    window.suppress_dialogs = True
    window.show()
    app.processEvents()
    try:
        scene = window.scene
        dialog = PropertyDialog(window.circuit, "R3")
        assert not dialog.unsimulated.isChecked()
        dialog.unsimulated.setChecked(True)
        dialog._accept()
        app.processEvents()
        assert not window.circuit.components["R3"].simulated and scene._items["R3"].opacity() == 0.5
        scene._items["R3"].setSelected(True)
        app.processEvents()
        assert "Excluded from the simulation" in window.inspector.header.text()

        class Event:                                    # a right click whose menu answers with the entry
            scenePos = staticmethod(lambda: scene._items["R3"].scenePos())
            screenPos = staticmethod(lambda: window.mapToGlobal(window.rect().center()))
            accept = staticmethod(lambda: None)

        class Menu(QMenu):
            def exec(self, *_):
                action = next(a for a in self.actions() if a.text() == "Exclude from Simulation")
                assert action.isChecked()
                action.toggle()
                return action
        monkeypatch.setattr(canvas_scene, "QMenu", Menu)
        scene.contextMenuEvent(Event())
        assert window.circuit.components["R3"].simulated and scene._items["R3"].opacity() == 1.0
        window.undo() if hasattr(window, "undo") else window.circuit.undo()
        assert not window.circuit.components["R3"].simulated
    finally:
        window.stop()
        window._saved_snapshot = window._project_state()
        window.close()
        app.processEvents()


def test_the_tools_for_agents(tmp_path):
    tools = Tools(Workspace(tmp_path))
    tools.project_new("p.json")
    tools.component_add("RESISTOR", ref="R1")
    assert tools.component_set("R1", simulated=False)["simulated"] is False
    assert "simulated" not in tools.component_set("R1", simulated=True)


def with_a_first_source() -> CircuitGraph:
    """The loaded divider behind another source, V0, which comes first in the list and drives nothing."""
    c = CircuitGraph()
    c.add_component(K.V_SOURCE, (0, 10), ref="V0")
    c.add_component(K.V_SOURCE, (10, 10), ref="V1")
    c.add_component(K.RESISTOR, (20, 6), ref="R1")
    for k, ref in enumerate(("R2", "R3")):
        c.add_component(K.RESISTOR, (30 + 10 * k, 10), 90, ref=ref)
    editing.connect(c, ["V1.+", "R1.A"])
    editing.connect(c, ["R1.B", "R2.A"])
    editing.connect(c, ["R2.A", "R3.A"])
    for pin in ("V0.-", "V1.-", "R2.B", "R3.B"):
        editing.ground(c, pin)
    c.add_probe(editing.point_of(c, "R1.B"), "out")
    c.set_use(["V0", "R3"], simulated=False)
    return c


@solver
def test_sweeps_take_their_source_and_parts_from_what_is_simulated():
    c, engine = with_a_first_source(), LibNgspiceEngine()
    transfer = sweeps.run_transfer_function(engine, c)
    named = sweeps.run_transfer_function(engine, c, input_source="V1")
    assert transfer.input_source == "V1" and transfer.dc_gain == pytest.approx(named.dc_gain) and transfer.dc_gain > 0.1
    with pytest.raises(SimulationError, match="V0"):
        sweeps.run_transfer_function(engine, c, input_source="V0")
    with pytest.raises(SimulationError, match="R3"):
        sweeps.run_parametric_sweep(engine, c, "R3", "value", ["1k", "2k"])
    assert sweeps.run_monte_carlo(engine, c, runs=2).curves
    assert sweeps.run_temperature_sweep(engine, c, [25.0], analysis="dc").curves


def test_a_changed_shape_respects_the_wires_of_a_part_that_is_left_out():
    c = CircuitGraph()
    c.add_component(K.LOGIC_IC, (10, 10), ref="U1", params={"device": "74HC00"})
    c.add_component(K.RESISTOR, (60, 40), ref="R1")
    c.add_wire_path([editing.point_of(c, f"U1.{c.components['U1'].pins[-1].name}"), editing.point_of(c, "R1.A")])
    for simulated in (True, False):
        c.set_use(["U1"], simulated=simulated)
        with pytest.raises(ValueError):
            c.set_params("U1", {"device": "74HC138"})


def test_agents_can_wire_a_part_that_is_left_out():
    c = loaded()
    c.set_use(["R3"], simulated=False)
    editing.disconnect(c, "R3.A")
    assert extract_netlist(c, everything=True).pin_to_node["R3.A"] != extract_netlist(c).pin_to_node["R2.A"]
    editing.connect(c, ["R3.A", "R1.A"])
    assert extract_netlist(c, everything=True).pin_to_node["R3.A"] == extract_netlist(c).pin_to_node["R1.A"]


@solver
def test_probes_and_instruments_that_are_left_out_stay_quiet():
    app = QApplication.instance() or QApplication([])
    c = loaded()
    c.add_current_probe("R3", "load")
    for k, kind in enumerate((K.OSCILLOSCOPE, K.LOGIC_ANALYSER, K.VIRTUAL_TERMINAL, K.COUNTER_TIMER)):
        c.add_component(kind, (60, 20 * k), ref=f"X{k}")
    c.set_use(["R3", "X0", "X1", "X2", "X3"], simulated=False)
    window = MainWindow(circuit=c)
    window.suppress_dialogs = True
    window.show()
    app.processEvents()
    try:
        window.coordinator.solve_dc(c)
        window.scene.apply_results(extract_netlist(c), {}, {})
        window._update_scope()
        window._update_logic_analyser()
    finally:
        window.stop()
        window._saved_snapshot = window._project_state()
        window.close()
        app.processEvents()


@solver
def test_the_plant_of_a_board_link_leaves_it_out(tmp_path):
    source = Path(sweeps.__file__).parents[1] / "mcu" / "examples" / "ATMEGA328P" / "uno_io"
    plant = shutil.copytree(source, tmp_path / "p") / "uno_io.json"
    data = json.loads(plant.read_text(encoding="utf-8"))
    parts = data["components"] if "components" in data else data["sheets"][0]["circuit"]["components"]
    parts.append({"ref": "C99", "kind": "CAPACITOR", "grid_pos": [200, 200], "simulated": False, "params": {"value": "1u"}})
    plant.write_text(json.dumps(data), encoding="utf-8")
    try:
        link = LinkSimulation(plant, engine=LibNgspiceEngine())
    except MCUError as exc:
        pytest.skip(f"simavr is not installed: {exc}")
    try:
        assert "C99" not in link.circuit.components
    finally:
        link.close()
