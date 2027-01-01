"""Source level part of the debugger dock: C source with breakpoints and variables, and the list of breakpoints."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPolygon, QShortcut, QTextCursor, QTextFormat
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QFileDialog, QHeaderView, QLabel, QPlainTextEdit,
                               QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget)

from ..debug import DwarfError, Mcs51Program, PicProgram, Program, load_program, sidecar
from ..debug.pic_program import sidecar as cod_file
from ..debug.sources import find_source
from ..model import format_si
from .flow import FlowLayout

# Translucent, so that the text stays readable in the light and the dark theme.
_CURRENT, _CHANGED = QColor(255, 196, 0, 80), QColor(255, 196, 0, 80)
_DOT, _ARROW = QColor("#d23b3b"), QColor("#e09a00")
KINDS = {"above": "goes above", "below": "goes below", "rising": "rising edge", "falling": "falling edge", "edge": "any edge"}


class _Gutter(QWidget):
    def __init__(self, view: "SourceView") -> None:
        super().__init__(view)
        self.view = view
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click a line number to set or remove a breakpoint. Bold numbers have machine code.")

    def sizeHint(self) -> QSize:
        return QSize(self.view.gutter_width(), 0)

    def paintEvent(self, event) -> None:
        self.view.paint_gutter(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            line = self.view.cursorForPosition(QPoint(0, int(event.position().y()))).blockNumber() + 1
            self.view.line_clicked.emit(line)


class SourceView(QPlainTextEdit):
    """Read-only text with line numbers, breakpoint dots and an arrow at the current line."""
    line_clicked = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("dbgSource")
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setStyleSheet("font-family:Consolas,'DejaVu Sans Mono',monospace; font-size:9pt;")
        self.code_lines: set[int] = set()
        self.breakpoints: set[int] = set()
        self.current = 0
        self.gutter = _Gutter(self)
        self.blockCountChanged.connect(self._fit)
        self.updateRequest.connect(self._scrolled)
        self._fit()

    def gutter_width(self) -> int:
        return 24 + self.fontMetrics().horizontalAdvance("9") * max(3, len(str(self.blockCount())))

    def _fit(self, *_args) -> None:
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)

    def _scrolled(self, rect, dy: int) -> None:
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        area = self.contentsRect()
        self.gutter.setGeometry(QRect(area.left(), area.top(), self.gutter_width(), area.height()))

    def paint_gutter(self, event) -> None:
        painter = QPainter(self.gutter)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(event.rect(), QColor(128, 128, 128, 40))
        font, width = self.font(), self.gutter.width()
        block, height = self.firstVisibleBlock(), self.fontMetrics().height()
        ink = self.palette().text().color()
        while block.isValid():
            top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
            if top > event.rect().bottom():
                break
            line = block.blockNumber() + 1
            if line in self.breakpoints:
                painter.setPen(Qt.NoPen)
                painter.setBrush(_DOT)
                painter.drawEllipse(QRect(3, top + (height - 10) // 2, 10, 10))
            if line == self.current:
                middle = top + height // 2
                painter.setPen(Qt.NoPen)
                painter.setBrush(_ARROW)
                painter.drawPolygon(QPolygon([QPoint(5, middle - 5), QPoint(13, middle), QPoint(5, middle + 5)]))
            has_code = line in self.code_lines
            font.setBold(has_code)
            painter.setFont(font)
            painter.setPen(ink if has_code else QColor(128, 128, 128))
            painter.drawText(QRect(0, top, width - 6, height), Qt.AlignRight | Qt.AlignVCenter, str(line))
            block = block.next()

    def show_text(self, text: str, code_lines: set[int]) -> None:
        self.code_lines, self.current = code_lines, 0
        self.setPlainText(text)
        self.setExtraSelections([])

    def set_current(self, line: int) -> None:
        """Mark a line and scroll to it; 0 removes the mark."""
        self.current = line
        selections = []
        block = self.document().findBlockByNumber(line - 1) if line else None
        if block is not None and block.isValid():
            mark = QTextEdit.ExtraSelection()
            mark.format.setBackground(_CURRENT)
            mark.format.setProperty(QTextFormat.FullWidthSelection, True)
            mark.cursor = QTextCursor(block)
            selections.append(mark)
            self.setTextCursor(QTextCursor(block))
            top, bottom = self.firstVisibleBlock().blockNumber(), self.cursorForPosition(QPoint(0, self.viewport().height() - 1)).blockNumber()
            if not top + 2 < line < bottom - 1:         # keep the text still while the line stays well inside
                self.centerCursor()
        self.setExtraSelections(selections)
        self.gutter.update()


def _table(name: str, headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setObjectName(name)
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setWordWrap(False)
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(22)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    table.horizontalHeader().setStretchLastSection(True)
    return table


class SourcePanel(QWidget):
    """Source of one controller at a time, with its variables while the simulation is paused."""
    breakpoints_changed = Signal()
    step_requested = Signal(str, str)           # controller, "into" / "over" / "out"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.breakpoints: set[tuple[str, str, int]] = set()         # controller, file, line
        self._firmware: dict[str, Path | None] = {}
        self._programs: dict[str, tuple[tuple, Program | Mcs51Program | PicProgram | str]] = {}
        self.mcs51: set[str] = set()                # the controllers whose source information is beside a HEX file
        self.pic: set[str] = set()                  # the same, with the .cod file of gputils
        self._folders: list[Path] = []
        self._states: dict[str, dict] = {}
        self._previous: dict[tuple, str] = {}
        self._shown: tuple = ()

        bar = FlowLayout()
        bar.setSpacing(4)
        self.controller_box, self.file_box = QComboBox(), QComboBox()
        self.controller_box.setObjectName("dbgController")
        self.controller_box.setToolTip("Controller")
        self.file_box.setObjectName("dbgSourceFile")
        self.file_box.setToolTip("Source file")
        for box in (self.controller_box, self.file_box):
            box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.controller_box.currentTextChanged.connect(lambda _text: self._controller_changed())
        self.file_box.currentIndexChanged.connect(lambda _index: self._show_file())
        bar.addWidget(self.controller_box)
        bar.addWidget(self.file_box)
        self.step_buttons = {}
        for kind, text, key, tip in (("into", "Step into", "F11", "Run to the next source line, also in a called function"),
                                     ("over", "Step over", "Ctrl+F11", "Run to the next source line of this function"),
                                     ("out", "Step out", "Shift+F11", "Run until this function returns")):
            button = QPushButton(text)
            button.setObjectName(f"dbgStep{kind.capitalize()}")
            button.setToolTip(f"{tip} ({key})")
            button.setShortcut(QKeySequence(key))
            button.setEnabled(False)
            button.clicked.connect(lambda _=False, k=kind: self.step_requested.emit(self.controller, k))
            self.step_buttons[kind] = button
            bar.addWidget(button)
        self.locate_button = QPushButton("Locate source...")
        self.locate_button.setObjectName("dbgLocateSource")
        self.locate_button.clicked.connect(self._locate_dialog)
        self.locate_button.hide()
        bar.addWidget(self.locate_button)

        self.position = QLabel("")
        self.position.setObjectName("dbgPosition")
        self.position.setWordWrap(True)
        self.view = SourceView()
        self.view.line_clicked.connect(self.toggle_breakpoint)
        QShortcut(QKeySequence("F9"), self.view, lambda: self.toggle_breakpoint(self.view.textCursor().blockNumber() + 1),
                  context=Qt.WidgetShortcut)
        self.variables = _table("dbgVariables", ["Name", "Value", "Type"])
        split = QSplitter(Qt.Vertical)
        split.addWidget(self.view)
        split.addWidget(self.variables)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addLayout(bar)
        layout.addWidget(self.position)
        layout.addWidget(split, 1)
        self._say("")

    # ------------------------------------------------------------- controllers
    @property
    def controller(self) -> str:
        return self.controller_box.currentText()

    @property
    def file(self) -> str:
        return self.file_box.currentData() or ""

    def set_controllers(self, firmware: dict[str, Path | None]) -> None:
        """The controllers whose source can be shown, and their firmware files."""
        if firmware == self._firmware and all(self._fresh(ref) for ref in self._programs):
            return
        self._firmware = dict(firmware)
        kept = self.controller
        self.controller_box.blockSignals(True)
        self.controller_box.clear()
        self.controller_box.addItems(list(firmware))
        self.controller_box.setCurrentText(kept)
        self.controller_box.blockSignals(False)
        self._controller_changed()

    def _stamp(self, ref: str) -> tuple:
        path = self._firmware.get(ref)
        try:
            find = sidecar if ref in self.mcs51 else cod_file if ref in self.pic else None
            beside = find(path) if path and find else None
            return path, path.stat().st_mtime_ns if path else 0, beside, beside.stat().st_mtime_ns if beside else 0
        except OSError:
            return path, 0

    def _fresh(self, ref: str) -> bool:
        return self._programs[ref][0] == self._stamp(ref)

    def program(self, ref: str) -> Program | str:
        """Debug information of a controller's firmware, or why there is none."""
        if ref not in self._programs or not self._fresh(ref):
            path = self._firmware.get(ref)
            try:
                found = load_program(path, ref in self.mcs51, ref in self.pic) if path else f"{ref} has no firmware file; double-click the part to choose one."
            except (DwarfError, OSError) as exc:
                found = f"{path.name}: {exc}"
            self._programs[ref] = self._stamp(ref), found
        return self._programs[ref][1]

    def _controller_changed(self) -> None:
        ref = self.controller
        program = self.program(ref) if ref else "Place a controller and give it an ELF file compiled with -g, an 8051 a HEX file with its .cdb or listing, or a PIC a HEX file with its .cod."
        self.file_box.blockSignals(True)
        self.file_box.clear()
        if isinstance(program, (Program, Mcs51Program, PicProgram)):
            for file in program.files:
                self.file_box.addItem(file.rsplit("/", 1)[-1], file)
            self.file_box.setCurrentIndex(max(0, self.file_box.findData(program.main_file())))
        self.file_box.blockSignals(False)
        self._shown = ()
        if isinstance(program, (Program, Mcs51Program, PicProgram)):
            self._show_file()
            self._show_state()
        else:
            self._say(program)
            self._fill_variables([])

    def _say(self, text: str) -> None:
        self.view.show_text("", set())
        self.position.setText(text)
        self.position.setVisible(bool(text))

    # ------------------------------------------------------------------ source
    def _show_file(self) -> None:
        ref, file = self.controller, self.file
        program = self.program(ref) if ref else ""
        if not isinstance(program, (Program, Mcs51Program, PicProgram)) or not file:
            return
        if self._shown != (ref, file, program):
            path = find_source(file, program.path, self._folders)
            text = path.read_text(encoding="utf-8", errors="replace") if path else f"/* {file} was not found next to the firmware. */"
            self.locate_button.setVisible(path is None)
            self.view.show_text(text, program.code_lines(file) if path else set())
            self._shown = ref, file, program
        self._mark()

    def _locate_dialog(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, f"Folder of {self.file}")
        if folder:
            self.add_source_folder(folder)

    def add_source_folder(self, folder: str | Path) -> None:
        self._folders.append(Path(folder))
        self._shown = ()
        self._show_file()

    def _mark(self) -> None:
        self.view.breakpoints = {line for ref, file, line in self.breakpoints if (ref, file) == (self.controller, self.file)}
        state = self._states.get(self.controller, {})
        self.view.set_current(state.get("line", 0) if state.get("file") == self.file else 0)

    def toggle_breakpoint(self, line: int) -> None:
        """Set or remove the breakpoint of a line; a line without code uses the next one that has some."""
        program = self.program(self.controller) if self.controller else ""
        if not isinstance(program, (Program, Mcs51Program, PicProgram)):
            return
        line = program.breakpoint(self.file, line)[0]
        if line:
            self.breakpoints ^= {(self.controller, self.file, line)}
            self.view.breakpoints = {n for ref, file, n in self.breakpoints if (ref, file) == (self.controller, self.file)}
            self.view.gutter.update()
            self.breakpoints_changed.emit()

    # ------------------------------------------------------------------- state
    def breakpoint_at_stop(self, ref: str) -> tuple:
        """The breakpoint at which a paused controller is. Its line can be the header of the function that is shown."""
        program, pc = self.program(ref), self._states.get(ref, {}).get("pc")
        return next((item for item in sorted(self.breakpoints) if item[0] == ref and isinstance(program, (Program, Mcs51Program, PicProgram))
                     and pc in program.breakpoint(item[1], item[2])[1]), ())

    def show_states(self, states: dict[str, dict], focus: str = "") -> None:
        """Positions of the paused controllers; none while the simulation runs."""
        self._states = states
        if focus and focus != self.controller:
            self.controller_box.setCurrentText(focus)
        self._show_state()

    def _show_state(self) -> None:
        state = self._states.get(self.controller)
        ready = bool(state) and "problem" not in state
        for button in self.step_buttons.values():
            button.setEnabled(ready)
        if not state:
            self.view.set_current(0)
            if isinstance(self.program(self.controller) if self.controller else "", (Program, Mcs51Program, PicProgram)):
                self.position.hide()
            return
        if not ready:
            return                                      # the message about the firmware file is already there
        index = self.file_box.findData(state["file"])
        if index >= 0 and index != self.file_box.currentIndex():
            self.file_box.setCurrentIndex(index)
        self._mark()
        calls = " < ".join(name or "?" for name, _file, _line in state["stack"])
        place = f"{state['file'].rsplit('/', 1)[-1]}:{state['line']}" if state["line"] else f"0x{state['pc']:X} (no source line)"
        self.position.setText(f"{place}   {calls}")
        self.position.show()
        self._fill_variables(state["variables"])

    def _fill_variables(self, rows: list[tuple]) -> None:
        self.variables.setRowCount(len(rows))
        now = {}
        for r, (scope, name, kind, text) in enumerate(rows):
            key = self.controller, scope, name
            now[key] = text
            changed = self._previous.get(key, text) != text
            for c, value in enumerate((name, text, kind)):
                item = QTableWidgetItem(value)
                item.setToolTip(f"{scope} {kind} {name} = {text}")
                if scope == "local" and c == 0:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                if changed:
                    item.setBackground(_CHANGED)
                self.variables.setItem(r, c, item)
        self._previous = now


