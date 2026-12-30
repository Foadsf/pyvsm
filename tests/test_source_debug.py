"""Source-level debugging: DWARF line lookup and variables, steps, line breakpoints and net conditions."""
from __future__ import annotations

import math
from pathlib import Path
import random
import re
import time

import pytest

from pyvsm.debug import DwarfError, Program
from pyvsm.debug.sources import find_source
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import LiveClient, LiveSession
from pyvsm.live.debugger import AvrView, CoreDebugger, DebugError, NetCondition
from pyvsm.model.demos import avr_source_debugging, msp430_source_debugging, stm32_source_debugging
from pyvsm.silicon import AvrCore, CortexMCore, MSP430Core

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
ROOT = Path(__file__).resolve().parents[1]
SELFTEST = ROOT / "tests" / "fixtures" / "arm" / "selftest.elf"
EXAMPLES = ROOT / "pyvsm" / "examples" / "source_debug"
STM32, MSP430, AVR = (EXAMPLES / f"{name}_oscillator.elf" for name in ("stm32", "msp430", "avr"))
EACH = pytest.mark.parametrize("path", [STM32, MSP430, AVR], ids=["stm32", "msp430", "avr"])


def line_of(path: Path, text: str) -> int:
    """Number of the only source line that contains `text`."""
    source = path.with_suffix(".c").read_text(encoding="utf-8").splitlines()
    found = [n for n, line in enumerate(source, 1) if text in line]
    assert len(found) == 1, (text, found)
    return found[0]


# ------------------------------------------------------------------------ line table
def test_lines_agree_with_llvm():
    """Recorded with `llvm-symbolizer --inlines -a`: DWARF 5 optimized with inlined functions, DWARF 5 -O0, DWARF 4."""
    for path, expected in ((SELFTEST, {0x080001E4: ("SysTick_Handler", 38), 0x0800029E: ("Reset_Handler", 79), 0x08000434: ("report", 19),
                                       0x0800040C: ("put", 16), 0x08001C52: ("fib", 27), 0x08001D50: ("sort", 36)}),
                           (STM32, {0x08000040: ("SysTick_Handler", 23), 0x080001DE: ("control", 47), 0x08000120: ("drive", 36)}),
                           (MSP430, {0xC012: ("timer_tick", 28), 0xC02A: ("main", 60), 0xC000: ("reset", 75)}),
                           (AVR, {0xA6: ("__vector_14", 18), 0xE2: ("read_adc", 22), 0x158: ("drive", 31), 0x1A0: ("remember", 36),
                                  0x25C: ("control", 47), 0x2D8: ("main", 61)})):      # avr-addr2line
        program = Program(path)
        assert {pc: (program.location(pc).function, program.location(pc).line) for pc in expected} == expected
        assert [name for name in program.files if "libgcc" not in name] == [path.stem + ".c"] and program.main_file() == path.stem + ".c"
    assert Program(SELFTEST).location(0x20000000) is None


@EACH
def test_a_breakpoint_goes_to_the_next_line_with_code_and_behind_the_prologue(path):
    program, file = Program(path), path.stem + ".c"
    header = line_of(path, "static void control(")
    actual, (address,) = program.breakpoint(file, header - 1)           # an empty line
    function = program.function_at(address)
    assert actual == header and function.name == "control"
    assert address == function.body > function.low                      # the parameter is on the stack by then
    assert program.breakpoint(file, 10_000) == (0, [])
    assert program.breakpoint("other.c", 1) == (0, [])


def test_a_line_of_an_inlined_function_has_one_address_per_copy():
    program = Program(SELFTEST)
    line, addresses = program.breakpoint("selftest.c", 19)              # report(), inlined into test() many times
    assert line == 19 and len(addresses) > 10
    assert {program.location(a).function for a in addresses} == {"report"}
    assert {program.function_at(a, physical=True).name for a in addresses} == {"Reset_Handler", "hang"}


def test_firmware_without_debug_information_says_what_to_do(tmp_path):
    bare = tmp_path / "a.hex"
    bare.write_text(":00000001FF\n")
    with pytest.raises(DwarfError, match="ELF"):
        Program(bare)
    data = bytearray(STM32.read_bytes())
    for name in (b".debug_info", b".debug_line"):
        data = data.replace(name, b".xxxxx_" + name[-4:])
    (tmp_path / "stripped.elf").write_bytes(data)
    with pytest.raises(DwarfError, match="-g"):
        Program(tmp_path / "stripped.elf")


