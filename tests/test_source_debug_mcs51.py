"""Source-level debugging of the 8051: the CDB file of SDCC, listings, breakpoints, steps, call stack and variables.

The files are written by hand after the descriptions of the formats; no compiler or assembler made them."""
from __future__ import annotations

import pytest

from pyvsm.debug import DwarfError, Mcs51Program, load_program
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import LiveSession
from pyvsm.live.debugger import CoreDebugger, DebugError, Mcs51View
from pyvsm.mcu.at89c2051_core import AT89C2051Core
from pyvsm.mcu.mcs51_core import MCS51Core
from pyvsm.model import CircuitGraph
from pyvsm.model import ComponentKind as K

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")

SOURCE = """__sfr __at(0x90) P1;
unsigned char count;
void bump(void) {
    count += 2;
}
void main(void) {
    P1 = 0;
    for (;;) {
        bump();
        P1 = count;
    }
}
"""
# address: (bytes, line of main.c)
CODE = {0x00: ("020030", 0), 0x30: ("758140", 0), 0x33: ("120040", 0), 0x36: ("80FE", 0),
        0x40: ("759000", 7), 0x43: ("120060", 9), 0x46: ("853090", 10), 0x49: ("80F8", 11),
        0x60: ("E530", 4), 0x62: ("2402", 4), 0x64: ("F530", 4), 0x66: ("22", 5)}
CDB = """M:main
F:G$bump$0$0({2}DF,SV:S),C,0,0,0,0,0
F:G$main$0$0({2}DF,SV:S),C,0,0,0,0,0
T:Fmain$point[({0}S:S$x$0$0({2}SI:S),Z,0,0)({2}S:S$tag$0$0({1}SC:U),Z,0,0)]
S:G$count$0$0({1}SC:U),E,0,0
S:G$where$0$0({3}STpoint:S),F,0,0
S:G$history$0$0({4}DA2d,SI:S),E,0,0
S:G$ratio$0$0({4}SF:S),E,0,0
S:G$text$0$0({2}DC,SC:U),E,0,0
S:G$gone$0$0({2}SI:U),E,0,0
S:G$P1$0$0({1}SC:U),I,0,0
S:Lmain.bump$step$1$1({2}SI:U),R,0,0,[r6,r7]
S:Lmain.main$depth$1$1({1}SC:S),B,1,3
L:G$bump$0$0:60
L:XG$bump$0$0:66
L:G$main$0$0:40
L:XG$main$0$0:49
L:G$count$0$0:30
L:G$where$0$0:10
L:G$history$0$0:32
L:G$ratio$0$0:38
L:G$text$0$0:3C
L:A$main$12:40
L:C$main.c$4$1$1:60
L:C$main.c$5$1$1:66
L:C$main.c$7$1$1:40
L:C$main.c$9$2$2:43
L:C$main.c$10$2$2:46
L:C$main.c$11$2$2:49
""".replace("DA2d,", "DA2,")


def hex_text() -> str:
    lines = []
    for address, (code, _) in CODE.items():
        data = bytes.fromhex(code)
        record = [len(data), address >> 8, address & 0xFF, 0, *data]
        lines.append(":" + "".join(f"{b:02X}" for b in record) + f"{-sum(record) & 0xFF:02X}")
    return "\n".join([*lines, ":00000001FF"]) + "\n"


def sdcc_listing() -> str:
    """As the assembler of SDCC writes it after linking (.rst): address, bytes, cycles, line, source."""
    names = {0x40: "_main:", 0x60: "_bump:"}
    out = ["                                      1 ;--------", "                                    100 ;	main.c:6: void main(void) {"]
    for number, (address, (code, _)) in enumerate(CODE.items(), 101):
        if address in names:
            out.append(f"      {address:06X}                        {number} {names[address]}")
        spaced = " ".join(code[k:k + 2] for k in range(0, len(code), 2))
        out.append(f"      {address:06X} {spaced:<14}   [24]  {number} 	mov	_P1,#0x00")
    return "\n".join(out) + "\n"


def asem_listing() -> str:
    """As ASEM-51 writes it: line number, address, bytes, source."""
    names = {0x40: "MAIN:", 0x60: "BUMP:"}
    out = ["       MCS-51 Family Macro Assembler   A S E M - 5 1", "", " Line  I  Addr  Code            Source", "",
           "    1:          N        90             P1    DATA 090H"]
    for number, (address, (code, _)) in enumerate(CODE.items(), 2):
        spaced = " ".join(code[k:k + 2] for k in range(0, len(code), 2))
        out.append(f"{number:5}:    {address:04X}  {spaced:<16}{names.get(address, ''):<8}NOP")
    return "\n".join(out) + "\n"


def files(tmp_path, suffix: str, text: str):
    firmware = tmp_path / "main.hex"
    firmware.write_text(hex_text(), encoding="ascii")
    (tmp_path / "main.c").write_text(SOURCE, encoding="utf-8")
    (tmp_path / f"main{suffix}").write_text(text, encoding="utf-8")
    return firmware


