"""Docked VSM Firmware Debugger: C source with breakpoints and variables, live CPU/pins, watches and memory."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QDockWidget, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QTabWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from .flow import FlowLayout, scrollable
from .source_view import BreakpointPanel, SourcePanel
from ..model import format_si

_CHANGED_BG = QBrush(QColor("#fff3cd"))
_TRIGGERED_BG = QBrush(QColor("#fecaca"))
_NORMAL_BG = QBrush(QColor("#ffffff"))


def format_intel_hex(mem: dict[int, int]) -> str:
    """Serialize an address->byte map into standard Intel HEX records."""
    if not mem:
        return ":00000001FF\n"
    addrs = sorted(mem)
    lines: list[str] = []
    i = 0
    while i < len(addrs):
        start = addrs[i]
        chunk = [mem[start] & 0xFF]
        i += 1
        while i < len(addrs) and addrs[i] == start + len(chunk) and len(chunk) < 16 and (start + len(chunk)) <= 0xFFFF:
            chunk.append(mem[addrs[i]] & 0xFF)
            i += 1
        hi, lo = (start >> 8) & 0xFF, start & 0xFF
        rec = [len(chunk), hi, lo, 0x00, *chunk]
        csum = (-sum(rec)) & 0xFF
        lines.append(":" + "".join(f"{b:02X}" for b in rec) + f"{csum:02X}")
    lines.append(":00000001FF")
    return "\n".join(lines) + "\n"


def evaluate_condition(expr: str, symbols: dict[str, float]) -> bool:
    """Safely evaluate a watchpoint condition like 'PC == 0x20' or 'V_MID > 2.5'."""
    env = {"__builtins__": {}, "abs": abs, "min": min, "max": max, "int": int, "float": float}
    for k, v in symbols.items():
        safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in str(k))
        env[safe] = v
    try:
        return bool(eval(expr, env, env))
    except Exception:
        return False


def parse_intel_hex(path: str | Path) -> dict[int, int]:
    """Parse an Intel HEX file into a sorted byte map {address: byte_val}."""
    memory: dict[int, int] = {}
    upper = 0
    for raw in Path(path).read_text(encoding="ascii", errors="ignore").splitlines():
        line = raw.strip()
        if not line.startswith(":") or len(line) < 11:
            continue
        try:
            count = int(line[1:3], 16)
            addr = int(line[3:7], 16)
            rtype = int(line[7:9], 16)
            data = bytes.fromhex(line[9:9 + 2 * count])
        except ValueError:
            continue
        if rtype == 0:
            for offset, byte_val in enumerate(data):
                memory[upper + addr + offset] = byte_val
        elif rtype == 1:
            break
        elif rtype == 2 and len(data) == 2:
            upper = ((data[0] << 8) | data[1]) << 4
        elif rtype == 4 and len(data) == 2:
            upper = ((data[0] << 8) | data[1]) << 16
    return memory


def format_hex_dump(memory: dict[int, int], max_bytes: int = 4096) -> str:
    if not memory:
        return "(No firmware HEX loaded)"
    addrs = sorted(memory)
    start = addrs[0] & ~0xF
    end = min(addrs[-1], start + max_bytes - 1)
    lines: list[str] = []
    for base in range(start, end + 1, 16):
        if not any((base + i) in memory for i in range(16)):
            continue
        hex_cols = [f"{memory[base + i]:02X}" if (base + i) in memory else ".." for i in range(16)]
        ascii_cols = [
            (chr(memory[base + i]) if 32 <= memory[base + i] <= 126 else ".") if (base + i) in memory else " "
            for i in range(16)
        ]
        lines.append(f"0x{base:04X}:  {' '.join(hex_cols[:8])}  {' '.join(hex_cols[8:])}   |{''.join(ascii_cols)}|")
    if len(memory) > max_bytes:
        lines.append(f"... ({len(memory)} bytes total; export to inspect full image)")
    return "\n".join(lines)


class DebuggerDock(QDockWidget):
    step_requested = Signal(float)
    reset_requested = Signal()
    source_step_requested = Signal(str, str)        # controller, "into" / "over" / "out"
    breakpoints_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("VSM DEBUGGER", parent)
        self.setObjectName("DebuggerDock")
        self._prev_pins: dict[str, str] = {}
        self._prev_watches: dict[str, str] = {}
        self._watch_exprs: list[str] = []
        self._watchpoints: list[str] = []
        self._triggered_watchpoints: list[str] = []
        self._memory: dict[int, int] = {}

        # Controls bar
        ctrl = FlowLayout()
        ctrl.setSpacing(4)
        self.step_1ms_btn = QPushButton("Step 1 ms")
        self.step_1ms_btn.setObjectName("dbgStep1ms")
        self.step_1ms_btn.clicked.connect(lambda: self.step_requested.emit(0.001))
        self.step_10ms_btn = QPushButton("Step 10 ms")
        self.step_10ms_btn.setObjectName("dbgStep10ms")
        self.step_10ms_btn.clicked.connect(lambda: self.step_requested.emit(0.01))
        self.reset_btn = QPushButton("Reset MCU")
        self.reset_btn.setObjectName("dbgReset")
        self.reset_btn.clicked.connect(self.reset_requested.emit)
        ctrl.addWidget(self.step_1ms_btn)
        ctrl.addWidget(self.step_10ms_btn)
        ctrl.addWidget(self.reset_btn)
        ctrl.addStretch(1)

        self.cpu_summary = QLabel("Idle - enable Live Interactive MCU Mode or run a capture.")
        self.cpu_summary.setObjectName("dbgSummary")
        self.cpu_summary.setStyleSheet("font-family:Consolas; padding:4px;")
        self.cpu_summary.setWordWrap(True)

        self.tabs = QTabWidget()

        self.source = SourcePanel()
        self.source.breakpoints_changed.connect(self._breakpoints_edited)
        self.source.step_requested.connect(self.source_step_requested)
        self.tabs.addTab(self.source, "Source")
        self.breakpoints = BreakpointPanel()
        self.breakpoints.changed.connect(self.breakpoints_changed)
        self.breakpoints.line_removed.connect(self.source.breakpoints.discard)
        self.breakpoints.line_removed.connect(lambda _line: self._breakpoints_edited())
        self.tabs.addTab(self.breakpoints, "Breakpoints")

        # Tab 1: Pins & Ports
        self.pin_table = QTableWidget(0, 4)
        self.pin_table.setObjectName("dbgPinTable")
        self.pin_table.setHorizontalHeaderLabels(["Pin", "Node", "Voltage", "Duty / State"])
        self.pin_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.pin_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tabs.addTab(self.pin_table, "Pins & Ports")

        # Tab 2: CPU Registers (8051 / ARM Cortex-M / MSP430 / PyBoard)
        self._prev_regs: dict[str, int] = {}
        self.reg_table = QTableWidget(0, 3)
        self.reg_table.setObjectName("dbgRegTable")
        self.reg_table.setHorizontalHeaderLabels(["Register", "Hex", "Decimal"])
        self.reg_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.reg_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tabs.addTab(self.reg_table, "CPU Registers")

        # Tab 2: Watch Window
        watch_box = QWidget()
        w_lay = QVBoxLayout(watch_box)
        w_lay.setContentsMargins(2, 2, 2, 2)
        w_bar = QHBoxLayout()
        self.watch_input = QLineEdit()
        self.watch_input.setObjectName("dbgWatchInput")
        self.watch_input.setPlaceholderText("Add node or probe (e.g. n1, VOUT, PB5)...")
        self.watch_input.setAccessibleName("Watch expression")
        self.watch_input.returnPressed.connect(self._add_watch_from_input)
        add_btn = QPushButton("Watch")
        add_btn.clicked.connect(self._add_watch_from_input)
        rem_btn = QPushButton("Remove")
        rem_btn.clicked.connect(self._remove_selected_watch)
        w_bar.addWidget(self.watch_input, 1)
        w_bar.addWidget(add_btn)
        w_bar.addWidget(rem_btn)
        self.watch_table = QTableWidget(0, 2)
        self.watch_table.setObjectName("dbgWatchTable")
        self.watch_table.setHorizontalHeaderLabels(["Expression", "Value"])
        self.watch_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.watch_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        wp_bar = QHBoxLayout()
        self.wp_input = QLineEdit()
        self.wp_input.setObjectName("dbgWatchpointInput")
        self.wp_input.setPlaceholderText("Conditional watchpoint (e.g. PC == 0x10 or ACC >= 85)...")
        self.wp_input.setAccessibleName("Watchpoint condition")
        self.wp_input.returnPressed.connect(self._add_watchpoint_from_input)
        add_wp = QPushButton("+ Watchpoint")
        add_wp.setObjectName("dbgAddWatchpoint")
        add_wp.clicked.connect(self._add_watchpoint_from_input)
        wp_bar.addWidget(self.wp_input, 1)
        wp_bar.addWidget(add_wp)
        self.wp_table = QTableWidget(0, 2)
        self.wp_table.setObjectName("dbgWatchpointTable")
        self.wp_table.setHorizontalHeaderLabels(["Watchpoint Condition", "Status"])
        self.wp_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.wp_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        w_lay.addLayout(w_bar)
        w_lay.addWidget(self.watch_table, 1)
        w_lay.addLayout(wp_bar)
        w_lay.addWidget(self.wp_table, 1)
        self.tabs.addTab(watch_box, "Watch & Watchpoints")

        # Tab 3: Firmware Memory (HEX)
        mem_box = QWidget()
        m_lay = QVBoxLayout(mem_box)
        m_lay.setContentsMargins(2, 2, 2, 2)
        m_bar = QHBoxLayout()
        self.mem_info = QLabel("No firmware image loaded")
        export_mem = QPushButton("Export Memory...")
        export_mem.setObjectName("dbgExportMemory")
        export_mem.clicked.connect(self._export_memory_dialog)
        m_bar.addWidget(self.mem_info, 1)
        m_bar.addWidget(export_mem)
        self.memory_view = QPlainTextEdit()
        self.memory_view.setObjectName("dbgMemoryView")
        self.memory_view.setReadOnly(True)
        self.memory_view.setStyleSheet("font-family:Consolas; font-size:8.5pt;")
        self.memory_view.setPlainText("(No firmware HEX loaded)")
        m_lay.addLayout(m_bar)
        m_lay.addWidget(self.memory_view, 1)
        self.tabs.addTab(mem_box, "Memory (HEX)")

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(ctrl)
        lay.addWidget(self.cpu_summary)
        lay.addWidget(self.tabs, 1)
        self.setWidget(scrollable(body))

    # ------------------------------------------------------- source and breakpoints
    def _breakpoints_edited(self) -> None:
        self.source._mark()
        self.breakpoints.show_lines(list(self.source.breakpoints))
        self.breakpoints_changed.emit()

    def all_breakpoints(self) -> tuple[list, list]:
        """(controller, file, line) and (net or pin, kind, value, label), as `LiveClient.set_breakpoints` takes them."""
        return sorted(self.source.breakpoints), list(self.breakpoints.conditions)

    def clear_breakpoints(self) -> None:
        self.source.breakpoints.clear()
        self.breakpoints.conditions.clear()
        self._breakpoints_edited()

    def show_halt(self, halt: dict) -> None:
        """Bring the reason of a pause to the front."""
        hit = self.source.breakpoint_at_stop(halt["ref"]) if halt["ref"] else (halt["net"],)
        self.breakpoints.show_lines(list(self.source.breakpoints), hit)
        self.tabs.setCurrentWidget(self.source if halt["ref"] else self.breakpoints)

    def leave_halt(self) -> None:
        """The run goes on: no current line, no steps, no breakpoint marked as the reason of a pause."""
        self.source.show_states({})
        self.breakpoints.show_lines(list(self.source.breakpoints))

    def add_watch(self, expr: str) -> None:
        cleaned = expr.strip()
        if cleaned and cleaned not in self._watch_exprs:
            self._watch_exprs.append(cleaned)
            self._render_watches({})

    def _add_watch_from_input(self) -> None:
        self.add_watch(self.watch_input.text())
        self.watch_input.clear()

    def _remove_selected_watch(self) -> None:
        rows = sorted({idx.row() for idx in self.watch_table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self._watch_exprs):
                self._watch_exprs.pop(r)
        self._render_watches({})

    def update_registers(self, regs: dict[str, int]) -> None:
        self.reg_table.setRowCount(len(regs))
        for r, (name, val) in enumerate(regs.items()):
            changed = name in self._prev_regs and self._prev_regs[name] != val
            hex_s = f"0x{val:08X}" if val > 0xFFFF else (f"0x{val:04X}" if val > 0xFF else f"0x{val:02X}")
            for c, txt in enumerate((name, hex_s, str(val))):
                it = QTableWidgetItem(txt)
                if changed:
                    it.setBackground(_CHANGED_BG)
                self.reg_table.setItem(r, c, it)
        self._prev_regs = dict(regs)

    def load_raw_memory(self, data: bytes, base_addr: int = 0, eeprom: bytes = b"") -> None:
        self._memory = {base_addr + i: b for i, b in enumerate(data)}
        self.mem_info.setText(f"RAM/ROM snapshot: {len(self._memory)} bytes @ 0x{base_addr:04X}")
        text = format_hex_dump(self._memory)
        if eeprom:
            text += "\n\nEEPROM\n" + format_hex_dump(dict(enumerate(eeprom)))
        self.memory_view.setPlainText(text)

    def load_firmware_hex(self, path: str | Path) -> int:
        p = Path(path)
        if not p.is_file():
            self._memory = {}
            self.mem_info.setText(f"Not found: {p.name}")
            self.memory_view.setPlainText("(Firmware file not found)")
            return 0
        self._memory = parse_intel_hex(p)
        self.mem_info.setText(f"{p.name} ({len(self._memory)} bytes)")
        self.memory_view.setPlainText(format_hex_dump(self._memory))
        return len(self._memory)

    def update_state(self, *, summary: str, pin_rows: list[tuple[str, str, str, str]],
                     values: dict[str, str]) -> None:
        self.cpu_summary.setText(summary)
        self.pin_table.setRowCount(len(pin_rows))
        next_prev: dict[str, str] = {}
        for r, (pin, node, volts, state) in enumerate(pin_rows):
            sig = f"{volts}|{state}"
            changed = pin in self._prev_pins and self._prev_pins[pin] != sig
            next_prev[pin] = sig
            for c, txt in enumerate((pin, node, volts, state)):
                it = QTableWidgetItem(txt)
                it.setBackground(_CHANGED_BG if changed else _NORMAL_BG)
                if c == 2:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.pin_table.setItem(r, c, it)
        self._prev_pins = next_prev
        self._render_watches(values)

    def _render_watches(self, values: dict[str, str]) -> None:
        self.watch_table.setRowCount(len(self._watch_exprs))
        for r, expr in enumerate(self._watch_exprs):
            val = values.get(expr, values.get(expr.lower(), "--"))
            changed = expr in self._prev_watches and self._prev_watches[expr] != val
            if val != "--":
                self._prev_watches[expr] = val
            it_name = QTableWidgetItem(expr)
            it_val = QTableWidgetItem(val)
            bg = _CHANGED_BG if changed else _NORMAL_BG
            it_name.setBackground(bg)
            it_val.setBackground(bg)
            self.watch_table.setItem(r, 0, it_name)
            self.watch_table.setItem(r, 1, it_val)

    def clear(self) -> None:
        self._prev_pins.clear()
        self._prev_watches.clear()
        self.leave_halt()
        self.pin_table.setRowCount(0)
        self.cpu_summary.setText("Idle - enable Live Interactive MCU Mode or run a capture.")

    def add_watchpoint(self, expr: str) -> None:
        cleaned = expr.strip()
        if cleaned and cleaned not in self._watchpoints:
            self._watchpoints.append(cleaned)
            self.evaluate_watchpoints({})

    def _add_watchpoint_from_input(self) -> None:
        self.add_watchpoint(self.wp_input.text())
        self.wp_input.clear()

    def evaluate_watchpoints(self, symbols: dict[str, float]) -> list[str]:
        triggered: list[str] = []
        self.wp_table.setRowCount(len(self._watchpoints))
        for r, expr in enumerate(self._watchpoints):
            hit = bool(symbols) and evaluate_condition(expr, symbols)
            if hit:
                triggered.append(expr)
            it_e = QTableWidgetItem(expr)
            it_s = QTableWidgetItem("TRIGGERED" if hit else "armed")
            bg = _TRIGGERED_BG if hit else _NORMAL_BG
            it_e.setBackground(bg)
            it_s.setBackground(bg)
            self.wp_table.setItem(r, 0, it_e)
            self.wp_table.setItem(r, 1, it_s)
        self._triggered_watchpoints = triggered
        return triggered

    def export_memory(self, path: str | Path) -> Path:
        out = Path(path)
        ext = out.suffix.lower()
        if ext == ".hex":
            out.write_text(format_intel_hex(self._memory), encoding="ascii")
        elif ext == ".bin":
            if not self._memory:
                out.write_bytes(b"")
            else:
                lo, hi = min(self._memory), max(self._memory)
                buf = bytearray(hi - lo + 1)
                for a, b in self._memory.items():
                    buf[a - lo] = b & 0xFF
                out.write_bytes(bytes(buf))
        else:
            out.write_text(format_hex_dump(self._memory, max_bytes=1 << 20), encoding="utf-8")
        return out

    def _export_memory_dialog(self) -> None:
        if not self._memory:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export Memory", "firmware_memory.hex",
            "Intel HEX (*.hex);;Raw Binary (*.bin);;Hex Dump (*.txt)"
        )
        if filename:
            self.export_memory(filename)

    @staticmethod
    def format_cpu_summary(kind: str, backend: str, sim_time_s: float, cycles: int,
                           clock_hz: float, supply_v: float) -> str:
        return (f"{kind}  |  {backend}  |  t={format_si(sim_time_s, 's')}  |  "
                f"cycles={cycles:,}  |  clk={format_si(clock_hz, 'Hz')}  |  Vdd={supply_v:.2f} V")


__all__ = ["DebuggerDock", "parse_intel_hex", "format_intel_hex", "format_hex_dump", "evaluate_condition"]
