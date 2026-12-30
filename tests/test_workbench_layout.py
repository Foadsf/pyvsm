"""Modes, object selector, editing of many parts, themes and the cost of large sheets."""

import time

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pyvsm.model import SPECS, CircuitGraph, ComponentKind as K
from pyvsm.ui import canvas_scene
from pyvsm.ui.canvas_scene import PROBE, CircuitScene
from pyvsm.ui.edit_tools import FindDialog, PropertyTool, assign, matching
from pyvsm.ui.graphics_items import GRID, ComponentItem
from pyvsm.ui.home import HomeDialog
from pyvsm.ui.icons import icon_names, tool_icon
from pyvsm.ui.main_window import MainWindow
from pyvsm.ui.palette_dock import MODES, kind_of
from pyvsm.ui.themes import THEMES, apply_canvas_palette, contrast, readable


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow(circuit=CircuitGraph())
    w.suppress_dialogs = True
    w.show()
    app.processEvents()
    yield w
    w.set_theme("Modern Light")
    w.close()
    app.processEvents()


def click_grid(win, pos, button=Qt.LeftButton):
    point = win.view.mapFromScene(QPointF(pos[0] * GRID, pos[1] * GRID))
    QTest.mouseClick(win.view.viewport(), button, pos=point)


def entry(win, text):
    return next(it for i in range(win.palette.others.count()) if text in (it := win.palette.others.item(i)).text())


# ------------------------------------------------------------------ modes and selector
def test_the_mode_column_changes_the_object_selector(win):
    for mode, action in win._mode_action.items():
        if mode in ("device", "probe"):
            continue
        action.trigger()
        assert win.palette.mode == mode and win.palette.title.text() == MODES[mode][0]
        assert action.isChecked() and sum(a.isChecked() for a in win.mode_actions) == 1
        assert win.palette.others.count() == len(MODES[mode][1]) and win.palette.list.isHidden()
    win.act_select.trigger()
    assert win.palette.mode == "device" and not win.palette.list.isHidden() and win.act_select.isChecked()


def test_every_entry_of_the_selector_leads_somewhere(win, monkeypatch):
    called = []
    for name in ("run_ac_sweep_dialog", "run_dc_sweep_dialog", "run_noise_dialog", "run_parametric_sweep_dialog",
                 "run_monte_carlo_dialog", "run_temperature_sweep_dialog", "run_dc_op_dialog",
                 "add_current_probe_dialog", "add_differential_probe_dialog"):
        monkeypatch.setattr(win, name, lambda n=name: called.append(n))
    for title, entries in MODES.values():
        for text, what in entries or ():
            if isinstance(what, tuple) and what[0] == "action":
                win._on_selector_action(what[1])
            elif what != PROBE:
                assert kind_of(what) in SPECS, text
    assert len(called) == 9
    assert not win.graph.isHidden() and not win.logic_analyser.isHidden()


def test_a_generator_preset_is_placed_with_its_waveform(win):
    win.act_generator.trigger()
    win.palette._clicked(entry(win, "PULSE"))
    assert win.act_generator.isChecked() and win.scene.placing == K.V_SOURCE
    click_grid(win, (10, 8))
    assert win.circuit.components["V1"].params["waveform"] == "PULSE"
    win.act_select.trigger()
    win.act_repeat.trigger()
    click_grid(win, (18, 8))
    assert win.circuit.components["V2"].params["waveform"] == "PULSE"


def test_the_selector_lists_the_parts_of_the_design(win):
    assert win.palette.used.isHidden()
    win.circuit.add_component(K.BME280, (10, 10))
    win.circuit.add_component(K.RESISTOR, (30, 10))
    win.circuit.add_component(K.RESISTOR, (30, 20))
    shown = [win.palette.used.item(i).data(Qt.UserRole) for i in range(win.palette.used.count())]
    assert shown == [K.BME280, K.RESISTOR] and not win.palette.used.isHidden()


