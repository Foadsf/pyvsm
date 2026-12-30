"""Commands, menus, tool bars and modes of the main window. The order follows what users of circuit simulators know:
modes in a column on the left, the object selector beside it, the transport buttons at the lower left."""

from __future__ import annotations

from PySide6.QtCore import QSettings, QSize, QTimer, Qt
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (QApplication, QComboBox, QDoubleSpinBox, QFormLayout, QLabel, QMenu, QSlider,
                               QToolBar, QToolButton, QWidget, QWidgetAction)

from ..model import ComponentKind
from ..model.demos import DEMOS, FIRMWARE_DEMOS, INSTRUMENT_DEMOS, SHEET_DEMOS
from ..model.peripheral_demos import PERIPHERAL_DEMOS
from .canvas_scene import PROBE
from .icons import tool_icon
from .live_run import SPEEDS
from .palette_dock import MODES, kind_of
from .themes import OLD_NAMES, THEMES, apply_canvas_palette, qt_palette


def fill(menu: QMenu, *entries) -> QMenu:
    for entry in entries:
        if entry is None:
            menu.addSeparator()
        elif isinstance(entry, QMenu):
            menu.addMenu(entry)
        else:
            menu.addAction(entry)
    return menu


class LayoutMixin:
    """Part of `MainWindow`; it owns the QActions and everything that shows them."""

    def _act(self, text, slot, shortcut=None, checkable=False, icon=None, tip=None) -> QAction:
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        # `triggered` carries a bool, which commands with optional arguments would take for the first of them.
        a.triggered.connect(slot if checkable else lambda _checked=False: slot())
        if icon:
            self._icon_names[a] = icon
            a.setIcon(tool_icon(icon))
        keys = f" ({a.shortcut().toString()})" if shortcut else ""
        a.setToolTip((tip or text.rstrip(".")) + keys)
        self.addAction(a)
        return a

    def _build_actions(self) -> None:
        self._icon_names: dict[QAction, str] = {}
        act = self._act
        scene, view = self.scene, self.view
        # File
        self.act_home = act("Home and Samples...", self.show_home, "Ctrl+H", icon="home",
                            tip="Recent projects and sample circuits with pictures")
        self.act_new = act("New", self.new_project, "Ctrl+N", icon="new")
        self.act_open = act("Open...", self.open_dialog, "Ctrl+O", icon="open")
        self.act_save = act("Save", self.save_dialog, "Ctrl+S", icon="save")
        self.act_save_as = act("Save As...", lambda: self.save_dialog(True), "Ctrl+Shift+S")
        self.act_export = act("Export SPICE Netlist...", self.export_dialog, "Ctrl+E", icon="netlist")
        self.act_export_schematic = act("Export Schematic (SVG/PDF/PNG)...", self.export_schematic_dialog)
        self.act_export_dxf = act("Export Schematic DXF (2D CAD)...", self.export_dxf_dialog)
        self.act_diff_project = act("Compare With Project...", self.compare_project_dialog)
        self.act_project_notes = act("Project Engineering Notes...", self.edit_project_notes_dialog)
        self.act_import_kicad = act("Import KiCad Schematic (.kicad_sch)...", self.import_kicad_dialog)
        self.act_quit = act("Quit", self.close, "Ctrl+Q")
        # Edit
        self.act_undo = act("Undo", self.undo, "Ctrl+Z", icon="undo")
        self.act_redo = act("Redo", self.redo, "Ctrl+Y", icon="redo")
        self.act_cut = act("Cut", scene.cut_selection, "Ctrl+X", icon="cut")
        self.act_copy = act("Copy", scene.copy_selection, "Ctrl+C", icon="copy")
        self.act_paste = act("Paste", scene.paste_selection, "Ctrl+V", icon="paste")
        self.act_duplicate = act("Duplicate", scene.duplicate_selection, "Ctrl+D", icon="duplicate")
        self.act_select_all = act("Select All", scene.select_all, "Ctrl+A")
        self._build_package_actions()
        self.act_rotate = act("Rotate", scene.rotate_selection, "R", icon="rotate")
        self.act_mirror_x = act("Mirror Horizontal", lambda: scene.mirror_selection("x"), "X", icon="mirror_x")
        self.act_mirror_y = act("Mirror Vertical", lambda: scene.mirror_selection("y"), "Y", icon="mirror_y")
        self.act_delete = act("Delete", scene.delete_selection, "Delete", icon="delete")
        self.act_repeat = act("Place Again", self.repeat_placement, "Ctrl+Space",
                              tip="Place another one of the part that was placed last")
        self.act_find = act("Find Component...", self.find_component_dialog, "Ctrl+F", icon="find")
        self.act_align = [act(f"Align {edge.capitalize()}", lambda _=False, e=edge: scene.align_selection(e))
                          for edge in ("left", "right", "top", "bottom")]
        self.act_property_tool = act("Search and Assign Properties...", self.show_property_tool, "Ctrl+Shift+F",
                                     icon="properties",
                                     tip="Select parts by a property, and change a value in all of them at once")
        self.act_add_note = act("Add Text Note...", self.add_text_note_dialog)
        self.act_sheet_info = act("Sheet Title Block Properties...", self.edit_sheet_info_dialog)
        self.act_new_sheet = act("New Sheet", lambda: self.add_sheet())
        # Library
        self.act_pick_device = act("Pick Devices...", self.open_pick_device_dialog, "Ctrl+P", icon="pick")
        self.act_lib_manager = act("Device Library Manager...", self.show_library_manager, "Ctrl+Shift+L", icon="library")
        self.act_plugin_manager = act("Plugin Manager (SDK)...", self.show_plugin_manager)
        self.act_bom = act("Bill of Materials / Explorer...", self.show_bom_explorer, "Ctrl+B", icon="bom")
        # View
        self.act_zoom_in = act("Zoom In", view.zoom_in, "F6", icon="zoom_in")
        self.act_zoom_out = act("Zoom Out", view.zoom_out, "F7", icon="zoom_out")
        self.act_fit = act("Fit Sheet", view.fit_all, "F8", icon="fit")
        self.act_zoom_area = act("Zoom to Area", view.begin_zoom_area, "Z", icon="zoom_area")
        self.act_center = act("Center at Cursor", view.center_on_cursor, "F5", icon="center")
        self.act_grid = act("Show Grid", scene.set_show_grid, "G", True, icon="grid")
        self.act_grid.setChecked(True)
        self.act_grid_lines = act("Grid as Lines", lambda on: scene.set_grid_style("lines" if on else "dots"), None, True)
        self.act_op_labels = act("Show Operating Point Labels", scene.set_show_op_annotations, None, True)
        self.act_flow_arrows = act("Show Current Flow Arrows", scene.set_show_current_arrows, None, True)
        self.act_flow_arrows.setChecked(True)
        self.act_title_block = act("Show Title Block and Sheet Frame", scene.set_show_title_block, None, True)
        self.act_theme = act("Light / Dark", self.toggle_theme, "Ctrl+T", icon="theme")
        # Run
        self.act_play = act("Run", self.play, "F12", icon="run", tip="Run the simulation")
        self.act_step = act("Step", self.step, "F10", icon="step")
        self.act_pause = act("Pause", self.pause, "Shift+F12", icon="pause")
        self.act_stop = act("Stop", self.stop, "Ctrl+F12", icon="stop")
        self.act_capture = act("Capture", self.capture, "Shift+F10", icon="capture",
                               tip="Compute the given time span as one batch, then replay it")
        self.act_gdb = act("Port for GDB or LLDB", self.set_gdb, None, True,
                           tip="Let another debugger on this computer control the controllers of the circuit")
        self.act_check = act("Check Circuit (ERC)", self.show_erc, icon="check")
        self.act_export_erc = act("Export ERC Report (.erc)...", self.export_erc_dialog)
        self.act_sim_log = act("View Simulation Log...", self.show_simulation_log, "Ctrl+L")
        self.act_dc_op = act("DC Operating Point (.op)...", self.run_dc_op_dialog)
        self.act_tf = act("Transfer Function (.tf Gain / Rin / Rout)...", self.run_transfer_function_dialog)
        self.act_ac_sweep = act("AC Frequency Sweep (Bode)...", self.run_ac_sweep_dialog)
        self.act_dc_sweep = act("DC Transfer Sweep...", self.run_dc_sweep_dialog)
        self.act_noise = act("Spectral Noise Analysis...", self.run_noise_dialog)
        self.act_solver = act("Simulation Options...", self.edit_solver_dialog, tip="Accuracy, temperature and method of the solver")
        self.act_param_sweep = act("Parametric Sweep...", self.run_parametric_sweep_dialog)
        self.act_monte_carlo = act("Monte Carlo Tolerance...", self.run_monte_carlo_dialog)
        self.act_temp_sweep = act("Temperature Sweep (.temp)...", self.run_temperature_sweep_dialog)
        self.act_current_probe = act("Add current probe...", self.add_current_probe_dialog)
        self.act_differential_probe = act("Add differential voltage probe...", self.add_differential_probe_dialog)
        self.act_save_reference = act("Save Results as Reference", lambda: self.run_reference(True),
                                      tip="Store the results in the project, to compare later versions with them")
        self.act_check_reference = act("Check Against Reference", lambda: self.run_reference(False), "Ctrl+R",
                                       tip="Simulate again and report every result that has changed")
        self.act_pic_firmware = act("PIC12F629 circuit transient...", self.open_pic_firmware)
        self.act_mcu_backends = act("AVR / PIC18 firmware debugger...", self.open_mcu_backends)
        self.act_shortcuts = act("Keyboard Shortcuts...", self.show_shortcuts_dialog, "F1")
        self.act_setup = act("About ngspice setup...", self.show_install_help)
        self._build_modes()
        self._build_sheet_actions()
        self.mode_actions = (*self.mode_actions[:3], self.act_bus, self.act_subsheet, *self.mode_actions[3:])
        self._build_menus()
        self._build_tool_bars()
        self._build_drawing()

    # ----------------------------------------------------------------- modes
    def _build_modes(self) -> None:
        act = self._act
        self.act_select = act("Select", self.select_mode, "Esc", True, "select", "Selection mode")
        self.act_device = act("Devices", self.pick_device, "P", True, "device", "Component mode")
        self.act_label = act("Net Label", lambda: self._on_palette(ComponentKind.NET_LABEL), "L", True, "label",
                             "Label mode: nets with the same name are connected")
        self.act_text = act("Text", self._text_mode, None, True, "text", "Add a text note")
        self.act_terminal = act("Terminals", lambda: self.enter_mode("terminal"), "T", True, "terminal",
                                "Terminals mode: ground, power, net labels, logic levels")
        self.act_graph_mode = act("Graphs", lambda: self.enter_mode("graph"), None, True, "graph",
                                  "Graph mode: calculate a transient, Bode, sweep or noise graph")
        self.act_generator = act("Generators", lambda: self.enter_mode("generator"), None, True, "generator",
                                 "Generator mode: DC, sine, pulse, clock and pattern sources")
        self.act_probe = act("Probes", lambda: self._on_palette(PROBE), "V", True, "probe",
                             "Probe mode: click a wire to measure its voltage")
        self.act_instrument = act("Instruments", lambda: self.enter_mode("instrument"), "I", True, "instrument",
                                  "Virtual instruments mode")
        self.act_ground = act("Ground terminal", lambda: self._on_palette(ComponentKind.GND), None, True, "ground")
        self.mode_actions = (self.act_select, self.act_device, self.act_label, self.act_text, self.act_terminal,
                             self.act_graph_mode, self.act_generator, self.act_probe, self.act_instrument)
        self._mode_action = {"device": self.act_device, "terminal": self.act_terminal, "graph": self.act_graph_mode,
                             "generator": self.act_generator, "probe": self.act_probe, "instrument": self.act_instrument}
        self.act_select.setChecked(True)

    def _check_mode(self, action: QAction) -> None:
        for other in self.mode_actions:
            other.setChecked(other is action)

    def enter_mode(self, mode: str) -> None:
        """Show the objects of a mode in the selector; one of them is chosen next."""
        self.scene.begin_placement(None)
        self.palette.clear_selection()
        self.palette.set_mode(mode)
        self.palette.show()
        self._check_mode(self._mode_action[mode])
        self._set_hint(self.palette.hint.text())

    def _text_mode(self) -> None:
        self._check_mode(self.act_text)
        self.add_text_note_dialog()
        self.select_mode()

    def _on_palette(self, what, params: dict | None = None) -> None:
        listed = MODES[self.palette.mode][1] or ()
        kind = kind_of(what)
        if what == PROBE:
            mode = "probe"
        elif self.palette.mode != "device" and any(kind_of(entry) == kind for _text, entry in listed):
            mode = self.palette.mode
        else:
            mode = "device"
        if what == PROBE or mode == "device":
            self.palette.set_mode(mode)
        self._check_mode(self.act_label if kind == ComponentKind.NET_LABEL and mode == "device"
                         else self._mode_action[mode])
        self.scene.begin_placement(what, params)
        self.view.setFocus()

    def _on_selector_action(self, name: str) -> None:
        slot = {"graph": self._show_graph, "digital": self._show_logic, "ac": self.run_ac_sweep_dialog,
                "dc": self.run_dc_sweep_dialog, "noise": self.run_noise_dialog,
                "parametric": self.run_parametric_sweep_dialog, "monte_carlo": self.run_monte_carlo_dialog,
                "temperature": self.run_temperature_sweep_dialog, "op": self.run_dc_op_dialog,
                "current_probe": self.add_current_probe_dialog,
                "differential_probe": self.add_differential_probe_dialog}[name]
        slot()

    def _show_graph(self) -> None:
        self.graph.show()
        self.graph.raise_()

    def _show_logic(self) -> None:
        self.logic_analyser.show()
        self.logic_analyser.raise_()

    def select_mode(self) -> None:
        self.scene.begin_placement(None)
        self.palette.clear_selection()
        self.palette.set_mode("device")
        self._check_mode(self.act_select)
        self.view.setFocus()
        self._set_hint("Select / move. Click a pin to wire; double-click a device for properties.")

    def pick_device(self) -> None:
        self.select_mode()
        self._check_mode(self.act_device)
        self.palette.show()
        self.palette.search.setFocus()
        self.palette.search.selectAll()

    def repeat_placement(self) -> None:
        if self.scene.last_placed is not None:
            self._on_palette(*self.scene.last_placed)

    # ----------------------------------------------------------------- menus
    def _build_menus(self) -> None:
        mb = self.menuBar()
        m = fill(mb.addMenu("&File"), self.act_home, self.act_new, self.act_open, self.act_import_kicad, self.act_save,
                 self.act_save_as, None, self.act_export, self.act_export_schematic, self.act_export_dxf, None,
                 self.act_diff_project, self.act_project_notes)
        self.recent_menu = m.addMenu("Recent Projects")
        self._load_recent_projects()
        fill(m, None, self.act_quit)
        align = fill(QMenu("Align", self), *self.act_align)
        fill(mb.addMenu("&Edit"), self.act_undo, self.act_redo, None, self.act_cut, self.act_copy, self.act_paste,
             self.act_duplicate, self.act_delete, self.act_select_all, self.act_group, self.act_ungroup, None, self.act_find, self.act_property_tool, None,
             self.act_rotate, self.act_mirror_x, self.act_mirror_y, align, None, self.act_repeat, self.act_numbered)
        m = fill(mb.addMenu("&View"), self.act_zoom_in, self.act_zoom_out, self.act_fit, self.act_zoom_area,
                 self.act_center, None, self.act_grid, self.act_grid_lines, self.act_op_labels, self.act_flow_arrows,
                 self.act_title_block, None)
        theme_menu = m.addMenu("Theme")
        group = QActionGroup(self)
        self.theme_actions: dict[str, QAction] = {}
        for name in THEMES:
            made = theme_menu.addAction(name)
            made.setCheckable(True)
            made.setChecked(name == self.current_theme)
            made.triggered.connect(lambda _=False, n=name: self.set_theme(n))
            group.addAction(made)
            self.theme_actions[name] = made
        fill(theme_menu, None, self.act_theme)
        panels = m.addMenu("Panels")
        for dock in (self.palette, self.inspector, self.graph, self.scope, self.siggen, self.counter,
                     self.logic_analyser, self.protocol_debugger, self.can_analyzer, self.terminal, self.debugger,
                     self.script_console):
            panels.addAction(dock.toggleViewAction())
        fill(mb.addMenu("&Design"), self.act_new_sheet, self.act_child, self.act_parent, self.act_sheet_parameters, self.act_annotate, self.act_sheet_info, self.act_add_note, None, self.act_check,
             self.act_export_erc, None, self.act_bom)
        fill(mb.addMenu("&Graph"), self.act_dc_op, self.act_tf, None, self.act_ac_sweep, self.act_dc_sweep,
             self.act_noise, None, self.act_param_sweep, self.act_monte_carlo, self.act_temp_sweep, None,
             self.act_solver, None, self.act_current_probe, self.act_differential_probe, None, self.act_save_reference,
             self.act_check_reference)
        fill(mb.addMenu("De&bug"), self.act_play, self.act_step, self.act_pause, self.act_stop, None, self.act_capture,
             None, self.debugger.toggleViewAction(), self.act_gdb, self.act_pic_firmware, self.act_mcu_backends, None, self.act_sim_log)
        fill(mb.addMenu("&Library"), self.act_pick_device, self.act_lib_manager, self.act_plugin_manager)
        self._sample_menu(mb.addMenu("&Samples"))
        fill(mb.addMenu("&Help"), self.act_shortcuts, self.act_setup)

    def _sample_menu(self, menu: QMenu) -> QMenu:
        fill(menu, self.act_home, None)
        for title, loaders in self.samples().items():
            part = menu.addMenu(title)
            for name, load in loaders.items():
                part.addAction(name.replace("&", "&&")).triggered.connect(lambda _=False, run=load: run())
        return menu

    def samples(self) -> dict[str, dict]:
        """Sample circuits by group: name -> function that opens it."""
        from ..model.pdf_mwes import PDF_MWES

        def demos(names):
            return {name: (lambda n=name: self.load_demo(n)) for name in names}
        controllers = {f"{kind.value} firmware + LED": (lambda k=kind: self.load_mcu_demo(k)) for kind in
                       (ComponentKind.PIC12F629, ComponentKind.ATMEGA328P, ComponentKind.PIC18F452)}
        controllers["CHC-102WR HMI Thermal Controller (ATmega328P)"] = self.load_chc102_demo
        controllers["CHA-102WR Status & I/O Controller (ATmega328P)"] = self.load_cha102_demo
        return {"Basics": demos((*DEMOS, *INSTRUMENT_DEMOS)),
                "Buses and subcircuits": demos(SHEET_DEMOS),
                "Controllers with sensors and displays": demos(PERIPHERAL_DEMOS),
                "Source debugging": demos(FIRMWARE_DEMOS), "Firmware boards": controllers,
                "Textbook circuits": {name: (lambda n=name: self.load_pdf_mwe(n)) for name in PDF_MWES}}

    def show_sheet_menu(self, position, point, wire_id) -> None:
        """Context menu of the empty sheet or of a wire at grid `point`."""
        if wire_id in self.circuit.buses:
            self.show_bus_menu(position, point, wire_id)
            return
        menu = QMenu(self)
        if wire_id is not None:
            menu.addAction("Measure Voltage Here").triggered.connect(lambda: self.circuit.add_probe(point))
            menu.addAction("Delete Wire").triggered.connect(lambda: self.circuit.remove_wire(wire_id))
            menu.addSeparator()
        place = menu.addMenu("Place")
        fill(place, self.act_pick_device, self.act_label, self.act_add_note, None)
        for mode in ("terminal", "generator", "probe", "instrument"):
            title, entries = MODES[mode]
            part = place.addMenu(title.capitalize())
            for text, what in entries:
                part.addAction(text).triggered.connect(lambda _=False, w=what, m=mode: self._place_from_menu(m, w))
        fill(menu, self.act_paste, self.act_select_all, None, self.act_fit, self.act_zoom_area, self.act_grid, None,
             self.act_check, self.act_sheet_info)
        menu.exec(position)

    def _place_from_menu(self, mode: str, what) -> None:
        self.palette.set_mode(mode)
        self.palette._emit(what)

    # ------------------------------------------------------------- tool bars
    def _bar(self, title: str, name: str, area, size: int, actions, style=Qt.ToolButtonIconOnly) -> QToolBar:
        bar = QToolBar(title)
        bar.setObjectName(name)
        bar.setMovable(False)
        bar.setIconSize(QSize(size, size))
        bar.setToolButtonStyle(style)
        for a in actions:
            bar.addSeparator() if a is None else bar.addAction(a)
        self.addToolBar(area, bar)
        return bar

    def _build_tool_bars(self) -> None:
        self._bar("File and editing", "EditToolbar", Qt.TopToolBarArea, 20, (
            self.act_home, self.act_new, self.act_open, self.act_save, None,
            self.act_undo, self.act_redo, self.act_cut, self.act_copy, self.act_paste, None,
            self.act_rotate, self.act_mirror_x, self.act_mirror_y, self.act_delete, None,
            self.act_zoom_in, self.act_zoom_out, self.act_fit, self.act_zoom_area, self.act_center, self.act_grid, None,
            self.act_pick_device, self.act_find, self.act_property_tool, None,
            self.act_check, self.act_bom, self.act_export, None, self.act_theme))
        self._bar("Schematic modes", "ModesToolbar", Qt.LeftToolBarArea, 24, (
            *self.mode_actions[:6], None, *self.mode_actions[6:]))
        bar = self._bar("Simulation controls", "SimToolbar", Qt.BottomToolBarArea, 20,
                        (self.act_play, self.act_step, self.act_pause, self.act_stop))
        for action, name in ((self.act_play, "runButton"), (self.act_step, "stepButton"),
                             (self.act_pause, "pauseButton"), (self.act_stop, "stopButton")):
            made = bar.widgetForAction(action)
            made.setObjectName(name)
            made.style().unpolish(made)         # the style sheet names them, so it has to look again
            made.style().polish(made)
        self.speed_box = QComboBox()
        self.speed_box.setObjectName("simulationSpeed")
        self.speed_box.setAccessibleName("Simulation speed")
        self.speed_box.setToolTip("Simulated time per second of real time")
        for text, factor in SPEEDS:
            self.speed_box.addItem(text, factor)
        self.speed_box.setCurrentIndex([factor for _text, factor in SPEEDS].index(1.0))
        self.speed_box.currentIndexChanged.connect(lambda _i: self.live.set_speed(self.speed_box.currentData()))
        bar.addSeparator()
        bar.addWidget(self.speed_box)
        bar.addSeparator()
        bar.addAction(self.act_capture)
        button = bar.widgetForAction(self.act_capture)
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        button.setPopupMode(QToolButton.MenuButtonPopup)
        button.setMenu(self._capture_menu())
        # Capture timeline: replays a finished batch capture on the schematic (wire colours,
        # LED glow, probe readouts), so blinking LEDs and toggling nets are visible.
        # Bound to `toggled`, not `triggered`: keyboard and UI Automation toggles of a
        # checkable tool button change its state without emitting `triggered`.
        self.act_animate = QAction("Animate", self)
        self.act_animate.setCheckable(True)
        self.act_animate.toggled.connect(self.toggle_animation)
        self.addAction(self.act_animate)
        self._icon_names[self.act_animate] = "replay"
        self.act_animate.setIcon(tool_icon("replay"))
        self.act_animate.setToolTip("Replay the completed capture on the schematic")
        bar.addAction(self.act_animate)
        self.timeline = QSlider(Qt.Horizontal)
        self.timeline.setObjectName("captureTimeline")
        self.timeline.setMinimumWidth(240)
        self.timeline.setToolTip("Capture instant shown on the schematic")
        self.timeline.setAccessibleName("Capture timeline")
        self.timeline.valueChanged.connect(self._show_instant)
        self.timeline_label = QLabel("t = --")
        self.timeline_label.setObjectName("captureTimelineLabel")
        self.timeline_label.setMinimumWidth(110)
        self._timeline_parts = (self.act_animate, bar.addWidget(self.timeline), bar.addWidget(self.timeline_label))
        self._animation = QTimer(self)
        self._animation.setInterval(30)
        self._animation.timeout.connect(self._animate_tick)
        self._reset_timeline()

    def _capture_menu(self) -> QMenu:
        """Time span and step of a batch capture; they are needed seldom, so they wait behind its arrow."""
        def box(name, decimals, low, high, value, suffix, tip):
            made = QDoubleSpinBox()
            made.setObjectName(name)
            made.setDecimals(decimals)
            made.setRange(low, high)
            made.setValue(value)
            made.setSuffix(suffix)
            made.setToolTip(tip)
            made.valueChanged.connect(self._capture_options_changed)
            return made
        self.capture_duration = box("captureDurationMs", 3, .001, 60000, 150, " ms",
                                    "Full native transient duration; firmware captures are limited to 2000 ms")
        self.capture_step = box("captureStepUs", 3, .001, 1000000, 1000, " us",
                                "Maximum native transient step / firmware coupling interval")
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("Time span", self.capture_duration)
        form.addRow("Largest step", self.capture_step)
        menu = QMenu(self)
        holder = QWidgetAction(menu)
        holder.setDefaultWidget(page)
        menu.addAction(holder)
        return menu

    def _show_timeline(self, on: bool) -> None:
        for part in self._timeline_parts:
            part.setVisible(on)

    # ---------------------------------------------------------------- themes
    def _dress(self, name: str) -> None:
        """Colours of the application and this window. Costs little before there are widgets and a lot after."""
        self.current_theme = name
        apply_canvas_palette(THEMES[name])
        app = QApplication.instance()
        if app.style().name().lower() != "fusion":
            app.setStyle("Fusion")      # the one style that takes all its colours from the palette
        app.setPalette(qt_palette(THEMES[name]))
        self.setStyleSheet(THEMES[name].stylesheet)

    def set_theme(self, name: str) -> None:
        name = OLD_NAMES.get(name, name)
        if name not in THEMES:
            raise ValueError(f"unknown theme {name!r}")
        theme = THEMES[name]
        self._dress(name)
        self.scene.set_theme_colors(theme.canvas_bg, theme.grid_color)
        for action, icon in self._icon_names.items():
            action.setIcon(tool_icon(icon))
        self.palette.overview.update()
        for made in (self.palette.list, self.palette.used, self.palette.others):
            made.viewport().update()
        for plot in (self.graph, self.scope):
            if hasattr(plot, "set_theme"):
                plot.set_theme(theme)
        self._show_messages()
        self.theme_actions[name].setChecked(True)
        if self._keep_preferences:
            QSettings("PyVSM", "PyVSMWorkbench").setValue("theme", name)

    def toggle_theme(self) -> None:
        self.set_theme("Modern Light" if THEMES[self.current_theme].dark else "Modern Dark")

    def restore_preferences(self) -> None:
        """Called by the program, not by tests: use the theme and the recent projects of last time, and keep new ones."""
        saved = str(QSettings("PyVSM", "PyVSMWorkbench").value("theme", ""))
        self._keep_preferences = True
        self._load_recent_projects()
        self.restore_shortcuts()
        name = OLD_NAMES.get(saved, saved)
        if name in THEMES and name != self.current_theme:
            self.set_theme(name)
