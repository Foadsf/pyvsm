"""Main window: menus, toolbars, docks, simulation controller and the missing-ngspice dialog."""

from __future__ import annotations

import bisect
import sys
import time
from pathlib import Path

from PySide6.QtCore import QSettings, QSize, QTimer, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QDoubleSpinBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
                               QMainWindow, QMessageBox, QPushButton, QSlider, QStyle, QTabBar,
                               QToolBar, QVBoxLayout, QWidget)

from .. import __version__
from ..engine import (SimulationCoordinator, SimulationEngine, SimulationError, best_engine,
                      run_monte_carlo, run_parametric_sweep, run_temperature_sweep)
from ..model import (LOGIC_ANALYSER_CHANNELS, MCU_KINDS, CircuitGraph, ComponentKind, format_si,
                     load_project, parse_spice_value, save_project)
from ..model.demos import DEMOS, INSTRUMENT_DEMOS
from ..model.kicad_import import load_kicad_schematic
from ..netlist import NetlistCompiler
from .can_dock import CanAnalyzerDock
from .canvas_scene import PROBE, CircuitScene
from .canvas_view import CircuitView
from .counter_dock import CounterTimerDock
from .dialogs import (ACSweepDialog, BomExplorerDialog, DCSweepDialog, KeyboardShortcutsDialog,
                      LibraryManagerDialog, MonteCarloDialog, NoiseDialog, OperatingPointDialog,
                      ParametricSweepDialog, PickDeviceDialog, PluginManagerDialog, SheetInfoDialog,
                      SimulationLogDialog, TemperatureSweepDialog)
from .debugger_dock import DebuggerDock
from .graph_dock import GraphDock
from .inspector_dock import PropertyInspectorDock
from .logic_analyser import LogicAnalyserDock
from .oscilloscope import CHANNELS as SCOPE_CHANNELS, OscilloscopeDock
from .protocol_dock import ProtocolDebuggerDock
from .script_dock import ScriptingConsoleDock
from .siggen_dock import SignalGeneratorDock
from .terminal_dock import VirtualTerminalDock
from .themes import LIGHT_QSS, THEMES, apply_canvas_palette
from .palette_dock import PaletteDock, edit_component
from .icons import tool_icon

SLICE_DT = 1e-3        # simulated seconds per slice
TICK_MS = 30           # wall-clock pause between slices while playing
STYLE = LIGHT_QSS


def install_instructions() -> str:
    common = "After installing, restart PyVSM. You can also point NGSPICE_EXE / NGSPICE_LIBRARY_PATH at your copy.\n"
    if sys.platform == "win32":
        return ("Windows:\n  - Download ngspice (shared library build) from https://ngspice.sourceforge.io/download.html\n"
                "    and unzip it, then add its bin folder to PATH, or\n  - scoop install ngspice  /  choco install ngspice\n"
                "  - KiCad and Qucs-S already bundle ngspice and are detected automatically.\n\n" + common)
    if sys.platform == "darwin":
        return "macOS:\n  brew install ngspice\n\n" + common
    return "Linux:\n  Debian/Ubuntu: sudo apt install ngspice libngspice0-dev\n  Fedora: sudo dnf install ngspice\n\n" + common


