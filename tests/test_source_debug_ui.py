"""The debugger dock: source with breakpoints, steps, variables and net conditions during a live simulation."""
from __future__ import annotations

from pathlib import Path
import shutil
import socket
import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.model.demos import FIRMWARE_DEMOS
from pyvsm.ui.main_window import MainWindow

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
STM32, MSP430, AVR, *_ = FIRMWARE_DEMOS


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow()
    w.suppress_dialogs = True
    w.resize(1366, 768)
    w.show()
    app.processEvents()
    yield w
    w.stop()
    w.close()
    app.processEvents()


def wait(condition, timeout_s=30.0):
    end = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < end, "timeout"
        QTest.qWait(10)


def click_line(view, line: int) -> None:
    view.setTextCursor(view.textCursor().__class__(view.document().findBlockByNumber(line - 1)))
    view.centerCursor()
    y = view.cursorRect().center().y()
    QTest.mouseClick(view.gutter, Qt.LeftButton, Qt.NoModifier, QPoint(5, y))


def source_line(panel, text: str) -> int:
    return next(n for n, line in enumerate(panel.view.toPlainText().splitlines(), 1) if text in line)


def table(widget) -> dict[str, str]:
    return {widget.item(r, 0).text(): widget.item(r, 1).text() for r in range(widget.rowCount())}


def test_the_demo_shows_its_source_and_a_click_sets_a_breakpoint(win):
    win.load_demo(STM32)
    dock, panel = win.debugger, win.debugger.source
    assert dock.isVisible() and (panel.controller, panel.file) == ("U1", "stm32_oscillator.c")
    assert "static void control(" in panel.view.toPlainText() and not panel.locate_button.isVisible()
    line = source_line(panel, "++periods;")
    click_line(panel.view, line)
    assert dock.all_breakpoints() == ([("U1", "stm32_oscillator.c", line)], []) and panel.view.breakpoints == {line}
    assert dock.breakpoints.table.rowCount() == 1
    click_line(panel.view, line)
    assert dock.all_breakpoints() == ([], []) and dock.breakpoints.table.rowCount() == 0
    click_line(panel.view, 1)                           # a comment: the next line with code is taken
    (_ref, _file, moved), = dock.all_breakpoints()[0]
    assert moved == min(panel.view.code_lines) > 1
    dock.breakpoints.add_condition("VC", "above", 1.5)
    assert dock.all_breakpoints()[1] == [("U1.PA0", "above", 1.5, "VC")]
    dock.breakpoints.table.selectAll()
    dock.breakpoints._remove_selected()
    assert dock.all_breakpoints() == ([], [])
    dock.breakpoints.add_condition("VC", "above", 1.5)
    win.load_demo("Voltage Divider")                    # another project has its own breakpoints
    assert dock.all_breakpoints() == ([], []) and panel.controller == ""
    assert not any(button.isEnabled() for button in panel.step_buttons.values())


@needs_ngspice
@pytest.mark.parametrize("name", [STM32, MSP430, AVR])
def test_a_run_pauses_at_the_condition_and_at_the_line_and_steps_on(win, name):
    win.load_demo(name)
    win.circuit.set_param("C1", "value", "1u")
    dock, panel = win.debugger, win.debugger.source
    line = source_line(panel, "++periods;")
    dock.breakpoints.add_condition("VC", "above", 1.5)
    panel.toggle_breakpoint(line)
    win.act_play.trigger()
    wait(lambda: win.sim_state == "paused")
    assert "VC went above 1.5 V" in win.statusBar().currentMessage() and win.act_play.isEnabled()
    assert dock.tabs.currentWidget() is dock.breakpoints
    assert list(table(dock.breakpoints.table).values()) == ["armed", "paused here"]
    probe = next(p.probe_id for p in win.circuit.probes.values() if p.label == "VC")
    assert win.coordinator.probe_voltage(win.circuit, probe) == pytest.approx(1.5, abs=0.005)
    win.act_play.trigger()
    assert "paused here" not in table(dock.breakpoints.table).values()
    wait(lambda: win.sim_state == "paused")
    assert panel.view.current == line and dock.tabs.currentWidget() is panel
    assert panel.position.text().endswith("control < main" + {STM32: " < Reset_Handler", MSP430: " < start", AVR: ""}[name])
    shown = table(panel.variables)
    assert shown["direction"] == "DISCHARGING" and shown["periods"] == "0"
    panel.step_buttons["over"].click()
    assert win.sim_state == "running"
    wait(lambda: win.sim_state == "paused")
    assert panel.view.current > line and table(panel.variables)["periods"] == "1"
    panel.step_buttons["out"].click()
    wait(lambda: win.sim_state == "paused")
    assert "   main" in panel.position.text()
    # Without breakpoints the run goes on, and the marks of the pause disappear.
    dock.clear_breakpoints()
    at = win.live.store.time
    win.act_play.trigger()
    assert panel.view.current == 0 and not panel.step_buttons["into"].isEnabled()       # at once, not at the next refresh
    wait(lambda: win.live.store.time > at + 0.03)
    assert win.sim_state == "running" and panel.view.current == 0 and not panel.step_buttons["into"].isEnabled()
    # A breakpoint set during the run works too.
    panel.toggle_breakpoint(line)
    wait(lambda: win.sim_state == "paused")
    assert panel.view.current == line
    # On the header of a function the pause is behind its prologue; the list still marks the breakpoint.
    dock.clear_breakpoints()
    header = source_line(panel, "static void control(")
    panel.toggle_breakpoint(header)
    win.act_play.trigger()
    wait(lambda: win.sim_state == "paused")
    assert panel.view.current == header + 1 and list(table(dock.breakpoints.table).values()) == ["paused here"]


