#!/usr/bin/env python3
"""
PyVSM: Cross-Platform, Hardware-Agnostic Virtual System Modeling (Proteus VSM Replica)
Requires: pip install PySide6 numpy
"""

import sys
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Callable
import numpy as np

from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, Signal, QObject
from PySide6.QtGui import (
    QPainter, QPen, QBrush, QColor, QFont, QPainterPath, QAction, QKeySequence, QPolygonF
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGraphicsView,
    QGraphicsScene, QGraphicsItem, QGraphicsObject, QDockWidget, QTableWidget,
    QTableWidgetItem, QHeaderView, QPushButton, QLabel, QComboBox, QLineEdit,
    QSplitter, QTabWidget, QTextEdit, QListWidget, QListWidgetItem, QToolBar,
    QStatusBar, QCheckBox, QDoubleSpinBox, QMenu, QMessageBox, QFrame, QGroupBox
)

# =====================================================================
# 1. HARDWARE-AGNOSTIC MICROCONTROLLER ABSTRACTION LAYER (HAL)
# =====================================================================

@dataclass
class SourceLine:
    line_no: int
    address: int
    opcode: str
    c_code: str
    asm_code: str
    action: Callable[["AbstractMCUCore"], None]

class AbstractMCUCore(ABC):
    """
    Hardware-agnostic interface for any simulated CPU/MCU (PIC, AVR, ARM, RISC-V, etc.).
    Decouples instruction execution and memory/register inspection from the MNA circuit solver.
    """
    def __init__(self, name: str, clock_hz: float = 4_000_000.0):
        self.name = name
        self.clock_hz = clock_hz
        self.pc: int = 0
        self.cycles: int = 0
        self.registers: Dict[str, int] = {}
        self.reg_addresses: Dict[str, int] = {}
        self.pins: Dict[str, float] = {}          # Pin Name -> Voltage (V)
        self.pin_dirs: Dict[str, str] = {}        # Pin Name -> 'IN' or 'OUT'
        self.program: List[SourceLine] = []
        self.breakpoints: set[int] = set()        # Set of line indices
        self.diagnostic_cb: Optional[Callable[[str, str, int], None]] = None

    @abstractmethod
    def reset(self) -> None:
        """Reset core registers, PC, and peripheral states to time zero."""

    @abstractmethod
    def step_instruction(self, external_Write_cb: Callable[[str, str], None]) -> float:
        """Execute one instruction and return elapsed simulation time in seconds."""

    def log_diag(self, module: str, msg: str) -> None:
        if self.diagnostic_cb:
            addr = self.program[self.pc].address if 0 <= self.pc < len(self.program) else 0
            self.diagnostic_cb(module, msg, addr)

class GenericDemoMCUCore(AbstractMCUCore):
    """
    Hardware-agnostic firmware model implementing the Evaluation Platform workflow:
    - S1 button on RD2 cycles modes: MODE_TIME -> MODE_TEMPERATURE -> MODE_POT -> MODE_TEST
    - MCP9800 I2C sensor on RC3 (SCL) / RC4 (SDA)
    - 10-bit ADC on RA0 connected to R4 10k Potentiometer (0..3.3V -> 0..1023)
    - Binary counter on PORTE (RE0..RE2 / RD7) driving LEDs D1..D4
    """
    def __init__(self, arch_name: str = "PIC16LF1937 (4MHz)", is_riscv: bool = False):
        super().__init__(arch_name, clock_hz=4_000_000.0 if not is_riscv else 16_000_000.0)
        self.is_riscv = is_riscv
        self.reg_addresses = {
            "PORTA": 0x000C, "PORTB": 0x000D, "PORTC": 0x000E, "PORTD": 0x000F, "PORTE": 0x0010,
            "ANSELE": 0x018C, "ADRESH": 0x009C, "ADRESL": 0x009B,
            "display_mode": 0x0020, "i2c_last_rx": 0x0075, "led_cnt": 0x0022
        }
        self._prev_button_low = False
        self.i2c_tx_hook: Optional[Callable[[float], int]] = None
        self.lcd_text: str = "1.200"
        self._build_firmware()
        self.reset()

    def reset(self) -> None:
        self.pc = 0
        self.cycles = 0
        self._prev_button_low = False
        self.lcd_text = "1.200"
        self.registers = {k: 0 for k in self.reg_addresses}
        self.registers["ANSELE"] = 1
        self.pins = {
            "RA0/AN0": 1.65, "RD2/SW1": 3.3, "RC3/SCL": 3.3, "RC4/SDA": 3.3,
            "RE0": 0.0, "RE1": 0.0, "RE2": 0.0, "RD7": 0.0
        }
        self.pin_dirs = {
            "RA0/AN0": "IN", "RD2/SW1": "IN", "RC3/SCL": "OUT", "RC4/SDA": "OUT",
            "RE0": "OUT", "RE1": "OUT", "RE2": "OUT", "RD7": "OUT"
        }

    def _build_firmware(self) -> None:
        def op_init_ansele(core: "GenericDemoMCUCore"):
            core.registers["ANSELE"] = 0
            core.log_diag("GPIO/LCD", "Configured ANSELE=0 (Digital Output) & LCD Segment Masks")

        def op_poll_btn(core: "GenericDemoMCUCore"):
            v_btn = core.pins.get("RD2/SW1", 3.3)
            is_low = v_btn < 1.0
            if is_low:
                core.registers["PORTD"] &= ~0x04
            else:
                core.registers["PORTD"] |= 0x04
            # Trigger mode switch on button release (or active low pulse)
            if core._prev_button_low and not is_low:
                mode = (core.registers["display_mode"] + 1) % 4
                core.registers["display_mode"] = mode
                core.log_diag("MAIN", f"Button S1 released -> display_mode = {mode}")
            core._prev_button_low = is_low

        def op_i2c_start(core: "GenericDemoMCUCore"):
            if core.registers["display_mode"] == 1:
                core.pins["RC4/SDA"] = 0.0  # Pull SDA low for start condition
                core.pins["RC3/SCL"] = 0.0

        def op_i2c_read(core: "GenericDemoMCUCore"):
            if core.registers["display_mode"] == 1:
                core.pins["RC3/SCL"] = 3.3
                core.pins["RC4/SDA"] = 3.3
                if core.i2c_tx_hook:
                    temp_val = core.i2c_tx_hook(0.0)
                    core.registers["i2c_last_rx"] = temp_val

        def op_adc_sample(core: "GenericDemoMCUCore"):
            v_pot = max(0.0, min(3.3, core.pins.get("RA0/AN0", 0.0)))
            adc_10bit = int(round((v_pot / 3.3) * 1023))
            core.registers["ADRESH"] = (adc_10bit >> 8) & 0x03
            core.registers["ADRESL"] = adc_10bit & 0xFF

        def op_dispatch_display(core: "GenericDemoMCUCore"):
            mode = core.registers["display_mode"]
            if mode == 0:
                core.lcd_text = "1.200"
            elif mode == 1:
                t = core.registers["i2c_last_rx"]
                core.lcd_text = f"{t:02d}.0C"
            elif mode == 2:
                adc_val = (core.registers["ADRESH"] << 8) | core.registers["ADRESL"]
                core.lcd_text = f"{adc_val / 1000.0:.3f}"
            elif mode == 3:
                core.lcd_text = "1.111"

        def op_test_leds(core: "GenericDemoMCUCore"):
            if core.registers["display_mode"] == 3:
                cnt = (core.registers["led_cnt"] + 1) & 0x0F
                core.registers["led_cnt"] = cnt
                core.registers["PORTE"] = cnt & 0x07
                core.pins["RE0"] = 3.3 if (cnt & 1) else 0.0
                core.pins["RE1"] = 3.3 if (cnt & 2) else 0.0
                core.pins["RE2"] = 3.3 if (cnt & 4) else 0.0
                core.pins["RD7"] = 3.3 if (cnt & 8) else 0.0
            else:
                core.registers["PORTE"] = 0
                for p in ("RE0", "RE1", "RE2", "RD7"):
                    core.pins[p] = 0.0

        def op_loop_back(core: "GenericDemoMCUCore"):
            pass

        ins = [
            (0x0084, "018C", "ANSELE = 0; // Init PORTE digital",
             "CLRF ANSELE" if not self.is_riscv else "sw zero, 0(s0)", op_init_ansele),
            (0x0110, "1D0F", "if (BUTTON_RELEASED) cycle_mode();",
             "BTFSS PORTD, 2" if not self.is_riscv else "andi t0, a0, 4", op_poll_btn),
            (0x0C24, "120E", "i2c_start(); SDA_TRIS = 0;",
             "BCF TRISC, 4" if not self.is_riscv else "jal ra, i2c_start", op_i2c_start),
            (0x0C29, "2045", "temp = mcp9800_get_temp(); // 0x91",
             "CALL mcp9800_read" if not self.is_riscv else "jal ra, mcp9800_rx", op_i2c_read),
            (0x0142, "169C", "adc = input_pot(); // 10-bit ADC",
             "BSF ADCON0, GO" if not self.is_riscv else "lw a1, ADC_DR(s1)", op_adc_sample),
            (0x0168, "2090", "switch(display_mode) update_lcd();",
             "CALL update_lcd" if not self.is_riscv else "jal ra, lcd_write", op_dispatch_display),
            (0x0345, "0090", "if (MODE_TEST) PORTE = ++i % 8;",
             "MOVWF PORTE" if not self.is_riscv else "sb t2, PORTE(s0)", op_test_leds),
            (0x0350, "2801", "goto main_loop;",
             "GOTO 0x0110" if not self.is_riscv else "j main_loop", op_loop_back),
        ]
        self.program = [
            SourceLine(idx + 1, addr, opc, c_src, asm_src, fn)
            for idx, (addr, opc, c_src, asm_src, fn) in enumerate(ins)
        ]

    def step_instruction(self, external_write_cb: Callable[[str, str], None]) -> float:
        line = self.program[self.pc]
        line.action(self)
        if self.pc == len(self.program) - 1:
            self.pc = 1  # Loop back to main_loop after init
        else:
            self.pc += 1
        self.cycles += 4
        return 4.0 / self.clock_hz