class BreakpointPanel(QWidget):
    """All breakpoints, and the form for conditions on nets."""
    changed = Signal()
    line_removed = Signal(tuple)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.conditions: list[tuple[str, str, float, str]] = []     # net or pin, kind, value, label
        self._lines: list[tuple[str, str, int]] = []
        self._nets: dict[str, str] = {}
        self._of_probes: list[tuple] = []       # conditions that belong to a voltage probe on the sheet
        bar = FlowLayout()
        bar.setSpacing(4)
        self.net_box = QComboBox()
        self.net_box.setObjectName("dbgConditionNet")
        self.net_box.setEditable(True)
        self.net_box.setMinimumWidth(110)
        self.net_box.setToolTip("Probe, net name or pin (for example R1.B)")
        self.kind_box = QComboBox()
        self.kind_box.setObjectName("dbgConditionKind")
        for kind, text in KINDS.items():
            self.kind_box.addItem(text, kind)
        self.value_box = QDoubleSpinBox()
        self.value_box.setObjectName("dbgConditionValue")
        self.value_box.setRange(-10000, 10000)
        self.value_box.setDecimals(4)
        self.value_box.setValue(2.5)
        self.value_box.setSuffix(" V")
        self.kind_box.currentIndexChanged.connect(lambda _index: self._explain())
        self.add_button = QPushButton("Add condition")
        self.add_button.setObjectName("dbgAddCondition")
        self.add_button.clicked.connect(lambda: self.add_condition(self.net_box.currentText(), self.kind_box.currentData(),
                                                                   self.value_box.value()))
        remove = QPushButton("Remove")
        remove.setObjectName("dbgRemoveBreakpoint")
        remove.clicked.connect(self._remove_selected)
        for widget in (self.net_box, self.kind_box, self.value_box, self.add_button, remove):
            bar.addWidget(widget)
        self.table = _table("dbgBreakpoints", ["Pause when", "Status"])
        self.table.setColumnWidth(0, 260)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.addLayout(bar)
        layout.addWidget(self.table, 1)
        self._explain()

    def _explain(self) -> None:
        edge = self.kind_box.currentData() in ("rising", "falling", "edge")
        self.value_box.setToolTip("Logic supply; low is below 30 % and high above 70 % of it" if edge else "Voltage limit")

    def set_nets(self, nets: dict[str, str]) -> None:
        """Names to offer, with the pin or net each stands for."""
        if nets == self._nets:
            return
        self._nets, text = dict(nets), self.net_box.currentText()
        self.net_box.clear()
        self.net_box.addItems(list(nets))
        if text:
            self.net_box.setEditText(text)

    def set_probe_conditions(self, conditions: list[tuple]) -> None:
        if conditions != self._of_probes:
            self._of_probes = conditions
            self.show_lines(self._lines)

    def add_condition(self, label: str, kind: str, value: float) -> None:
        label = label.strip()
        item = self._nets.get(label, label), kind, float(value), label
        if label and item not in self.conditions:
            self.conditions.append(item)
            self.show_lines(self._lines)
            self.changed.emit()

    def _remove_selected(self) -> None:
        for row in sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True):
            if row >= len(self._lines) + len(self.conditions):
                continue                        # it is changed at its probe
            if row < len(self._lines):
                self.line_removed.emit(self._lines[row])
            else:
                self.conditions.pop(row - len(self._lines))
        self.show_lines(self._lines)
        self.changed.emit()

    def show_lines(self, lines: list[tuple[str, str, int]], hit: tuple = ()) -> None:
        """Fill the list. `hit` is the line or the net whose breakpoint has just paused the simulation."""
        self._lines = sorted(lines)
        texts = [(f"{ref}  {file.rsplit('/', 1)[-1]}:{line}", (ref, file, line)) for ref, file, line in self._lines]
        texts += [(f"{label} {KINDS[kind]}" + (f" {format_si(value, 'V')}" if kind in ("above", "below") else f" ({format_si(value, 'V')} logic)"),
                   (net, kind)) for net, kind, value, label, *_ in [*self.conditions, *self._of_probes]]
        own = len(self._lines) + len(self.conditions)
        self.table.setRowCount(len(texts))
        for r, (text, key) in enumerate(texts):
            here = bool(hit) and key[:len(hit)] == hit
            for c, value in enumerate((text, "paused here" if here else "armed" if r < own else "armed by its probe")):
                item = QTableWidgetItem(value)
                if here:
                    item.setBackground(_CHANGED)
                self.table.setItem(r, c, item)


__all__ = ["BreakpointPanel", "SourcePanel", "SourceView"]
