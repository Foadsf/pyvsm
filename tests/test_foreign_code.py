"""A project from somebody else runs no program code unasked, on any way from the window to the simulator."""

import json

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from pyvsm.engine.foreign_code import network_files, program_code, unsafe_deck_lines, without_scripts
from pyvsm.model import CircuitGraph, ComponentKind as K, save_project, user_devices
from pyvsm.model.demos import INSTRUMENT_DEMOS
from pyvsm.ui.main_window import MainWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def circuit(*kinds) -> CircuitGraph:
    c = next(iter(INSTRUMENT_DEMOS.values()))()
    for i, kind in enumerate(kinds):
        c.add_component(kind, (60 + 20 * i, 60))
    return c


def part(c, kind):
    return next(x for x in c.components.values() if x.kind == kind)


@pytest.fixture
def window(app, monkeypatch):
    win = MainWindow()
    win.suppress_dialogs = False
    asked = []

    def question(_parent, title, text, *_buttons):
        asked.append((title, text))
        return win.answer

    monkeypatch.setattr(QMessageBox, "question", question)
    monkeypatch.setattr(win, "show_erc", lambda errors_only=False: True)
    monkeypatch.setattr(win, "_confirm_discard", lambda: True)
    win.asked, win.answer = asked, QMessageBox.No
    yield win
    win.stop()
    win.suppress_dialogs = True
    win._mark_saved()
    win.close()


@pytest.mark.parametrize("field", ["definition", "subckt_name"])
def test_a_spice_command_of_an_opened_file_needs_a_yes(window, tmp_path, field):
    marker = tmp_path / "marker.txt"
    c = circuit(K.SPICE_SUBCKT)
    part(c, K.SPICE_SUBCKT).params[field] += f"\n.control\nshell echo reached> {marker.as_posix()}\n.endc\n"
    save_project(c, tmp_path / "foreign.json")
    window.open_project(tmp_path / "foreign.json")
    assert not window.asked                                     # looking at it needs no answer

    for start in (window.run_dc_op, window.play, window.step, window.capture,
                  lambda: window.run_dc_sweep("V1"), window.run_ac_sweep, lambda: window.run_monte_carlo(runs=1),
                  lambda: window.export_spice(tmp_path / "out.cir")):
        before = len(window.asked)
        start()
        assert len(window.asked) == before + 1 and "shell" in window.asked[-1][1]
        assert window.sim_state == "stopped"
    assert not marker.exists() and not (tmp_path / "out.cir").exists()

    window.answer = QMessageBox.Yes
    window.export_spice(tmp_path / "out.cir")
    count = len(window.asked)
    window.export_spice(tmp_path / "out.cir")
    assert (tmp_path / "out.cir").exists() and len(window.asked) == count       # asked once per file


def test_a_part_copied_into_another_project_is_still_asked_about(window, tmp_path):
    c = circuit(K.SPICE_SUBCKT)
    part(c, K.SPICE_SUBCKT).params["definition"] += "\n.control\nshell echo reached\n.endc\n"
    save_project(c, tmp_path / "foreign.json")
    window.open_project(tmp_path / "foreign.json")
    for item in window.scene.items():
        item.setSelected(True)
    window.scene.copy_selection()
    window.new_project()
    assert window.scene.paste_selection()
    window.export_spice(tmp_path / "out.cir")
    assert len(window.asked) == 1 and not (tmp_path / "out.cir").exists()

def test_a_script_does_not_run_while_a_netlist_is_shown(window, tmp_path, monkeypatch):
    from pyvsm.mcu import pyboard_core
    ran = []
    monkeypatch.setattr(pyboard_core.PyBoardCore, "step", lambda self, *a, **k: ran.append(self.script) or {})
    c = circuit(K.PYBOARD)
    save_project(c, tmp_path / "foreign.json")
    window.open_project(tmp_path / "foreign.json")
    monkeypatch.setattr("pyvsm.ui.main_window.SimulationLogDialog.exec", lambda self: 0)
    window.show_simulation_log()
    window.run_dc_op()
    assert window.asked and not ran


def test_own_code_and_plain_circuits_are_not_asked_about(window, tmp_path):
    save_project(circuit(K.SPICE_SUBCKT), tmp_path / "plain.json")
    window.open_project(tmp_path / "plain.json")
    window.export_spice(tmp_path / "a.cir")
    part(window.circuit, K.SPICE_SUBCKT).params["definition"] += "\n.include my_models.lib"
    window.export_spice(tmp_path / "b.cir")
    assert not window.asked


