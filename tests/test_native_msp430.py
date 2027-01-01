"""The compiled library of the MSP430 against the Python interpreter, which is the reference.

Skipped without the library (`python scripts/build_native.py`), unless PYVSM_REQUIRE_NATIVE=1."""
from __future__ import annotations

import os
import random
import struct
import sys
from pathlib import Path

import pytest
import test_translation as programs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pyvsm.silicon import native
from pyvsm.silicon.msp430_chips import CHIPS
from pyvsm.silicon.msp430_core import MSP430Core, MSP430Error
from pyvsm.silicon.msp430_variants import MSP430G2Core
from pyvsm.silicon.native import msp430 as accelerated

if not native.library():
    if os.environ.get("PYVSM_REQUIRE_NATIVE") == "1":
        raise RuntimeError(native.description())
    pytest.skip(native.description(), allow_module_level=True)

FUZZ = int(os.environ.get("PYVSM_FUZZ", "1"))           # 20 makes every random test twenty times as long
EXAMPLE = Path(__file__).resolve().parents[1] / "pyvsm/examples/source_debug/msp430_oscillator.elf"


def whole_state(core: MSP430Core) -> dict:
    return {**programs.msp430_state(core), "mem": bytes(core.mem), "depth": core.interrupt_depth, "sent": bytes(core.uart_tx),
            "notes": dict(core.notes), "resets": core.watchdog_resets, "stopped": (core.stopped, core.skip), "started": core._started}


def same(cores) -> None:
    one, two = map(whole_state, cores)
    assert one == two, {key: (one[key], two[key]) for key in one if one[key] != two[key] and key != "mem"} or [
        (f"{k:04X}", one["mem"][k], two["mem"][k]) for k in range(len(one["mem"])) if one["mem"][k] != two["mem"][k]][:8]


def run_both(cores, target: int) -> list:
    out = []
    for core in cores:
        try:
            core.run_until(target)
            out.append(None)
        except MSP430Error as exc:                      # the same in both
            out.append(str(exc))
    return out


def program_pair(seed: int) -> list[MSP430Core]:
    """The interpreter and the same core with the library."""
    cores = []
    for _ in range(2):
        program, vectors = programs.random_msp430(seed)
        cores.append(program.core(False, **vectors))
    cores[1].translate = cores[1].native = True
    return cores


@pytest.mark.parametrize("seed", range(60 * FUZZ))
def test_programs(seed):
    cores = program_pair(seed)
    rng = random.Random(seed)
    for _ in range(60):
        target = cores[0].cycles + rng.choice((1, 2, 5, 30, 200, 1000, 5000, 20000))
        ports = rng.randrange(256)
        for core in cores:
            core.pin_events.clear()
            core.set_port_input("P1", ports)
        first, second = run_both(cores, target)
        assert first == second
        same(cores)
        if first:
            break
    assert cores[1]._context and not cores[0]._context


def _pair(code: bytes, chip: str = "") -> list[MSP430Core]:
    cores = [MSP430G2Core(chip) if chip else MSP430Core() for _ in range(2)]
    cores[0].translate = False
    for core in cores:
        core.load_code(code, 0xC000)
    return cores


# Registers of the peripherals that programs read and write, and of the chips that lack them.
PLACES = (0x0000, 0x0002, 0x0003, 0x0020, 0x0021, 0x0022, 0x0023, 0x0026, 0x0028, 0x0029, 0x0041, 0x0048, 0x0060, 0x0061,
          0x0066, 0x0067, 0x0068, 0x0069, 0x006D, 0x006E, 0x0078, 0x011A, 0x011E, 0x0120, 0x012E, 0x0160, 0x0162, 0x0166,
          0x0170, 0x0172, 0x0180, 0x0190, 0x01B0, 0x01B2, 0x01B4, 0x01FE, 0x0200, 0x0201, 0x027E, 0x0280, 0x03FF, 0x0400,
          0x0FFF, 0x1000, 0xC000, 0xC100, 0xFFFE, 0xFFFF)


