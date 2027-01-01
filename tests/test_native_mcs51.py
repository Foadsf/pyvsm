"""The compiled library of the MCS-51 against the Python interpreter, which is the reference.

Skipped without the library (`python scripts/build_native.py`), unless PYVSM_REQUIRE_NATIVE=1."""
from __future__ import annotations

import os
from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pyvsm.mcu.at89c2051_core import AT89C2051Core
from pyvsm.mcu.mcs51_core import MCS51Core, MCS51Error
from pyvsm.silicon import native

if not native.library():
    if os.environ.get("PYVSM_REQUIRE_NATIVE") == "1":
        raise RuntimeError(native.description())
    pytest.skip(native.description(), allow_module_level=True)

FUZZ = int(os.environ.get("PYVSM_FUZZ", "1"))           # 20 makes every random test twenty times as long
CHIPS = ["8051", "8052", "AT89C2051"]
# Direct addresses of every kind: RAM, ports, timers, serial port, interrupt control, CPU registers, unused ones.
PLACES = (0x00, 0x07, 0x1F, 0x20, 0x2F, 0x30, 0x7F, 0x80, 0x81, 0x82, 0x83, 0x87, 0x88, 0x89, 0x8A, 0x8C, 0x90, 0x98, 0x99,
          0xA0, 0xA8, 0xB0, 0xB8, 0xC8, 0xC9, 0xCA, 0xCC, 0xD0, 0xE0, 0xF0, 0x8E, 0xC0, 0xFF)
BITS = (0x00, 0x07, 0x7F, 0x80, 0x90, 0x93, 0x88, 0x8C, 0x8D, 0x98, 0x99, 0xA0, 0xA8, 0xAF, 0xB0, 0xB2, 0xB8, 0xC8, 0xCF,
        0xD0, 0xD7, 0xE0, 0xE7, 0xF0, 0xF7)


def make(chip: str, native_too: bool) -> MCS51Core:
    core = AT89C2051Core() if chip == "AT89C2051" else MCS51Core(12e6, 256 if chip == "8052" else 128, chip == "8052")
    core.native = native_too
    return core


def whole_state(core: MCS51Core) -> dict:
    core._sync_timers()
    return {"cycles": core.cycles, "pc": core.pc, "iram": bytes(core.iram), "sfr": bytes(core.sfr), "xram": hash(bytes(core.xram)),
            "ports": list(core.port_events), "sent": bytes(core.uart_tx), "waiting": list(core.uart_rx), "txd": core._txd,
            "service": list(core._in_service), "hold": core._irq_hold, "halted": core.halted, "notes": dict(core.notes),
            "stopped": (core.stopped, core.skip)}


def same(cores) -> None:
    one, two = map(whole_state, cores)
    assert one == two, {key: (one[key], two[key]) for key in one if one[key] != two[key] and key not in ("iram", "sfr")} or [
        (name, k, a, b) for name in ("iram", "sfr") for k, (a, b) in enumerate(zip(one[name], two[name])) if a != b][:8]


def run_both(cores, target: int) -> list:
    out = []
    for core in cores:
        try:
            core.run_until(target)
            out.append(None)
        except MCS51Error as exc:                       # the same in both
            out.append(str(exc))
    return out


def _operand(rng: random.Random, places) -> int:
    return rng.choice(places) if rng.random() < 0.8 else rng.randrange(256)