def setup(tmp_path, native: bool, suffix: str = ".cdb", text: str = CDB, chip=MCS51Core):
    firmware = files(tmp_path, suffix, text)
    core = chip()
    core.native = native
    core.load_hex_file(firmware)
    return core, CoreDebugger(Mcs51View(core), Mcs51Program(firmware))


def run(core, debugger, cycles: int = 10_000) -> str:
    """Run to the next stop; the reason, or "" without one."""
    core.run_until(core.cycles + cycles)
    return debugger.take_stop() if core.stopped else ""


def place(debugger) -> tuple:
    state = debugger.state()
    return state["function"], state["line"]


def stop_at(core, debugger, line: int) -> None:
    assert not debugger.set_breakpoints([("main.c", line)])
    assert run(core, debugger) == "breakpoint"


def step(core, debugger, kind: str) -> tuple:
    debugger.start_step(kind)
    assert run(core, debugger) in ("step", "breakpoint")
    return place(debugger)


def values(debugger) -> dict:
    return {name: (scope, kind, text) for scope, name, kind, text in debugger.state()["variables"]}


NATIVE = pytest.mark.parametrize("native", [False, True], ids=["python", "library"])


def test_the_cdb_file_gives_lines_and_functions(tmp_path):
    program = Mcs51Program(files(tmp_path, ".cdb", CDB))
    assert program.files == ["main.c"] and program.main_file() == "main.c"
    assert program.code_lines("main.c") == {4, 5, 7, 9, 10, 11}
    assert program.breakpoint("main.c", 8) == (9, [0x43]) and program.breakpoint("main.c", 99) == (0, [])
    assert program.breakpoint("other.c", 1) == (0, [])
    assert [(f.name, f.low, f.ranges) for f in (program.function_at(0x62), program.function_at(0x46))] == [
        ("bump", 0x60, [(0x60, 0x67)]), ("main", 0x40, [(0x40, 0x4A)])]
    assert program.location(0x62).line == 4 and program.location(0x46).line == 10
    assert program.location(0x30) is None                       # the startup code has no lines


@NATIVE
def test_breakpoints_steps_and_the_call_stack(tmp_path, native):
    core, debugger = setup(tmp_path, native)
    stop_at(core, debugger, 9)
    assert place(debugger) == ("main", 9) and core.pc == 0x43
    assert step(core, debugger, "into") == ("bump", 4)
    assert [(name, line) for name, _file, line in debugger.state()["stack"]] == [("bump", 4), ("main", 9)]
    assert step(core, debugger, "out") == ("main", 10)          # behind the call, where line 10 begins
    debugger.set_breakpoints([])
    assert step(core, debugger, "into") == ("main", 11)
    assert step(core, debugger, "into") == ("main", 9)
    assert step(core, debugger, "over") == ("main", 10)         # not into bump
    assert core.iram[0x30] == 4


@NATIVE
def test_a_breakpoint_stops_every_time_and_a_step_over_stops_at_one_inside(tmp_path, native):
    core, debugger = setup(tmp_path, native)
    stop_at(core, debugger, 5)
    assert core.iram[0x30] == 2
    debugger.leave()
    assert run(core, debugger) == "breakpoint" and core.iram[0x30] == 4
    assert step(core, debugger, "into") == ("main", 10)         # the return
    debugger.set_breakpoints([("main.c", 5)])
    assert step(core, debugger, "into") == ("main", 11) and step(core, debugger, "into") == ("main", 9)
    assert step(core, debugger, "over") == ("bump", 5)          # the breakpoint comes first


def test_main_has_no_caller_to_return_to(tmp_path):
    core, debugger = setup(tmp_path, True)
    stop_at(core, debugger, 7)                  # called by the startup code, which has no source
    assert debugger.state()["stack"] == [("main", "main.c", 7)]


def test_variables_of_every_kind(tmp_path):
    core, debugger = setup(tmp_path, True)
    stop_at(core, debugger, 5)
    core.xram[0x10:0x13] = bytes([0xFE, 0xFF, ord("A")])        # where = {-2, 'A'}
    core.iram[0x32:0x36] = bytes([1, 0, 0x00, 0x80])
    core.iram[0x38:0x3C] = bytes([0, 0, 0xC0, 0x3F])
    core.iram[0x3C:0x3E] = bytes([0x34, 0x12])
    core.iram[6:8] = bytes([0x39, 0x30])                        # r6, r7
    found = values(debugger)
    assert found["count"] == ("global", "unsigned char", "2")
    assert found["where"] == ("global", "struct point", "{x = -2, tag = 65 'A'}")
    assert found["history"] == ("global", "int[2]", "{1, -32768}")
    assert found["ratio"] == ("global", "float", "1.5")
    assert found["text"] == ("global", "unsigned char *", "0x1234")
    assert found["gone"][2] == "optimized out"
    assert found["step"] == ("local", "unsigned int", str(0x3039))
    assert "P1" not in found and "depth" not in found           # a register of a header; a local of another function
    debugger.set_breakpoints([("main.c", 10)])
    debugger.leave()
    assert run(core, debugger) == "breakpoint"
    assert values(debugger)["depth"] == ("local", "char", "on the stack") and "step" not in values(debugger)