# =====================================================================
# 2. MIXED-MODE MNA CIRCUIT & CO-SIMULATION ENGINE
# =====================================================================

@dataclass
class WatchItem:
    name: str
    address: int
    fmt: str = "HEX"           # HEX, BIN, DEC
    cond_enabled: bool = False
    mask: int = 0xFF
    operator: str = "=="       # ==, <=, >=, !=
    target_val: int = 0

class MixedSignalSimulator(QObject):
    """
    Time-controlled co-simulation engine coupling MNA analog nodal equations,
    peripheral models (MCP9800 I2C, Potentiometer, Pushbutton, Pulse Generator),
    hardware probe breakpoints, and software/watchpoint conditions.
    """
    state_updated = Signal()
    paused_on_event = Signal(str)
    i2c_packet_logged = Signal(float, str, List[str])
    diag_logged = Signal(float, str, str, int)

    def __init__(self):
        super().__init__()
        self.sim_time: float = 0.0
        self.running: bool = False
        self.mcu: GenericDemoMCUCore = GenericDemoMCUCore("PIC16LF1937 (4MHz)", is_riscv=False)
        self.mcu.diagnostic_cb = self._on_mcu_diag
        self.mcu.i2c_tx_hook = self._perform_i2c_transaction

        # Interactive peripheral states
        self.pot_percent: int = 65             # R4 10k POT (0..100%)
        self.mcp9800_temp: int = 27            # U2 MCP9800 Temperature (C)
        self.button_s1_pressed: bool = False   # S1 interactive state

        # Hardware breakpoint on SDA probe
        self.hw_bp_enabled: bool = False
        self.hw_bp_trigger_val: int = 0        # 0 = Active Low, 1 = Active High
        self.hw_bp_arm_time: float = 0.0

        # Digital Pulse Generator on RD2 (for non-interactive Graph Simulation)
        self.pulse_gen_enabled: bool = False
        self.pulse_start_s: float = 1.25
        self.pulse_width_s: float = 0.05

        # Watch window items
        self.watch_items: List[WatchItem] = [
            WatchItem("ADRESH", 0x009C, "HEX", False, 0xFF, "==", 0x01),
            WatchItem("ADRESL", 0x009B, "HEX", False, 0xFF, "<=", 0xFF),
            WatchItem("PORTE", 0x0010, "BIN", False, 0x01, "==", 0x01),
            WatchItem("display_mode", 0x0020, "DEC", False, 0xFF, "==", 0x01),
            WatchItem("i2c_last_rx", 0x0075, "HEX", False, 0xFF, "==", 0x1B),
        ]
        self.watch_break_mode: str = "OFF"     # OFF, ANY, ALL

        # Waveform history buffers
        self.max_samples = 600
        self.time_history: List[float] = []
        self.waveforms: Dict[str, List[float]] = {
            "RA0 (POT)": [], "RD2 (S1)": [], "SCL (RC3)": [], "SDA (RC4)": []
        }

        self.solve_mna_network()

    def set_architecture(self, is_riscv: bool) -> None:
        arch = "RISC-V RV32I (16MHz)" if is_riscv else "PIC16LF1937 (4MHz)"
        self.mcu = GenericDemoMCUCore(arch, is_riscv=is_riscv)
        self.mcu.diagnostic_cb = self._on_mcu_diag
        self.mcu.i2c_tx_hook = self._perform_i2c_transaction
        self.reset_simulation()

    def reset_simulation(self) -> None:
        self.sim_time = 0.0
        self.running = False
        self.mcu.reset()
        self.time_history.clear()
        for k in self.waveforms:
            self.waveforms[k].clear()
        self.solve_mna_network()
        self.diag_logged.emit(0.0, "SYSTEM", f"Booted {self.mcu.name}. Stable DC operating point found.", 0x0084)
        self.state_updated.emit()

    def solve_mna_network(self) -> None:
        """
        Solves the Modified Nodal Analysis (MNA) linear network G * V = I
        for the analog subcircuits (Potentiometer voltage divider + RC pullups).
        """
        vcc = 3.3
        r_total = 10_000.0
        alpha = max(0.001, min(0.999, self.pot_percent / 100.0))
        r_top = r_total * (1.0 - alpha)
        r_bot = r_total * alpha
        r_adc_in = 10_000_000.0  # 10 MOhm ADC input impedance

        # 1-node MNA for RA0 wiper: (1/r_top + 1/r_bot + 1/r_adc_in) * V_ra0 = Vcc / r_top
        G = np.array([[1.0 / r_top + 1.0 / r_bot + 1.0 / r_adc_in]])
        I = np.array([vcc / r_top])
        v_ra0 = float(np.linalg.solve(G, I)[0])
        self.mcu.pins["RA0/AN0"] = v_ra0

        # Resolve RD2 (S1 button + R1 10k pullup + optional Digital Pulse Generator)
        pulse_low = (
            self.pulse_gen_enabled
            and (self.pulse_start_s <= self.sim_time <= self.pulse_start_s + self.pulse_width_s)
        )
        if self.button_s1_pressed or pulse_low:
            self.mcu.pins["RD2/SW1"] = 0.0
        else:
            self.mcu.pins["RD2/SW1"] = vcc

    def _perform_i2c_transaction(self, _unused: float) -> int:
        val = int(self.mcp9800_temp) & 0xFF
        summary = f"S 90 A 00 A P  |  S 91 A {val:02X} A 00 N P"
        details = [
            "S (Start Condition)",
            "90 A (Write Address 0x90 -> ACK)",
            "00 A (Register Pointer 0x00 Ambient Temp -> ACK)",
            "Sr (Repeated Start)",
            "91 A (Read Address 0x91 -> ACK)",
            f"{val:02X} A (Data MSB = {val} C -> ACK)",
            "00 N (Data LSB = 0x00 -> NACK)",
            "P (Stop Condition)"
        ]
        self.i2c_packet_logged.emit(self.sim_time, summary, details)
        return val

    def _on_mcu_diag(self, module: str, msg: str, pc_addr: int) -> None:
        self.diag_logged.emit(self.sim_time, module, msg, pc_addr)

    def step_once(self, check_breakpoints: bool = True) -> Optional[str]:
        """Advances the entire mixed-signal system by one instruction step."""
        self.solve_mna_network()
        dt = self.mcu.step_instruction(lambda m, s: None)
        # Scale dt for interactive human-observable responsiveness while preserving cycle ratios
        self.sim_time += max(dt, 0.0025)

        # Record waveforms
        self.time_history.append(self.sim_time)
        self.waveforms["RA0 (POT)"].append(self.mcu.pins["RA0/AN0"])
        self.waveforms["RD2 (S1)"].append(self.mcu.pins["RD2/SW1"])
        self.waveforms["SCL (RC3)"].append(self.mcu.pins["RC3/SCL"])
        self.waveforms["SDA (RC4)"].append(self.mcu.pins["RC4/SDA"])
        if len(self.time_history) > self.max_samples:
            self.time_history.pop(0)
            for k in self.waveforms:
                self.waveforms[k].pop(0)

        if not check_breakpoints:
            return None

        # 1. Check Software Breakpoints
        if self.mcu.pc in self.mcu.breakpoints:
            line = self.mcu.program[self.mcu.pc]
            return f"Software Breakpoint hit at Line {line.line_no} (PC=0x{line.address:04X})"

        # 2. Check Hardware Voltage Probe Breakpoint on SDA
        if self.hw_bp_enabled and self.sim_time >= self.hw_bp_arm_time:
            sda_logic = 1 if self.mcu.pins["RC4/SDA"] > 1.65 else 0
            if sda_logic == self.hw_bp_trigger_val:
                return f"Hardware Breakpoint (SDA == {self.hw_bp_trigger_val}) triggered at t={self.sim_time:.4f}s"

        # 3. Check Watchpoint Conditions
        if self.watch_break_mode in ("ANY", "ALL"):
            active_results = []
            for item in self.watch_items:
                if not item.cond_enabled:
                    continue
                raw_val = self.mcu.registers.get(item.name, 0) & item.mask
                if item.operator == "==":
                    res = (raw_val == item.target_val)
                elif item.operator == "<=":
                    res = (raw_val <= item.target_val)
                elif item.operator == ">=":
                    res = (raw_val >= item.target_val)
                else:
                    res = (raw_val != item.target_val)
                active_results.append((item.name, res))

            if active_results:
                if self.watch_break_mode == "ANY" and any(r for _, r in active_results):
                    names = ", ".join(n for n, r in active_results if r)
                    return f"Watchpoint Condition (ANY) met on: {names}"
                if self.watch_break_mode == "ALL" and all(r for _, r in active_results):
                    names = ", ".join(n for n, _ in active_results)
                    return f"Watchpoint Condition (ALL) met on: {names}"

        return None