@pytest.mark.parametrize("chip", CHIPS)
def test_one_instruction_with_any_state(chip):
    """Every operation code with operands that point anywhere, with ports that the circuit has yet to answer."""
    rng, done, handed = random.Random(chip), 0, 0
    cores = [make(chip, False), make(chip, True)]
    for n in range(12_000 * FUZZ):
        if n % 25 == 0:                                 # no leftovers of peripherals that were started
            cores = [make(chip, False), make(chip, True)]
        op = n % 256 if n < 2048 else rng.randrange(256)
        if op == 0xA5:
            continue
        bit = (op in (0x10, 0x20, 0x30, 0x72, 0x82, 0x92, 0xA0, 0xA2, 0xB0, 0xB2, 0xC2, 0xD2))
        code = bytes([op, _operand(rng, BITS if bit else PLACES), rng.choice((0xFE, _operand(rng, PLACES)))])
        at = rng.choice((0x100, 0x7FD, 0x200, 0x2FE))
        sfr = bytearray(rng.randrange(256) for _ in range(128))
        for name in (0xA8, 0xB8, 0x87):                 # no interrupts and no sleep between the test and the instruction
            sfr[name - 0x80] = 0
        if rng.random() < 0.6:
            sfr[0x81 - 0x80] = rng.choice((0x00, 0x07, 0x30, 0x7E, 0x7F, 0xFF, 0x82, 0xD0))
        iram = bytes(rng.choice((0, 1, 0x7F, 0x80, 0xFF, _operand(rng, PLACES))) for _ in range(256))
        pins = [rng.randrange(256) for _ in range(4)]
        blocked, ahead = rng.random() < 0.25, rng.choice((1, 2, 5, 100))
        found, states = [], []
        for core in cores:
            core.port_events.clear()
            core.uart_tx.clear()
            core.uart_rx.clear()
            core.notes.clear()
            core._in_service.clear()
            core._tx_edges.clear()
            core._tx_done = core._rx_due = 1 << 62
            core.halted = core._irq_hold = core._irq_check = False
            core.rom[at:at + 3] = code
            core.sfr[:] = sfr
            core.iram[:] = iram[:len(core.iram)]
            core.xram[:64] = iram[:64]
            core.pin_inputs.update(zip(("P0", "P1", "P2", "P3"), pins))
            core._ext_levels = pins[3]
            core.pc, core._timer_sync = at, core.cycles
            core.lockstep = blocked
            if blocked:
                core.port_events.append((0, "P1", 0))
            try:
                core.run_until(core.cycles + ahead)
                found.append(None)
            except MCS51Error as exc:
                found.append(str(exc))
            states.append(whole_state(core))
        assert found[0] == found[1], f"{code.hex()} at {at:04X}"
        differ = {key: (states[0][key], states[1][key]) for key in states[0] if states[0][key] != states[1][key]}
        assert not differ, f"{code.hex()} at {at:04X}, SP {sfr[1]:02X}, PSW {sfr[0x50]:02X}: {differ}"
        done += 1
        if found[0]:
            cores = [make(chip, False), make(chip, True)]
    assert done > 11_000 and cores[1]._context


def _random_code(seed: int) -> bytes:
    """Any instructions, most of them harmless, with operands that point to the places that matter."""
    rng = random.Random(seed)
    code = bytearray()
    while len(code) < 2048:
        op = rng.randrange(256)
        if op in (0xA5, 0x22, 0x32, 0x73) and rng.random() < 0.9:
            continue
        code.append(op)
        if rng.random() < 0.7:
            code.append(_operand(rng, BITS if rng.random() < 0.4 else PLACES))
        if rng.random() < 0.3:
            code.append(rng.choice((0xFE, 0xF0, 0x05, _operand(rng, PLACES))))
    return bytes(code[:2048])