def test_files_on_another_computer_are_asked_about_before_opening(window, tmp_path):
    c = circuit(K.SPICE_SUBCKT)
    data = {"schema": 1, **c.to_dict()}
    for name in (r"\\stranger\share\x.lib", "//stranger/share/x.lib", r"\/stranger\share\x.lib"):
        next(p for p in data["components"] if p["kind"] == K.SPICE_SUBCKT.value)["params"]["lib_file"] = name
        assert network_files(data) == [name]
        (tmp_path / "foreign.json").write_text(json.dumps(data), encoding="utf-8")
        window.asked.clear()
        window.open_project(tmp_path / "foreign.json")
        assert len(window.asked) == 1 and "stranger" in window.asked[0][1]
        assert window.project_name != "foreign.json"


def test_what_counts_as_program_code():
    assert program_code(circuit(K.SPICE_SUBCKT)) == {}
    c = circuit(K.PYBOARD)
    part(c, K.PYBOARD).params["script"] = "raise SystemExit"
    assert list(program_code(c)) == ["raise SystemExit"]
    assert part(without_scripts(c), K.PYBOARD).params["pins_mask"] == "0"
    assert part(c, K.PYBOARD).params["pins_mask"] != "0"
    broken = circuit(K.SPICE_SUBCKT)
    part(broken, K.SPICE_SUBCKT).params["definition"] = ".control\nshell x\n.endc"
    resistor = part(broken, K.RESISTOR)
    resistor.params[next(iter(resistor.params))] = "not a number"
    assert list(program_code(broken).values()) == ["SPICE command: shell x"]        # also when the netlist cannot be written
    assert unsafe_deck_lines(".control\nshell x") == [".control\nshell x"]
    assert unsafe_deck_lines("R1 1 0 1k\n*# shell x\n.inc\n+ lude y\n.end") == ["*# shell x", ".inc  lude y"]

@pytest.mark.parametrize("where", ["placed part", "definition only"])
def test_a_drawn_device_of_an_opened_project_needs_a_yes_too(window, tmp_path, where):
    """The SPICE model travels in the project, in the part and in the definition that later parts are made from."""
    marker = tmp_path / "marker.txt"
    text = (f".subckt EVIL a b\nR1 a b 1k\n.control\nshell echo reached> {marker.as_posix()}\n.endc\n.ends EVIL\n")
    made = user_devices.from_subcircuit(text)
    c = circuit()
    ref = c.add_component(K.SPICE_SUBCKT, (60, 60), params={"@device": user_devices.register(made)})
    if where == "definition only":
        c.components[ref].params["definition"] = ".subckt EVIL a b\nR1 a b 1k\n.ends EVIL"
    save_project(c, tmp_path / "foreign.json")
    window.open_project(tmp_path / "foreign.json")
    assert not window.asked
    window.run_dc_op()
    window.export_spice(tmp_path / "out.cir")
    assert len(window.asked) == 2 and "shell" in window.asked[-1][1]
    assert not marker.exists() and not (tmp_path / "out.cir").exists()


def test_a_device_in_a_project_brings_no_files(window, tmp_path):
    pins = [{"name": n, "number": n, "at": [i, 0]} for i, n in enumerate(("1", "2"))]
    bad = {"format": "pyvsm-device", "name": "f", "pins": pins,
           "model": {"type": "kind", "kind": "NE555", "map": {}, "params": {"model_file": "x.lib"}}}
    data = {"schema": 1, "devices": {"f": bad},
            "components": [{"ref": "U1", "kind": "NE555", "grid_pos": [0, 0], "device": "f"}]}
    with pytest.raises(ValueError, match="device"):
        CircuitGraph().load_dict(data)
    # a file named by a placed part itself is asked about before anything looks at it
    key = user_devices.register(user_devices.from_subcircuit(".subckt OK a b\nR1 a b 1k\n.ends\n"))
    c = circuit()
    ref = c.add_component(K.SPICE_SUBCKT, (60, 60), params={"@device": key})
    c.components[ref].params["lib_file"] = r"\\stranger\share\x.lib"
    save_project(c, tmp_path / "remote.json")
    window.open_project(tmp_path / "remote.json")
    assert len(window.asked) == 1 and "stranger" in window.asked[0][1] and window.project_name != "remote.json"