# =====================================================================
# 3. INTERACTIVE SCHEMATIC CANVAS (ISIS REPLICA)
# =====================================================================

class InteractiveSchematicScene(QGraphicsScene):
    """
    Vector schematic scene featuring animated wires, red/blue logic state pin indicators,
    clickable S1 pushbutton, R4 potentiometer with +/- actuators, MCP9800 with +/- buttons,
    VIM-332-DP 4-digit LCD, PORTE LEDs (D1..D4), and SDA/SCL Voltage Probes.
    """
    def __init__(self, sim: MixedSignalSimulator):
        super().__init__(0, 0, 980, 620)
        self.sim = sim
        self.setBackgroundBrush(QBrush(QColor("#181825")))

        # Clickable hitboxes in scene coordinates
        self.rect_s1 = QRectF(105, 250, 70, 42)
        self.rect_pot_up = QRectF(82, 415, 24, 24)
        self.rect_pot_dn = QRectF(82, 465, 24, 24)
        self.rect_temp_dn = QRectF(230, 148, 22, 22)
        self.rect_temp_up = QRectF(268, 148, 22, 22)
        self.rect_sda_probe = QRectF(330, 120, 95, 28)

    def mousePressEvent(self, event):
        pos = event.scenePos()
        if event.button() == Qt.LeftButton:
            if self.rect_s1.contains(pos):
                # Momentary press & release cycle on S1
                self.sim.button_s1_pressed = True
                self.sim.step_once(check_breakpoints=False)
                self.sim.button_s1_pressed = False
                self.sim.step_once(check_breakpoints=False)
                self.sim.state_updated.emit()
                self.update()
                return
            elif self.rect_pot_up.contains(pos):
                self.sim.pot_percent = min(100, self.sim.pot_percent + 5)
                self.sim.solve_mna_network()
                self.sim.state_updated.emit()
                self.update()
                return
            elif self.rect_pot_dn.contains(pos):
                self.sim.pot_percent = max(0, self.sim.pot_percent - 5)
                self.sim.solve_mna_network()
                self.sim.state_updated.emit()
                self.update()
                return
            elif self.rect_temp_dn.contains(pos):
                self.sim.mcp9800_temp = max(-25, self.sim.mcp9800_temp - 1)
                self.sim.state_updated.emit()
                self.update()
                return
            elif self.rect_temp_up.contains(pos):
                self.sim.mcp9800_temp = min(125, self.sim.mcp9800_temp + 1)
                self.sim.state_updated.emit()
                self.update()
                return
        super().mousePressEvent(event)

    def _wire_color(self, voltage: float) -> QColor:
        """Maps node voltage to Proteus-style animated wire colors (Red=High, Blue=GND, Green=Mid)."""
        if voltage >= 2.2:
            return QColor("#f38ba8")  # Logic High / Positive rail
        elif voltage <= 0.6:
            return QColor("#89b4fa")  # Logic Low / Ground
        return QColor("#a6e3a1")      # Analog intermediate voltage

    def _draw_pin_state(self, painter: QPainter, x: float, y: float, voltage: float):
        """Draws the classic Proteus red/blue/grey logic state square next to a component pin."""
        if voltage >= 2.2:
            color = QColor("#f34b5a")
        elif voltage <= 0.6:
            color = QColor("#3b82f6")
        else:
            color = QColor("#f9e2af")
        painter.setPen(QPen(Qt.black, 1))
        painter.setBrush(QBrush(color))
        painter.drawRect(QRectF(x - 4, y - 4, 8, 8))

    def drawBackground(self, painter: QPainter, rect: QRectF):
        super().drawBackground(painter, rect)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 1. Draw Subtle Engineering Dots Grid
        grid_pen = QPen(QColor("#313244"), 1)
        painter.setPen(grid_pen)
        for gx in range(20, 960, 20):
            for gy in range(20, 600, 20):
                painter.drawPoint(gx, gy)

        # Sheet border & Title Block
        painter.setPen(QPen(QColor("#585b70"), 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(15, 15, 950, 590)

        painter.setBrush(QBrush(QColor("#1e1e2e")))
        painter.drawRect(15, 555, 950, 50)
        painter.setFont(QFont("Sans Serif", 12, QFont.Bold))
        painter.setPen(QColor("#cdd6f4"))
        painter.drawText(30, 585, f"PyVSM  |  Virtual System Modeling Platform ({self.sim.mcu.name})")
        painter.setFont(QFont("Sans Serif", 9))
        painter.setPen(QColor("#a6adc8"))
        painter.drawText(620, 585, "Click S1, R4 (+/-), or MCP9800 (+/-) to interact live")

        pins = self.sim.mcu.pins

        # -----------------------------------------------------------------
        # 2. U1: Microcontroller Central Block
        # -----------------------------------------------------------------
        u1_rect = QRectF(370, 230, 240, 270)
        painter.setPen(QPen(QColor("#f38ba8"), 2))
        painter.setBrush(QBrush(QColor("#313244")))
        painter.drawRoundedRect(u1_rect, 6, 6)

        painter.setFont(QFont("Monospace", 10, QFont.Bold))
        painter.setPen(QColor("#f9e2af"))
        painter.drawText(382, 252, f"U1: {self.sim.mcu.name.split()[0]}")
        painter.setFont(QFont("Monospace", 8))
        painter.setPen(QColor("#cdd6f4"))
        painter.drawText(382, 270, f"CLK: {self.sim.mcu.clock_hz/1e6:.1f}MHz | PC: 0x{self.sim.mcu.program[self.sim.mcu.pc].address:04X}")

        # Left side MCU pins
        left_pins = [
            ("RD2/SW1", 300, pins["RD2/SW1"]),
            ("RA0/AN0", 450, pins["RA0/AN0"]),
        ]
        for label, py, v in left_pins:
            painter.setPen(QPen(self._wire_color(v), 2.5))
            painter.drawLine(340, py, 370, py)
            painter.setPen(QColor("#cdd6f4"))
            painter.drawText(378, py + 4, label)
            self._draw_pin_state(painter, 360, py, v)

        # Right side MCU pins
        right_pins = [
            ("RC3/SCL", 290, pins["RC3/SCL"]),
            ("RC4/SDA", 320, pins["RC4/SDA"]),
            ("RD7 (D1)", 380, pins["RD7"]),
            ("RE2 (D2)", 415, pins["RE2"]),
            ("RE1 (D3)", 450, pins["RE1"]),
            ("RE0 (D4)", 485, pins["RE0"]),
        ]
        for label, py, v in right_pins:
            painter.setPen(QPen(self._wire_color(v), 2.5))
            painter.drawLine(610, py, 645, py)
            painter.setPen(QColor("#cdd6f4"))
            painter.drawText(535, py + 4, label)
            self._draw_pin_state(painter, 620, py, v)

        # -----------------------------------------------------------------
        # 3. D5: VIM-332-DP 4-Digit LCD Panel (Top Center)
        # -----------------------------------------------------------------
        lcd_outer = QRectF(350, 40, 280, 130)
        painter.setPen(QPen(QColor("#9399b2"), 2))
        painter.setBrush(QBrush(QColor("#45475a")))
        painter.drawRoundedRect(lcd_outer, 8, 8)

        lcd_screen = QRectF(368, 62, 244, 86)
        painter.setPen(QPen(QColor("#11111b"), 2))
        painter.setBrush(QBrush(QColor("#a6d189")))  # Classic reflective green-grey LCD
        painter.drawRoundedRect(lcd_screen, 4, 4)

        painter.setFont(QFont("Sans Serif", 8, QFont.Bold))
        painter.setPen(QColor("#1e1e2e"))
        painter.drawText(380, 78, "RC      RH      DH      [D5: VIM-332-DP]")
        painter.setFont(QFont("Monospace", 32, QFont.Bold))
        painter.drawText(lcd_screen, Qt.AlignCenter | Qt.AlignVCenter, self.sim.mcu.lcd_text)

        # Bus connecting U1 to LCD
        painter.setPen(QPen(QColor("#89b4fa"), 4))
        painter.drawLine(490, 170, 490, 230)

        # -----------------------------------------------------------------
        # 4. U2: MCP9800 I2C Temperature Sensor & SDA/SCL Probes (Top Left)
        # -----------------------------------------------------------------
        u2_rect = QRectF(170, 65, 150, 115)
        painter.setPen(QPen(QColor("#f38ba8"), 2))
        painter.setBrush(QBrush(QColor("#313244")))
        painter.drawRoundedRect(u2_rect, 6, 6)
        painter.setFont(QFont("Sans Serif", 9, QFont.Bold))
        painter.setPen(QColor("#f9e2af"))
        painter.drawText(180, 85, "U2: MCP9800 (I2C)")

        # Temperature digital readout box
        painter.setBrush(QBrush(QColor("#11111b")))
        painter.setPen(QPen(QColor("#a6e3a1"), 1.5))
        painter.drawRect(215, 100, 80, 34)
        painter.setFont(QFont("Monospace", 13, QFont.Bold))
        painter.setPen(QColor("#a6e3a1"))
        painter.drawText(QRectF(215, 100, 80, 34), Qt.AlignCenter, f"{self.sim.mcp9800_temp}.0°C")

        # Interactive +/- actuator buttons on MCP9800
        for r_btn, sym in [(self.rect_temp_dn, "-"), (self.rect_temp_up, "+")]:
            painter.setBrush(QBrush(QColor("#d20f39")))
            painter.setPen(QPen(QColor("#cdd6f4"), 1))
            painter.drawEllipse(r_btn)
            painter.setFont(QFont("Sans Serif", 11, QFont.Bold))
            painter.setPen(Qt.white)
            painter.drawText(r_btn, Qt.AlignCenter, sym)

        # SCLK and SDA wires & Voltage Probes
        v_scl = pins["RC3/SCL"]
        v_sda = pins["RC4/SDA"]
        painter.setPen(QPen(self._wire_color(v_scl), 2))
        painter.drawLine(80, 105, 170, 105)
        painter.setPen(QPen(self._wire_color(v_sda), 2))
        painter.drawLine(80, 135, 170, 135)

        self._draw_pin_state(painter, 160, 105, v_scl)
        self._draw_pin_state(painter, 160, 135, v_sda)

        painter.setFont(QFont("Monospace", 8))
        painter.setPen(QColor("#cdd6f4"))
        painter.drawText(42, 109, "RC3")
        painter.drawText(42, 139, "RC4")

        # Voltage Probes on SCL & SDA
        painter.setPen(QPen(QColor("#89dceb"), 2))
        painter.drawLine(115, 105, 135, 85)
        painter.drawText(138, 88, "SCL")
        painter.setPen(QPen(QColor("#f38ba8") if self.sim.hw_bp_enabled else QColor("#89dceb"), 2))
        painter.drawLine(115, 135, 135, 118)
        bp_tag = "SDA [HW-BP]" if self.sim.hw_bp_enabled else "SDA (Probe)"
        painter.drawText(138, 122, bp_tag)

        # -----------------------------------------------------------------
        # 5. S1: Mode Switch Pushbutton & Pulse Generator (Mid Left)
        # -----------------------------------------------------------------
        v_rd2 = pins["RD2/SW1"]
        painter.setPen(QPen(self._wire_color(v_rd2), 2.5))
        painter.drawLine(175, 300, 340, 300)
        painter.setPen(QPen(QColor("#89b4fa"), 2.5))
        painter.drawLine(65, 300, 105, 300)
        painter.drawLine(65, 300, 65, 330)
        # Ground symbol
        painter.drawLine(53, 330, 77, 330)
        painter.drawLine(58, 335, 72, 335)
        painter.drawLine(62, 340, 68, 340)

        # Pullup resistor R1 (10k)
        painter.setPen(QPen(QColor("#f38ba8"), 2))
        painter.drawLine(210, 210, 210, 235)
        painter.setBrush(QBrush(QColor("#45475a")))
        painter.drawRect(203, 235, 14, 38)
        painter.setPen(QPen(self._wire_color(v_rd2), 2))
        painter.drawLine(210, 273, 210, 300)
        painter.setPen(QColor("#cdd6f4"))
        painter.drawText(222, 258, "R1 10k")

        # S1 Button Actuator Graphic
        painter.setPen(QPen(QColor("#f9e2af"), 2))
        painter.setBrush(QBrush(QColor("#45475a") if not self.sim.button_s1_pressed else QColor("#f38ba8")))
        painter.drawRoundedRect(self.rect_s1, 6, 6)
        painter.setFont(QFont("Sans Serif", 9, QFont.Bold))
        painter.setPen(Qt.white)
        painter.drawText(self.rect_s1, Qt.AlignCenter, "S1 (MODE)")
        self._draw_pin_state(painter, 95, 300, 0.0)
        self._draw_pin_state(painter, 185, 300, v_rd2)

        # Digital Pulse Generator marker on RD2
        if self.sim.pulse_gen_enabled:
            painter.setPen(QPen(QColor("#f38ba8"), 1.8))
            painter.drawText(235, 290, "DPULSE (1.25s)")

        # -----------------------------------------------------------------
        # 6. R4: 10k Interactive Potentiometer on RA0/AN0 (Bottom Left)
        # -----------------------------------------------------------------
        v_ra0 = pins["RA0/AN0"]
        painter.setPen(QPen(QColor("#f38ba8"), 2))
        painter.drawLine(140, 385, 140, 410)
        painter.setBrush(QBrush(QColor("#45475a")))
        painter.setPen(QPen(QColor("#cba6f7"), 2))
        painter.drawRect(126, 410, 28, 80)
        painter.setPen(QPen(QColor("#89b4fa"), 2))
        painter.drawLine(140, 490, 140, 520)
        painter.drawLine(128, 520, 152, 520)
        painter.drawLine(133, 525, 147, 525)

        # Wiper line to RA0/AN0
        wiper_y = 490 - (self.sim.pot_percent / 100.0) * 80.0
        painter.setPen(QPen(self._wire_color(v_ra0), 2.5))
        painter.drawLine(154, int(wiper_y), 240, int(wiper_y))
        painter.drawLine(240, int(wiper_y), 240, 450)
        painter.drawLine(240, 450, 340, 450)

        painter.setFont(QFont("Monospace", 9, QFont.Bold))
        painter.setPen(QColor("#f9e2af"))
        painter.drawText(162, 430, f"R4 10k ({self.sim.pot_percent}%)")
        painter.setPen(QColor("#a6e3a1"))
        painter.drawText(162, 446, f"V = {v_ra0:.2f}V")

        for r_btn, sym in [(self.rect_pot_up, "+"), (self.rect_pot_dn, "-")]:
            painter.setBrush(QBrush(QColor("#d20f39")))
            painter.setPen(QPen(QColor("#cdd6f4"), 1))
            painter.drawEllipse(r_btn)
            painter.setFont(QFont("Sans Serif", 11, QFont.Bold))
            painter.setPen(Qt.white)
            painter.drawText(r_btn, Qt.AlignCenter, sym)

        # -----------------------------------------------------------------
        # 7. D1..D4: PORTE Binary Counter LEDs (Bottom Right)
        # -----------------------------------------------------------------
        led_specs = [
            ("D1 (RD7)", 380, pins["RD7"]),
            ("D2 (RE2)", 415, pins["RE2"]),
            ("D3 (RE1)", 450, pins["RE1"]),
            ("D4 (RE0)", 485, pins["RE0"]),
        ]
        for name, ly, lv in led_specs:
            painter.setPen(QPen(self._wire_color(lv), 2.5))
            painter.drawLine(645, ly, 735, ly)
            # Current limiting resistor R5:A..D
            painter.setBrush(QBrush(QColor("#45475a")))
            painter.setPen(QPen(QColor("#9399b2"), 1.5))
            painter.drawRect(675, ly - 6, 36, 12)
            # LED Circle
            is_on = lv >= 2.0
            led_col = QColor("#f9e2af") if is_on else QColor("#45475a")
            painter.setPen(QPen(QColor("#f38ba8") if is_on else QColor("#6c7086"), 2))
            painter.setBrush(QBrush(led_col))
            painter.drawEllipse(QPointF(755, ly), 11, 11)
            painter.setFont(QFont("Monospace", 9))
            painter.setPen(QColor("#cdd6f4"))
            painter.drawText(775, ly + 4, name)

# =====================================================================
# 4. VIRTUAL OSCILLOSCOPE & TRANSIENT GRAPH WITH DUAL CURSORS
# =====================================================================

class WaveformGraphWidget(QWidget):
    """
    Replicates Proteus PROSPICE Digital/Analogue Graph and Virtual Oscilloscope:
    - Left-click places/drags the Primary (Green) cursor.
    - Ctrl + Left-click places/drags the Reference (Red) cursor.
    - Displays real-time Delta Time (dt) and Delta Voltage (dV) in the bottom status bar.
    """
    def __init__(self, sim: MixedSignalSimulator):
        super().__init__()
        self.sim = sim
        self.setMinimumHeight(210)
        self.primary_cursor_idx: Optional[int] = None    # Green cursor
        self.reference_cursor_idx: Optional[int] = None  # Red cursor (Ctrl + Click)
        self.selected_trace: str = "RA0 (POT)"

    def mousePressEvent(self, event):
        self._update_cursor_from_mouse(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self._update_cursor_from_mouse(event)

    def _update_cursor_from_mouse(self, event):
        n = len(self.sim.time_history)
        if n == 0:
            return
        plot_left = 95
        plot_width = max(1, self.width() - plot_left - 20)
        rel_x = max(0.0, min(1.0, (event.position().x() - plot_left) / plot_width))
        idx = int(round(rel_x * (n - 1)))
        if event.modifiers() & Qt.ControlModifier:
            self.reference_cursor_idx = idx
        else:
            self.primary_cursor_idx = idx
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#0b1811"))  # Classic PROSPICE dark green/black

        w = self.width()
        h = self.height()
        plot_left = 95
        plot_top = 24
        plot_bottom = h - 28
        plot_w = max(10, w - plot_left - 20)
        plot_h = max(10, plot_bottom - plot_top)

        # Header banner
        painter.fillRect(0, 0, w, 20, QColor("#16a34a"))
        painter.setFont(QFont("Monospace", 9, QFont.Bold))
        painter.setPen(Qt.black)
        painter.drawText(10, 14, "MIXED TRANSIENT / DSO ANALYSIS - PROSPICE  (Left-Click: Green Cursor | Ctrl+Click: Red Cursor)")

        # Grid lines
        painter.setPen(QPen(QColor("#14532d"), 1))
        for gx in range(plot_left, plot_left + plot_w, 60):
            painter.drawLine(gx, plot_top, gx, plot_bottom)

        traces = [
            ("RA0 (POT)", QColor("#a6e3a1")),
            ("RD2 (S1)", QColor("#f9e2af")),
            ("SCL (RC3)", QColor("#89dceb")),
            ("SDA (RC4)", QColor("#f38ba8")),
        ]
        n = len(self.sim.time_history)
        lane_h = plot_h / len(traces)

        for idx, (t_name, col) in enumerate(traces):
            y0 = plot_top + idx * lane_h
            y_low = y0 + lane_h - 8
            y_high = y0 + 8
            painter.setPen(QPen(QColor("#14532d"), 1))
            painter.drawLine(plot_left, int(y_low), plot_left + plot_w, int(y_low))

            painter.setFont(QFont("Monospace", 8, QFont.Bold))
            painter.setPen(col)
            painter.drawText(8, int(y0 + lane_h / 2 + 4), t_name)

            data = self.sim.waveforms.get(t_name, [])
            if len(data) >= 2:
                painter.setPen(QPen(col, 1.8))
                path = QPainterPath()
                for i, val in enumerate(data):
                    px = plot_left + (i / max(1, n - 1)) * plot_w
                    norm_v = max(0.0, min(1.0, val / 3.3))
                    py = y_low - norm_v * (y_low - y_high)
                    if i == 0:
                        path.moveTo(px, py)
                    else:
                        path.lineTo(px, py)
                painter.drawPath(path)

        # Draw Primary (Green) & Reference (Red) Cursors
        status_parts = []
        if self.primary_cursor_idx is not None and 0 <= self.primary_cursor_idx < n:
            cx = plot_left + (self.primary_cursor_idx / max(1, n - 1)) * plot_w
            painter.setPen(QPen(QColor("#4ade80"), 1.5, Qt.DashLine))
            painter.drawLine(int(cx), plot_top, int(cx), plot_bottom)
            t_p = self.sim.time_history[self.primary_cursor_idx]
            v_p = self.sim.waveforms[self.selected_trace][self.primary_cursor_idx]
            status_parts.append(f"Primary(G): t={t_p:.4f}s, V={v_p:.3f}V")

        if self.reference_cursor_idx is not None and 0 <= self.reference_cursor_idx < n:
            cx = plot_left + (self.reference_cursor_idx / max(1, n - 1)) * plot_w
            painter.setPen(QPen(QColor("#f87171"), 1.5, Qt.DashLine))
            painter.drawLine(int(cx), plot_top, int(cx), plot_bottom)
            t_r = self.sim.time_history[self.reference_cursor_idx]
            v_r = self.sim.waveforms[self.selected_trace][self.reference_cursor_idx]
            status_parts.append(f"Ref(R): t={t_r:.4f}s, V={v_r:.3f}V")

        if (
            self.primary_cursor_idx is not None
            and self.reference_cursor_idx is not None
            and 0 <= self.primary_cursor_idx < n
            and 0 <= self.reference_cursor_idx < n
        ):
            dt = self.sim.time_history[self.primary_cursor_idx] - self.sim.time_history[self.reference_cursor_idx]
            dv = (
                self.sim.waveforms[self.selected_trace][self.primary_cursor_idx]
                - self.sim.waveforms[self.selected_trace][self.reference_cursor_idx]
            )
            status_parts.append(f"Δt = {dt*1000:.2f} ms  |  ΔV = {dv*1000:.1f} mV")

        # Bottom Cursor Measurement Bar
        painter.fillRect(0, h - 24, w, 24, QColor("#11111b"))
        painter.setPen(QColor("#cdd6f4"))
        painter.setFont(QFont("Monospace", 8))
        readout = "   |   ".join(status_parts) if status_parts else "Click graph to place Primary (Green) cursor; Ctrl+Click for Reference (Red) cursor."
        painter.drawText(10, h - 8, readout)

# =====================================================================
# 5. MAIN APPLICATION WINDOW (VSM STUDIO + ISIS WORKBENCH)
# =====================================================================

class PyVSMMainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PyVSM Studio — Cross-Platform Mixed-Mode Circuit & MCU Co-Simulator")
        self.resize(1460, 900)

        self.sim = MixedSignalSimulator()
        self.show_disassembly = False

        self.timer = QTimer(self)
        self.timer.setInterval(35)
        self.timer.timeout.connect(self._on_timer_tick)

        self._apply_dark_theme()
        self._build_ui()
        self._connect_signals()
        self.sim.reset_simulation()

    def _apply_dark_theme(self):
        self.setStyleSheet("""
            QMainWindow, QWidget { background-color: #1e1e2e; color: #cdd6f4; font-family: 'Segoe UI', 'Ubuntu', sans-serif; }
            QDockWidget { font-weight: bold; color: #89b4fa; }
            QDockWidget::title { background: #181825; padding: 6px; border: 1px solid #313244; }
            QTableWidget, QListWidget, QTextEdit { background-color: #181825; color: #cdd6f4; border: 1px solid #313244; font-family: 'Consolas', 'Monospace'; }
            QPushButton { background-color: #313244; color: #cdd6f4; border: 1px solid #45475a; border-radius: 4px; padding: 5px 10px; font-weight: bold; }
            QPushButton:hover { background-color: #45475a; border-color: #89b4fa; }
            QPushButton:checked { background-color: #89b4fa; color: #11111b; }
            QComboBox, QLineEdit, QDoubleSpinBox { background-color: #181825; color: #cdd6f4; border: 1px solid #45475a; border-radius: 3px; padding: 3px; }
            QGroupBox { border: 1px solid #45475a; border-radius: 5px; margin-top: 8px; padding-top: 10px; font-weight: bold; }
            QHeaderView::section { background-color: #313244; color: #f9e2af; padding: 4px; border: 1px solid #181825; }
        """)

    def _build_ui(self):
        # Top Toolbar
        tb = QToolBar("Main Toolbar")
        self.addToolBar(tb)

        tb.addWidget(QLabel("  Target MCU Architecture: "))
        self.arch_combo = QComboBox()
        self.arch_combo.addItems(["PIC16LF1937 (HI-TECH C / MPASM)", "RISC-V RV32I (GCC ELF/DWARF)"])
        self.arch_combo.currentIndexChanged.connect(lambda idx: self.sim.set_architecture(idx == 1))
        tb.addWidget(self.arch_combo)
        tb.addSeparator()

        act_zoom_in = QAction("Zoom In (F6)", self)
        act_zoom_in.setShortcut(QKeySequence("F6"))
        act_zoom_in.triggered.connect(lambda: self.view.scale(1.15, 1.15))
        tb.addAction(act_zoom_in)

        act_zoom_out = QAction("Zoom Out (F7)", self)
        act_zoom_out.setShortcut(QKeySequence("F7"))
        act_zoom_out.triggered.connect(lambda: self.view.scale(1 / 1.15, 1 / 1.15))
        tb.addAction(act_zoom_out)

        act_fit = QAction("Fit Sheet (F8)", self)
        act_fit.setShortcut(QKeySequence("F8"))
        act_fit.triggered.connect(lambda: self.view.resetTransform())
        tb.addAction(act_fit)
        tb.addSeparator()

        act_sim_graph = QAction("Simulate Transient Graph (Space)", self)
        act_sim_graph.setShortcut(QKeySequence(Qt.Key_Space))
        act_sim_graph.triggered.connect(self.run_batch_graph_simulation)
        tb.addAction(act_sim_graph)

        # Central Schematic & Bottom Waveform Graph Splitter
        central_splitter = QSplitter(Qt.Vertical)
        self.scene = InteractiveSchematicScene(self.sim)
        self.view = QGraphicsView(self.scene)
        self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        central_splitter.addWidget(self.view)

        self.graph_widget = WaveformGraphWidget(self.sim)
        central_splitter.addWidget(self.graph_widget)
        central_splitter.setSizes([580, 230])
        self.setCentralWidget(central_splitter)

        # -----------------------------------------------------------------
        # RIGHT DOCK 1: Source Code & Disassembly Debugger (VSM Studio)
        # -----------------------------------------------------------------
        dbg_dock = QDockWidget("CPU Source Code & Disassembly Debugger (U1)", self)
        dbg_widget = QWidget()
        dbg_layout = QVBoxLayout(dbg_widget)

        dbg_btn_row = QHBoxLayout()
        self.btn_step = QPushButton("Step Over (F10)")
        self.btn_step.setShortcut(QKeySequence("F10"))
        self.btn_step.clicked.connect(self.action_step)
        self.btn_disasm = QPushButton("Disassembly (Ctrl+D)")
        self.btn_disasm.setCheckable(True)
        self.btn_disasm.setShortcut(QKeySequence("Ctrl+D"))
        self.btn_disasm.toggled.connect(self._toggle_disassembly)
        self.btn_clr_bp = QPushButton("Clear Breakpoints (Ctrl+F9)")
        self.btn_clr_bp.setShortcut(QKeySequence("Ctrl+F9"))
        self.btn_clr_bp.clicked.connect(self._clear_all_breakpoints)

        dbg_btn_row.addWidget(self.btn_step)
        dbg_btn_row.addWidget(self.btn_disasm)
        dbg_btn_row.addWidget(self.btn_clr_bp)
        dbg_layout.addLayout(dbg_btn_row)

        self.src_table = QTableWidget(0, 4)
        self.src_table.setHorizontalHeaderLabels(["BP", "Address", "Opcode", "Source / Disassembly (Double-Click for BP)"])
        self.src_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.src_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.src_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.src_table.cellDoubleClicked.connect(self._toggle_line_breakpoint)
        dbg_layout.addWidget(self.src_table)

        dbg_dock.setWidget(dbg_widget)
        self.addDockWidget(Qt.RightDockWidgetArea, dbg_dock)

        # -----------------------------------------------------------------
        # RIGHT DOCK 2: Persistent Watch Window & Hardware Breakpoints
        # -----------------------------------------------------------------
        watch_dock = QDockWidget("Watch Window & Hardware Breakpoints", self)
        watch_widget = QWidget()
        watch_layout = QVBoxLayout(watch_widget)

        # Watchpoint global condition selector
        wp_row = QHBoxLayout()
        wp_row.addWidget(QLabel("Watchpoint Trigger:"))
        self.wp_mode_combo = QComboBox()
        self.wp_mode_combo.addItems([
            "Turn off (disable) watchpoints",
            "Suspend if ANY expression is true",
            "Stop only when ALL expressions are true"
        ])
        self.wp_mode_combo.currentIndexChanged.connect(self._on_wp_mode_changed)
        wp_row.addWidget(self.wp_mode_combo)
        watch_layout.addLayout(wp_row)

        self.watch_table = QTableWidget(0, 5)
        self.watch_table.setHorizontalHeaderLabels(["Name", "Address", "Value", "Format", "Watch Exp (Click to Toggle)"])
        self.watch_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.watch_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.watch_table.cellClicked.connect(self._on_watch_cell_clicked)
        watch_layout.addWidget(self.watch_table)

        # Quick Preset: Catch ADC Midpoint (0x1FF)
        btn_adc_mid = QPushButton("Preset: Arm Watchpoint for ADC Midpoint (ADRESH==1 && ADRESL<=0xFF)")
        btn_adc_mid.clicked.connect(self._arm_adc_midpoint_watchpoint)
        watch_layout.addWidget(btn_adc_mid)

        # Hardware Breakpoint & Pulse Generator group
        hw_grp = QGroupBox("SDA Probe Hardware Breakpoint & Graph Pulse Generator")
        hw_lay = QHBoxLayout(hw_grp)
        self.chk_hw_bp = QCheckBox("SDA Digital BP (Trigger=0)")
        self.chk_hw_bp.toggled.connect(self._update_hw_bp)
        self.spin_arm_time = QDoubleSpinBox()
        self.spin_arm_time.setPrefix("Arm @ ")
        self.spin_arm_time.setSuffix(" s")
        self.spin_arm_time.setRange(0.0, 60.0)
        self.spin_arm_time.setValue(1.0)
        self.spin_arm_time.valueChanged.connect(self._update_hw_bp)

        self.chk_pulse_gen = QCheckBox("Inject RD2 Pulse (1.25s)")
        self.chk_pulse_gen.toggled.connect(lambda v: setattr(self.sim, "pulse_gen_enabled", v))

        hw_lay.addWidget(self.chk_hw_bp)
        hw_lay.addWidget(self.spin_arm_time)
        hw_lay.addWidget(self.chk_pulse_gen)
        watch_layout.addWidget(hw_grp)

        watch_dock.setWidget(watch_widget)
        self.addDockWidget(Qt.RightDockWidgetArea, watch_dock)

        # -----------------------------------------------------------------
        # LEFT DOCK: I2C Protocol Analyzer & Diagnostic Simulation Log
        # -----------------------------------------------------------------
        inst_dock = QDockWidget("I2C Protocol Analyzer & Diagnostic Simulation Log", self)
        inst_tabs = QTabWidget()

        self.i2c_list = QListWidget()
        inst_tabs.addTab(self.i2c_list, "I2C Debugger (U2: 0x90)")

        self.diag_list = QListWidget()
        self.diag_list.itemClicked.connect(self._on_diag_item_clicked)
        inst_tabs.addTab(self.diag_list, "Simulation Log (Click PC to Jump)")

        inst_dock.setWidget(inst_tabs)
        self.addDockWidget(Qt.LeftDockWidgetArea, inst_dock)

        # -----------------------------------------------------------------
        # BOTTOM ANIMATION CONTROL PANEL (Play, Step, Pause, Stop)
        # -----------------------------------------------------------------
        status = QStatusBar()
        self.setStatusBar(status)

        self.btn_play = QPushButton("▶ Play")
        self.btn_play.clicked.connect(self.action_play)
        self.btn_step_bar = QPushButton("▶| Step")
        self.btn_step_bar.clicked.connect(self.action_step)
        self.btn_pause = QPushButton("|| Pause")
        self.btn_pause.clicked.connect(self.action_pause)
        self.btn_stop = QPushButton("■ Stop")
        self.btn_stop.clicked.connect(self.action_stop)

        for b in (self.btn_play, self.btn_step_bar, self.btn_pause, self.btn_stop):
            status.addWidget(b)

        self.lbl_sim_status = QLabel("  PAUSED: 00:00:00.000000  |  Messages: 1")
        self.lbl_sim_status.setStyleSheet("color: #a6e3a1; font-family: 'Monospace'; font-weight: bold;")
        status.addPermanentWidget(self.lbl_sim_status)

    def _connect_signals(self):
        self.sim.state_updated.connect(self.refresh_all_views)
        self.sim.i2c_packet_logged.connect(self._on_i2c_packet)
        self.sim.diag_logged.connect(self._on_diag_message)

    # -----------------------------------------------------------------
    # UI INTERACTION & SIMULATION CONTROL SLOTS
    # -----------------------------------------------------------------

    def action_play(self):
        self.sim.running = True
        self.timer.start()
        self.refresh_all_views()

    def action_pause(self):
        self.sim.running = False
        self.timer.stop()
        self.refresh_all_views()

    def action_stop(self):
        self.timer.stop()
        self.sim.reset_simulation()

    def action_step(self):
        self.action_pause()
        reason = self.sim.step_once(check_breakpoints=False)
        self.refresh_all_views()

    def _on_timer_tick(self):
        for _ in range(4):
            reason = self.sim.step_once(check_breakpoints=True)
            if reason:
                self.action_pause()
                self._on_diag_message(self.sim.sim_time, "BREAKPOINT", reason, self.sim.mcu.program[self.sim.mcu.pc].address)
                self.statusBar().showMessage(f"PAUSED ON BREAKPOINT: {reason}", 6000)
                break
        self.refresh_all_views()

    def run_batch_graph_simulation(self):
        """Replicates Proteus 'Simulate Graph (Space)' fixed-time non-interactive analysis."""
        self.action_stop()
        self.chk_pulse_gen.setChecked(True)
        self.sim.pulse_gen_enabled = True
        while self.sim.sim_time < 2.0:
            self.sim.step_once(check_breakpoints=False)
        self.refresh_all_views()
        self.statusBar().showMessage("Transient Graph Simulation completed (0.00s -> 2.00s with RD2 negative pulse @ 1.25s).", 6000)

    def _toggle_disassembly(self, checked: bool):
        self.show_disassembly = checked
        self.refresh_all_views()

    def _toggle_line_breakpoint(self, row: int, _col: int):
        if row in self.sim.mcu.breakpoints:
            self.sim.mcu.breakpoints.remove(row)
        else:
            self.sim.mcu.breakpoints.add(row)
        self.refresh_all_views()

    def _clear_all_breakpoints(self):
        self.sim.mcu.breakpoints.clear()
        self.refresh_all_views()

    def _on_wp_mode_changed(self, idx: int):
        modes = ["OFF", "ANY", "ALL"]
        self.sim.watch_break_mode = modes[idx]

    def _on_watch_cell_clicked(self, row: int, col: int):
        item = self.sim.watch_items[row]
        if col == 3:
            # Cycle display format: HEX -> BIN -> DEC
            order = ["HEX", "BIN", "DEC"]
            item.fmt = order[(order.index(item.fmt) + 1) % len(order)]
        elif col == 4:
            item.cond_enabled = not item.cond_enabled
        self.refresh_all_views()

    def _arm_adc_midpoint_watchpoint(self):
        """Configures ADRESH == 1 and ADRESL <= 0xFF with ALL mode to catch 0x1FF on the way down."""
        self.sim.watch_items[0].cond_enabled = True
        self.sim.watch_items[0].operator = "=="
        self.sim.watch_items[0].target_val = 1
        self.sim.watch_items[1].cond_enabled = True
        self.sim.watch_items[1].operator = "<="
        self.sim.watch_items[1].target_val = 0xFF
        self.wp_mode_combo.setCurrentIndex(2)  # ALL expressions true
        # Switch MCU into MODE_POT (mode 2) and ramp POT to 100% ready for user to step down
        self.sim.mcu.registers["display_mode"] = 2
        self.sim.pot_percent = 100
        self.sim.solve_mna_network()
        self.refresh_all_views()

    def _update_hw_bp(self):
        self.sim.hw_bp_enabled = self.chk_hw_bp.isChecked()
        self.sim.hw_bp_arm_time = self.spin_arm_time.value()
        self.scene.update()

    def _on_i2c_packet(self, t: float, summary: str, details: List[str]):
        item = QListWidgetItem(f"[{t:06.3f}s]  {summary}")
        item.setToolTip("\n".join(details))
        self.i2c_list.addItem(item)
        self.i2c_list.scrollToBottom()

    def _on_diag_message(self, t: float, mod: str, msg: str, pc_addr: int):
        item = QListWidgetItem(f"[{t:08.4f}s] [{mod}] PC=0x{pc_addr:04X}: {msg}")
        item.setData(Qt.UserRole, pc_addr)
        self.diag_list.addItem(item)
        self.diag_list.scrollToBottom()

    def _on_diag_item_clicked(self, item: QListWidgetItem):
        pc_addr = item.data(Qt.UserRole)
        for idx, line in enumerate(self.sim.mcu.program):
            if line.address == pc_addr:
                self.src_table.selectRow(idx)
                break

    def refresh_all_views(self):
        # 1. Update Source / Disassembly Table
        prog = self.sim.mcu.program
        self.src_table.setRowCount(len(prog))
        for idx, line in enumerate(prog):
            is_pc = (idx == self.sim.mcu.pc)
            has_bp = (idx in self.sim.mcu.breakpoints)
            bp_str = "●" if has_bp else ""
            if is_pc:
                bp_str += " ▶"

            code_str = f"{line.c_code}    ; [{line.asm_code}]" if self.show_disassembly else line.c_code
            row_vals = [bp_str, f"0x{line.address:04X}", line.opcode, code_str]
            for c, val in enumerate(row_vals):
                cell = QTableWidgetItem(val)
                if is_pc:
                    cell.setBackground(QColor("#313244"))
                    cell.setForeground(QColor("#f9e2af"))
                elif has_bp:
                    cell.setForeground(QColor("#f38ba8"))
                self.src_table.setItem(idx, c, cell)

        # 2. Update Watch Window
        self.watch_table.setRowCount(len(self.sim.watch_items))
        for r, w_item in enumerate(self.sim.watch_items):
            val = self.sim.mcu.registers.get(w_item.name, 0)
            if w_item.fmt == "HEX":
                val_str = f"0x{val:02X}"
            elif w_item.fmt == "BIN":
                val_str = f"0b{val:08b}"
            else:
                val_str = str(val)

            exp_str = f"& 0x{w_item.mask:02X} {w_item.operator} 0x{w_item.target_val:02X}" if w_item.cond_enabled else "(Click to Enable)"
            cols = [w_item.name, f"0x{w_item.address:04X}", val_str, w_item.fmt, exp_str]
            for c, text in enumerate(cols):
                cell = QTableWidgetItem(text)
                if w_item.cond_enabled:
                    cell.setForeground(QColor("#f38ba8"))
                self.watch_table.setItem(r, c, cell)

        # 3. Refresh Canvas, Graph, and Status Bar
        self.scene.update()
        self.graph_widget.update()
        state_lbl = "ANIMATING" if self.sim.running else "PAUSED"
        self.lbl_sim_status.setText(
            f"  {state_lbl}: {self.sim.sim_time:09.6f} s  |  {self.diag_list.count()} Message(s)  "
        )

if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = PyVSMMainWindow()
    win.show()
    sys.exit(app.exec())