def test_damaged_debug_information_never_raises_anything_else(tmp_path):
    """Random damage to the debug sections. The simulation reads this file in its own process and must survive it."""
    rnd, survived = random.Random(5), 0
    for path, stop in ((SELFTEST, 0x08001C52), (STM32, 0x080001DE), (MSP430, 0xC02A), (AVR, 0x158)):
        original = path.read_bytes()
        begin = original.index(b"clang version") if path != AVR else 0x4A0        # behind the code
        memory = lambda address, size: bytes(size)
        for _ in range(40):
            data = bytearray(original)
            for _ in range(rnd.choice([1, 3, 30])):
                data[rnd.randrange(begin, len(data))] = rnd.randrange(256)
            (tmp_path / "x.elf").write_bytes(data)
            try:
                program = Program(tmp_path / "x.elf")
            except DwarfError:
                continue
            survived += 1
            registers = [stop if n == program.target.pc else 0x20000400 for n in range(37)]
            program.main_file(), program.stack(registers, memory), program.variables(registers, memory)
            for file in program.files:
                for line in program.code_lines(file):
                    program.breakpoint(file, line)
    assert survived > 40


@pytest.mark.parametrize("path", [SELFTEST, STM32, MSP430, AVR], ids=["selftest", "stm32", "msp430", "avr"])
def test_shipped_firmware_contains_no_paths_of_the_build_computer(path):
    text = path.read_bytes()
    found = re.findall(rb"[A-Za-z]:[\\/][ -~]{2,}|/(?:home|mnt|Users|usr|tmp)/[ -~]+", text)
    assert [item for item in found if not item.startswith(b"s://")] == []


def test_sources_are_found_next_to_the_firmware_but_never_on_the_network(tmp_path, monkeypatch):
    firmware = tmp_path / "project" / "build" / "a.elf"
    source = tmp_path / "project" / "Core" / "main.c"
    for item in (firmware, source):
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_text("x")
    assert find_source("C:/elsewhere/project/Core/main.c", firmware) == source
    assert find_source("missing.c", firmware) is None
    assert find_source("main.c", firmware, [source.parent]) == source
    asked = []
    monkeypatch.setattr(Path, "is_file", lambda self: asked.append(str(self)) or False)
    find_source("//server/share/main.c", firmware)
    assert asked and not [item for item in asked if item.replace("\\", "/").startswith("//")]


# ------------------------------------------------------------------- steps, without a circuit
def debugger(path: Path) -> CoreDebugger:
    core = {MSP430: MSP430Core, AVR: AvrCore}.get(path, lambda: CortexMCore(strict_clock_gate=False))()
    core.load_file(path)
    return CoreDebugger(AvrView(core) if path == AVR else core, Program(path))


def go(debug: CoreDebugger, cycles: int = 3_000_000) -> dict:
    cpu = getattr(debug.cpu, "cpu", debug.cpu)                     # behind the view of an AVR
    cpu.run_until(cpu.cycles + cycles)
    assert cpu.stopped, "no breakpoint reached"
    debug.take_stop()
    return debug.state()


def step(debug: CoreDebugger, kind: str) -> dict:
    debug.start_step(kind)
    return go(debug)


def values(state: dict) -> dict[str, str]:
    return {name: text for _scope, name, _type, text in state["variables"]}


@EACH
def test_step_over_into_and_out(path):
    debug, file = debugger(path), path.stem + ".c"
    main = line_of(path, "int main(void)")
    debug.set_breakpoints([(file, main)])
    state = go(debug)
    assert (state["function"], state["line"]) == ("main", main + 1)         # behind the prologue, like GDB
    seen = []
    while state["function"] == "main" and "drive(CHARGING);" not in source_line(path, state["line"]):
        state = step(debug, "over")
        seen.append(state["line"])
    assert set(seen) == set(range(main + 1 + (path != STM32), state["line"] + 1))    # clang moved a constant of the first line down
    call = state["line"]
    inside = step(debug, "into")
    assert (inside["function"], inside["line"]) == ("drive", line_of(path, "direction = next;"))
    assert [name for name, _file, _line in inside["stack"]][:2] == ["drive", "main"] and inside["stack"][1][2] == call
    assert values(inside)["next"] == "CHARGING"
    back = step(debug, "out")
    assert back["function"] == "main" and back["line"] >= call
    assert step(debug, "over")["function"] == "main"