def _interrupted(rng: random.Random) -> bytes:
    """Timer, external, serial and timer 2 interrupts over a main program of waits, delays and port accesses."""
    rom = bytearray(0x800)

    def put(at: int, *data: int) -> None:
        rom[at:at + len(data)] = bytes(data)

    put(0, 0x02, 0x01, 0x00)                                        # LJMP 0x100
    put(0x03, 0x05, 0x30, 0x32)                                     # INC 30h ; RETI
    put(0x0B, 0x05, 0x31, 0xB2, 0x97, 0x32)                         # INC 31h ; CPL P1.7 ; RETI
    put(0x13, 0x05, 0x32, 0x32)
    put(0x1B, 0x05, 0x33, 0x32)
    put(0x23, 0xC2, 0x98, 0xC2, 0x99, 0x32)                         # CLR RI ; CLR TI ; RETI
    put(0x2B, 0xC2, 0xCF, 0x05, 0x34, 0x32)                         # CLR TF2 ; INC 34h ; RETI
    setup = [(0x89, rng.choice((0x22, 0x21, 0x12, 0x01, 0x20, 0x03, 0x62))), (0x8C, rng.randrange(256)), (0x8A, rng.randrange(256)),
             (0x8D, rng.choice((0xFD, 0xF0, 0x40))), (0x8B, rng.randrange(256)), (0x98, 0x50), (0xCB, 0xFF), (0xCA, rng.randrange(200)),
             (0xC8, rng.choice((0x04, 0x00, 0x34, 0x05, 0x0C))), (0xB8, rng.choice((0, 2, 8, 0x10, 0x0A))),
             (0x88, rng.choice((0x50, 0x51, 0x55, 0x40, 0x10))), (0xA8, rng.choice((0x82, 0x8A, 0x87, 0x92, 0xA2, 0xBF, 0x08, 0x80)))]
    code = [byte for address, value in setup for byte in (0x75, address, value)]
    main = 0x100 + len(code)
    for _ in range(rng.randrange(3, 9)):
        code += rng.choice((
            [0x7F, rng.randrange(1, 200), 0xDF, 0xFE],              # MOV R7,# ; DJNZ R7,$
            [0x30, 0x8D, 0xFD, 0xC2, 0x8D],                         # JNB TF0,$ ; CLR TF0
            [0x30, 0x8F, 0xFD, 0xC2, 0x8F],                         # JNB TF1,$ ; CLR TF1
            [0x30, 0xCF, 0xFD, 0xC2, 0xCF],                         # JNB TF2,$ ; CLR TF2
            [0x75, 0x99, rng.randrange(256), 0x30, 0x99, 0xFD, 0xC2, 0x99],     # send and wait
            [0xE5, 0xB0, 0xF5, 0x40, 0x54, 0x0F, 0xF5, 0x90],       # MOV A,P3 ; MOV 40h,A ; ANL A,#15 ; MOV P1,A
            [0x20, 0xB2, 0x02, 0x05, 0x41],                         # JB P3.2,+2 ; INC 41h
            [0x75, 0x87, 0x01],                                     # idle
            [0xE5, 0x8A, 0x25, 0x8C, 0xF5, 0x42],                   # the counts of timer 0
            [0xC0, 0xE0, 0x04, 0xA4, 0x84, 0xD4, 0xD0, 0xE0],       # PUSH ACC ; INC A ; MUL ; DIV ; DA ; POP ACC
            [0x90, 0x00, rng.randrange(40), 0xF0, 0xA3, 0xE0, 0x93],    # the external RAM and the code
            [0x80, 0x00]))
    code += [0x02, main >> 8, main & 0xFF]
    put(0x100, *code)
    return bytes(rom)


def _programs(chip: str, code: bytes) -> list[MCS51Core]:
    cores = [make(chip, False), make(chip, True)]
    for core in cores:
        core.load_binary(code)
        core.lockstep = True
    return cores


def _drive(cores, rng: random.Random, steps: int) -> None:
    for _ in range(steps):
        target = cores[0].cycles + rng.choice((1, 2, 5, 30, 200, 1000, 5000))
        port, value, received = rng.choice(("P1", "P3")), rng.randrange(256), rng.random() < 0.05
        for core in cores:
            core.port_events.clear()
            core.set_port_input(port, value)
            if received:
                core.send_uart(b"ab")
        first, second = run_both(cores, target)
        assert first == second
        same(cores)
        if first:
            return


@pytest.mark.parametrize("chip", CHIPS)
@pytest.mark.parametrize("seed", range(20 * FUZZ))
def test_random_programs(chip, seed):
    code = _random_code(seed)
    _drive(_programs(chip, code), random.Random(seed), 60)


@pytest.mark.parametrize("seed", range(60 * FUZZ))
def test_interrupts_and_waiting(seed):
    chip = CHIPS[seed % 2]
    cores = _programs(chip, _interrupted(random.Random(seed)))
    _drive(cores, random.Random(seed), 80)
    assert cores[1]._context and not cores[0]._context