def test_the_registers_of_the_current_bank_are_used(tmp_path):
    core, debugger = setup(tmp_path, True)
    stop_at(core, debugger, 5)
    core.sfr[0xD0 - 0x80] |= 0x08                              # bank 1
    core.iram[14:16] = bytes([5, 0])
    assert values(debugger)["step"][2] == "5"


@pytest.mark.parametrize("suffix,text,main,bump", [(".rst", sdcc_listing(), "main", "bump"), (".lst", asem_listing(), "MAIN", "BUMP")],
                         ids=["sdcc", "asem-51"])
@NATIVE
def test_a_listing_is_the_source(tmp_path, native, suffix, text, main, bump):
    core, debugger = setup(tmp_path, native, suffix, text)
    program = debugger.program
    assert program.files == [f"main{suffix}"] and len(program.code_lines(program.files[0])) == len(CODE)
    rows = text.splitlines()
    call = next(n for n, row in enumerate(rows, 1) if "12 00 60" in row)
    assert not debugger.set_breakpoints([(program.files[0], call)])
    assert run(core, debugger) == "breakpoint" and core.pc == 0x43
    assert step(core, debugger, "over")[1] > call and core.pc == 0x46
    debugger.set_breakpoints([])
    for _ in range(2):                                          # MOV, SJMP
        step(core, debugger, "into")
    assert core.pc == 0x43
    assert step(core, debugger, "into")[0] == bump and core.pc == 0x60
    assert [frame[0] for frame in debugger.state()["stack"]] == [bump, main]
    step(core, debugger, "out")
    assert core.pc == 0x46 and debugger.state()["variables"] == []


def test_a_listing_of_other_code_is_refused(tmp_path):
    moved = sdcc_listing().replace("000040 ", "000000 ").replace("000043 ", "000003 ").replace("000060 ", "000000 ")
    with pytest.raises(DwarfError, match="does not belong"):        # what the .lst of SDCC looks like before linking
        Mcs51Program(files(tmp_path, ".lst", moved))


def test_what_cannot_be_read_is_said(tmp_path):
    firmware = tmp_path / "bare.hex"
    firmware.write_text(hex_text(), encoding="ascii")
    with pytest.raises(DwarfError, match="no source information"):
        load_program(firmware, mcs51=True)
    with pytest.raises(DwarfError, match="no source lines"):
        Mcs51Program(files(tmp_path, ".cdb", "M:main\nL:C$main.c$x:zz\n"))
    with pytest.raises(DwarfError):
        load_program(firmware)                                  # a HEX file of another controller


def test_the_at89c2051(tmp_path):
    core, debugger = setup(tmp_path, True, chip=AT89C2051Core)
    stop_at(core, debugger, 4)
    assert place(debugger) == ("bump", 4) and core.breakpoints == {0x60}


def circuit(firmware, kind=K.AT89C51) -> CircuitGraph:
    c = CircuitGraph()
    c.add_component(kind, (24, 18), params={"firmware": str(firmware), "clock_hz": "12Meg"}, ref="U1")
    at = c.components["U1"].world_pins()
    c.add_component(K.POWER_RAIL, (40, 4), params={"rail": "VCC", "voltage": "5", "drive_dc": True})
    c.add_component(K.GND, (8, 52))
    c.add_wire_path([(40, 4), at["VCC"]])
    c.add_wire_path([at["GND"], (8, 52)])
    return c


@needs_ngspice
def test_a_live_session_stops_at_a_line_and_steps(tmp_path):
    with LiveSession(circuit(files(tmp_path, ".cdb", CDB))) as session:
        assert not session.set_breakpoints([("U1", "main.c", 10)], [])
        session.advance(0.01)
        assert session.halt["reason"] == "breakpoint" and session.halt["ref"] == "U1"
        state = session.source_state("U1")
        assert (state["function"], state["line"]) == ("main", 10) and session.time < 1e-3
        session.leave_breakpoints()
        session.set_breakpoints([], [])
        session.start_source_step("U1", "into")
        session.advance(0.01)
        assert session.halt["reason"] == "step" and session.source_state("U1")["line"] == 11
        with pytest.raises(DebugError, match="no caller"):
            session.start_source_step("U1", "out")


def test_the_source_panel_shows_c_and_listings(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from pyvsm.ui.source_view import SourcePanel
    app = QApplication.instance() or QApplication([])
    panel = SourcePanel()
    panel.mcs51 = {"U1"}
    panel.set_controllers({"U1": files(tmp_path, ".cdb", CDB)})
    assert panel.file == "main.c" and "count += 2" in panel.view.toPlainText() and panel.view.code_lines == {4, 5, 7, 9, 10, 11}
    panel.toggle_breakpoint(8)
    assert panel.breakpoints == {("U1", "main.c", 9)}
    (tmp_path / "main.cdb").unlink()
    (tmp_path / "main.rst").write_text(sdcc_listing(), encoding="utf-8")
    panel.set_controllers({"U1": tmp_path / "main.hex"})
    assert panel.file == "main.rst" and "_bump:" in panel.view.toPlainText()
    assert app