# ------------------------------------------------------------------ editing
def test_an_edit_of_many_parts_is_one_undo_step(win):
    for n in range(4):
        win.circuit.add_component(K.RESISTOR, (n * 6, n))
    win.scene.select_all()
    heard = []
    win.circuit.add_listener(lambda: heard.append(1))
    win.act_rotate.trigger()
    assert len(heard) == 1 and {c.rotation_deg for c in win.circuit.components.values()} == {90}
    win.undo()
    assert {c.rotation_deg for c in win.circuit.components.values()} == {0}
    win.scene.select_all()
    win.act_cut.trigger()
    assert not win.circuit.components
    win.undo()
    assert len(win.circuit.components) == 4
    win.act_paste.trigger()                     # through the command, as Ctrl+V does
    assert len(win.circuit.components) == 8
    win.act_duplicate.trigger()
    assert len(win.circuit.components) == 12


def test_an_edit_that_changes_nothing_leaves_no_undo_step():
    c = CircuitGraph()
    ref = c.add_component(K.RESISTOR, (0, 0))
    c.set_param(ref, "value", "2k")
    c.undo()
    steps, heard = len(c._undo), []
    c.add_listener(lambda: heard.append(1))
    with c.edit("nothing"):
        c.set_param(ref, "value", "3k")
        c.set_param(ref, "value", "1k")
    assert len(c._undo) == steps and c.can_redo and not heard
    c.redo()
    assert c.components[ref].params["value"] == "2k"


def test_an_error_inside_an_edit_can_be_undone():
    c = CircuitGraph()
    with pytest.raises(RuntimeError):
        with c.edit("broken"):
            c.add_component(K.RESISTOR, (0, 0))
            raise RuntimeError
    assert len(c.components) == 1
    c.undo()
    assert not c.components
    c.add_component(K.RESISTOR, (0, 0))         # notifications and undo work again
    assert c.can_undo


def test_later_edits_do_not_reach_the_undo_steps():
    c = CircuitGraph()
    ref = c.add_component(K.RESISTOR, (0, 0))
    c.move_components({ref: (5, 5)})
    c.components[ref].params["value"] = "changed in place"
    c.undo()
    assert c.components[ref].params["value"] == "1k" and c.components[ref].grid_pos == (0, 0)


def test_align(win):
    for n in range(3):
        win.circuit.add_component(K.RESISTOR, (n * 8, n * 3 + 1))
    win.scene.select_all()
    win.scene.align_selection("bottom")
    assert {c.grid_pos[1] for c in win.circuit.components.values()} == {7}
    win.undo()
    win.scene.select_all()
    win.scene.align_selection("left")
    assert {c.grid_pos[0] for c in win.circuit.components.values()} == {0}


def test_search_and_assign_properties(win):
    c = win.circuit
    refs = [c.add_component(K.RESISTOR, (n * 8, 0), params={"value": v}) for n, v in enumerate(("1k", "1000", "4.7k", "22"))]
    c.add_component(K.CAPACITOR, (0, 8))
    assert matching(c, "value", "equals", "1k") == refs[:2]
    assert set(matching(c, "value", "is greater than", "100")) == set(refs[:3])
    assert matching(c, "Reference", "begins with", "c") == ["C1"]
    tool = PropertyTool(win)
    tool.prop.setCurrentText("value")
    tool.condition.setCurrentText("equals")
    tool.wanted.setText("1k")
    tool.select()
    assert sorted(win.scene.selected_refs()) == refs[:2]
    tool.target.setCurrentText("value")
    tool.value.setText("nonsense?")
    before = c.to_dict()
    tool.assign()
    assert c.to_dict() == before and "Nothing changed" in tool.result.text()
    tool.value.setText("3.3k")
    tool.assign()
    assert [c.components[r].params["value"] for r in refs] == ["3.3k", "3.3k", "4.7k", "22"]
    c.undo()
    assert c.to_dict() == before
    assert assign(c, refs, "no_such_property", "1") == []