@pytest.mark.parametrize("seed", range(20 * FUZZ))
def test_breakpoints_stop_at_the_same_cycles(seed):
    rng = random.Random(seed)
    code = _interrupted(rng)
    scout = _programs("8052", code)[0]
    scout.lockstep = False
    visited = []                                        # what still runs once the breakpoints are set
    scout.watch = lambda pc: scout.cycles > 4000 and visited.append(pc)
    scout.run_until(12_000)
    chosen = rng.sample(sorted(set(visited)), min(4, len(set(visited))))
    stops = []
    for core in _programs("8052", code):
        found = []
        for end in range(1000, 20_000, 1000):
            core.breakpoints = chosen if end > 4000 else ()
            while core.cycles < end and len(found) < 150:
                core.port_events.clear()
                core.run_until(end)
                found.append(whole_state(core))
        stops.append(found)
    assert stops[0] == stops[1]
    assert not visited or any(state["stopped"][0] for state in stops[0])     # some programs sleep for ever


def test_a_program_runs_in_the_library():
    core = make("8051", True)
    core.load_binary(bytes([0x05, 0x30, 0x80, 0xFC]))           # INC 30h ; SJMP back
    calls = []
    context = core.accelerator()
    go = context.go
    context.go = lambda: calls.append(1) or go()
    core.run_until(1_000_000)
    assert core.cycles >= 1_000_000 and len(calls) == 1


# ------------------------------------------------------------------ the comparisons notice a deliberate error
# A copy of the C source with one small mistake is built and loaded instead of the library.
MISTAKES = {
    "half carry of an addition": ("(a & 15) + (value & 15) + carry > 15", "(a & 15) + (value & 15) > 15"),
    "overflow of a subtraction": ("| ((a ^ value) & (a ^ r) & 0x80 ? OV : 0);\n                    PSWR = (uint8_t)((PSWR & 0x3B) | flags);\n                    SET_A(r);\n                } else {",
                                  "| ((a ^ r) & 0x80 ? OV : 0);\n                    PSWR = (uint8_t)((PSWR & 0x3B) | flags);\n                    SET_A(r);\n                } else {"),
    "carry of a decimal adjust": ("if (carry)                  /*", "if (0)                      /*"),
    "cycle of a move to a register": ("write_at(s, at, value);\n                    NEXT(2, 2);\n                }\n                break;\n            case 10:",
                                      "write_at(s, at, value);\n                    NEXT(2, 1);\n                }\n                break;\n            case 10:"),
    "a delay loop that ends late": ("skipped = (limit - cycles) / 2 - 1;", "skipped = (limit - cycles) / 2;"),
    "a timer flag read too early": ("return cycles < s->flags_until;", "return 1;"),
    "stale pins after an output": ("return latch || !s->blocked;", "return 1;"),
    "read-modify-write of the pins": ("if (is_port(at) && !latch)", "if (is_port(at))"),
    "interrupts after RETI": ("why = PV_RETI;", "break;"),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_deliberate_error_in_the_library_is_noticed(mistake, tmp_path, monkeypatch):
    import build_native
    if not build_native.find_compiler():
        pytest.skip("no C compiler")
    right, wrong = MISTAKES[mistake]
    for path in native.HERE.glob("*.[ch]"):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if path.name == "mcs51.c":
            assert text.count(right) == 1, mistake
            text = text.replace(right, wrong)
        (tmp_path / path.name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(native, "HERE", tmp_path)
    library = build_native.build(tmp_path / native.library_name())
    monkeypatch.setenv("PYVSM_NATIVE_LIB", str(library))
    monkeypatch.setattr(native, "_loaded", {})
    assert native.library()._name == str(library)
    with pytest.raises(AssertionError):
        test_one_instruction_with_any_state("8052")
        for seed in range(60):
            test_interrupts_and_waiting(seed)
        for seed in range(10):
            test_random_programs("8051", seed)