def _state(rng: random.Random) -> list[int]:
    """Registers that point to every kind of place."""
    registers = [rng.choice((*PLACES, *PLACES, 0, 1, 0x7F, 0x80, 0xFF, 0x7FFF, 0x8000, rng.randrange(65536))) for _ in range(16)]
    registers[0] = 0xC100
    registers[1] = rng.choice((0x280, 0x400, 0x202, 0x200, 0x1FE, 0x1000, 0xFFFE, 2, rng.randrange(0x200, 0x400) & ~1))
    registers[2] = rng.randrange(0x200) & ~0x18 | rng.choice((0, 0, 0, 8))
    return registers


@pytest.mark.parametrize("chip", ["", *CHIPS])
def test_one_instruction_with_any_state(chip):
    """Every operation code, also those that are none, with registers and addresses that point anywhere."""
    rng, ran, asked = random.Random(chip or "G2553"), 0, 0
    rounds = 600 if chip else 6000
    for n in range(rounds * FUZZ):
        if n % 25 == 0:                                 # no leftovers of peripherals that were started
            cores = _pair(b"", chip)
        kind = rng.random()
        ins = rng.randrange(65536) if kind < 0.2 else rng.randrange(0x1000, 0x1400) if kind < 0.4 else rng.randrange(0x4000, 0x10000)
        extra = [rng.choice((*PLACES, rng.randrange(65536), 2, 0xFFFE)) for _ in range(2)]
        given, ports = _state(rng), (rng.randrange(256), rng.randrange(256))
        blocked = rng.random() < 0.2
        low = bytes(rng.randrange(256) for _ in range(16))
        found, states = [], []
        for core in cores:
            core.pin_events.clear()
            core.notes.clear()
            core.uart_tx.clear()
            core.mem[0xC100:0xC106] = struct.pack("<3H", ins, *extra)
            core.mem[0x240:0x250] = low
            core.p1_ext, core.p2_ext = ports
            core.lockstep = blocked
            if blocked:
                core.pin_events.append((0, "P1", 0))
            core.regs[:] = given
            core.skip, core.stopped, core._dirty = -1, False, False
            core._limit = core.cycles + 1
            try:
                if core.translate:
                    context = core.accelerator()
                    context.store(core, core.cycles + 1)
                    why = context.go()
                    if why in (accelerated.LOAD, accelerated.STORE, accelerated.BAIL):
                        asked += 1
                        before = (core.regs[:], core.cycles)
                        context.load(core)
                        assert (core.regs[:], core.cycles) == before, f"{ins:04X}: a handed back instruction had an effect"
                        core.run_native(context, core.cycles + 1)
                    else:
                        context.load(core)
                        ran += 1
                        core._dirty = core._dirty or why == accelerated.LOOK
                else:
                    core.step()
                found.append(None)
            except MSP430Error as exc:
                found.append(str(exc))
            except Exception as exc:  # noqa: BLE001  (the core waits for the circuit)
                found.append(type(exc).__name__)
            states.append(whole_state(core))
            states[-1]["stopped"] = None
        assert found[0] == found[1], f"{ins:04X} {extra} {given}"
        differ = {key: (states[0][key], states[1][key]) for key in states[0] if states[0][key] != states[1][key] and key != "mem"}
        assert states[0] == states[1], f"{ins:04X} {extra} {given}: {differ}" + str(
            [(f"{k:04X}", a, b) for k, (a, b) in enumerate(zip(states[0]["mem"], states[1]["mem"])) if a != b][:8])
        if found[0]:
            cores = _pair(b"", chip)
    assert ran > rounds / 3 and asked > rounds / 20