def test_find_component(win):
    for n in range(12):
        win.circuit.add_component(K.RESISTOR, (n * 8, 0))
    dlg = FindDialog(win.circuit, win)
    dlg.search.setText("r1")
    assert dlg.list.currentItem().data(Qt.UserRole) == "R1"       # the exact reference wins over R10 to R12
    dlg.search.setText("nothing like this")
    dlg._take()
    assert dlg.chosen is None


def test_keys_operate_switches_only_during_a_run(win):
    c = win.circuit
    switch, button = c.add_component(K.SWITCH, (0, 0)), c.add_component(K.PUSHBUTTON, (10, 0))
    win.view.setFocus()
    start = c.components[switch].params["closed"]
    QTest.keyClick(win.view, Qt.Key_1)
    assert c.components[switch].params["closed"] == start
    win.scene.set_interactive(True)
    QTest.keyClick(win.view, Qt.Key_1)
    assert c.components[switch].params["closed"] != start
    QTest.keyPress(win.view, Qt.Key_2)
    assert c.components[button].params["pressed"]
    QTest.keyRelease(win.view, Qt.Key_2)
    assert not c.components[button].params["pressed"]
    QTest.keyClick(win.view, Qt.Key_9)
    win.scene.set_interactive(False)


# ------------------------------------------------------------------ items that stay in the scene
def test_items_follow_their_parts_and_stay_when_nothing_changed(win):
    c = win.circuit
    a, b = c.add_component(K.RESISTOR, (0, 0)), c.add_component(K.RESISTOR, (10, 0))
    c.add_wire_path([(2, 0), (8, 0)])
    items = win.scene._items
    first, second = items[a], items[b]
    first.setSelected(True)
    c.move_components({b: (12, 4)})
    assert items[a] is first and items[b] is second and second.grid_position() == (12, 4)
    assert win.scene.selected_refs() == [a]
    c.rotate_component(a)
    assert items[a] is not first and items[a].rotation() == 90 and items[a].isSelected()
    c.undo()
    c.undo()
    assert items[b].grid_position() == (10, 0) and items[b].comp is c.components[b]
    drawn = [i for i in win.scene.items() if isinstance(i, ComponentItem)]
    assert len(drawn) == 2
    c.remove_component(a)
    assert a not in items and len([i for i in win.scene.items() if isinstance(i, ComponentItem)]) == 1


def test_junctions_and_connection_points(app):
    c = CircuitGraph()
    c.add_wire_path([(0, 0), (10, 0)])
    c.add_wire_path([(5, 0), (5, 6)])           # a tee on the inside of the first wire
    scene = CircuitScene(c)
    assert len(scene._junctions) == 1
    for point, expected in (((3, 0), True), ((5, 3), True), ((10, 0), True), ((11, 0), False), ((3, 1), False)):
        assert scene._connectable(point) is expected, point


def sheet(count):
    c = CircuitGraph()
    c._batch = True
    for n in range(count):
        x, y = n % 30 * 10, n // 30 * 6
        c.add_component(K.RESISTOR, (x, y))
        c.add_wire_path([(x + 2, y), (x + 8, y)])
    c._batch = False
    return c


def test_editing_a_large_sheet_stays_fast(app):
    """The time per part must not grow with the number of parts; it did, 3 s per edit with 1000 parts."""
    cost = {}
    for count in (150, 1200):
        c = sheet(count)
        scene = CircuitScene(c)
        best = 1e9
        for step in range(4):
            start = time.thread_time()
            c.move_components({"R1": (0, 40 + step)})
            best = min(best, time.thread_time() - start)
        assert scene._items["R1"].grid_position() == (0, 43)
        cost[count] = best
    assert cost[1200] < 24 * max(cost[150], 0.016), cost     # 8 times the parts, with room for the coarse clock
    assert cost[1200] < 1.0