def source_line(path: Path, line: int) -> str:
    return path.with_suffix(".c").read_text(encoding="utf-8").splitlines()[line - 1]


def first_drive(path: Path) -> int:
    """Line of the call of drive() in main()."""
    return next(n for n in range(line_of(path, "int main(void)"), 1000) if "drive(CHARGING);" in source_line(path, n))


def test_step_over_does_not_stop_inside_the_called_function():
    """Without the frame comparison it stops in drive(); the same start with `into` proves that the call is made."""
    for kind, function in (("into", "drive"), ("over", "main")):
        debug = debugger(STM32)
        debug.set_breakpoints([("stm32_oscillator.c", first_drive(STM32))])
        go(debug)
        debug.set_breakpoints([])
        state = step(debug, kind)
        assert state["function"] == function and values(state)["direction"] == "CHARGING"


def test_steps_through_a_recursion_in_optimized_code():
    debug = debugger(SELFTEST)
    debug.set_breakpoints([("selftest.c", 27)])
    depth, arguments = [], []
    for _ in range(4):
        state = go(debug)
        depth.append([name for name, _f, _l in state["stack"]].count("fib"))
        arguments.append(int(values(state)["n"]))
    assert depth == [1, 2, 3, 4] and arguments == [12, 11, 10, 9]
    debug.set_breakpoints([])
    assert [name for name, _f, _l in step(debug, "out")["stack"]].count("fib") == 3
    for expected in (2, 1):
        assert [name for name, _f, _l in step(debug, "out")["stack"]].count("fib") == expected
    assert len(step(debug, "out")["stack"]) == 1 and debug.cpu.regs[0] == 144       # fib(12) is in r0; all callers are inlined


def test_a_step_ignores_interrupts_and_step_out_leaves_a_handler():
    debug, file = debugger(STM32), "stm32_oscillator.c"
    wait = line_of(STM32, "while (ticks == now)")
    debug.set_breakpoints([(file, wait)])
    go(debug)
    debug.set_breakpoints([])
    lines = [step(debug, "into")["line"] for _ in range(3)]         # sleeps in wfi, the handler wakes it
    assert lines[:2] == [wait + 1, wait] and lines[2] == wait + 2
    debug.set_breakpoints([(file, line_of(STM32, "++ticks;"))])
    state = go(debug)
    assert debug.cpu.interrupt_depth == 1 and [name for name, _f, _l in state["stack"]][:2] == ["SysTick_Handler", "main"]
    debug.set_breakpoints([])
    before = int(values(state)["ticks"])
    after = step(debug, "out")
    assert debug.cpu.interrupt_depth == 0 and after["function"] == "main" and int(values(after)["ticks"]) == before + 1


def test_the_call_stack_of_an_avr_handler_goes_through_its_saved_registers():
    """GCC leaves the status register out of its frame information, which moves the return address by one byte."""
    debug = debugger(AVR)
    debug.set_breakpoints([("avr_oscillator.c", line_of(AVR, "++ticks;"))])
    state = go(debug)
    assert [(name, line) for name, _f, line in state["stack"]] == [("__vector_14", line_of(AVR, "++ticks;")), ("main", line_of(AVR, "while (ticks == now)"))]
    debug.set_breakpoints([])
    registers = list(debug.cpu.regs)
    above = debug.program.caller(registers, debug.read)[1]
    after = step(debug, "out")
    assert after["function"] == "main" and int(values(after)["ticks"]) == 1
    now = list(debug.cpu.regs)
    assert above[28:33] == now[28:33] and above[0:2] == now[0:2]        # frame pointer, stack pointer, r0 and r1 of main()


def test_an_avr_has_its_own_memory_for_code():
    debug = debugger(AVR)
    flash = debug.cpu.cpu.flash
    assert debug.read(0x1000000, 4) == bytes(flash[:4]) and debug.read(0x810000, 2) == b"\xFF\xFF"
    debug.cpu.cpu.mem[0x100:0x102] = b"ab"
    assert debug.read(0x800100, 2) == debug.read(0x100, 2) == b"ab" and debug.cpu.peek(0x8FF, 2) is None