def _interrupted(rng: random.Random) -> programs.Msp430Program:
    """A timer, a port and a receiver interrupt, sleep modes, and loops that poll peripheral registers."""
    p = programs.Msp430Program()
    p("jmp", "start")
    p.label("tick")
    p("add", "#1", "&0x200")
    if rng.random() < 0.5:
        p("xor", "$1", "&0x21", byte=1)
    if rng.random() < 0.5:
        p("bic", "#0x10", "0(1)")                       # wake the main program
    p("reti")
    p.label("edge")
    p("add", "#1", "&0x202")
    p("bic", "#0xFF", "&0x23", byte=1)
    p("reti")
    p.label("start")
    p("mov", "#0x5A80", "&0x120")
    p("mov", "#0xC1", "&0x22", byte=1)
    p("mov", "#0x08", "&0x25", byte=1)
    p("mov", f"#{rng.randrange(40, 900)}", "&0x172")
    p("mov", "#0x10", "&0x162")
    p("mov", f"#{rng.choice((0x210, 0x250, 0x230, 0x110, 0x2D0))}", "&0x160")        # also with ACLK, and divided
    p("mov", "#104", "&0x62", byte=1)
    p("bis", "#0x80", "&0x61", byte=1)
    p("bic", "#1", "&0x61", byte=1)
    p("bis", "#8", 2)
    p.label("main")
    for k in range(rng.randrange(2, 7)):
        wait = f"wait{k}"
        kind = rng.randrange(9)
        if kind == 0:
            p("bis", "#0x18", 2)                        # sleep
        elif kind == 1:
            p.label(wait)
            p("bit", "#2", "&0x03", byte=1)             # the transmitter
            p("jz", wait)
            p("mov", "#0x41", "&0x67", byte=1)
        elif kind == 2:
            p.label(wait)
            p("bit", "#1", "&0x162")
            p("jz", wait)
            p("bic", "#1", "&0x162")
        elif kind == 3:
            p("mov", "&0x170", 14)
            p("add", f"#{rng.randrange(2, 300)}", 14)
            p.label(wait)
            p("cmp", 14, "&0x170")
            p("jl", wait)
        elif kind == 4:
            p("mov", "&0x20", 13, byte=1)
            p("xor", 13, "&0x21", byte=1)
            p("push", "&0x28")
            p("mov", "@1+", 12)
        elif kind == 5:
            p("mov", "#0x1090", "&0x1B0")               # ADC10ON, ENC off
            p("bis", "#3", "&0x1B0")
            p.label(wait)
            p("bit", "#1", "&0x1B2")
            p("jnz", wait)
            p("mov", "&0x1B4", 11)
        elif kind == 6:
            p("mov", "#0x204", 15)
            p("add", "#1", "0(15)")
            p("mov", "@15+", 10)
            p("dadd", "#1", 9)
        elif kind == 7:
            p("add", "&0x66", 8, byte=1)
            p("bit", "#1", "&0x03", byte=1)
        else:
            p("mov", f"#{rng.randrange(1, 60)}", 7)
            p.label(wait)
            p("sub", "#1", 7)
            p("jnz", wait)
    p("jmp", "main")
    return p


@pytest.mark.parametrize("seed", range(40 * FUZZ))
def test_interrupts_sleep_and_polling(seed):
    cores = [_interrupted(random.Random(seed)).core(True, xFFF2="tick", xFFE4="edge") for _ in range(2)]
    cores[0].translate = False
    cores[1].native = True
    rng, depth = random.Random(seed), 0
    for _ in range(60):
        target = cores[0].cycles + rng.choice((1, 3, 50, 700, 4000, 20000))
        ports, received = rng.choice((0, 8)), rng.random() < 0.1
        for core in cores:
            core.pin_events.clear()
            core.set_port_input("P1", ports)
            core.adc_inputs[0] = 1.5
            if received:
                core.send_uart(b"xy")
        first, second = run_both(cores, target)
        while not (first or second) and cores[0].cycles < target:       # lockstep: the circuit has caught up
            for core in cores:
                core.pin_events.clear()
            first, second = run_both(cores, target)
        assert first == second
        same(cores)
        depth = max(depth, cores[0].mem[0x200])
    assert depth or cores[0].mem[0x201]