# ------------------------------------------------------------------ look
@pytest.mark.parametrize("name", THEMES)
def test_texts_can_be_read_in_every_theme(name):
    theme = THEMES[name]
    for front, back, least in ((theme.text, theme.window, 7), (theme.text, theme.panel, 7), (theme.text, theme.raised, 7),
                               (theme.text, theme.highlight, 4.5), (theme.muted, theme.panel, 4), (theme.muted, theme.window, 4),
                               (theme.ink, theme.canvas_bg, 4.5), (theme.ink, theme.body, 4.5),
                               (theme.label, theme.canvas_bg, 4.5), (theme.probe, theme.canvas_bg, 4.5),
                               (theme.supply, theme.canvas_bg, 4.5), (theme.wire_idle, theme.canvas_bg, 4.5),
                               (theme.icon, theme.raised, 4.5)):
        assert contrast(front, back) >= least, (front, back)
    for color in ("#243b9b", "#111111", "#ffffff", "#ffff00"):
        assert contrast(readable(color, theme.canvas_bg), theme.canvas_bg) >= 4.5


def test_peripheral_parts_take_the_theme(win, app):
    ref = win.circuit.add_component(K.DS18B20, (10, 10))
    colors = {}
    for name in ("Modern Light", "Modern Dark"):
        win.set_theme(name)
        app.processEvents()
        item = win.scene._items[ref]
        spot = win.view.mapFromScene(item.mapToScene(item._rect.center() + QPointF(8, 12)))
        colors[name] = win.view.viewport().grab().toImage().pixelColor(spot).lightness()
    assert colors["Modern Light"] > 200 and colors["Modern Dark"] < 90


def test_every_icon_draws_something(app):
    for theme in THEMES.values():
        apply_canvas_palette(theme)
        for name in icon_names():
            image = tool_icon(name).pixmap(24, 24).toImage()
            assert any(image.pixelColor(x, y).alpha() > 100 for x in range(24) for y in range(24)), name
    apply_canvas_palette(THEMES["Modern Light"])


def test_the_old_theme_name_still_works(win):
    win.set_theme("Proteus Dark")
    assert win.current_theme == "Modern Dark" and win.theme_actions["Modern Dark"].isChecked()
    win.act_theme.trigger()
    assert win.current_theme == "Modern Light"
    with pytest.raises(ValueError):
        win.set_theme("no such theme")


def test_a_constant_voltage_is_drawn_as_a_line(win):
    t = [k * 1e-3 for k in range(200)]
    win.graph.show()
    win.graph.set_data(t, {"V": [1.7405627634882 + (k % 2) * 2e-14 for k in range(200)]})
    QApplication.processEvents()
    low, high = win.graph.plot.getViewBox().viewRange()[1]
    assert high - low > 1e-5
    win.graph.set_data(t, {"V": [1.0 + (k % 2) * 0.01 for k in range(200)]})
    QApplication.processEvents()
    low, high = win.graph.plot.getViewBox().viewRange()[1]
    assert 0.009 < high - low < 0.03


def test_the_message_button_counts_findings_but_not_free_controller_pins(win):
    win._check_in_background()
    assert win.messages_button.text() == "No messages"
    win.load_demo("ATmega328P LCD Thermometer (HD44780, DS18B20, HC-SR04)")
    win._check_in_background()
    assert "PB3" not in win.messages_button.toolTip()
    win.circuit.add_component(K.RESISTOR, (200, 200))
    win._check_in_background()
    assert "R" in win.messages_button.toolTip() and win.messages_button.text() != "No messages"