def test_step_over_a_long_call_looks_only_at_its_return(monkeypatch):
    """A step over a delay routine has to be about as fast as a run."""
    debug = debugger(SELFTEST)
    debug.set_breakpoints([("selftest.c", 50)])                     # calls fib(12) and prints the result
    go(debug)
    debug.set_breakpoints([])
    calls = []
    original = Program.frame_address
    monkeypatch.setattr(Program, "frame_address", lambda *args: calls.append(1) or original(*args))
    begin = debug.cpu.cycles
    state = step(debug, "over")
    # report(), text(), hex() and put() are inlined in line 50; they are stepped over like calls.
    assert (state["function"], state["line"]) == ("test", 51)
    assert debug.cpu.cycles - begin > 5_000 and len(calls) < 2_000


def test_steps_treat_inlined_functions_like_calls():
    debug = debugger(SELFTEST)
    debug.set_breakpoints([("selftest.c", 48)])
    assert go(debug)["function"] == "test"
    debug.set_breakpoints([])
    seen = [step(debug, "into")["function"] for _ in range(12)]
    while "put" not in seen:
        seen.append(step(debug, "into")["function"])
    copy = debug.program.function_at(debug.cpu.regs[15])
    assert copy.inlined and copy.name == "put"
    step(debug, "out")                              # perhaps to the next copy of put(), but out of this one
    assert not copy.holds(debug.cpu.regs[15])
    assert debug.program.function_at(debug.cpu.regs[15], physical=True).name == "Reset_Handler"


def test_step_out_of_the_first_function_is_refused():
    debug = debugger(MSP430)
    debug.set_breakpoints([("msp430_oscillator.c", line_of(MSP430, "uint16_t *to = &_sbss"))])
    go(debug)
    with pytest.raises(DebugError, match="no caller"):
        debug.start_step("out")
    # Reset_Handler never returns, so the compiler does not save its return address; the call stack ends there.
    debug = debugger(SELFTEST)
    debug.set_breakpoints([("selftest.c", 84)])
    assert len(go(debug)["stack"]) == 1
    with pytest.raises(DebugError, match="no caller"):
        debug.start_step("out")


def test_breakpoints_do_not_change_what_the_firmware_does():
    debug = debugger(SELFTEST)
    debug.set_breakpoints([("selftest.c", 27), ("selftest.c", 38)])
    core, stops = debug.cpu, 0
    while b"done" not in core.uart_tx:
        core.run_until(core.cycles + 20_000)
        stops += core.stopped
    assert stops == 233 + 5                                         # one of the two recursions became a loop; 5 ticks
    assert core.uart_tx.decode().split() == SELFTEST.with_suffix(".expected").read_text().split()


