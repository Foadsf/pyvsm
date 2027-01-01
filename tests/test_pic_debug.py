"""Debugging the built-in PIC cores: breakpoints, steps, and the source view from the .cod files of gputils.

The images in `fixtures/pic/debug` were built with gpasm and gplink 1.5.2 from the .asm files beside them.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from test_mcp_server import client  # noqa: F401  (the fixture of the server)

from pyvsm.debug import DwarfError, PicProgram, load_program
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.debugger import CoreDebugger, DebugError, PicView
from pyvsm.live.session import LiveSession
from pyvsm.model import CircuitGraph, ComponentKind as K, save_project
from pyvsm.silicon.pic_core import make_core

DEBUG = Path(__file__).parent / "fixtures" / "pic" / "debug"
needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
BLINK = DEBUG / "blink.hex", "PIC16F877A"
TWO = DEBUG / "two18.hex", "PIC18F452"


def line_of(file: str, text: str) -> int:
    lines = (DEBUG / file).read_text().splitlines()
    return next(n for n, line in enumerate(lines, 1) if text in line.split(";")[0])


def setup(image):
    path, chip = image
    core, program = make_core(chip, 4e6), PicProgram(path)
    core.load_file(path)
    return core, CoreDebugger(PicView(core), program), program


def resume(core, limit=400_000):
    core.run_until(core.cycles + limit)
    assert core.stopped


def place(debugger):
    state = debugger.state()
    return state["function"], state["file"].rsplit("/", 1)[-1], state["line"]


def stop_at(core, debugger, file, text):
    assert not debugger.set_breakpoints([(file, line_of(file, text))])
    resume(core)


def step(core, debugger, kind):
    debugger.start_step(kind)
    resume(core)
    assert debugger.take_stop() == "step"
    return place(debugger)


# ------------------------------------------------------------------- the files
def test_lines_functions_and_the_macro():
    program = PicProgram(BLINK[0])
    assert [f.rsplit("/", 1)[-1] for f in program.files] == ["blink.asm", "delay.inc"] and program.main_file() == program.files[0]
    assert [f.name for f in program._functions] == ["reset", "interrupt", "main", "delay", "inner"] or \
        [f.name for f in program._functions] == ["reset", "interrupt", "start", "delay", "inner"]
    macro = program.breakpoint(program.files[0], line_of("blink.asm", "xorwf"))[1]
    assert len(macro) == 2                                  # the macro is used twice
    assert program.breakpoint(program.files[0], 10 ** 6) == (0, [])


def test_relocatable_pic18_files_of_gplink():
    program = load_program(TWO[0], pic=True)
    assert [f.rsplit("/", 1)[-1] for f in program.files] == ["add18.asm", "main18.asm"]
    assert {"add_two", "add_one"} <= {f.name for f in program._functions}
    assert program.main_file().endswith("main18.asm")


def copy(tmp_path, cod: bytes, hex_text: str) -> Path:
    (tmp_path / "x.cod").write_bytes(cod)
    (tmp_path / "x.hex").write_text(hex_text)
    return tmp_path / "x.hex"


def test_files_that_do_not_help_are_said_to_be_so(tmp_path):
    cod, hex_text = (DEBUG / "blink.cod").read_bytes(), BLINK[0].read_text()
    with pytest.raises(DwarfError, match="does not belong"):           # the image of another program
        PicProgram(copy(tmp_path, cod, TWO[0].read_text()))
    damaged = bytearray(cod)
    damaged[0x1B2], damaged[0x1B4] = 200, 200                           # the line table outside the file
    with pytest.raises(DwarfError, match="damaged"):
        PicProgram(copy(tmp_path, bytes(damaged), hex_text))
    with pytest.raises(DwarfError, match="damaged"):
        PicProgram(copy(tmp_path, cod[:700], hex_text))
    (tmp_path / "x.cod").unlink()
    with pytest.raises(DwarfError, match="needs the .cod file"):
        PicProgram(tmp_path / "x.hex")


# ------------------------------------------------------------------- stepping
def test_step_into_over_and_out_of_calls():
    core, debugger, program = setup(BLINK)
    stop_at(core, debugger, "delay.inc", "movlw 3")
    debugger.take_stop()
    assert place(debugger) == ("delay", "delay.inc", line_of("delay.inc", "delay:"))
    debugger.set_breakpoints([])
    step(core, debugger, "into")                                        # movwf d1
    assert step(core, debugger, "into")[0] == "delay"                   # at the call
    assert step(core, debugger, "into") == ("inner", "delay.inc", line_of("delay.inc", "inner:"))
    assert len(core.stack) == 2 and [f[0] for f in debugger.state()["stack"]][:2] == ["inner", "delay"]
    assert step(core, debugger, "out") == ("delay", "delay.inc", line_of("delay.inc", "decfsz d1, f"))
    step(core, debugger, "into")                                        # goto d_outer
    assert step(core, debugger, "into")[2] == line_of("delay.inc", "d_outer:")
    assert step(core, debugger, "over")[2] == line_of("delay.inc", "decfsz d1, f") and len(core.stack) == 1
    assert step(core, debugger, "out")[2] == line_of("blink.asm", "incf count") and not core.stack
    with pytest.raises(DebugError, match="no caller"):
        debugger.start_step("out")


def test_variables_registers_stack_and_eeprom():
    core, debugger, _ = setup(BLINK)
    stop_at(core, debugger, "blink.asm", "incf count")
    debugger.leave()
    resume(core)                                                        # the second pass: count is 1
    rows = {name: (scope, kind, text) for scope, name, kind, text in debugger.state()["variables"]}
    assert rows["count"] == ("global", "byte", "1") and rows["d1"][1] == "2 bytes"
    assert rows["stack"][1] == "0 levels" and rows["W"][0] == "register"
    assert rows["EEPROM"][2].startswith("01 02 03 04 ff")
    assert {"ticks", "w_save"} <= set(rows) and "PORTB" not in rows
    stop_at(core, debugger, "delay.inc", "decfsz d1+1")
    assert {name: text for _, name, _, text in debugger.state()["variables"]}["stack"].count("0x") == 2


def test_pic18_two_files():
    core, debugger, _ = setup(TWO)
    stop_at(core, debugger, "add18.asm", "incf total, f")
    assert place(debugger) == ("add_one", "add18.asm", line_of("add18.asm", "add_one:"))
    assert [f[0] for f in debugger.state()["stack"]] == ["add_one", "add_two", "main"]
    debugger.set_breakpoints([])
    assert step(core, debugger, "out") == ("add_two", "add18.asm", line_of("add18.asm", "rcall add_one") + 1)
    assert step(core, debugger, "over")[2] == line_of("add18.asm", "rcall add_one") + 2
    assert step(core, debugger, "out")[:2] == ("main", "main18.asm")
    assert core.mem[0] | core.mem[1] << 8 == 2


def test_an_interrupt_is_not_part_of_a_step():
    core, debugger, _ = setup(BLINK)
    stop_at(core, debugger, "delay.inc", "call inner")
    debugger.set_breakpoints([])
    for _ in range(40):                                                 # Timer0 interrupts every 512 cycles
        before = core.interrupt_count
        assert step(core, debugger, "over")[0] == "delay"
        if core.interrupt_count > before:
            break
        debugger.set_breakpoints([("delay.inc", line_of("delay.inc", "call inner"))])
        debugger.leave()
        resume(core)
        debugger.set_breakpoints([])
    assert core.interrupt_count > before and core.interrupt_depth == 0
    stop_at(core, debugger, "blink.asm", "incf ticks")
    assert debugger.state()["function"] == "interrupt" and core.interrupt_depth == 1
    debugger.set_breakpoints([])
    assert step(core, debugger, "out")[0] != "interrupt" and core.interrupt_depth == 0


# ------------------------------------------------------------- the same cycles
def outcome(core):
    return core.cycles, core.pc, core.w, list(core.stack), bytes(core.mem), core.interrupt_count, core.take_events()


@pytest.mark.parametrize("image", [BLINK, TWO], ids=["mid", "pic18"])
def test_breakpoints_and_watching_change_no_cycle(image):
    plain, _, program = setup(image)
    plain.run_until(60_000)
    wanted = outcome(plain)
    core, _, _ = setup(image)
    core.breakpoints = program.statements                              # stop before every line, also after reset
    stops = 0
    while core.cycles < 60_000:
        core.run_until(60_000)
        stops += core.stopped
    assert stops > 1000 and outcome(core) == wanted
    watched, _, _ = setup(image)
    watched.watch = lambda pc: False
    watched.run_until(60_000)
    assert outcome(watched) == wanted


def test_a_breakpoint_in_a_waiting_loop_is_met_in_every_pass():
    core, debugger, _ = setup(BLINK)
    stop_at(core, debugger, "delay.inc", "goto d_inner")
    left = core.mem[0x23]
    for expected in range(left - 1, left - 6, -1):
        debugger.leave()
        resume(core, 100)
        assert core.mem[0x23] == expected


def test_a_breakpoint_is_passed_once_after_leaving_it():
    core, debugger, _ = setup(BLINK)
    stop_at(core, debugger, "blink.asm", "incf count")
    assert core.skip == core.pc and {"breakpoints", "watch"} <= core.CONSTANT and "skip" not in core.CONSTANT


# ------------------------------------------------------------------- live, GDB, MCP, window
def circuit(image=BLINK) -> CircuitGraph:
    c = CircuitGraph()
    c.add_component(K.PIC16F877A, (30, 30), params={"firmware": str(image[0]), "chip": image[1]}, ref="U1")
    at = c.components["U1"].world_pins()
    c.add_component(K.V_SOURCE, (0, 0), params={"dc": "5"}, ref="V1")
    ends = c.components["V1"].world_pins()
    for point, label in ((ends["+"], "VCC"), (at["VDD"], "VCC")):
        c.add_component(K.NET_LABEL, point, params={"label": label})
    for point in (ends["-"], at["VSS"]):
        c.add_component(K.GND, point)
    return c


@needs_ngspice
def test_a_live_session_stops_at_a_line_and_steps():
    with LiveSession(circuit()) as session:
        lines = [("U1", "delay.inc", line_of("delay.inc", "movwf d1+1"))]
        assert not session.set_breakpoints(lines, [])
        session.advance(0.01)
        assert session.halt["reason"] == "breakpoint" and session.time < 1e-3
        state = session.source_state("U1")
        assert state["function"] == "inner" and [f[0] for f in state["stack"]][:2] == ["inner", "delay"]
        core = session.cores["U1"]
        assert {"STACK0", "STACK1"} <= set(core.registers()) and core.eeprom()[:4] == b"\x01\x02\x03\x04"
        session.set_breakpoints([], [])
        session.leave_breakpoints()
        session.start_source_step("U1", "out")
        session.advance(0.01)
        assert session.halt["reason"] == "step" and session.source_state("U1")["function"] == "delay"


@needs_ngspice
def test_there_is_no_gdb_port_for_a_pic():
    from pyvsm.debug.gdb_targets import make_target
    with LiveSession(circuit()) as session:
        with pytest.raises(ValueError, match="no GDB port for a PIC"):
            make_target(session, "U1")


@needs_ngspice
def test_mcp_reads_registers_and_the_eeprom(client):  # noqa: F811
    for name in ("blink.hex", "blink.cod"):
        shutil.copy(DEBUG / name, client.workspace / name)
    save_project(circuit((client.workspace / "blink.hex", "PIC16F877A")), client.workspace / "pic.json")
    client.call("project_open", path="pic.json")
    client.call("live_start")
    client.call("live_step", duration_s="1m")
    out = client.call("live_read", memory={"ref": "U1", "space": "eeprom", "length": 4})
    assert out["memory"]["hex"] == "01020304" and "STACK" in out["controllers"]["U1"]["registers"]
    assert "unknown memory space" in client.refused("live_read", memory={"ref": "U1", "space": "flash"})
    client.call("live_stop")


def test_the_source_panel_shows_assembler(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from pyvsm.ui.source_view import SourcePanel
    app = QApplication.instance() or QApplication([])
    panel = SourcePanel()
    panel.pic = {"U1"}
    panel.set_controllers({"U1": BLINK[0]})
    assert panel.file.endswith("blink.asm") and "toggle  macro" in panel.view.toPlainText()
    panel.toggle_breakpoint(line_of("blink.asm", "main:"))
    assert panel.breakpoints and app