def test_every_sample_has_a_picture_and_opens(win, app):
    home = HomeDialog(win)
    while home._timer.isActive():
        app.processEvents()
    names = [home.gallery.item(i).text() for i in range(home.gallery.count())]
    assert len(names) == len(set(names)) == sum(len(group) for group in win.samples().values())
    assert all(win.sample_circuit(name) is not None for name in names)
    home.search.setText("stm32")
    assert [n for i, n in enumerate(names) if not home.gallery.item(i).isHidden()] == ["STM32 Source Debugging (RC oscillator)", "STM32F103 Blue Pill (LED, ADC, UART)"]
    home._leave(win.samples()["Basics"]["Op-Amp Amplifier"])
    home._open()
    assert win.project_name == "Op-Amp Amplifier"


def test_instruments_of_another_design_are_closed(win):
    win.load_demo("Signal Gen + RC Filter + Scope & Counter")
    win.scope.show()
    win.load_demo("Voltage Divider")
    assert win.scope.isHidden()


def test_grid_styles(win, app):
    for style in ("lines", "dots"):
        win.scene.set_grid_style(style)
        for scale in (0.1, 0.4, 1.0, 3.0):
            win.view.resetTransform()
            win.view.scale(scale, scale)
            assert not win.view.grab().isNull()
    assert canvas_scene.GRID == GRID


def test_reference_results_from_the_window(win, app, tmp_path):
    def wait():
        deadline = time.monotonic() + 60
        while win._reference_run.isRunning() or win.last_reference is None:
            app.processEvents()
            time.sleep(0.005)
            assert time.monotonic() < deadline
        title, win.last_reference = win.last_reference[0], None
        return title

    win.load_demo("Voltage Divider")
    win.act_save_reference.trigger()
    assert win._reference_run is None                       # nothing to store it in yet
    win.save_project(tmp_path / "divider.json")
    win.act_save_reference.trigger()
    assert wait() == "Reference saved"
    win.act_check_reference.trigger()
    assert wait() == "Same as the reference"
    win.circuit.set_param("R1", "value", "1.1k")
    win.act_check_reference.trigger()                       # the unsaved change is what is checked
    assert wait() == "Different from the reference"
    win.undo()
    win.save_project(tmp_path / "copy.json")                # Save As takes the reference along
    win.act_check_reference.trigger()
    assert wait() == "Same as the reference"


def test_a_message_of_the_check_leads_to_its_part_on_any_sheet(win, app):
    win.circuit.add_component(K.RESISTOR, (0, 0), ref="R1")
    win.circuit.add_component(K.GND, (0, 10))
    win.add_sheet("SECOND")
    win.circuit.add_component(K.RESISTOR, (40, 40), ref="R2")
    win.suppress_dialogs = False
    try:
        win.show_erc()
        dialog = win._messages_dialog
        assert dialog.isVisible() and not dialog.isModal()
        texts = [dialog.list.item(i).text() for i in range(dialog.list.count())]
        for ref, sheet in (("R1", 0), ("R2", 1)):
            dialog.list.itemClicked.emit(dialog.list.item(next(i for i, t in enumerate(texts) if t.startswith(f"{ref}."))))
            assert win.sheet_tabs.currentIndex() == sheet and win.scene.selected_refs() == [ref]
        dialog.close()
        assert win._messages_dialog is None
        win.show_erc(errors_only=True)          # warnings do not stop an analysis
        assert win._messages_dialog is None
    finally:
        win.suppress_dialogs = True


def test_a_new_servo_angle_is_drawn_but_a_run_keeps_its_own(win):
    ref = win.circuit.add_component(K.SERVO_MOTOR, (10, 10))
    item = win.scene._items[ref]
    win.circuit.set_param(ref, "angle_deg", "10")
    assert item.servo_angle == 10
    item.servo_angle = 55.0                                 # turned by the pulses of a run
    win.circuit.move_component(ref, (20, 10))
    assert item.servo_angle == 55


def test_the_home_page_goes_when_it_is_closed(win, app):
    from PySide6.QtCore import QEvent, QTimer
    for _ in range(3):
        QTimer.singleShot(50, lambda: win.findChildren(HomeDialog)[-1].reject())
        HomeDialog(win).run()
        app.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not win.findChildren(HomeDialog)