@EACH
def test_variables_have_c_types_and_values(path):
    debug, file = debugger(path), path.stem + ".c"
    if path == AVR:
        debug.cpu.cpu.set_analog([2.2], 5.0)
    else:
        debug.cpu.adc_inputs[0] = 2.2                               # above the upper limit
    debug.set_breakpoints([(file, line_of(path, "++periods;"))])
    state = go(debug)
    steps = {STM32: 2730 * 3300 // 4095, MSP430: 682, AVR: 450}[path]
    shown = {name: (scope, kind, text) for scope, name, kind, text in state["variables"]}
    argument = "millivolts" if path == STM32 else "steps"
    assert shown[argument] == ("local", "int", str(steps))
    assert shown["direction"] == ("global", "enum direction", "DISCHARGING")
    assert shown["history"] == ("global", "int16_t[4]", f"{{{steps}, 0, 0, 0}}")
    assert shown["periods"][2] == "0"
    assert shown["limits"][2] == {STM32: "{low_mv = 1000, high_mv = 2000}", MSP430: "{low = 310, high = 620}", AVR: "{low = 205, high = 410}"}[path]
    assert values(step(debug, "over"))["periods"] == "1"


def test_bit_fields_64_bit_and_optimized_out_values():
    debug = debugger(SELFTEST)
    debug.set_breakpoints([("selftest.c", 28)])
    state = go(debug)
    b = debug.cpu.regs[2]
    # llvm-dwarfdump: only the low half of `a` has a place here; both halves have one at 0x08001C78.
    assert values(state)["a"] == "optimized out" and values(state)["b"] == str(b - (b >> 31 << 32))
    debug.breakpoints = frozenset([0x08001C78])
    debug.cancel_step()
    state = go(debug)
    a = debug.cpu.regs[0] | debug.cpu.regs[1] << 32
    assert values(state)["a"] == str(a - (a >> 63 << 64)) and ("local", "a", "int64_t") in [v[:3] for v in state["variables"]]
    debug.set_breakpoints([("selftest.c", 35)])
    go(debug)
    second = go(debug)                                              # after one update of the structure
    pointer = debug.cpu.regs[0]
    raw = int.from_bytes(debug.read(pointer, 4), "little")
    program = debug.program
    kind = next(d for d in program.function_at(second["pc"]).die.children if d.name == "p").type.type
    from pyvsm.debug.program import decode
    d = raw >> 21 & 0x1FF
    assert decode(kind, raw.to_bytes(4, "little")) == {"a": raw & 7, "b": raw >> 3 & 0x7FF, "c": raw >> 14 & 0x7F, "d": d - 512 * (d >> 8)}
    assert raw


# ------------------------------------------------------------------------ net conditions
def test_net_conditions_need_a_change_and_edges_ignore_noise():
    def hits(kind, value, volts):
        condition = NetCondition("n1", kind, value)
        return [k for k, v in enumerate(volts) if condition.update(v)[1]]
    assert hits("above", 2, [3, 3, 1, 2.5, 3, 1, 2.1]) == [3, 6]        # it has to become true
    assert hits("below", 2, [3, 1.9, 1, 3, 1]) == [1, 4]
    edges = [0, 1.2, 0.9, 1.4, 5, 3.2, 3.6, 1.6, 1.4, 0]                # 1.5 V and 3.5 V are the limits of 5 V logic
    assert hits("rising", 5, edges) == [4] and hits("falling", 5, edges) == [8] and hits("edge", 5, edges) == [4, 8]
    with pytest.raises(DebugError):
        NetCondition("n1", "sideways", 1)


def oscillator(make=stm32_source_debugging, farad="1u"):
    circuit = make()
    circuit.set_param("C1", "value", farad)
    return circuit


@needs_ngspice
@pytest.mark.parametrize("make", [stm32_source_debugging, msp430_source_debugging, avr_source_debugging])
def test_a_session_pauses_at_the_line_and_at_the_voltage(make):
    with LiveSession(oscillator(make)) as session:
        core = session.cores["U1"]
        path = Path(core.firmware())
        # R1 and the pin driver (100 ohm) charge C1 from the supply.
        supply = 5 if path.name == AVR.name else 3.3            # the installed package has its own copy
        reaches = lambda volts: 10.1e3 * 1e-6 * -math.log(1 - volts / supply)
        session.set_breakpoints([], [("R1.B", "rising", supply, "DRIVE")])
        session.advance(1.0)
        begin = session.time                                    # the firmware has started and drives the pin
        assert session.halt["reason"] == "net" and begin < 0.5e-3
        assert session.set_breakpoints([("U1", path.stem + ".c", line_of(path, "++periods;"))], [("C1.A", "above", 1.5, "VC")]) == []
        session.advance(1.0)
        node = session.ext.pin_to_node["C1.A"]
        assert session.halt["reason"] == "net" and session.halt["net"] == "C1.A" and "VC went above" in session.halt["text"]
        assert session.time - begin == pytest.approx(reaches(1.5), rel=0.01)
        assert 1.5 < session.voltages()[node] < 1.505
        # The controller is at the same moment, not at the end of the interval it had computed ahead.
        assert core._origin + core.cpu.cycles / core.cycle_hz == pytest.approx(session.time, abs=20 / core.cycle_hz)
        at = session.time
        session.leave_breakpoints()
        session.advance(1.0)
        assert (session.halt["reason"], session.halt["ref"]) == ("breakpoint", "U1") and session.time > at
        state = session.source_state("U1")
        assert (state["function"], state["line"]) == ("control", line_of(path, "++periods;"))
        assert session.time - begin == pytest.approx(reaches(2.0), abs=1.5e-3)      # inputs are looked at once per millisecond
        assert values(state)["direction"] == "DISCHARGING"
        session.start_source_step("U1", "over")
        session.advance(1.0)
        assert session.halt["reason"] == "step" and values(session.source_state("U1"))["periods"] == "1"


@needs_ngspice
def test_the_voltage_is_exact_also_right_after_the_samples_were_read():
    """The window takes the samples 30 times per second; that must not blind the search for the crossing."""
    with LiveSession(oscillator()) as session:
        node = session.ext.pin_to_node["C1.A"]
        session.set_breakpoints([], [("C1.A", "above", 1.5, "VC")])
        while not session.halt:
            session.samples()
            session.advance(1e-3)
        assert session.voltages()[node] == pytest.approx(1.5, abs=0.002)


@needs_ngspice
def test_a_net_that_rests_at_its_limit_does_not_stop_the_time():
    """Rounding noise just below the limit looks like a crossing within nanoseconds, again and again."""
    from pyvsm.model.demos import voltage_divider
    with LiveSession(voltage_divider()) as session:
        session.advance(1e-3)
        session.set_breakpoints([], [("R1.B", "above", 2.6, "MID")])
        session._last_two = lambda name: (0.0, 1e-8) if name == "time" else (2.6 - 2e-12, 2.6 - 1e-12)
        looks, resume = [], session._resume
        session._resume = lambda until: looks.append(until) or resume(until)
        begin = time.monotonic()
        while session.time < 0.02 and time.monotonic() - begin < 5:
            session.advance(min(1e-3, 0.02 - session.time))
        assert session.time == pytest.approx(0.02) and session.halt is None and len(looks) < 1000

@needs_ngspice
def test_an_edge_pauses_at_the_clock_cycle_of_the_pin_change():
    with LiveSession(oscillator()) as session:
        core = session.cores["U1"]
        session.set_breakpoints([], [("R1.B", "falling", 3.3, "DRIVE")])
        session.advance(1.0)
        assert session.halt["text"].startswith("DRIVE has a falling edge")
        assert core.cpu.gpio["GPIOA"].odr >> 1 & 1 == 0
        assert session.source_state("U1")["function"] in ("drive", "control")
        first = session.time
        session.advance(1.0)                                    # the next falling edge, one period later
        assert session.halt and 5e-3 < session.time - first < 30e-3


@needs_ngspice
def test_net_conditions_work_without_a_controller_and_report_unknown_nets():
    from pyvsm.model.demos import rc_switch
    circuit = rc_switch()
    circuit.set_param("SW1", "closed", True)
    with LiveSession(circuit) as session:
        problems = session.set_breakpoints([("U9", "a.c", 1)], [("C1.A", "above", 2.5, "VC"), ("C1.B", "above", 1, "G"), ("NOPE", "edge", 5, "")])
        assert problems == ["G is ground", "NOPE is not a net of the circuit"]
        session.advance(1.0)
        assert session.time == pytest.approx(0.1 * math.log(2), rel=0.01)
        session.advance(0.01)
        assert session.halt is None                             # it is still above: no second pause
        # The condition follows its pin through a change of the circuit.
        circuit = rc_switch()
        circuit.set_param("SW1", "closed", False)
        circuit.set_param("R1", "value", "1k")
        session.update(circuit)
        session.set_breakpoints([], [("C1.A", "below", 1.0, "VC")])
        circuit.set_param("SW1", "closed", True)
        circuit.set_param("V1", "dc", "0")
        session.update(circuit)
        session.advance(1.0)
        assert session.halt["reason"] == "net" and session.voltages()[session.ext.pin_to_node["C1.A"]] == pytest.approx(1.0, abs=0.01)


@needs_ngspice
def test_a_controller_repeats_its_run_exactly_after_going_back():
    from pyvsm.live.cores import CORES
    for make in (stm32_source_debugging, msp430_source_debugging):
        comp = make().components["U1"]
        core = CORES[comp.kind](comp, Path("."))
        volts = {pin: 0.0 for pin in core.io_pins}
        core.advance(0.0, 3e-3, volts, 3.3)
        saved, runs = core.snapshot(), []
        for _ in range(2):
            volts[core.io_pins[0]] = 2.5
            result = [core.advance(3e-3, 5e-3, volts, 3.3), core.registers(), core.memory(), core.pins()]
            runs.append(result)
            assert result[0][1], "the pin has to change for this to mean something"
            core.restore(saved)
            saved = core.snapshot()
        assert runs[0] == runs[1]


@needs_ngspice
def test_two_controllers_one_breakpoint():
    """The controller that is computed first is ahead when the second one stops; its pin changes must not be lost."""
    from pyvsm.model import ComponentKind as K
    circuit = oscillator()
    ref = circuit.add_component(K.STM32F407, (60, 14), params={"firmware": str(STM32)})
    circuit.add_component(K.POWER_RAIL, circuit.components[ref].pin_world("VDD"), params={"voltage": "3.3", "drive_dc": True})
    circuit.add_component(K.GND, circuit.components[ref].pin_world("VSS"))
    with LiveSession(circuit) as session:
        session.set_breakpoints([(ref, "stm32_oscillator.c", line_of(STM32, "++ticks;"))], [])
        hits = []
        for k in range(1, 4):
            session.leave_breakpoints()
            session.advance(1.0)
            assert session.halt["ref"] == ref and values(session.source_state(ref))["ticks"] == str(k - 1)
            hits.append(session.time)
        assert [b - a for a, b in zip(hits, hits[1:])] == pytest.approx([1e-4, 1e-4], abs=2e-6)
        assert int(values(session.source_state("U1"))["ticks"]) in (2, 3)


@needs_ngspice
def test_breakpoints_of_two_controllers_in_the_same_interval_are_both_reported():
    from pyvsm.model import ComponentKind as K
    circuit = oscillator()
    ref = circuit.add_component(K.STM32F407, (60, 14), params={"firmware": str(STM32)})
    circuit.add_component(K.POWER_RAIL, circuit.components[ref].pin_world("VDD"), params={"voltage": "3.3", "drive_dc": True})
    circuit.add_component(K.GND, circuit.components[ref].pin_world("VSS"))
    with LiveSession(circuit) as session:
        file = "stm32_oscillator.c"
        # U1 is computed first and stops at a later line than the other one, a few cycles apart.
        session.set_breakpoints([("U1", file, line_of(STM32, "SYSTICK(8) = 0;")), (ref, file, line_of(STM32, "SYSTICK(4) = 1599;"))], [])
        stops = []
        for _ in range(2):
            session.leave_breakpoints()
            session.advance(1e-3)
            stops.append((session.halt["ref"], session.time))
        assert [name for name, _ in stops] == [ref, "U1"] and 0 < stops[1][1] - stops[0][1] < 20e-6
        session.leave_breakpoints()
        session.advance(1e-3)
        assert session.halt is None


# ------------------------------------------------------------------------ worker process
def frame_with_halt(client: LiveClient, timeout: float = 30.0) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for message in client.poll(0.05):
            assert message[0] != "error", message
            if message[0] == "frame" and message[1]["halt"]:
                return message[1]
    raise AssertionError("no breakpoint reached")


@needs_ngspice
def test_the_worker_pauses_itself_and_sends_the_source_position():
    file, line = "stm32_oscillator.c", line_of(STM32, "++periods;")
    client = LiveClient(oscillator(), breakpoints=([("U1", file, line)], []), source=True)
    try:
        frame = frame_with_halt(client)
        state = frame["cores"]["U1"]["source"]
        assert not frame["running"] and frame["halt"]["reason"] == "breakpoint" and (state["file"], state["line"]) == (file, line)
        time.sleep(0.2)
        assert all(m[1]["time"] == frame["time"] for m in client.poll() if m[0] == "frame")     # it stays there
        client.source_step("U1", "out")
        state = frame_with_halt(client)["cores"]["U1"]["source"]
        assert state["function"] == "main"
        client.set_breakpoints([], [("C1.A", "below", 1.5, "VC")])
        client.run()
        frame = frame_with_halt(client)
        assert frame["halt"]["reason"] == "net" and frame["volts"][frame["extracted"].pin_to_node["C1.A"]] == pytest.approx(1.5, abs=0.01)
        client.set_breakpoints([("U1", file, 9999)], [])
        client.source_step("R1", "over")
        messages = []
        end = time.monotonic() + 10
        while not any(m[0] == "frame" and m[1]["halt"] for m in messages) and time.monotonic() < end:
            messages += client.poll(0.05)
        assert "no machine code" in next(m[1] for m in messages if m[0] == "notice")
        assert next(m[1]["halt"]["reason"] for m in messages if m[0] == "frame" and m[1]["halt"]) == "refused"
    finally:
        client.close()
