"""2D graphics, drawn devices, block editing, printing and keyboard shortcuts."""

import base64
import json

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pyvsm.engine import best_engine
from pyvsm.engine.foreign_code import program_code
from pyvsm.model import CircuitGraph, ComponentKind as K, load_project, save_project, user_devices
from pyvsm.model.block import transform
from pyvsm.model.demos import DEMOS
from pyvsm.model.drawing import clean_shape, image_bytes, mirrored, rotated, sheet_frame
from pyvsm.netlist import NetlistCompiler
from pyvsm.ui import shortcuts
from pyvsm.ui.device_maker import DeviceMakerDialog, MyDevicesDialog
from pyvsm.ui.dialogs import PickDeviceDialog
from pyvsm.ui.drawing import image_shape
from pyvsm.ui.graphics_items import GRID
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.printing import PrintDialog, make_printer, print_sheets

SIXPIN = """* six connections
.subckt SIXPIN in1 in2 out1 out2 vcc gnd
R1 in1 out1 1k
R2 out1 gnd 3k
R3 in2 out2 2k
R4 out2 gnd 2k
R5 vcc gnd 10k
.ends SIXPIN
"""


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("PYVSM_USER_DATA", str(tmp_path / "userdata"))
    return tmp_path / "userdata"


@pytest.fixture
def win(app, library):
    w = MainWindow(circuit=CircuitGraph())
    w.suppress_dialogs = True
    w.show()
    app.processEvents()
    w.view.resetTransform()
    w.view.centerOn(400, 300)
    yield w
    w.set_theme("Modern Light")
    w._mark_saved()
    w.close()
    app.processEvents()


def at(win, x, y):
    return win.view.mapFromScene(QPointF(x * GRID, y * GRID))


def click(win, x, y, modifier=Qt.NoModifier):
    QTest.mouseClick(win.view.viewport(), Qt.LeftButton, modifier, at(win, x, y))


def shapes(circuit, kind=None):
    return [s for s in circuit.drawings.values() if kind in (None, s["type"])]


def box(x0=0, y0=0, x1=4, y1=3, **more):
    return clean_shape({"type": "box", "pts": [[x0, y0], [x1, y1]], **more})


def wire_up(circuit, ref):
    """A source on the inputs of a placed SIXPIN and names on its outputs."""
    pins = circuit.components[ref].world_pins()
    circuit.add_component(K.V_SOURCE, (40, 20), params={"dc": "10"})
    circuit.add_component(K.GND, (40, 22))
    circuit.add_component(K.NET_LABEL, (40, 18), params={"label": "IN"})
    for pin, label in (("in1", "IN"), ("in2", "IN"), ("vcc", "IN"), ("out1", "OUT1"), ("out2", "OUT2")):
        circuit.add_component(K.NET_LABEL, pins[pin], params={"label": label})
    circuit.add_component(K.GND, pins["gnd"])


def solve(circuit):
    compiler = NetlistCompiler()
    ext = compiler.extract(circuit)
    result = best_engine().run_dc_op(compiler.to_spice(circuit, ext, ".op"))
    voltages = getattr(result, "node_voltages", result)
    return {pin: voltages[ext.pin_to_node[key]][-1] for key, pin in
            ((f"{ref}.{p.name}", p.name) for ref, c in circuit.components.items() if c.device for p in c.pins)
            if pin.startswith("out")}