def test_missing_sources_and_firmware_without_debug_information(win, tmp_path):
    win.load_demo(STM32)
    panel = win.debugger.source
    elf = Path(win.circuit.components["U1"].params["firmware"])
    (tmp_path / "a" / "b" / "c" / "d").mkdir(parents=True)
    copy = tmp_path / "a" / "b" / "c" / "d" / elf.name
    shutil.copy(elf, copy)
    win.circuit.set_param("U1", "firmware", str(copy))
    assert panel.locate_button.isVisibleTo(panel) and "was not found" in panel.view.toPlainText()
    panel.add_source_folder(elf.parent)
    assert not panel.locate_button.isVisibleTo(panel) and "static void control(" in panel.view.toPlainText()
    (tmp_path / "plain.hex").write_text(":00000001FF\n")
    win.circuit.set_param("U1", "firmware", str(tmp_path / "plain.hex"))
    assert "ELF" in panel.position.text() and panel.view.toPlainText() == ""
    win.circuit.set_param("U1", "firmware", "")
    assert "no firmware file" in panel.position.text()


class Debugger:
    """As much of GDB as this test needs."""

    def __init__(self, port: int) -> None:
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.socket.settimeout(0.01)
        self.data = b""

    def ask(self, packet: str) -> str:
        self.send(packet)
        return self.receive()

    def send(self, packet: str) -> None:
        self.socket.sendall(b"$" + packet.encode() + b"#%02x" % (sum(packet.encode()) & 255))

    def receive(self) -> str:
        def arrived():
            try:
                self.data += self.socket.recv(4096)
            except TimeoutError:
                pass
            return b"#" in self.data and len(self.data) >= self.data.index(b"#") + 3
        wait(arrived)
        packet, self.data = self.data[self.data.index(b"$") + 1:self.data.index(b"#")], self.data[self.data.index(b"#") + 3:]
        self.socket.sendall(b"+")
        return packet.decode()


@needs_ngspice
def test_another_debugger_holds_and_releases_the_running_circuit(win):
    win.load_demo(STM32)
    ports = []
    win.live.gdb_ports.connect(ports.append)
    win.act_gdb.trigger()
    assert win.act_gdb.isChecked()
    win.play()
    wait(lambda: ports and win.live.store.time > 0.01)
    assert set(ports[0]) == {"U1"} and str(ports[0]["U1"]) in win.statusBar().currentMessage()

    debugger = Debugger(ports[0]["U1"])
    assert debugger.ask("?").startswith("T05")
    wait(lambda: "HELD BY DEBUGGER" in win.sim_label.text())
    held = win.live.store.time
    QTest.qWait(300)
    assert win.live.store.time == held and win.sim_state == "running"

    before = debugger.ask("g")
    assert debugger.ask("s").startswith("T05") and debugger.ask("g") != before
    debugger.send("c")
    wait(lambda: win.live.store.time > held + 0.02)         # it goes on, without a jump over the time that it stood still
    assert "HELD" not in win.sim_label.text() and win.live.store.time < held + 5

    win.pause()                                             # the debugger learns that the window has paused
    assert debugger.receive().startswith("T02")
    wait(lambda: "HELD" in win.sim_label.text())
    held = win.live.store.time
    win.step()                                              # not behind the back of the debugger
    assert win.live.store.time == held and "holds U1" in win.statusBar().currentMessage()
    debugger.send("c")
    wait(lambda: win.live.store.time > held + 0.02 and win.sim_state == "running")

    win.act_gdb.trigger()
    wait(lambda: ports[-1] != ports[0] or debugger_gone(debugger))
    now = win.live.store.time
    wait(lambda: win.live.store.time > now + 0.02)


def debugger_gone(debugger) -> bool:
    try:
        return debugger.socket.recv(100) == b""
    except TimeoutError:
        return False
    except OSError:
        return True