class MainWindow(QMainWindow):
    def __init__(self, engine: SimulationEngine | None = None, circuit: CircuitGraph | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"PyVSM {__version__}")
        self.resize(1400, 900)
        self.setStyleSheet(STYLE)
        self.circuit = circuit if circuit is not None else DEMOS["Voltage Divider"]()
        self._saved_snapshot = self.circuit.to_dict()
        self.project_name = "Untitled" if circuit is not None else "Voltage Divider"
        self.engine = engine if engine is not None else best_engine()
        self.compiler = NetlistCompiler()
        self.coordinator = SimulationCoordinator(self.engine) if self.engine else None
        self.project_path: Path | None = None
        self.sim_state = "stopped"          # stopped | running | paused
        self.suppress_dialogs = False       # tests set this to avoid modal boxes
        self._capture_worker = None
        self._live_mcu = None
        self._close_after_capture = False
        self.last_capture = None

        self.scene = CircuitScene(self.circuit)
        self.view = CircuitView(self.scene)
        sheet = QWidget()
        layout = QVBoxLayout(sheet)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._sheets: list[tuple[str, dict]] = [("ROOT SHEET 1", self.circuit.to_dict())]
        self._active_sheet_idx = 0
        sheet_bar = QHBoxLayout()
        sheet_bar.setContentsMargins(2, 2, 4, 2)
        sheet_bar.setSpacing(4)
        self.sheet_tabs = QTabBar()
        self.sheet_tabs.setObjectName("sheetTabs")
        self.sheet_tabs.setExpanding(False)
        self.sheet_tabs.setUsesScrollButtons(False)
        self.sheet_tabs.addTab("ROOT SHEET 1")
        self.sheet_tabs.currentChanged.connect(self._switch_sheet)
        self.add_sheet_btn = QPushButton("+ Sheet")
        self.add_sheet_btn.setObjectName("addSheetBtn")
        self.add_sheet_btn.clicked.connect(lambda: self.add_sheet())
        self.sheet_header = QLabel("ROOT SHEET 1    /    Voltage Divider")
        self.sheet_header.setObjectName("SheetHeader")
        sheet_bar.addWidget(self.sheet_tabs)
        sheet_bar.addWidget(self.add_sheet_btn)
        sheet_bar.addWidget(self.sheet_header, 1)
        layout.addLayout(sheet_bar)
        layout.addWidget(self.view)
        self.setCentralWidget(sheet)
        self.palette = PaletteDock(self, self.view)
        self.graph = GraphDock(self)
        self.scope = OscilloscopeDock(self)
        self.logic_analyser = LogicAnalyserDock(self)
        self.terminal = VirtualTerminalDock(self)
        self.debugger = DebuggerDock(self)
        self.inspector = PropertyInspectorDock(self)
        self.siggen = SignalGeneratorDock(self)
        self.counter = CounterTimerDock(self)
        self.protocol_debugger = ProtocolDebuggerDock(self)
        self.can_analyzer = CanAnalyzerDock(self)
        self.script_console = ScriptingConsoleDock(self)
        self.script_console.set_namespace_provider(self._script_namespace)
        self.current_theme = "Modern Light"
        self._recent_files: list[str] = []
        self.project_notes: str = ""
        self.addDockWidget(Qt.LeftDockWidgetArea, self.palette)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.graph)
        self.addDockWidget(Qt.RightDockWidgetArea, self.scope)
        self.addDockWidget(Qt.RightDockWidgetArea, self.inspector)
        self.addDockWidget(Qt.RightDockWidgetArea, self.siggen)
        self.addDockWidget(Qt.RightDockWidgetArea, self.debugger)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.logic_analyser)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.terminal)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.counter)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.protocol_debugger)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.can_analyzer)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.script_console)
        self.tabifyDockWidget(self.graph, self.logic_analyser)
        self.tabifyDockWidget(self.graph, self.terminal)
        self.tabifyDockWidget(self.graph, self.counter)
        self.tabifyDockWidget(self.graph, self.protocol_debugger)
        self.tabifyDockWidget(self.graph, self.can_analyzer)
        self.tabifyDockWidget(self.graph, self.script_console)
        self.tabifyDockWidget(self.scope, self.inspector)
        self.tabifyDockWidget(self.scope, self.siggen)
        self.tabifyDockWidget(self.scope, self.debugger)
        self.graph.raise_()
        self.scope.hide()
        self.inspector.hide()
        self.siggen.hide()
        self.debugger.hide()
        self.logic_analyser.hide()
        self.terminal.hide()
        self.counter.hide()
        self.protocol_debugger.hide()
        self.can_analyzer.hide()
        self.script_console.hide()
        self.setCorner(Qt.BottomLeftCorner, Qt.LeftDockWidgetArea)
        self.graph.ac_sweep_requested.connect(self.run_ac_sweep_dialog)
        self.graph.dc_sweep_requested.connect(self.run_dc_sweep_dialog)
        self.graph.noise_requested.connect(self.run_noise_dialog)
        self.graph.parametric_requested.connect(self.run_parametric_sweep_dialog)
        self.graph.monte_carlo_requested.connect(self.run_monte_carlo_dialog)
        self.graph.temp_sweep_requested.connect(self.run_temperature_sweep_dialog)
        self.graph.tf_requested.connect(self.run_transfer_function_dialog)
        self.terminal.tx_submitted.connect(self._on_terminal_tx)
        self.debugger.step_requested.connect(self._step_live_mcu_dt)
        self.debugger.reset_requested.connect(self._reset_live_mcu)
        self.siggen.bind_circuit(self.circuit)
        self.palette.kind_selected.connect(self._on_palette)
        self.scene.status_message.connect(self._set_hint)
        self.scene.edit_properties_requested.connect(lambda ref: edit_component(self.circuit, ref, self))
        self.scene.placement_finished.connect(self.select_mode)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self.sim_label = QLabel("STOPPED")
        self.selection_label = QLabel("0 selected")
        self.scene.selection_refs_changed.connect(self._on_selection_changed)
        self.statusBar().addPermanentWidget(self.selection_label)
        self.engine_label = QLabel("")
        self.cursor_label = QLabel("X 0  Y 0  |  100%")
        self.statusBar().addPermanentWidget(self.cursor_label)
        self.statusBar().addPermanentWidget(self.engine_label)
        self.statusBar().addPermanentWidget(self.sim_label)
        self._build_actions()
        self._sync_capture_controls()
        self.view.cursor_moved.connect(self._cursor_metrics)
        self.view.viewport_changed.connect(self._cursor_metrics)
        self._update_engine_label()
        self.circuit.add_listener(self._on_circuit_changed)
        self._update_actions()
        self._update_title()
        self.resizeDocks([self.palette], [230], Qt.Horizontal)
        self.resizeDocks([self.graph], [245], Qt.Vertical)
        QTimer.singleShot(0, self.view.fit_all)
        self._set_hint("Ready. F12 runs; select a device to place; click a pin to wire.")

    # --------------------------------------------------------------- actions
    def _act(self, text, slot, shortcut=None, checkable=False) -> QAction:
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.setCheckable(checkable)
        a.triggered.connect(slot)
        self.addAction(a)
        return a

    def _build_actions(self) -> None:
        self.act_new = self._act("New", self.new_project, "Ctrl+N")
        self.act_open = self._act("Open...", self.open_dialog, "Ctrl+O")
        self.act_save = self._act("Save", self.save_dialog, "Ctrl+S")
        self.act_save_as = self._act("Save As...", lambda: self.save_dialog(True), "Ctrl+Shift+S")
        self.act_export = self._act("Export SPICE Netlist...", self.export_dialog, "Ctrl+E")
        self.act_export_schematic = self._act("Export Schematic (SVG/PDF/PNG)...", self.export_schematic_dialog)
        self.act_export_dxf = self._act("Export Schematic DXF (2D CAD)...", self.export_dxf_dialog)
        self.act_diff_project = self._act("Compare With Project...", self.compare_project_dialog)
        self.act_project_notes = self._act("Project Engineering Notes...", self.edit_project_notes_dialog)
        self.act_import_kicad = self._act("Import KiCad Schematic (.kicad_sch)...", self.import_kicad_dialog)
        self.act_quit = self._act("Quit", self.close, "Ctrl+Q")
        self.act_undo = self._act("Undo", self.undo, "Ctrl+Z")
        self.act_redo = self._act("Redo", self.redo, "Ctrl+Y")
        self.act_rotate = self._act("Rotate", self.scene.rotate_selection, "R")
        self.act_mirror_x = self._act("Mirror Horizontal", lambda: self.scene.mirror_selection("x"), "X")
        self.act_mirror_y = self._act("Mirror Vertical", lambda: self.scene.mirror_selection("y"), "Y")
        self.act_copy = self._act("Copy", self.scene.copy_selection, "Ctrl+C")
        self.act_paste = self._act("Paste", self.scene.paste_selection, "Ctrl+V")
        self.act_duplicate = self._act("Duplicate", self.scene.duplicate_selection, "Ctrl+D")
        self.act_pick_device = self._act("Pick Devices...", self.open_pick_device_dialog, "Ctrl+P")
        self.act_lib_manager = self._act("Device Library Manager...", self.show_library_manager, "Ctrl+Shift+L")
        self.act_plugin_manager = self._act("Plugin Manager (SDK)...", self.show_plugin_manager)
        self.act_add_note = self._act("Add Text Note...", self.add_text_note_dialog)
        self.act_sheet_info = self._act("Sheet Title Block Properties...", self.edit_sheet_info_dialog)
        self.act_shortcuts = self._act("Keyboard Shortcuts...", self.show_shortcuts_dialog)
        self.act_delete = self._act("Delete", self.scene.delete_selection, "Delete")
        self.act_zoom_in = self._act("Zoom In", self.view.zoom_in, "F6")
        self.act_zoom_out = self._act("Zoom Out", self.view.zoom_out, "F7")
        self.act_fit = self._act("Fit Sheet", self.view.fit_all, "F8")
        self.act_zoom_area = self._act("Zoom to Area", self.view.begin_zoom_area, "Z")
        self.act_center = self._act("Center at Cursor", self.view.center_on_cursor, "F5")
        self.act_play = self._act("Run", self.play, "F12")
        self.act_pause = self._act("Pause", self.pause, "Shift+F12")
        self.act_step = self._act("Step", self.step, "F10")
        self.act_stop = self._act("Stop", self.stop, "Ctrl+F12")
        self.act_check = self._act("Check Circuit (ERC)", self.show_erc)
        self.act_export_erc = self._act("Export ERC Report (.erc)...", self.export_erc_dialog)
        self.act_dc_op = self._act("DC Operating Point (.op)...", self.run_dc_op_dialog)
        self.act_tf = self._act("Transfer Function (.tf Gain / Rin / Rout)...", self.run_transfer_function_dialog)
        self.act_ac_sweep = self._act("AC Frequency Sweep (Bode)...", self.run_ac_sweep_dialog)
        self.act_dc_sweep = self._act("DC Transfer Sweep...", self.run_dc_sweep_dialog)
        self.act_noise = self._act("Spectral Noise Analysis...", self.run_noise_dialog)
        self.act_param_sweep = self._act("Parametric Sweep...", self.run_parametric_sweep_dialog)
        self.act_monte_carlo = self._act("Monte Carlo Tolerance...", self.run_monte_carlo_dialog)
        self.act_temp_sweep = self._act("Temperature Sweep (.temp)...", self.run_temperature_sweep_dialog)
        self.act_live_mcu = self._act("Live Interactive MCU Mode", self._on_live_mcu_toggled, None, True)
        self.act_sim_log = self._act("View Simulation Log...", self.show_simulation_log, "Ctrl+L")
        self.act_bom = self._act("Bill of Materials / Explorer...", self.show_bom_explorer, "Ctrl+B")
        self.act_grid = self._act("Show Grid", self.scene.set_show_grid, "G", True)
        self.act_grid.setChecked(True)
        self.act_op_labels = self._act("Show Operating Point Labels", self.scene.set_show_op_annotations, None, True)
        self.act_flow_arrows = self._act("Show Current Flow Arrows", self.scene.set_show_current_arrows, None, True)
        self.act_flow_arrows.setChecked(True)
        self.act_title_block = self._act("Show Title Block & Sheet Frame", self.scene.set_show_title_block, None, True)
        self.act_current_probe = self._act("Add current probe...", self.add_current_probe_dialog)
        self.act_differential_probe = self._act("Add differential voltage probe...", self.add_differential_probe_dialog)
        self.act_select = self._act("Select", self.select_mode, "Esc", True)
        self.act_device = self._act("Devices", self.pick_device, "P", True)
        self.act_ground = self._act("Ground terminal", lambda: self._on_palette(ComponentKind.GND), None, True)
        self.act_probe = self._act("Voltage probe", lambda: self._on_palette(PROBE), None, True)
        self.mode_actions = (self.act_select, self.act_device, self.act_ground, self.act_probe)
        self.act_select.setChecked(True)
        for action, name in ((self.act_play, "run"), (self.act_pause, "pause"), (self.act_step, "step"),
                             (self.act_stop, "stop"), (self.act_select, "select"), (self.act_device, "device"),
                             (self.act_ground, "ground"), (self.act_probe, "probe")):
            action.setIcon(tool_icon(name))
        for action, icon in ((self.act_new, QStyle.SP_FileIcon), (self.act_open, QStyle.SP_DialogOpenButton),
                             (self.act_save, QStyle.SP_DialogSaveButton), (self.act_undo, QStyle.SP_ArrowBack),
                             (self.act_redo, QStyle.SP_ArrowForward)):
            action.setIcon(self.style().standardIcon(icon))

        mb = self.menuBar()
        m = mb.addMenu("&File")
        for a in (self.act_new, self.act_open, self.act_import_kicad, self.act_save, self.act_save_as,
                  None, self.act_export, self.act_export_schematic, self.act_export_dxf,
                  None, self.act_diff_project, self.act_project_notes):
            m.addSeparator() if a is None else m.addAction(a)
        self.recent_menu = m.addMenu("Recent Projects")
        self._load_recent_projects()
        m.addSeparator()
        m.addAction(self.act_quit)
        m = mb.addMenu("&Edit")
        for a in (self.act_undo, self.act_redo, None, self.act_copy, self.act_paste, self.act_duplicate, None,
                  self.act_rotate, self.act_mirror_x, self.act_mirror_y, self.act_delete, None,
                  self.act_pick_device, self.act_lib_manager, self.act_plugin_manager, self.act_bom, None,
                  self.act_add_note, self.act_sheet_info, self.act_shortcuts):
            m.addSeparator() if a is None else m.addAction(a)
        m = mb.addMenu("&View")
        for a in (self.act_zoom_in, self.act_zoom_out, self.act_fit, self.act_zoom_area, self.act_center,
                  None, self.act_grid, self.act_op_labels, self.act_flow_arrows, self.act_title_block):
            m.addSeparator() if a is None else m.addAction(a)
        theme_menu = m.addMenu("Theme")
        self.theme_actions: dict[str, QAction] = {}
        for tname in THEMES:
            tact = QAction(tname, self)
            tact.setCheckable(True)
            tact.setChecked(tname == self.current_theme)
            tact.triggered.connect(lambda _=False, n=tname: self.set_theme(n))
            theme_menu.addAction(tact)
            self.theme_actions[tname] = tact
        m.addSeparator()
        m.addAction(self.palette.toggleViewAction())
        m.addAction(self.inspector.toggleViewAction())
        m.addAction(self.graph.toggleViewAction())
        m.addAction(self.scope.toggleViewAction())
        m.addAction(self.siggen.toggleViewAction())
        m.addAction(self.counter.toggleViewAction())
        m.addAction(self.logic_analyser.toggleViewAction())
        m.addAction(self.protocol_debugger.toggleViewAction())
        m.addAction(self.can_analyzer.toggleViewAction())
        m.addAction(self.terminal.toggleViewAction())
        m.addAction(self.debugger.toggleViewAction())
        m.addAction(self.script_console.toggleViewAction())
        m = mb.addMenu("&Simulate")
        for a in (self.act_play, self.act_pause, self.act_step, self.act_stop, None,
                  self.act_live_mcu, None, self.act_dc_op, self.act_tf, self.act_ac_sweep, self.act_dc_sweep,
                  self.act_noise, self.act_param_sweep, self.act_monte_carlo, self.act_temp_sweep,
                  None, self.act_check, self.act_export_erc, self.act_sim_log):
            m.addSeparator() if a is None else m.addAction(a)
        m.addAction(self.act_current_probe)
        m.addAction(self.act_differential_probe)
        m = mb.addMenu("&Firmware")
        self.act_pic_firmware = self._act("PIC12F629 circuit transient...", self.open_pic_firmware)
        self.act_mcu_backends = self._act("AVR / PIC18 firmware debugger...", self.open_mcu_backends)
        m.addAction(self.act_pic_firmware)
        m.addAction(self.act_mcu_backends)
        m = mb.addMenu("&Demos")
        for name in DEMOS:
            act = QAction(name, self)
            act.triggered.connect(lambda _=False, n=name: self.load_demo(n))
            m.addAction(act)
        for name in INSTRUMENT_DEMOS:
            act = QAction(name, self)
            act.triggered.connect(lambda _=False, n=name: self.load_demo(n))
            m.addAction(act)
        m.addSeparator()
        for kind in (ComponentKind.PIC12F629, ComponentKind.ATMEGA328P, ComponentKind.PIC18F452):
            act = QAction(f"{kind.value} firmware + LED", self)
            act.triggered.connect(lambda _=False, k=kind: self.load_mcu_demo(k))
            m.addAction(act)
        act_hmi = QAction("CHC-102WR HMI Thermal Controller (ATmega328P)", self)
        act_hmi.triggered.connect(self.load_chc102_demo)
        m.addAction(act_hmi)
        act_cha = QAction("CHA-102WR Status & I/O Controller (ATmega328P)", self)
        act_cha.triggered.connect(self.load_cha102_demo)
        m.addAction(act_cha)
        from ..model.pdf_mwes import PDF_MWES
        m.addSeparator()
        for name in PDF_MWES:
            act = QAction(name, self)
            act.triggered.connect(lambda _=False, n=name: self.load_pdf_mwe(n))
            m.addAction(act)
        mb.addMenu("&Help").addAction(self._act("About ngspice setup...", self.show_install_help))

        tb = QToolBar("File and editing")
        tb.setObjectName("EditToolbar")
        tb.setMovable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        for a in (self.act_new, self.act_open, self.act_save):
            tb.addAction(a)
        tb.addSeparator()
        for a in (self.act_undo, self.act_redo, self.act_rotate, self.act_delete):
            tb.addAction(a)
        tb.addSeparator()
        for a in (self.act_zoom_in, self.act_zoom_out, self.act_fit):
            tb.addAction(a)
        self.addToolBar(tb)
        modes = QToolBar("Schematic modes")
        modes.setObjectName("ModesToolbar")
        modes.setMovable(False)
        modes.setIconSize(QSize(24, 24))
        for a in self.mode_actions:
            modes.addAction(a)
        self.addToolBar(Qt.LeftToolBarArea, modes)
        simulation = QToolBar("Simulation controls")
        simulation.setObjectName("SimToolbar")
        simulation.setMovable(False)
        simulation.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        for a in (self.act_play, self.act_pause, self.act_step, self.act_stop):
            simulation.addAction(a)
        simulation.addSeparator()
        simulation.addWidget(QLabel("Capture:"))
        self.capture_duration = QDoubleSpinBox()
        self.capture_duration.setObjectName("captureDurationMs")
        self.capture_duration.setRange(.001, 60000)
        self.capture_duration.setDecimals(3)
        self.capture_duration.setValue(150)
        self.capture_duration.setSuffix(" ms")
        self.capture_duration.setToolTip("Full native transient duration; firmware captures are limited to 2000 ms")
        simulation.addWidget(self.capture_duration)
        self.capture_step = QDoubleSpinBox()
        self.capture_step.setObjectName("captureStepUs")
        self.capture_step.setDecimals(3)
        self.capture_step.setRange(.001, 1000000)
        self.capture_step.setValue(1000)
        self.capture_step.setSuffix(" us step")
        self.capture_step.setToolTip("Maximum native transient step / firmware coupling interval")
        simulation.addWidget(self.capture_step)
        self.capture_duration.valueChanged.connect(self._capture_options_changed)
        self.capture_step.valueChanged.connect(self._capture_options_changed)
        # Capture timeline: replays a finished batch capture on the schematic (wire colours,
        # LED glow, probe readouts), so blinking LEDs and toggling nets are visible.
        simulation.addSeparator()
        # Bound to `toggled`, not `triggered`: keyboard and UI Automation toggles of a
        # checkable tool button change its state without emitting `triggered`.
        self.act_animate = QAction("Animate", self)
        self.act_animate.setCheckable(True)
        self.act_animate.toggled.connect(self.toggle_animation)
        self.addAction(self.act_animate)
        self.act_animate.setIcon(self.style().standardIcon(QStyle.SP_MediaPlay))
        self.act_animate.setToolTip("Replay the completed capture on the schematic")
        simulation.addAction(self.act_animate)
        self.timeline = QSlider(Qt.Horizontal)
        self.timeline.setObjectName("captureTimeline")
        self.timeline.setMinimumWidth(240)
        self.timeline.setToolTip("Capture instant shown on the schematic")
        self.timeline.setAccessibleName("Capture timeline")
        self.timeline.valueChanged.connect(self._show_instant)
        simulation.addWidget(self.timeline)
        self.timeline_label = QLabel("t = --")
        self.timeline_label.setObjectName("captureTimelineLabel")
        self.timeline_label.setMinimumWidth(110)
        simulation.addWidget(self.timeline_label)
        self._animation = QTimer(self)
        self._animation.setInterval(30)
        self._animation.timeout.connect(self._animate_tick)
        self.addToolBar(Qt.BottomToolBarArea, simulation)
        self._reset_timeline()

    def _has_real_mcu(self) -> bool:
        return any(component.kind in MCU_KINDS for component in self.circuit.components.values())

    def _has_batch_capture(self):
        from ..engine.capture import requires_full_transient
        if self._has_live_mcu_target():
            return False
        return self._has_real_mcu() or requires_full_transient(self.circuit)

    def _has_live_mcu_target(self) -> bool:
        if not self.act_live_mcu.isChecked():
            return False
        mcus = [c for c in self.circuit.components.values() if c.kind in MCU_KINDS]
        return len(mcus) == 1 and mcus[0].kind != ComponentKind.PIC12F629

    def _on_live_mcu_toggled(self, _checked: bool) -> None:
        self.stop()
        self._update_actions()

    def _capture_label(self):
        return "MCU transient capture" if self._has_real_mcu() else "Transient capture"

    def _sync_capture_controls(self):
        for widget, key, factor, default in ((self.capture_duration, "duration_s", 1000, .15),
                                              (self.capture_step, "max_step_s", 1e6, .001)):
            widget.blockSignals(True)
            widget.setValue(self.circuit.simulation.get(key, default) * factor)
            widget.blockSignals(False)

    def _capture_options_changed(self):
        if self._has_batch_capture() and self._capture_worker is None:
            self.circuit.set_simulation(duration_s=self.capture_duration.value() / 1000,
                                         max_step_s=self.capture_step.value() / 1e6)

    def _update_actions(self) -> None:
        busy = self._capture_worker is not None
        self.act_undo.setEnabled(self.circuit.can_undo and not busy)
        self.act_redo.setEnabled(self.circuit.can_redo and not busy)
        self.act_play.setEnabled(self.sim_state != "running" and not busy)
        self.act_pause.setEnabled(self.sim_state == "running" and not self._has_batch_capture())
        self.act_step.setEnabled(not self._has_batch_capture() and not busy)
        self.act_step.setToolTip("Run a full native transient capture with Run (F12)" if self._has_batch_capture()
                                 else "Advance one analog simulation slice")
        self.act_stop.setEnabled(self.sim_state != "stopped" or busy)
        for action in (self.act_new, self.act_open, self.act_rotate, self.act_delete, self.act_export,
                       self.act_pic_firmware, self.act_mcu_backends, *self.mode_actions):
            action.setEnabled(not busy)
        self.palette.setEnabled(not busy)
        self.view.setInteractive(not busy)
        self.view.setEnabled(not busy)
        self.capture_duration.setEnabled(not busy)
        self.capture_step.setEnabled(not busy)
        self.act_current_probe.setEnabled(not busy)
        self.act_differential_probe.setEnabled(not busy)
        if self._has_real_mcu() and not self.graph._traces:
            self.graph.capture_status.setText("MCU transient capture - Run (F12); Stop cancels the batch")

    def _update_engine_label(self) -> None:
        self.engine_label.setText(f"engine: {self.engine.name}" if self.engine else "engine: none (edit-only)")

    def _set_hint(self, text: str) -> None:
        self.statusBar().showMessage(text, 0)

    # --------------------------------------------------------------- palette
    def _on_palette(self, what) -> None:
        selected = self.act_probe if what == PROBE else self.act_ground if what == ComponentKind.GND else self.act_device
        for action in self.mode_actions:
            action.setChecked(action is selected)
        self.scene.begin_placement(what)
        self.view.setFocus()

    def select_mode(self) -> None:
        self.scene.begin_placement(None)
        self.palette.clear_selection()
        for action in self.mode_actions:
            action.setChecked(action is self.act_select)
        self.view.setFocus()
        self._set_hint("Select / move. Click a pin to wire; double-click a device for properties.")

    def pick_device(self) -> None:
        self.select_mode()
        self.palette.show()
        self.palette.search.setFocus()
        self.palette.search.selectAll()

    def _cursor_metrics(self, pos=None) -> None:
        if pos is not None:
            self._cursor_pos = self.scene.snap(pos)
        x, y = getattr(self, "_cursor_pos", (0, 0))
        hover = self.scene.hover_net_text((x, y))
        tail = f"  |  {hover}" if hover else ""
        self.cursor_label.setText(f"X {x}  Y {y}  |  {self.view.transform().m11() * 100:.0f}%{tail}")

    def set_theme(self, name: str) -> None:
        if name not in THEMES:
            raise ValueError(f"unknown theme {name!r}")
        theme = THEMES[name]
        self.current_theme = name
        apply_canvas_palette(theme)
        self.setStyleSheet(theme.stylesheet)
        self.scene.set_theme_colors(theme.canvas_bg, theme.grid_color)
        if hasattr(self.palette, "overview"):
            self.palette.overview.update()
        self.scene._rebuild_title_block()
        for tname, act in getattr(self, "theme_actions", {}).items():
            act.setChecked(tname == name)

    def _script_namespace(self) -> dict:
        return {
            "win": self,
            "circuit": self.circuit,
            "engine": self.engine,
            "coordinator": self.coordinator,
            "K": ComponentKind,
            "run_op": self.run_dc_op,
            "run_ac": self.run_ac_sweep,
            "run_parametric_sweep": self.run_parametric_sweep,
            "run_monte_carlo": self.run_monte_carlo,
            "run_temperature_sweep": self.run_temperature_sweep,
        }

    def _load_recent_projects(self) -> None:
        settings = QSettings("PyVSM", "PyVSMWorkbench")
        raw = settings.value("recent_projects", [])
        self._recent_files = [str(p) for p in raw if p][:8] if isinstance(raw, list) else []
        self._rebuild_recent_menu()

    def _record_recent_project(self, path: str | Path) -> None:
        s = str(Path(path).resolve())
        self._recent_files = [s] + [p for p in self._recent_files if p != s][:7]
        QSettings("PyVSM", "PyVSMWorkbench").setValue("recent_projects", self._recent_files)
        self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        if not hasattr(self, "recent_menu"):
            return
        self.recent_menu.clear()
        if not self._recent_files:
            empty = self.recent_menu.addAction("(No recent projects)")
            empty.setEnabled(False)
            return
        for p in self._recent_files:
            act = self.recent_menu.addAction(Path(p).name)
            act.setToolTip(p)
            act.triggered.connect(lambda _=False, fp=p: self.open_project(fp))

    def show_library_manager(self) -> None:
        dlg = LibraryManagerDialog(self)
        dlg.insert_spice_model.connect(self._insert_spice_subckt_from_library)
        if not self.suppress_dialogs:
            dlg.exec()

    def _insert_spice_subckt_from_library(self, model_name: str, spice_text: str) -> None:
        pos = getattr(self, "_cursor_pos", (10, 10))
        self.circuit.add_component(
            ComponentKind.SPICE_SUBCKT,
            pos,
            params={"subckt_name": model_name, "definition": spice_text},
        )
        self._set_hint(f"Inserted SPICE model {model_name} on sheet")

    def show_plugin_manager(self) -> None:
        dlg = PluginManagerDialog(self)
        if not self.suppress_dialogs:
            dlg.exec()

    def add_sheet(self, name: str | None = None) -> int:
        self._sheets[self._active_sheet_idx] = (self._sheets[self._active_sheet_idx][0], self.circuit.to_dict())
        title = name or f"SHEET {len(self._sheets) + 1}"
        self._sheets.append((title, CircuitGraph().to_dict()))
        idx = self.sheet_tabs.addTab(title)
        self.sheet_tabs.setCurrentIndex(idx)
        return idx

    def _switch_sheet(self, index: int) -> None:
        if not 0 <= index < len(self._sheets) or index == self._active_sheet_idx:
            return
        self._sheets[self._active_sheet_idx] = (self._sheets[self._active_sheet_idx][0], self.circuit.to_dict())
        self._active_sheet_idx = index
        sname, snap = self._sheets[index]
        self.stop()
        self.circuit.load_dict(snap)
        self.circuit.clear_history()
        self.circuit._notify()
        self._update_title()
        self.view.fit_all()
        self._set_hint(f"Switched to {sname}")

    def show_shortcuts_dialog(self) -> None:
        dlg = KeyboardShortcutsDialog(self.actions(), self)
        if not self.suppress_dialogs:
            dlg.exec()

    def add_text_note_dialog(self) -> None:
        text, ok = QInputDialog.getText(self, "Add Schematic Text Note", "Note text:")
        if ok and text.strip():
            pos = getattr(self, "_cursor_pos", (6, 2))
            self.circuit.add_note(text.strip(), pos)

    def edit_sheet_info_dialog(self) -> None:
        dlg = SheetInfoDialog(self.circuit.sheet_info, self)
        if not self.suppress_dialogs and dlg.exec() == dlg.DialogCode.Accepted:
            self.circuit.set_sheet_info(**dlg.values())
            self.act_title_block.setChecked(True)
            self.scene.set_show_title_block(True)

    def _on_selection_changed(self, refs: list[str]) -> None:
        self.selection_label.setText(f"{len(refs)} selected")
        comp_refs = [r for r in refs if r in self.circuit.components]
        wire_refs = [r for r in refs if r in self.circuit.wires]
        co = self.coordinator
        ext = co.extracted if co and co.extracted else self.compiler.extract(self.circuit)
        volts = co.latest_node_voltages if co else None
        self.inspector.inspect(self.circuit, comp_refs[0] if comp_refs else None, ext, volts)
        net_msg = self.scene.highlight_net_for_wire(wire_refs[0] if wire_refs else None)
        if net_msg:
            self._set_hint(net_msg)

    @property
    def is_dirty(self) -> bool:
        return self.circuit.to_dict() != self._saved_snapshot

    def _update_title(self) -> None:
        self.setWindowTitle(f"{'* ' if self.is_dirty else ''}{self.project_name} - PyVSM {__version__}")
        active_sheet = self._sheets[self._active_sheet_idx][0] if getattr(self, "_sheets", None) else "ROOT SHEET 1"
        self.sheet_header.setText(f"{active_sheet}    /    {self.project_name}{'  [modified]' if self.is_dirty else ''}")

    def _confirm_discard(self) -> bool:
        if not self.is_dirty or self.suppress_dialogs:
            return True
        answer = QMessageBox.question(self, "Unsaved schematic", "Save your schematic before continuing?",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if answer == QMessageBox.Save:
            return self.save_dialog()
        return answer == QMessageBox.Discard

    def closeEvent(self, event) -> None:
        if self._capture_worker is not None:
            self._close_after_capture = True
            self.stop()
            event.ignore()
            return
        if self._confirm_discard():
            self.stop()
            event.accept()
        else:
            event.ignore()

    # ------------------------------------------------------------------ files
    def new_project(self) -> None:
        if self._capture_worker is not None:
            return
        if not self._confirm_discard():
            return
        self.stop()
        self.select_mode()
        self.circuit.clear()
        self._reset_sheets(self.circuit.to_dict())
        self.project_notes = ""
        self.project_path = None
        self.project_name = "Untitled"
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._sync_capture_controls()

    def load_demo(self, name: str) -> None:
        if self._capture_worker is not None:
            return
        if not self._confirm_discard():
            return
        self.stop()
        self.select_mode()
        demo = (DEMOS.get(name) or INSTRUMENT_DEMOS[name])()
        self._reset_sheets(demo.to_dict())
        self.circuit.load_dict(demo.to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = None
        self.project_name = name
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._clear_plots()
        self._sync_capture_controls()

    def open_project(self, path: str | Path) -> None:
        if self._capture_worker is not None:
            return
        p = Path(path)
        ext = p.suffix.lower()
        if ext == ".kicad_sch":
            self.import_kicad_schematic(p)
            return
        if ext == ".pdsprj":
            try:
                from ..pdsprj.importer import load_pdsprj_to_circuit
            except ImportError as exc:
                raise ValueError("pyvsm.pdsprj importer is not installed") from exc
            loaded = load_pdsprj_to_circuit(p)
        else:
            loaded = load_project(p)
        if not self._confirm_discard():
            return
        self.stop()
        self.select_mode()
        self._reset_sheets(loaded.to_dict(), p if ext == ".json" else None)
        self.circuit.load_dict(loaded.to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = p if ext == ".json" else None
        self.project_name = p.name
        self._record_recent_project(p)
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._sync_capture_controls()

    def _reset_sheets(self, root_dict: dict, json_path: Path | None = None) -> None:
        import json
        sheets = [("ROOT SHEET 1", root_dict)]
        notes = ""
        if json_path is not None and json_path.is_file():
            try:
                raw = json.loads(json_path.read_text(encoding="utf-8"))
                extra = raw.get("sheets")
                if isinstance(extra, list) and extra:
                    sheets = [(str(s["name"]), dict(s["circuit"])) for s in extra if "name" in s and "circuit" in s]
                notes = str(raw.get("project_notes", ""))
            except Exception:
                pass
        self.project_notes = notes
        self._sheets = sheets or [("ROOT SHEET 1", root_dict)]
        self._active_sheet_idx = 0
        self.sheet_tabs.blockSignals(True)
        while self.sheet_tabs.count():
            self.sheet_tabs.removeTab(0)
        for name, _snap in self._sheets:
            self.sheet_tabs.addTab(name)
        self.sheet_tabs.setCurrentIndex(0)
        self.sheet_tabs.blockSignals(False)

    def load_mcu_demo(self, kind) -> None:
        if self._capture_worker is not None or not self._confirm_discard():
            return
        path = Path(__file__).resolve().parents[1] / "mcu" / "examples" / kind.value / "high.json"
        loaded = load_project(path)
        self.stop()
        self.select_mode()
        self.circuit.load_dict(loaded.to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = None
        self.project_name = f"{kind.value} firmware + LED"
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._sync_capture_controls()

    def load_chc102_demo(self) -> None:
        if self._capture_worker is not None or not self._confirm_discard():
            return
        path = (
            Path(__file__).resolve().parents[1]
            / "mcu"
            / "examples"
            / "ATMEGA328P"
            / "chc102_hmi"
            / "chc102_hmi_plant.json"
        )
        loaded = load_project(path)
        self.stop()
        self.select_mode()
        self.circuit.load_dict(loaded.to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = path
        self.project_name = "CHC-102WR HMI Thermal Controller"
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._sync_capture_controls()

    def load_cha102_demo(self) -> None:
        if self._capture_worker is not None or not self._confirm_discard():
            return
        path = (
            Path(__file__).resolve().parents[1]
            / "mcu"
            / "examples"
            / "ATMEGA328P"
            / "cha102_hmi"
            / "cha102_hmi_plant.json"
        )
        loaded = load_project(path)
        self.stop()
        self.select_mode()
        self.circuit.load_dict(loaded.to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = path
        self.project_name = "CHA-102WR Status & I/O Controller"
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._sync_capture_controls()

    def load_pdf_mwe(self, name):
        if self._capture_worker is not None or not self._confirm_discard():
            return
        from ..model.pdf_mwes import PDF_MWES
        self.stop()
        self.select_mode()
        self.circuit.load_dict(PDF_MWES[name]().to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = None
        self.project_name = name
        self._saved_snapshot = self.circuit.to_dict()
        self._sync_capture_controls()
        self._update_title()
        self.view.fit_all()

    def add_current_probe_dialog(self):
        eligible = [c.ref for c in self.circuit.components.values() if c.kind in
                    (ComponentKind.RESISTOR, ComponentKind.V_SOURCE, ComponentKind.LED, ComponentKind.INDUCTOR)]
        if not eligible:
            self._set_hint("Place a resistor, source, LED or inductor before adding a current probe.")
            return
        ref, ok = QInputDialog.getItem(self, "Current probe", "Branch component:", eligible, 0, False)
        if not ok:
            return
        direction, ok = QInputDialog.getItem(self, "Current probe direction",
                "+ to - for voltage sources; A to B for passive parts:", ["Forward", "Reverse"], 0, False)
        if ok:
            try:
                self.circuit.add_current_probe(ref, direction=1 if direction == "Forward" else -1)
            except ValueError as exc:
                self._set_hint(str(exc))

    def add_differential_probe_dialog(self):
        pins = {f"{c.ref}.{name}": point for c in self.circuit.components.values()
                for name, point in c.world_pins().items()}
        if not pins:
            return
        positive, ok = QInputDialog.getItem(self, "Differential voltage probe", "Positive terminal:", list(pins), 0, False)
        if not ok:
            return
        negative, ok = QInputDialog.getItem(self, "Differential voltage probe", "Reference terminal:", list(pins), 0, False)
        if ok:
            try:
                self.circuit.add_probe(pins[positive], reference=pins[negative])
            except ValueError as exc:
                self._set_hint(str(exc))

    def save_project(self, path: str | Path) -> None:
        import json
        self._sheets[self._active_sheet_idx] = (self._sheets[self._active_sheet_idx][0], self.circuit.to_dict())
        root_circuit = CircuitGraph()
        root_circuit.load_dict(self._sheets[0][1])
        save_project(root_circuit, path)
        if len(self._sheets) > 1 or self.project_notes:
            p = Path(path)
            data = json.loads(p.read_text(encoding="utf-8"))
            if len(self._sheets) > 1:
                data["sheets"] = [{"name": name, "circuit": snap} for name, snap in self._sheets]
            if self.project_notes:
                data["project_notes"] = self.project_notes
            p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.project_path = Path(path)
        self.project_name = self.project_path.name
        self._record_recent_project(path)
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.statusBar().showMessage(f"Saved {path}", 4000)

    def export_spice(self, path: str | Path) -> None:
        ext = self.compiler.extract(self.circuit)
        Path(path).write_text(self.compiler.to_spice(self.circuit, ext, ".op"), encoding="utf-8")
        self.statusBar().showMessage(f"Exported {path}", 4000)

    def open_dialog(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self, "Open project", "",
            "All Supported Schematics (*.json *.kicad_sch *.pdsprj);;PyVSM projects (*.json);;KiCad (*.kicad_sch);;Proteus (*.pdsprj)"
        )
        if p:
            try:
                self.open_project(p)
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "Cannot open project", str(exc))

    def save_dialog(self, save_as: bool = False) -> bool:
        if self.project_path is None or save_as:
            p, _ = QFileDialog.getSaveFileName(self, "Save project", "circuit.json", "PyVSM projects (*.json)")
            if not p:
                return False
        else:
            p = self.project_path
        try:
            self.save_project(p)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Cannot save project", str(exc))
            return False
        return True

    def export_dialog(self) -> None:
        p, _ = QFileDialog.getSaveFileName(self, "Export SPICE netlist", "circuit.cir", "SPICE netlist (*.cir *.sp)")
        if p:
            try:
                self.export_spice(p)
            except (ValueError, OSError) as exc:
                self._set_hint(f"Cannot export SPICE: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "Cannot export SPICE", str(exc))

    def export_schematic_dialog(self) -> None:
        p, _ = QFileDialog.getSaveFileName(
            self, "Export Schematic", "schematic.svg",
            "SVG vector (*.svg);;PDF document (*.pdf);;PNG image (*.png)"
        )
        if p:
            self.scene.export_schematic(p)
            self.statusBar().showMessage(f"Exported schematic to {p}", 4000)

    def import_kicad_schematic(self, path: str | Path) -> None:
        if self._capture_worker is not None:
            return
        loaded = load_kicad_schematic(path)
        if not self._confirm_discard():
            return
        self.stop()
        self.select_mode()
        self.circuit.load_dict(loaded.to_dict())
        self.circuit.clear_history()
        self.circuit._notify()
        self.project_path = None
        self.project_name = Path(path).name
        self._saved_snapshot = self.circuit.to_dict()
        self._update_title()
        self.view.fit_all()
        self._sync_capture_controls()

    def import_kicad_dialog(self) -> None:
        p, _ = QFileDialog.getOpenFileName(self, "Import KiCad Schematic", "", "KiCad Schematic (*.kicad_sch)")
        if p:
            try:
                self.import_kicad_schematic(p)
            except (ValueError, OSError) as exc:
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "Cannot import KiCad schematic", str(exc))

    # ------------------------------------------------------------------- edit
    def undo(self) -> None:
        self.circuit.undo()

    def redo(self) -> None:
        self.circuit.redo()

    def _on_circuit_changed(self) -> None:
        self._update_actions()
        self._update_title()
        self.siggen.bind_circuit(self.circuit)
        if self.last_capture is not None:
            self.last_capture = None
            self.scene.clear_results()
            self._clear_plots()
            if self.coordinator:
                self.coordinator.reset()
            self._update_engine_label()
            self.sim_label.setText("Edited - Run to capture again")
        if (not self._has_batch_capture() and self.sim_state != "stopped"
                and self.circuit.last_change == "structure"):
            self.scene.clear_results()
            self._clear_plots()
            self.sim_label.setText("Edited - next step recompiles")

    # ------------------------------------------------------------ diagnostics
    def show_erc(self) -> bool:
        """Returns True when the circuit has no blocking errors."""
        ext = self.compiler.extract(self.circuit)
        if not ext.diagnostics:
            self.statusBar().showMessage("ERC: no problems found", 4000)
            return True
        text = "\n".join(f"[{d.severity.upper()}] {d.message}" for d in ext.diagnostics)
        if not self.suppress_dialogs:
            QMessageBox.warning(self, "Circuit check", text)
        self.statusBar().showMessage(text.splitlines()[0], 6000)
        return not ext.has_errors

    def show_install_help(self) -> None:
        if not self.suppress_dialogs:
            current = f"Selected backend: {self.engine.name}." if self.engine else "ngspice is unavailable; the workspace is in edit-only mode."
            QMessageBox.information(self, "Simulation backend setup", current + "\n\n"
                                    + install_instructions())

    def show_simulation_log(self) -> None:
        ext = self.compiler.extract(self.circuit)
        erc_lines = [f"[{d.severity.upper()}] {d.code}: {d.message}" for d in ext.diagnostics]
        if not erc_lines:
            erc_lines.append("ERC: no problems found.")
        erc_lines.append("")
        erc_lines.append("Pin-to-Node Map:")
        for pin_key in sorted(ext.pin_to_node):
            erc_lines.append(f"  {pin_key} -> {ext.pin_to_node[pin_key]}")
        deck = self.coordinator.last_deck if self.coordinator else ""
        if not deck:
            try:
                deck = self.compiler.to_spice(self.circuit, ext)
            except Exception as exc:
                deck = f"(Could not generate static SPICE deck: {exc})"
        log = self.coordinator.last_log if self.coordinator else ""
        dlg = SimulationLogDialog(deck, log, "\n".join(erc_lines), self)
        if not self.suppress_dialogs:
            dlg.exec()

    def show_bom_explorer(self) -> None:
        ext = self.compiler.extract(self.circuit)
        dlg = BomExplorerDialog(self.circuit, ext, self)
        dlg.component_selected.connect(self._locate_component)
        if not self.suppress_dialogs:
            dlg.exec()

    def export_dxf(self, path: str | Path) -> Path:
        from ..model.engineering_tools import export_circuit_dxf
        return export_circuit_dxf(self.circuit, path)

    def export_dxf_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export 2D CAD DXF", "schematic.dxf", "DXF files (*.dxf)")
        if filename:
            self.export_dxf(filename)
            self._set_hint(f"Exported 2D CAD DXF: {Path(filename).name}")

    def export_erc_report(self, path: str | Path) -> Path:
        from ..model.engineering_tools import format_erc_report
        ext = self.compiler.extract(self.circuit)
        out = Path(path)
        out.write_text(format_erc_report(self.circuit, ext, self.project_name), encoding="utf-8")
        return out

    def export_erc_dialog(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(self, "Export ERC Report", "erc_report.erc",
                                                  "ERC reports (*.erc *.txt)")
        if filename:
            self.export_erc_report(filename)
            self._set_hint(f"Exported ERC report: {Path(filename).name}")

    def compare_with_project(self, other_path: str | Path):
        from ..model.engineering_tools import diff_circuits
        other = load_project(other_path)
        return diff_circuits(other, self.circuit, str(Path(other_path).name), self.project_name)

    def compare_project_dialog(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "Compare Current Schematic With Project", "",
                                                  "PyVSM projects (*.json)")
        if filename:
            from .dialogs import CircuitDiffDialog
            diff = self.compare_with_project(filename)
            dlg = CircuitDiffDialog(diff, self)
            if not self.suppress_dialogs:
                dlg.exec()

    def edit_project_notes_dialog(self) -> None:
        from .dialogs import ProjectNotesDialog
        dlg = ProjectNotesDialog(self.project_notes, self)
        if not self.suppress_dialogs and dlg.exec() == dlg.DialogCode.Accepted:
            self.project_notes = dlg.notes_text()
            self._update_title()

    def run_transfer_function(self, output_node: str | None = None, input_source: str | None = None):
        from ..engine import run_transfer_function as _run_tf
        if self.engine is None:
            raise SimulationError("No ngspice engine available for Transfer Function (.tf)")
        tf = _run_tf(self.engine, self.circuit, output_node=output_node, input_source=input_source)
        msg = (f"TF ({tf.output_node}/{tf.input_source}): Gain={tf.dc_gain:.4g} | "
               f"Rin={format_si(tf.input_resistance_ohm, 'ohm')} | "
               f"Rout={format_si(tf.output_resistance_ohm, 'ohm')} | Vout={tf.operating_vout:.4g} V")
        self.graph.capture_status.setText(msg)
        self._set_hint(msg)
        return tf

    def run_transfer_function_dialog(self) -> None:
        try:
            tf = self.run_transfer_function()
            if not self.suppress_dialogs:
                QMessageBox.information(
                    self, "DC Transfer Function (.tf)",
                    f"Output node: {tf.output_node}\nInput source: {tf.input_source}\n\n"
                    f"DC Gain (dVout/dVin): {tf.dc_gain:.6g}\n"
                    f"Input Resistance (Rin): {format_si(tf.input_resistance_ohm, 'ohm')}\n"
                    f"Output Resistance (Rout): {format_si(tf.output_resistance_ohm, 'ohm')}\n"
                    f"Operating Point Vout: {tf.operating_vout:.6g} V",
                )
        except Exception as exc:
            self._set_hint(f"Transfer Function error: {exc}")

    def open_pick_device_dialog(self) -> None:
        dlg = PickDeviceDialog(self)
        if not self.suppress_dialogs and dlg.exec() == dlg.DialogCode.Accepted and dlg.selected_kind is not None:
            self._on_palette(dlg.selected_kind)

    def _locate_component(self, ref: str) -> None:
        item = self.scene._items.get(ref)
        if item is not None:
            self.scene.clearSelection()
            item.setSelected(True)
            self.view.centerOn(item)

    def run_ac_sweep(self, sweep_mode: str = "dec", points: int = 25,
                     f_start: float = 10.0, f_stop: float = 1e6,
                     ac_source: str = "auto"):
        """Run a real ngspice AC frequency sweep and publish Bode curves to GraphDock."""
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.coordinator is not None
        ac_res, ext = self.coordinator.run_ac(self.circuit, sweep_mode, points, f_start, f_stop, ac_source)
        mag_db: dict[str, list[float]] = {}
        phase_deg: dict[str, list[float]] = {}
        for probe in self.circuit.probes.values():
            node = ext.point_to_node.get(probe.grid_pos)
            if node and (node == "0" or node in ac_res.node_complex):
                mag_db[probe.label] = ac_res.mag_db(node)
                phase_deg[probe.label] = ac_res.phase_deg(node)
        if not mag_db:
            for node in sorted(ac_res.node_complex)[:6]:
                mag_db[node] = ac_res.mag_db(node)
                phase_deg[node] = ac_res.phase_deg(node)
        self.graph.set_ac_data(ac_res.freq_hz, mag_db, phase_deg)
        self.graph.show()
        self.graph.raise_()
        self._set_hint(f"AC Sweep complete: {len(ac_res.freq_hz)} frequency points ({f_start:g}..{f_stop:g} Hz)")
        return ac_res

    def run_ac_sweep_dialog(self) -> None:
        if not self._ensure_engine():
            return
        dlg = ACSweepDialog(self.circuit, self)
        if self.suppress_dialogs or dlg.exec() == dlg.DialogCode.Accepted:
            try:
                params = dlg.parameters()
                self.run_ac_sweep(**params)
            except (ValueError, SimulationError) as exc:
                self._set_hint(f"AC sweep error: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "AC frequency sweep failed", str(exc))

    def run_dc_sweep(self, source: str, v_start: float = 0.0, v_stop: float = 5.0, v_step: float = 0.1):
        """Run a real ngspice DC transfer sweep (.dc) and publish curves to GraphDock."""
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.coordinator is not None
        dc_res, ext = self.coordinator.run_dc_sweep(self.circuit, source, v_start, v_stop, v_step)
        series: dict[str, list[float]] = {}
        for probe in self.circuit.probes.values():
            node = ext.point_to_node.get(probe.grid_pos)
            if node and node in dc_res.node_voltages:
                series[probe.label] = dc_res.node_voltages[node]
        if not series:
            for node in sorted(dc_res.node_voltages)[:6]:
                series[node] = dc_res.node_voltages[node]
        self.graph.set_dc_sweep_data(source, dc_res.sweep_values, series)
        self.graph.show()
        self.graph.raise_()
        self._set_hint(f"DC Sweep complete: {len(dc_res.sweep_values)} points on {source}")
        return dc_res

    def run_dc_sweep_dialog(self) -> None:
        if not self._ensure_engine():
            return
        dlg = DCSweepDialog(self.circuit, self)
        if self.suppress_dialogs or dlg.exec() == dlg.DialogCode.Accepted:
            try:
                self.run_dc_sweep(**dlg.parameters())
            except (ValueError, SimulationError) as exc:
                self._set_hint(f"DC sweep error: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "DC sweep failed", str(exc))

    def run_noise(self, out_node: str, source: str, sweep_mode: str = "dec",
                  points: int = 20, f_start: float = 10.0, f_stop: float = 1e6):
        """Run a real ngspice spectral noise analysis (.noise) and publish to GraphDock."""
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.coordinator is not None
        res, _ext = self.coordinator.run_noise(self.circuit, out_node, source, sweep_mode, points, f_start, f_stop)
        self.graph.set_noise_data(res.freq_hz, res.onoise_spectrum, res.inoise_spectrum)
        self.graph.show()
        self.graph.raise_()
        self._set_hint(f"Noise analysis complete: {len(res.freq_hz)} frequency points")
        return res

    def run_noise_dialog(self) -> None:
        if not self._ensure_engine():
            return
        ext = self.compiler.extract(self.circuit)
        dlg = NoiseDialog(self.circuit, ext.node_names(), self)
        if self.suppress_dialogs or dlg.exec() == dlg.DialogCode.Accepted:
            try:
                self.run_noise(**dlg.parameters())
            except (ValueError, SimulationError) as exc:
                self._set_hint(f"Noise analysis error: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "Noise analysis failed", str(exc))

    def run_dc_op(self):
        """Run a real ngspice DC operating point (.op), annotate schematic, and return SimulationResult."""
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.coordinator is not None
        res = self.coordinator.solve_dc(self.circuit)
        co = self.coordinator
        self.act_op_labels.setChecked(True)
        self.scene.set_show_op_annotations(True)
        self.scene.apply_results(co.extracted, co.latest_node_voltages, co.latest_currents)
        self._set_hint(f"DC Operating Point complete: {len(co.latest_node_voltages) - 1} active nodes")
        return res

    def run_dc_op_dialog(self) -> None:
        try:
            res = self.run_dc_op()
        except (ValueError, SimulationError) as exc:
            self._set_hint(f"DC OP error: {exc}")
            if not self.suppress_dialogs:
                QMessageBox.warning(self, "DC Operating Point failed", str(exc))
            return
        if res is not None and not self.suppress_dialogs and self.coordinator is not None:
            OperatingPointDialog(self.coordinator.latest_node_voltages,
                                 self.coordinator.latest_currents, self).exec()

    def run_parametric_sweep(self, ref: str, param_name: str, values: list[str], analysis: str = "ac"):
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.engine is not None
        res = run_parametric_sweep(self.engine, self.circuit, ref, param_name, values, analysis=analysis)
        self.graph.set_family_data(res.title, res.curves, res.x_label, res.x_unit,
                                   res.y_label, res.y_unit, log_x=res.log_x)
        self.graph.show()
        self.graph.raise_()
        self._set_hint(res.summary)
        return res

    def run_parametric_sweep_dialog(self) -> None:
        if not self._ensure_engine():
            return
        dlg = ParametricSweepDialog(self.circuit, self)
        if self.suppress_dialogs or dlg.exec() == dlg.DialogCode.Accepted:
            try:
                self.run_parametric_sweep(**dlg.parameters())
            except (ValueError, SimulationError) as exc:
                self._set_hint(f"Parametric sweep error: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "Parametric sweep failed", str(exc))

    def run_monte_carlo(self, tolerance_pct: float = 5.0, runs: int = 8, analysis: str = "ac", seed: int = 42):
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.engine is not None
        res = run_monte_carlo(self.engine, self.circuit, tolerance_pct=tolerance_pct,
                              runs=runs, seed=seed, analysis=analysis)
        self.graph.set_family_data(res.title, res.curves, res.x_label, res.x_unit,
                                   res.y_label, res.y_unit, log_x=res.log_x)
        self.graph.show()
        self.graph.raise_()
        self._set_hint(res.summary)
        return res

    def run_monte_carlo_dialog(self) -> None:
        if not self._ensure_engine():
            return
        dlg = MonteCarloDialog(self)
        if self.suppress_dialogs or dlg.exec() == dlg.DialogCode.Accepted:
            try:
                self.run_monte_carlo(**dlg.parameters())
            except (ValueError, SimulationError) as exc:
                self._set_hint(f"Monte Carlo error: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "Monte Carlo failed", str(exc))

    def run_temperature_sweep(self, temps_c: list[float], analysis: str = "dc"):
        if not self._ensure_engine():
            return None
        if not self.show_erc():
            return None
        assert self.engine is not None
        res = run_temperature_sweep(self.engine, self.circuit, temps_c=temps_c, analysis=analysis)
        self.graph.set_family_data(res.title, res.curves, res.x_label, res.x_unit,
                                   res.y_label, res.y_unit, log_x=res.log_x)
        self.graph.show()
        self.graph.raise_()
        self._set_hint(res.summary)
        return res

    def run_temperature_sweep_dialog(self) -> None:
        if not self._ensure_engine():
            return
        dlg = TemperatureSweepDialog(self)
        if self.suppress_dialogs or dlg.exec() == dlg.DialogCode.Accepted:
            try:
                self.run_temperature_sweep(**dlg.parameters())
            except (ValueError, SimulationError) as exc:
                self._set_hint(f"Temperature sweep error: {exc}")
                if not self.suppress_dialogs:
                    QMessageBox.warning(self, "Temperature sweep failed", str(exc))

    def open_pic_firmware(self) -> None:
        self.pause()
        from .firmware_dialog import FirmwareDialog
        FirmwareDialog(self).exec()

    def open_mcu_backends(self) -> None:
        self.pause()
        from .target_dialog import BackendDialog
        BackendDialog(self).exec()

    # ------------------------------------------------------------- simulation
    def _ensure_engine(self) -> bool:
        if self.engine is None:
            self.engine = best_engine()
            self.coordinator = SimulationCoordinator(self.engine) if self.engine else None
            self._update_engine_label()
        if self.engine is None:
            self.show_install_help()
            return False
        return True

    def play(self) -> None:
        if self._has_batch_capture():
            self._start_mcu_capture()
            return
        if not self._ensure_engine():
            return
        if self.sim_state == "stopped" and not self.show_erc():
            return
        self.sim_state = "running"
        self.select_mode()
        self.scene.set_interactive(True)
        self._update_actions()
        self._timer.start(TICK_MS)

    def pause(self) -> None:
        if self._capture_worker is not None:
            self._set_hint("This is a batch transient. Stop cancels the capture.")
            return
        self._timer.stop()
        if self.sim_state == "running":
            self.sim_state = "paused"
        self._update_actions()

    def step(self) -> None:
        if self._has_batch_capture():
            self._set_hint("Run (F12) captures the full native transient. F10 does not step a batch capture.")
            return
        if not self._ensure_engine():
            return
        if self.sim_state == "stopped" and not self.show_erc():
            return
        if self.sim_state != "running":
            self.sim_state = "paused"
        self.scene.set_interactive(True)
        self._advance()
        self._update_actions()

    def stop(self) -> None:
        self._timer.stop()
        if self._capture_worker is not None:
            self._capture_worker.cancel()
            self.sim_label.setText(f"{self._capture_label()}: cancelling...")
            self._set_hint("Cancellation requested; waiting for the circuit backend to finish safely.")
            return
        self.sim_state = "stopped"
        self._close_live_mcu()
        if self.coordinator:
            self.coordinator.reset()
        self.scene.set_interactive(False)
        self.scene.clear_results()
        self._clear_plots()
        self.last_capture = None
        self.sim_label.setText("STOPPED")
        self._update_engine_label()
        self._update_actions()

    def _start_mcu_capture(self) -> None:
        if self._capture_worker is not None:
            return
        from .schematic_run_worker import SchematicRunWorker
        self._timer.stop()
        self.select_mode()
        self.scene.set_interactive(False)
        self.scene.clear_results()
        self._clear_plots()
        self.last_capture = None
        if self.coordinator:
            self.coordinator.reset()
        self.sim_state = "running"
        self.sim_label.setText(f"{self._capture_label()}: starting...")
        worker = SchematicRunWorker(self.circuit, self.capture_duration.value() / 1000, self,
                                    max_step_s=self.capture_step.value() / 1e6)
        self._capture_worker = worker
        worker.progress_message.connect(self._capture_progress)
        worker.captured.connect(self._capture_complete)
        worker.failed.connect(self._capture_error)
        worker.finished.connect(self._capture_finished)
        self._update_actions()
        worker.start()

    def _capture_progress(self, message: str) -> None:
        self._set_hint(f"{self._capture_label()}: {message}")

    def _capture_complete(self, result) -> None:
        if self._capture_worker is None or self._capture_worker.cancel_event.is_set():
            return
        if self.circuit.to_dict() != self._capture_worker.snapshot:
            self._capture_error("Circuit changed during capture; result discarded. Run again.")
            return
        try:
            if self.coordinator is None:
                # The firmware runner owns its backend; publishing needs no analog engine.
                self.coordinator = SimulationCoordinator(self.engine)
            self.coordinator.publish_capture(self.circuit, result.simulation, result.extracted,
                                             deck=result.metadata.get("deck", ""))
            co = self.coordinator
            self.scene.apply_results(co.extracted, co.latest_node_voltages, co.latest_currents)
            series = {p.label: co.probe_series(self.circuit, p.probe_id) for p in self.circuit.probes.values()}
            currents = {p.label: co.current_probe_series(self.circuit, p.probe_id)
                        for p in self.circuit.current_probes.values()}
            self.graph.set_data(co.history_t, series, currents)
            self._update_scope()
            self._update_logic_analyser()
            self._update_counter_and_protocols()
            self._update_terminal_from_capture()
            self._update_debugger_from_capture()
            self.inspector.update_live_pins(co.extracted, co.latest_node_voltages)
            self._arm_timeline()
            self.graph.capture_status.setText(
                f"{self._capture_label()} | {result.backend} | {len(co.history_t)} samples | {len(series)} voltage, {len(currents)} current probes")
            self.last_capture = result
            self.sim_state = "paused"
            self.engine_label.setText(f"engine: {result.backend}")
            self.sim_label.setText(f"{self._capture_label()}: {co.current_time_s * 1000:.1f} ms COMPLETE")
            self._set_hint(f"{self._capture_label()} complete using {result.backend}")
        except Exception as exc:
            self._capture_error(str(exc))

    def _capture_error(self, message: str) -> None:
        self.sim_state = "stopped"
        self.last_capture = None
        if self.coordinator:
            self.coordinator.reset()
        self.scene.clear_results()
        self._clear_plots()
        prefix = "MCU capture" if self._has_real_mcu() else "Transient capture"
        self.sim_label.setText(f"{prefix} FAILED")
        self._set_hint(f"{prefix} error: {message}")
        if not self.suppress_dialogs:
            QMessageBox.critical(self, "MCU capture error", message)

    def _capture_finished(self) -> None:
        worker = self._capture_worker
        self._capture_worker = None
        if worker.cancel_event.is_set():
            self.sim_state = "stopped"
            self.last_capture = None
            if self.coordinator:
                self.coordinator.reset()
            self.scene.clear_results()
            self._clear_plots()
            self._update_engine_label()
            self.sim_label.setText(f"{'MCU capture' if self._has_real_mcu() else 'Transient capture'} CANCELLED")
            self._set_hint(f"{self._capture_label()} cancelled")
        worker.deleteLater()
        self._update_actions()
        if self._close_after_capture:
            self._close_after_capture = False
            QTimer.singleShot(0, self.close)

    def _tick(self) -> None:
        if self.sim_state != "running":
            return
        if self._advance():
            self._timer.start(TICK_MS)   # next slice only after this one finished: natural throttling

    def _advance(self, dt_override: float | None = None) -> bool:
        """Run one slice and refresh all views. Returns False (and pauses) on engine errors."""
        if self._has_live_mcu_target():
            return self._advance_live_mcu(dt_override)
        assert self.coordinator is not None
        self._step_builtin_silicon_cores(dt_override or SLICE_DT)
        try:
            self.coordinator.step_slice(self.circuit, dt_override or SLICE_DT)
        except SimulationError as exc:
            self.pause()
            self.scene.clear_results()
            self._clear_plots()
            self.statusBar().showMessage(f"Simulation error: {exc}", 8000)
            if not self.suppress_dialogs:
                QMessageBox.critical(self, "Simulation error", str(exc))
            return False
        co = self.coordinator
        self.scene.apply_results(co.extracted, co.latest_node_voltages, co.latest_currents)
        series = {p.label: co.probe_series(self.circuit, p.probe_id) for p in self.circuit.probes.values()}
        self.graph.set_data(co.history_t, series,
                {p.label: co.current_probe_series(self.circuit, p.probe_id) for p in self.circuit.current_probes.values()})
        self._update_scope()
        self._update_logic_analyser()
        self._update_counter_and_protocols()
        self._update_debugger_from_capture()
        self.inspector.update_live_pins(co.extracted, co.latest_node_voltages)
        self.sim_label.setText(f"t = {co.current_time_s * 1e3:.1f} ms   {self.sim_state.upper()}")
        return True

    # ------------------------------------------------- live interactive MCU
    def _step_builtin_silicon_cores(self, dt_s: float) -> None:
        """Step live built-in PyBoard / 8051 / ARM Cortex-M / MSP430 cores coupled with ngspice."""
        if not hasattr(self, "_silicon_cores"):
            self._silicon_cores: dict[str, object] = {}
        co = self.coordinator
        volts = co.latest_node_voltages if co else {}
        ext = co.extracted if co else None
        t_now = co.current_time_s if co else 0.0
        for comp in self.circuit.components.values():
            if comp.kind == ComponentKind.PYBOARD:
                from ..mcu.pyboard_core import PyBoardCore
                core = self._silicon_cores.get(comp.ref)
                if not isinstance(core, PyBoardCore):
                    core = PyBoardCore(script=str(comp.params.get("script", "")),
                                       v_high=parse_spice_value(comp.params.get("v_high", "3.3")))
                    self._silicon_cores[comp.ref] = core
                adc_in = {}
                if ext is not None:
                    for ch in ("ADC0", "ADC1"):
                        n = ext.pin_to_node.get(f"{comp.ref}.{ch}")
                        if n in volts:
                            adc_in[ch] = volts[n]
                core.step(t_now, adc=adc_in)
                mask = sum((1 << i) for i in range(6) if core.pins.get(f"D{i}", 0))
                self.circuit.set_param(comp.ref, "pins_mask", str(mask), record=False)
                if core.uart_tx:
                    self.terminal.append_rx(bytes(core.uart_tx))
                    core.uart_tx.clear()
                self.debugger.update_registers({"STEP": core.step_count, **{k: int(v) for k, v in core.pins.items()}})
            elif comp.kind == ComponentKind.AT89C51:
                from ..mcu.mcs51_core import MCS51Core
                core = self._silicon_cores.get(comp.ref)
                if not isinstance(core, MCS51Core):
                    core = MCS51Core(clock_hz=parse_spice_value(comp.params.get("clock_hz", "12e6")))
                    fw = str(comp.params.get("firmware", "")).strip()
                    if fw and Path(fw).is_file():
                        core.load_hex_file(fw)
                    else:
                        core.write_direct(0x90, int(parse_spice_value(comp.params.get("p1_latch", "255"))) & 0xFF)
                    self._silicon_cores[comp.ref] = core
                core.run_for_seconds(min(dt_s, 1e-4))
                self.circuit.set_param(comp.ref, "p1_latch", str(core.read_direct(0x90)), record=False)
                if core.uart_tx:
                    self.terminal.append_rx(bytes(core.uart_tx))
                    core.uart_tx.clear()
                self.debugger.update_registers(core.registers())
                self.debugger.load_raw_memory(bytes(core.iram), base_addr=0)
            elif comp.kind == ComponentKind.STM32F407:
                try:
                    from ..silicon.arm_cortex_m import CortexMCore
                except ImportError:
                    continue
                core = self._silicon_cores.get(comp.ref)
                if not isinstance(core, CortexMCore):
                    core = CortexMCore(variant="STM32F407VG",
                                       clock_hz=parse_spice_value(comp.params.get("clock_hz", "168e6")),
                                       strict_clock_gate=False)
                    fw = str(comp.params.get("firmware", "")).strip()
                    if fw and Path(fw).is_file():
                        core.load_binary(Path(fw).read_bytes())
                    else:
                        core.gpio["GPIOA"].odr = int(parse_spice_value(comp.params.get("pa_odr", "0"))) & 0xFFFF
                    self._silicon_cores[comp.ref] = core
                if str(comp.params.get("firmware", "")).strip():
                    core.run_cycles(100)
                    self.circuit.set_param(comp.ref, "pa_odr", str(core.gpio["GPIOA"].odr), record=False)
                if core.uart_tx:
                    self.terminal.append_rx(bytes(core.uart_tx))
                    core.uart_tx.clear()
                self.debugger.update_registers(core.registers())
            elif comp.kind == ComponentKind.MSP430G2553:
                try:
                    from ..silicon.msp430_core import MSP430Core
                except ImportError:
                    continue
                core = self._silicon_cores.get(comp.ref)
                if not isinstance(core, MSP430Core):
                    core = MSP430Core(variant="MSP430G2553",
                                      clock_hz=parse_spice_value(comp.params.get("clock_hz", "16e6")))
                    core.mem[0x0021] = int(parse_spice_value(comp.params.get("p1_out", "0"))) & 0xFF
                    self._silicon_cores[comp.ref] = core
                self.debugger.update_registers(core.registers())

    def _close_live_mcu(self) -> None:
        if hasattr(self, "_silicon_cores"):
            self._silicon_cores.clear()
        if self._live_mcu is not None:
            try:
                self._live_mcu.close()
            except Exception:
                pass
            self._live_mcu = None

    def _ensure_live_mcu(self):
        if self._live_mcu is not None:
            return self._live_mcu
        from ..link.simulation import LinkSimulation
        from ..tempdirs import TemporaryDirectory
        self._live_mcu_tmp = TemporaryDirectory(prefix="pyvsm_live_mcu_")
        plant_path = Path(self._live_mcu_tmp.name) / "live_circuit.json"
        save_project(self.circuit, plant_path)
        sim = LinkSimulation(plant_path, engine=self.engine)
        sim.circuit = self.circuit
        self._live_mcu = sim
        self.debugger.load_firmware_hex(sim.firmware)
        self.debugger.show()
        if any(c.kind == ComponentKind.VIRTUAL_TERMINAL for c in self.circuit.components.values()):
            self.terminal.show()
        return sim

    def _advance_live_mcu(self, dt_override: float | None = None) -> bool:
        try:
            sim = self._ensure_live_mcu()
            sim.step(dt_override or SLICE_DT)
        except Exception as exc:
            self.pause()
            self._close_live_mcu()
            self.statusBar().showMessage(f"Live MCU error: {exc}", 8000)
            if not self.suppress_dialogs:
                QMessageBox.critical(self, "Live MCU simulation error", str(exc))
            return False
        el = sim._electrical
        volts = {node: vals[-1] for node, vals in el.node_voltages.items()}
        volts["0"] = 0.0
        currents = {name: vals[-1] for name, vals in el.branch_currents.items()}
        self.scene.apply_results(sim.ext, volts, currents)
        if sim.uart_tx:
            self.terminal.append_rx(bytes(sim.uart_tx))
            sim.uart_tx.clear()
        pin_rows = []
        watch_vals: dict[str, str] = {n: format_si(v, "V") for n, v in volts.items()}
        for pin in sim.comp.pins:
            node = sim.ext.pin_to_node.get(f"{sim.comp.ref}.{pin.name}", "?")
            v = volts.get(node, 0.0)
            duty = sim.duty.get(pin.name)
            state_str = f"duty={duty * 100:.0f}%" if duty is not None else ("HIGH" if v >= sim.supply_v / 2 else "LOW")
            pin_rows.append((pin.name, node, format_si(v, "V"), state_str))
            watch_vals[pin.name] = format_si(v, "V")
        for probe in self.circuit.probes.values():
            node = sim.ext.point_to_node.get(probe.grid_pos)
            if node in volts:
                watch_vals[probe.label] = format_si(volts[node], "V")
        summary = self.debugger.format_cpu_summary(
            sim.comp.kind.value, sim.backend, sim.sim_time_s, sim.cycles, sim.clock_hz, sim.supply_v
        )
        self.debugger.update_state(summary=summary, pin_rows=pin_rows, values=watch_vals)
        self.sim_label.setText(f"LIVE MCU t = {sim.sim_time_s * 1e3:.1f} ms   {self.sim_state.upper()}")
        return True

    def _step_live_mcu_dt(self, dt_s: float) -> None:
        if not self._ensure_engine():
            return
        if self.sim_state == "stopped" and not self.show_erc():
            return
        self.sim_state = "paused"
        self.scene.set_interactive(True)
        self._advance(dt_override=dt_s)
        self._update_actions()

    def _reset_live_mcu(self) -> None:
        if self._live_mcu is not None:
            self._live_mcu.reset()
            self.terminal.clear_buffer()
            self._advance_live_mcu(SLICE_DT)

    def _on_terminal_tx(self, data: bytes) -> None:
        if self._live_mcu is not None:
            self._live_mcu.queue_uart(data)

    # ------------------------------------------------------------ instruments
    def _clear_plots(self) -> None:
        self._reset_timeline()
        self.graph.clear()
        self.scope.clear()
        self.logic_analyser.clear()
        self.terminal.clear_buffer()
        self.debugger.clear()
        self.counter.clear()
        self.protocol_debugger.clear()

    # ---------------------------------------------------------- capture replay
    def _reset_timeline(self) -> None:
        self._animation.stop()
        self.act_animate.setChecked(False)
        self.act_animate.setEnabled(False)
        self.timeline.blockSignals(True)
        self.timeline.setRange(0, 0)
        self.timeline.blockSignals(False)
        self.timeline.setEnabled(False)
        self.timeline_label.setText("t = --")
        self.graph.set_playhead(None)

    def _arm_timeline(self) -> None:
        samples = len(self.coordinator.history_t) if self.coordinator else 0
        if samples < 2:
            return
        self.timeline.blockSignals(True)
        self.timeline.setRange(0, samples - 1)
        self.timeline.setValue(samples - 1)
        self.timeline.blockSignals(False)
        self.timeline.setEnabled(True)
        self.act_animate.setEnabled(True)
        self.timeline_label.setText(f"t = {format_si(self.coordinator.history_t[-1], 's')}")

    def _show_instant(self, index: int) -> None:
        co = self.coordinator
        if co is None or co.extracted is None or not 0 <= index < len(co.history_t):
            return
        volts = {node: values[index] for node, values in co.history_v.items()}
        volts["0"] = 0.0
        currents = {name: values[index] for name, values in co.history_i.items()}
        self.scene.apply_results(co.extracted, volts, currents)
        self.graph.set_playhead(co.history_t[index])
        self.timeline_label.setText(f"t = {format_si(co.history_t[index], 's')}")

    def toggle_animation(self, on: bool) -> None:
        co = self.coordinator
        if not on or co is None or len(co.history_t) < 2:
            self._animation.stop()
            self.act_animate.setChecked(False)
            return
        if self.timeline.value() >= self.timeline.maximum():
            self.timeline.setValue(0)
        duration = co.history_t[-1] - co.history_t[0]
        # Real time for captures of a second or more; shorter ones are slowed to about 4 s.
        self._animation_speed = 1.0 if duration >= 1.0 else duration / 4.0
        self._animation_origin = (time.monotonic(), co.history_t[self.timeline.value()])
        self._animation.start()

    def _animate_tick(self) -> None:
        co = self.coordinator
        if co is None or len(co.history_t) < 2:
            self.toggle_animation(False)
            return
        wall, start = self._animation_origin
        target = start + (time.monotonic() - wall) * self._animation_speed
        index = min(bisect.bisect_left(co.history_t, target), len(co.history_t) - 1)
        self.timeline.setValue(index)
        if index >= len(co.history_t) - 1:
            self.toggle_animation(False)

    def _update_scope(self) -> None:
        """Feed the first OSCILLOSCOPE part's A-D nets from the published capture."""
        scopes = [c for c in self.circuit.components.values() if c.kind == ComponentKind.OSCILLOSCOPE]
        co = self.coordinator
        if not scopes or co is None or co.extracted is None:
            return
        comp, ext = scopes[0], co.extracted
        nodes = ext.pin_to_node
        shared = {}
        for node in nodes.values():
            shared[node] = shared.get(node, 0) + 1
        channels, nets = {}, {}
        for c in SCOPE_CHANNELS:
            node = nodes[f"{comp.ref}.{c}"]
            # A net reaching only this input is an unconnected channel.
            connected = shared[node] > 1
            channels[c] = co._node_series(node) if connected else None
            nets[c] = node if connected else None
        self.scope.set_capture(comp.ref, co.history_t, channels, nets)
        self.scope.show()
        self.scope.raise_()

    def _update_logic_analyser(self) -> None:
        """Feed the first LOGIC_ANALYSER part's D0-D7 nets from the published capture."""
        las = [c for c in self.circuit.components.values() if c.kind == ComponentKind.LOGIC_ANALYSER]
        co = self.coordinator
        if not las or co is None or co.extracted is None:
            return
        comp, ext = las[0], co.extracted
        nodes = ext.pin_to_node
        shared: dict[str, int] = {}
        for node in nodes.values():
            shared[node] = shared.get(node, 0) + 1
        channels, nets = {}, {}
        for ch in LOGIC_ANALYSER_CHANNELS:
            node = nodes[f"{comp.ref}.{ch}"]
            connected = shared[node] > 1
            channels[ch] = co._node_series(node) if connected else None
            nets[ch] = node if connected else None
        thr = parse_spice_value(comp.params.get("threshold", "2.5"))
        self.logic_analyser.set_capture(comp.ref, co.history_t, channels, nets, threshold_v=thr)
        self.logic_analyser.show()
        self.logic_analyser.raise_()

    def _update_terminal_from_capture(self) -> None:
        terms = [c for c in self.circuit.components.values() if c.kind == ComponentKind.VIRTUAL_TERMINAL]
        lcds = [c for c in self.circuit.components.values() if c.kind == ComponentKind.LCD_16X2]
        co = self.coordinator
        if co is None or co.extracted is None or len(co.history_t) < 4:
            return
        ext = co.extracted
        if terms:
            comp = terms[0]
            rx_node = ext.pin_to_node.get(f"{comp.ref}.RX")
            if rx_node and rx_node != "0":
                baud = parse_spice_value(comp.params.get("baud", "9600"))
                self.terminal.decode_waveform(co.history_t, co._node_series(rx_node), baud=baud)
                self.terminal.show()
        for lcd in lcds:
            rx_node = ext.pin_to_node.get(f"{lcd.ref}.RX")
            if rx_node and rx_node != "0":
                from .protocol_decoders import decode_uart
                baud = parse_spice_value(lcd.params.get("baud", "9600"))
                frames = decode_uart(co.history_t, co._node_series(rx_node), baud=baud)
                if frames:
                    text = "".join(str(f.get("char", "")) for f in frames)
                    lines = text.splitlines()
                    item = self.scene._items.get(lcd.ref)
                    if item is not None:
                        item.lcd_lines = (lines[0][:16] if lines else "", lines[1][:16] if len(lines) > 1 else "")
                        item.update()

    def _update_counter_and_protocols(self) -> None:
        co = self.coordinator
        if co is None or co.extracted is None or len(co.history_t) < 2:
            return
        ext = co.extracted
        counters = [c for c in self.circuit.components.values() if c.kind == ComponentKind.COUNTER_TIMER]
        if counters:
            comp = counters[0]
            node = ext.pin_to_node.get(f"{comp.ref}.IN")
            if node and node != "0":
                thr = parse_spice_value(comp.params.get("threshold", "2.5"))
                self.counter.set_capture(comp.ref, co.history_t, co._node_series(node), threshold=thr)
                item = self.scene._items.get(comp.ref)
                if item is not None:
                    item.meter_text = self.counter.summary_text()
                    item.update()
                self.counter.show()

        # Live RC Servo horn angle from measured PWM pulse width (1.0..2.0 ms -> 0..180 deg)
        for comp in self.circuit.components.values():
            if comp.kind == ComponentKind.SERVO_MOTOR:
                node = ext.pin_to_node.get(f"{comp.ref}.PWM")
                if node and node != "0":
                    from .counter_dock import measure_counter_waveform
                    m = measure_counter_waveform(co.history_t, co._node_series(node), threshold=2.5)
                    if m.pulse_width_s == m.pulse_width_s and 0.5e-3 <= m.pulse_width_s <= 2.5e-3:
                        ang = max(0.0, min(180.0, (m.pulse_width_s - 1.0e-3) / 1.0e-3 * 180.0))
                        item = self.scene._items.get(comp.ref)
                        if item is not None:
                            item.servo_angle = ang
                            item.update()

        from .protocol_dock import format_i2c_event, format_spi_frame
        all_rows: list[tuple[str, float, str, str]] = []
        for comp in self.circuit.components.values():
            if comp.kind == ComponentKind.I2C_DEBUGGER:
                scl = ext.pin_to_node.get(f"{comp.ref}.SCL")
                sda = ext.pin_to_node.get(f"{comp.ref}.SDA")
                if scl and sda and scl != "0" and sda != "0":
                    thr = parse_spice_value(comp.params.get("threshold", "2.5"))
                    from .protocol_decoders import decode_i2c
                    events = decode_i2c(co.history_t, co._node_series(scl), co._node_series(sda), threshold=thr)
                    all_rows.extend((comp.ref, float(ev["time_s"]), "I2C", format_i2c_event(ev)) for ev in events)
                    item = self.scene._items.get(comp.ref)
                    if item is not None:
                        item.meter_text = f"{len(events)} ev" if events else "I2C IDLE"
                        item.update()
            elif comp.kind == ComponentKind.SPI_DEBUGGER:
                sck = ext.pin_to_node.get(f"{comp.ref}.SCK")
                mosi = ext.pin_to_node.get(f"{comp.ref}.MOSI")
                miso = ext.pin_to_node.get(f"{comp.ref}.MISO")
                cs = ext.pin_to_node.get(f"{comp.ref}.CS")
                if sck and mosi and sck != "0" and mosi != "0":
                    thr = parse_spice_value(comp.params.get("threshold", "2.5"))
                    mode = int(comp.params.get("mode", "0"))
                    from .protocol_decoders import decode_spi
                    frames = decode_spi(
                        co.history_t, co._node_series(sck), co._node_series(mosi),
                        miso_v=co._node_series(miso) if miso and miso != "0" else None,
                        cs_v=co._node_series(cs) if cs and cs != "0" else None,
                        threshold=thr, cpol=(mode >> 1) & 1, cpha=mode & 1,
                    )
                    all_rows.extend((comp.ref, float(ev["time_s"]), "SPI", format_spi_frame(ev)) for ev in frames)
                    item = self.scene._items.get(comp.ref)
                    if item is not None:
                        item.meter_text = f"{len(frames)} B" if frames else "SPI IDLE"
                        item.update()
        if all_rows:
            self.protocol_debugger.set_events(all_rows)
            self.protocol_debugger.show()

    def _update_debugger_from_capture(self) -> None:
        co = self.coordinator
        if co is None or co.extracted is None:
            return
        volts = dict(co.latest_node_voltages)
        volts["0"] = 0.0
        watch_vals = {n: format_si(v, "V") for n, v in volts.items()}
        for probe in self.circuit.probes.values():
            node = co.extracted.point_to_node.get(probe.grid_pos)
            if node in volts:
                watch_vals[probe.label] = format_si(volts[node], "V")
        mcus = [c for c in self.circuit.components.values() if c.kind in MCU_KINDS]
        pin_rows: list[tuple[str, str, str, str]] = []
        if mcus:
            mcu = mcus[0]
            for pin in mcu.pins:
                node = co.extracted.pin_to_node.get(f"{mcu.ref}.{pin.name}", "?")
                v = volts.get(node, 0.0)
                pin_rows.append((pin.name, node, format_si(v, "V"), "HIGH" if v >= 2.5 else "LOW"))
            summary = f"{mcu.kind.value}  |  t={format_si(co.current_time_s, 's')}  |  {len(co.history_t)} samples"
        else:
            for node, v in sorted(volts.items()):
                if node != "0":
                    pin_rows.append((node, node, format_si(v, "V"), "ANALOG"))
            summary = f"Circuit  |  t={format_si(co.current_time_s, 's')}  |  {len(volts) - 1} active nodes"
        self.debugger.update_state(summary=summary, pin_rows=pin_rows, values=watch_vals)


__all__ = ["MainWindow", "install_instructions", "PROBE"]