# ------------------------------------------------------------------ devices
def test_a_six_pin_device_from_a_subcircuit_simulates_and_opens_elsewhere(win, tmp_path, monkeypatch):
    made = user_devices.from_subcircuit(SIXPIN)
    assert [p["name"] for p in made["pins"]] == ["in1", "in2", "out1", "out2", "vcc", "gnd"]
    dialog = DeviceMakerDialog(user_devices.shapes_of(made), made, win)
    dialog.name.setText("Six pin")
    dialog.value.setText("divider pair")
    dialog.package.setText("SIP6")
    dialog._accept()
    assert dialog.definition, dialog.error.text()
    assert dialog.definition["model"]["ports"] == ["in1", "in2", "out1", "out2", "vcc", "gnd"]
    win.store_device(dialog.definition)
    assert [p.name for p in user_devices.library_dir().iterdir()] == ["Six pin.pyvsmdev"]
    entry = next(it for it in (win.palette.list.item(i) for i in range(win.palette.list.count())) if it.text() == "Six pin")
    win.palette._clicked(entry)                         # from the object selector onto the sheet
    click(win, 12, 10)
    click(win, 30, 10)
    win.select_mode()
    assert sorted(win.circuit.components) == ["U1", "U2"]
    win.circuit.remove_component("U2")
    wire_up(win.circuit, "U1")
    first = solve(win.circuit)
    assert first == {"out1": pytest.approx(7.5), "out2": pytest.approx(5.0)}
    # the same through the window's own simulation
    assert win.run_dc_op() is not None
    # a second part of the same device must not define the subcircuit twice
    win.circuit.add_component(K.SPICE_SUBCKT, (60, 10), params={"@device": win.circuit.components["U1"].device})
    assert NetlistCompiler().to_spice(win.circuit).lower().count(".subckt sixpin") == 1
    win.circuit.remove_component("U2")

    path = tmp_path / "six.json"
    win.save_project(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert len(saved["devices"]) == 1
    monkeypatch.setenv("PYVSM_USER_DATA", str(tmp_path / "another computer"))
    monkeypatch.setattr(user_devices, "_known", {})
    assert user_devices.library() == {}
    again = load_project(path)
    assert solve(again) == first
    assert user_devices.definition(again.components["U1"].device)["package"] == "SIP6"
    win.new_project()
    win.open_project(path)
    assert win.circuit.components["U1"].device and not win.scene._items["U1"].boundingRect().isEmpty()
    assert "Six pin" in [win.palette.used.item(i).text() for i in range(win.palette.used.count())]
    win.keep_project_devices()
    assert list(user_devices.library()) == ["Six pin"]


def test_a_device_of_a_built_in_part_uses_its_model_and_values(win):
    drawn = [box(-1, -1, 1, 1),
             clean_shape({"type": "pin", "pts": [[-3, 0]], "name": "1", "number": "1", "dir": 180, "length": 2}),
             clean_shape({"type": "pin", "pts": [[3, 0]], "name": "2", "number": "2", "dir": 0, "length": 2})]
    win.circuit.add_drawings(drawn)
    win.scene.select_all()
    dialog = DeviceMakerDialog(win._selected_shapes(), None, win)
    dialog.name.setText("Shunt")
    dialog.prefix.setText("RS")
    dialog.model.setCurrentIndex(dialog.model.findData("kind"))
    dialog.kind.setCurrentIndex(dialog.kind.findData("RESISTOR"))
    dialog._getters["value"][2].setText("0R1")
    dialog._accept()
    if not dialog.definition:                           # the value is checked like that of any resistor
        dialog._getters["value"][2].setText("0.1")
        dialog._accept()
    assert dialog.definition, dialog.error.text()
    key = win.store_device(dialog.definition)
    ref = win.circuit.add_component(K.RESISTOR, (20, 10), params={"@device": key})
    assert ref == "RS1" and [p.name for p in win.circuit.components[ref].pins] == ["A", "B"]
    assert float(win.circuit.components[ref].params["value"]) == 0.1
    a, b = win.circuit.components[ref].world_pins().values()
    win.circuit.add_component(K.I_SOURCE, (40, 20), params={"dc": "2"})
    for point, label in ((a, "X"), (b, "Y"), ((40, 18), "Y"), ((40, 22), "X")):
        win.circuit.add_component(K.NET_LABEL, point, params={"label": label})
    win.circuit.add_component(K.GND, b)
    ext = NetlistCompiler().extract(win.circuit)
    result = best_engine().run_dc_op(NetlistCompiler().to_spice(win.circuit, ext, ".op"))
    voltages = getattr(result, "node_voltages", result)
    assert abs(voltages[ext.pin_to_node[f"{ref}.A"]][-1]) == pytest.approx(0.2, rel=1e-3)


def test_decompose_change_and_remake_updates_the_placed_parts(win):
    key = user_devices.save_to_library(user_devices.from_subcircuit(SIXPIN))
    win.refresh_library()
    ref = win.circuit.add_component(K.SPICE_SUBCKT, (20, 12), 90, {"@device": key})
    other = win.circuit.add_component(K.SPICE_SUBCKT, (40, 12), params={"@device": key})
    pins = win.circuit.components[ref].world_pins()
    win.circuit.add_wire(pins["in1"], (pins["in1"][0], pins["in1"][1] - 4))
    win.scene.select_refs([ref])
    win.decompose_selection()
    assert ref not in win.circuit.components and len(shapes(win.circuit, "pin")) == 6
    where = {s["name"]: tuple(s["pts"][0]) for s in shapes(win.circuit, "pin")}
    assert where == pins                                # turned with the part
    pin = next(s for s in shapes(win.circuit, "pin") if s["name"] == "in1")
    win.circuit.update_drawings({pin["id"]: {**pin, "pts": [[pin["pts"][0][0] + 1, pin["pts"][0][1]]]}})
    # still the selection of the decompose: a new version under the old name
    win.scene.clearSelection()
    for item in win.scene._drawings.values():
        item.setSelected(True)
    dialog = DeviceMakerDialog(win._selected_shapes(), user_devices.definition(key), win)
    dialog._accept()
    assert dialog.definition, dialog.error.text()
    new = win.store_device(dialog.definition, ask=False)
    assert new != key and win.circuit.components[other].device == new
    assert win.circuit.undo() and win.circuit.components[other].device == key


def test_more_than_four_pins_symbols_import_and_export(win, tmp_path):
    names = [f"p{i}" for i in range(40)]
    text = f".subckt BIG {' '.join(names)}\n" + "".join(f"R{i} {n} 0 1k\n" for i, n in enumerate(names)) + ".ends\n"
    key = user_devices.save_to_library(user_devices.from_subcircuit(text))
    assert len(user_devices.pins_of(key)) == 40
    target = tmp_path / "big.pyvsmdev"
    win.export_user_device("BIG", target)
    win.delete_user_device("BIG")
    assert user_devices.library() == {}
    assert win.import_device(target) == key
    win.circuit.add_drawings([box()])
    win.scene.select_all()
    win.make_symbol_dialog("Frame")
    assert user_devices.library()["Frame"]["model"] == {"type": "symbol"}
    assert win.graphics_panel.symbols.item(0).text() == "Frame"
    win.place_user_entry("Frame")
    click(win, 20, 14)
    assert len(shapes(win.circuit, "box")) == 2
    dialog = MyDevicesDialog(win)
    assert [dialog.list.item(i).text() for i in range(dialog.list.count())] == ["BIG", "Frame"]


def test_a_device_file_from_somebody_else_is_checked(win, tmp_path, monkeypatch):
    bad = user_devices.from_subcircuit(SIXPIN.replace("R5 vcc gnd 10k", "R5 vcc gnd 10k\n.control\nshell calc\n.endc"))
    path = tmp_path / "bad.pyvsmdev"
    user_devices.write_file(bad, path)
    assert win.import_device(path) is None and user_devices.library() == {}       # no yes, no device
    asked = []
    monkeypatch.setattr(win, "_confirm", lambda title, text, unattended: asked.append(text) or True)
    assert win.import_device(path) and "shell calc" in asked[0]
    # a part placed from a project's device cannot bring commands that opening the project did not list
    key = user_devices.register(bad)
    circuit = CircuitGraph()
    circuit.add_component(K.SPICE_SUBCKT, (0, 0), params={"@device": key, "definition": SIXPIN})
    assert any("shell calc" in text for text in program_code(circuit))


def test_damaged_files_are_refused_with_a_message(tmp_path):
    for damage in ({"drawings": 5}, {"drawings": [{"type": "box", "pts": [1, 2]}]}, {"devices": [1]},
                   {"devices": {"k": {"format": "pyvsm-device", "name": "x", "pins": [{"at": 3}]}},
                    "components": [{"ref": "U1", "kind": "SPICE_SUBCKT", "grid_pos": [0, 0], "device": "k"}]},
                   {"components": [{"ref": "U1", "kind": "SPICE_SUBCKT", "grid_pos": [0, 0], "device": "gone"}]}):
        with pytest.raises(ValueError):
            CircuitGraph().load_dict(damage)


def test_names_never_become_paths_and_files_are_limited(library, tmp_path):
    for name in ("..\\..\\evil", "../up", "CON", "a" * 64, "x?y"):
        made = user_devices.make_definition(name, [box()], {"type": "symbol"})
        user_devices.save_to_library(made)
    files = list(user_devices.library_dir().iterdir())
    assert len(files) == 5 and all(f.parent == user_devices.library_dir() for f in files)
    assert not list(tmp_path.glob("evil*")) and len(user_devices.library()) == 5
    big = tmp_path / "big.pyvsmdev"
    big.write_bytes(b" " * (user_devices.MAX_FILE_BYTES + 1))
    with pytest.raises(ValueError, match="MB at most"):
        user_devices.read_file(big)
    with pytest.raises(ValueError, match="only PNG"):
        image_bytes(base64.b64encode(b"<svg xmlns:xlink='x'/>").decode())
    for wrong in ({"type": "kind", "kind": "PYBOARD", "map": {}},
                  {"type": "kind", "kind": "RESISTOR", "map": {"A": "1", "B": "2"}, "params": {"value": "1k\n.control"}}):
        pins = [clean_shape({"type": "pin", "pts": [[i, 0]], "name": str(i), "number": str(i)}) for i in (1, 2)]
        with pytest.raises(ValueError):
            user_devices.make_definition("w", pins, wrong)
    with pytest.raises(ValueError):
        clean_shape({"type": "box", "pts": [[0, 0], [float("nan"), 1]]})


# ------------------------------------------------------------------ graphics
def test_the_drawing_tools_with_the_mouse(win):
    win.draw("line")
    click(win, 2, 2)
    click(win, 8, 2)
    win.draw("box")
    QTest.mousePress(win.view.viewport(), Qt.LeftButton, Qt.NoModifier, at(win, 2, 4))
    QTest.mouseMove(win.view.viewport(), at(win, 8, 8))
    QTest.mouseRelease(win.view.viewport(), Qt.LeftButton, Qt.NoModifier, at(win, 8, 8))
    win.draw("circle")
    click(win, 14, 6)
    click(win, 17, 6)
    win.draw("arc")
    click(win, 20, 6)
    click(win, 26, 6)
    click(win, 23, 3)
    win.draw("path")
    for point in ((2, 12), (8, 12)):
        click(win, *point)
    click(win, 10, 15, Qt.ControlModifier)              # the next side runs through this point
    click(win, 8, 18)
    click(win, 2, 18)
    click(win, 2, 12)
    win.scene.ask_text = lambda shape: {"text": "Hello", "size": 14, "bold": True, "italic": False, "align": "center"}
    win.draw("text")
    click(win, 14, 14)
    win.draw("pin")
    click(win, 20, 14)
    win.act_rotate.trigger()
    click(win, 24, 14)
    assert [s["type"] for s in shapes(win.circuit)] == ["line", "box", "circle", "arc", "path", "text", "pin", "pin"]
    assert shapes(win.circuit, "box")[0]["pts"] == [[2, 4], [8, 8]]
    assert shapes(win.circuit, "circle")[0]["pts"] == [[11, 3], [17, 9]]
    assert shapes(win.circuit, "path")[0]["via"] == [None, [10, 15], None, None]
    assert [(s["name"], s["dir"]) for s in shapes(win.circuit, "pin")] == [("P1", 180), ("P2", 270)]
    # the tool stays until it is ended
    assert win.draw_actions["pin"].isChecked() and win.palette.drawing_panel_shown()
    win.act_select.trigger()
    assert win.scene.tool is None and not win.palette.drawing_panel_shown() and not win.palette.list.isHidden()


def test_select_move_resize_style_and_order(win):
    win.circuit.add_drawings([box(4, 4, 10, 8)])
    click(win, 4, 6)                                    # on the outline
    item = win.scene._drawings["#1"]
    assert item.isSelected() and win.palette.drawing_panel_shown()
    QTest.mousePress(win.view.viewport(), Qt.LeftButton, Qt.NoModifier, at(win, 10, 8))     # its corner handle
    QTest.mouseMove(win.view.viewport(), at(win, 14, 11))
    QTest.mouseRelease(win.view.viewport(), Qt.LeftButton, Qt.NoModifier, at(win, 14, 11))
    assert win.circuit.drawings["#1"]["pts"] == [[4, 4], [14, 11]]
    QTest.mousePress(win.view.viewport(), Qt.LeftButton, Qt.NoModifier, at(win, 4, 6))
    QTest.mouseMove(win.view.viewport(), at(win, 6, 7))
    QTest.mouseRelease(win.view.viewport(), Qt.LeftButton, Qt.NoModifier, at(win, 6, 7))
    assert win.circuit.drawings["#1"]["pts"] == [[6, 5], [16, 12]]
    win.set_draw_style(color="#c0392b", fill="sheet", dash="dash", width=4.0)
    shape = win.circuit.drawings["#1"]
    assert (shape["color"], shape["fill"], shape["dash"], shape["width"]) == ("#c0392b", "sheet", "dash", 4)
    win.act_rotate.trigger()
    turned = win.circuit.drawings["#1"]["pts"]
    assert abs(turned[0][0] - turned[1][0]) == 7 and abs(turned[0][1] - turned[1][1]) == 10
    win.circuit.add_drawings([box()])
    win.scene.select_refs([])
    win.scene._drawings["#1"].setSelected(True)
    win.act_front.trigger()
    assert list(win.circuit.drawings) == ["#2", "#1"] and win.scene._drawings["#1"].zValue() > 3
    win.act_back.trigger()
    assert list(win.circuit.drawings) == ["#1", "#2"] and win.scene._drawings["#1"].zValue() < 1
    win.set_snap(0.5)
    win.draw("line")
    click(win, 2.5, 20)
    click(win, 6.5, 20)
    assert shapes(win.circuit, "line")[0]["pts"] == [[2.5, 20], [6.5, 20]]


def test_mirroring_and_turning_twice_and_four_times_is_nothing():
    pin = clean_shape({"type": "pin", "pts": [[3, 1]], "name": "a", "dir": 90})
    text = clean_shape({"type": "text", "pts": [[2, 5]], "text": "x", "align": "left"})
    for shape in (pin, text, box(), clean_shape({"type": "arc", "pts": [[0, 0], [1, 1], [2, 0]]})):
        turned = shape
        for _ in range(4):
            turned = rotated(turned, (1, 1))
        assert turned == shape
        for axis in "xy":
            assert mirrored(mirrored(shape, axis, (4, 4)), axis, (4, 4)) == shape


def _picture(tmp_path, color="#2471a3"):
    image = QImage(60, 30, QImage.Format_RGB32)
    image.fill(QColor(color))
    path = tmp_path / "logo.png"
    assert image.save(str(path))
    return path


def _colors(image):
    return {image.pixel(x, y) & 0xffffff for x in range(0, image.width(), 3) for y in range(0, image.height(), 3)}


def test_graphics_survive_undo_copy_save_and_every_export(win, tmp_path):
    before = win.circuit.to_dict()
    picture = image_shape(_picture(tmp_path))
    win.circuit.add_drawings([box(0, 0, 8, 6, color="#c0392b"), picture,
                              clean_shape({"type": "text", "pts": [[2, 8]], "text": "Logo\nline two", "size": 12})])
    win.scene.select_all()
    win.scene.copy_selection()
    win.scene.paste_selection((12, 0))
    assert len(win.circuit.drawings) == 6 and len(win.scene.selected_refs()) == 3
    win.scene.delete_selection()
    assert len(win.circuit.drawings) == 3
    win.undo()
    assert len(win.circuit.drawings) == 6
    win.undo()
    win.undo()
    assert win.circuit.to_dict() == before
    win.redo()
    path = tmp_path / "drawn.json"
    win.save_project(path)
    assert load_project(path).drawings == win.circuit.drawings
    for suffix in ("svg", "pdf", "png"):
        out = win.scene.export_schematic(tmp_path / f"out.{suffix}")
        assert out.stat().st_size > 500, suffix
    png = _colors(QImage(str(tmp_path / "out.png")))
    assert {0x2471a3, 0xc0392b} <= png
    dxf = win.export_dxf(tmp_path / "out.dxf").read_text()
    assert "GRAPHICS" in dxf and "line two" in dxf


def test_old_projects_are_saved_as_before(tmp_path):
    for name, make in DEMOS.items():
        circuit = make()
        data = circuit.to_dict()
        assert not {"drawings", "devices"} & set(data), name
        assert all("device" not in c for c in data["components"]), name
        save_project(circuit, tmp_path / "old.json", keep_from=None)
        assert load_project(tmp_path / "old.json").to_dict() == data, name


# ------------------------------------------------------------------ blocks, tidy, view
def test_block_commands_keep_the_wiring(win):
    c = win.circuit
    c.add_component(K.RESISTOR, (10, 10))
    c.add_component(K.RESISTOR, (18, 14), 90)
    c.add_wire_path([(12, 10), (18, 10), (18, 12)])
    c.add_drawings([box(8, 8, 20, 18)])

    def nets():
        groups = {}
        for pin, node in NetlistCompiler().extract(c).pin_to_node.items():
            groups.setdefault(node, []).append(pin)
        return sorted(sorted(g) for g in groups.values())
    wired = nets()
    for operation in ("rotate", "mirror_x", "mirror_y", "rotate"):
        win.scene.select_all()
        transform(c, win.scene.selected_refs(), operation)
        assert nets() == wired, operation
    win.scene.select_all()
    win.act_block_move.trigger()
    click(win, 40, 24)
    assert nets() == wired and c.drawings["#1"]["pts"][0] != [8, 8]
    win.scene.select_all()
    win.act_block_copy.trigger()
    click(win, 20, 30)
    assert len(c.components) == 4 and len(c.drawings) == 2
    win.undo()
    assert len(c.components) == 2 and len(c.drawings) == 1


def test_tidy_snap_origin_and_crosshair(win):
    win.circuit.add_component(K.RESISTOR, (10, 10))
    win.circuit.add_component(K.CAPACITOR, (10, 16))
    win.circuit.remove_component("C1")
    assert win.palette.used.count() == 2                # a picked part stays until Tidy
    win.act_tidy.trigger()
    assert [win.palette.used.item(i).data(Qt.UserRole) for i in range(win.palette.used.count())] == [K.RESISTOR]
    win.act_snaps[3].trigger()
    assert win.scene.snap_step == 5
    win._on_palette(K.RESISTOR)
    click(win, 23, 19)
    assert win.circuit.components["R2"].grid_pos == (25, 20)
    win._cursor_pos = (12, 8)
    win.act_origin.trigger()
    win._cursor_pos = (15, 9)
    win._cursor_metrics()
    assert win.cursor_label.text().startswith("X 3  Y 1 from origin")
    win.act_crosshair.trigger()
    assert win.view._crosshair and not win.view.grab().isNull()
    win.act_redraw.trigger()
    assert set(win.scene._items) == set(win.circuit.components)


# ------------------------------------------------------------------ printing and sheet sizes
def test_sheet_size_frame_and_printing(win, tmp_path, app):
    win.circuit.add_component(K.RESISTOR, (10, 10))
    win.circuit.add_drawings([box()])
    win.apply_sheet_info({"size": "A3", "frame": "0,0", "title": "Frame test"})
    assert sheet_frame(win.circuit.sheet_info) == pytest.approx((0, 0, 420 / 2.54, 297 / 2.54))
    assert win.scene.itemsBoundingRect().width() == pytest.approx(420 / 2.54 * GRID, rel=0.01)
    path = tmp_path / "framed.json"
    win.save_project(path)
    assert load_project(path).sheet_info["size"] == "A3"
    dialog = PrintDialog(win)
    assert dialog.paper.currentText() == "A3"
    out = tmp_path / "printed.pdf"
    dialog.save_pdf(str(out))
    assert out.read_bytes().startswith(b"%PDF") and out.stat().st_size > 3000
    win.add_sheet()
    two = tmp_path / "two.pdf"
    print_sheets(make_printer("A4", False, str(two)), [d for _n, d in win._project_sheets()], 1.0, False, True)
    assert two.read_bytes().count(b"/Type /Page\n") == 2
    preview = PrintDialog(win).preview_dialog()
    preview.show()
    app.processEvents()
    preview.close()


# ------------------------------------------------------------------ shortcuts
def test_shortcuts_are_changed_checked_and_kept(win, library):
    dialog = shortcuts.ShortcutDialog(win)
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert not shortcuts.conflicts(dialog.keys()), shortcuts.conflicts(dialog.keys())
    dialog.set_key("rotate", "Ctrl+Z")
    assert not ok.isEnabled() and "Undo" in dialog.warning.text()
    dialog.set_key("rotate", "Ctrl+Shift+Y")
    win._keep_preferences = True
    dialog.accept()
    win._keep_preferences = False
    assert win.act_rotate.shortcut().toString() == "Ctrl+Shift+Y" and "Ctrl+Shift+Y" in win.act_rotate.toolTip()
    assert json.loads(shortcuts.settings_file().read_text()) == {"rotate": "Ctrl+Shift+Y"}
    second = MainWindow(circuit=CircuitGraph())
    second.restore_shortcuts()
    assert second.act_rotate.shortcut().toString() == "Ctrl+Shift+Y"
    second.close()
    again = shortcuts.ShortcutDialog(win)
    again.restore_defaults()
    again.accept()
    assert win.act_rotate.shortcut().toString() == "R"


def test_a_device_whose_name_differs_only_in_case_is_not_replaced_silently(win, monkeypatch):
    mine = user_devices.from_subcircuit(SIXPIN)
    user_devices.save_to_library({**mine, "name": "relay", "value": "mine"})
    theirs = user_devices.register({**mine, "name": "Relay", "value": "theirs"})
    win.circuit.add_component(K.SPICE_SUBCKT, (20, 10), params={"@device": theirs})
    win.keep_project_devices()
    assert {n: d["value"] for n, d in user_devices.library().items()} == {"relay": "mine"}
    asked = []
    monkeypatch.setattr(win, "_confirm", lambda title, text, default: asked.append(text) and False)
    assert win.store_device({**mine, "name": "RELAY", "value": "new"}) is None
    assert "relay" in asked[0] and list(user_devices.library()) == ["relay"]


def test_the_list_of_the_design_names_part_numbers_and_devices(win):
    c = win.circuit
    c.add_component(K.LOGIC_IC, (0, 0), params={"device": "74HC138"})
    c.add_component(K.LOGIC_IC, (20, 0), params={"device": "74HC00"})
    c.add_component(K.RESISTOR, (40, 0))
    c.add_component(K.SPICE_SUBCKT, (60, 0), params={"@device": user_devices.register({**user_devices.from_subcircuit(SIXPIN), "name": "Six"})})
    win.tidy()
    names = [win.palette.used.item(i).text().split()[0] for i in range(win.palette.used.count())]
    assert names == ["74HC138", "74HC00", "Resistor", "Six"]
    win.palette._clicked(win.palette.used.item(0))
    assert win.scene.place_params == {"device": "74HC138"}
    win.select_mode()


def test_the_pick_dialog_finds_drawn_devices_and_part_numbers(win):
    user_devices.save_to_library({**user_devices.from_subcircuit(SIXPIN), "name": "Six pin"})
    dialog = PickDeviceDialog(win)
    for words, kind, key in (("six pin", K.SPICE_SUBCKT, "@device"), ("74hc138", K.LOGIC_IC, "device"), ("subcircuit sheet", None, None)):
        dialog.selected_kind = None
        dialog.search.setText(words)
        dialog._accept_current()
        assert dialog.selected_kind == kind and (kind is None or key in dialog.selected_params), words
    dialog.close()