def test_the_example_firmware():
    cores = [MSP430Core(), MSP430Core()]
    cores[0].translate = False
    for core in cores:
        core.load_file(EXAMPLE)
    for ms in range(1, 200):
        volts = 1.65 + 1.2 * ((ms // 20) % 2 - 0.5)
        for core in cores:
            core.pin_events.clear()
            core.adc_inputs[0] = volts
            core.run_until(ms * 1000)
        same(cores)


@pytest.mark.parametrize("seed", range(10 * FUZZ))
def test_breakpoints_stop_at_the_same_cycles(seed):
    rng = random.Random(seed)
    scout = program_pair(seed)[0]
    scout.lockstep = False
    visited = []
    while scout.cycles < 12_000:
        if scout.cycles > 4000:                         # what is still run once the breakpoints are set
            visited.append(scout.regs[0])
        scout.pin_events.clear()
        scout.run_until(scout.cycles + 1)               # unlike `step`, this takes interrupts
    chosen = rng.sample(sorted(set(visited)), min(3, len(set(visited))))
    stops = []
    for core in program_pair(seed):
        found = []
        for end in range(1000, 20_000, 1000):
            core.breakpoints = chosen if end > 4000 else ()
            while core.cycles < end and len(found) < 150:
                core.pin_events.clear()
                core.run_until(end)
                found.append(whole_state(core))
        stops.append(found)
    assert stops[0] == stops[1]
    assert any(state["stopped"][0] for state in stops[0])


def test_the_core_waits_when_an_input_is_read_after_an_output_changed():
    p = programs.Msp430Program()
    p("mov", "#1", "&0x22", byte=1)
    p("mov", "#1", "&0x21", byte=1)
    p("mov", "&0x20", 12, byte=1)
    p.label("end")
    p("jmp", "end")
    found = []
    for core in (p.core(False), p.core(True)):
        core.native = core.translate
        core.run_until(100)
        first = whole_state(core)
        core.set_port_input("P1", 0x80)
        core.pin_events.clear()
        core.run_until(100)
        found.append((first, whole_state(core)))
    assert found[0] == found[1]
    assert found[1][0]["cycles"] < 100 <= found[1][1]["cycles"] and found[1][1]["regs"][12] == 0x81


def test_loops_run_in_the_library_without_asking_python():
    """A wait for a flag of the port and a delay are the business of the library alone."""
    p = programs.Msp430Program()
    p.label("wait")
    p("bit", "#1", "&0x23", byte=1)
    p("jz", "wait")
    core = p.core(True)
    core.native = True
    core.run_until(10)                                  # the watchdog is off by now
    core.mem[0x120] = 0x80
    calls = []
    context = core.accelerator()
    go = context.go
    context.go = lambda: calls.append(1) or go()
    core.run_until(1_000_000)
    assert core.cycles >= 1_000_000 and len(calls) < 4


# ------------------------------------------------------------------ the comparisons notice a deliberate error
# A copy of the C source with one small mistake is built and loaded instead of the library.
MISTAKES = {
    "overflow of an addition": ("~(dst ^ src) & (dst ^ total) & sign", "(dst ^ total) & sign"),
    "carry of a subtraction": ("(~src & mask) + (op == 7 ? sr & SR_C : 1)", "(~src & mask) + 1"),
    "autoincrement of a byte": ("byte && reg > 1 ? 1 : 2", "byte ? 1 : 2"),
    "cycle of an indexed source": ("src_at = (base + offset) & 0xFFFF;\n            cost = 2;", "src_at = (base + offset) & 0xFFFF;\n            cost = 1;"),
    "direction of a port input": ("(ext & ~dir & 0xFF)", "(ext & 0xFF)"),
    "a sleep mode that goes unnoticed": ("why = PV_LOOK;\n                    if (dreg != 3)", "if (dreg != 3)"),
    "interrupts after RETI": ("why = PV_LOOK;\n                goto commit;", "goto commit;"),
    "stale inputs after an output": ("return s->blocked != 0;", "return 0;"),
    "a flag of a timer read too early": ("return !s->plain[at];\n        return asks", "return 0;\n        return asks"),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_deliberate_error_in_the_library_is_noticed(mistake, tmp_path, monkeypatch):
    import build_native
    if not build_native.find_compiler():
        pytest.skip("no C compiler")
    right, wrong = MISTAKES[mistake]
    for path in native.HERE.glob("*.[ch]"):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if path.name == "msp430.c":
            assert text.count(right) == 1, mistake
            text = text.replace(right, wrong)
        (tmp_path / path.name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(native, "HERE", tmp_path)
    library = build_native.build(tmp_path / native.library_name())
    monkeypatch.setenv("PYVSM_NATIVE_LIB", str(library))
    monkeypatch.setattr(native, "_loaded", {})
    assert native.library()._name == str(library)
    with pytest.raises(AssertionError):
        test_one_instruction_with_any_state("")
        for seed in range(20):
            test_programs(seed)
        for seed in range(40):
            test_interrupts_sleep_and_polling(seed)
        test_the_core_waits_when_an_input_is_read_after_an_output_changed()
