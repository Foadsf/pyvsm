"""The compiled library of the processor cores against the Python cores, which are the reference.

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
from pyvsm.silicon.arm_cortex_m import CortexMCore

if not native.library():
    if os.environ.get("PYVSM_REQUIRE_NATIVE") == "1":
        raise RuntimeError(native.description())
    pytest.skip(native.description(), allow_module_level=True)

# Number of cases; PYVSM_FUZZ=20 makes every random test twenty times as long.
FUZZ = int(os.environ.get("PYVSM_FUZZ", "1"))


def thumb_pair(image: bytes) -> list[CortexMCore]:
    """The interpreter and the same core with the library."""
    cores = [programs.thumb_core(image, False), programs.thumb_core(image, True)]
    cores[1].native = True
    return cores


def whole_state(core: CortexMCore) -> dict:
    return {**programs.thumb_state(core), "sram": bytes(core.sram), "ccm": bytes(core.ccm), "stopped": core.stopped,
            "effects_seen": (core.other_sp, core.faultmask, core.basepri, core.fpccr)}


def run_both(cores, target: int) -> list:
    out = []
    for core in cores:
        try:
            core.run_until(target)
            out.append(None)
        except Exception as exc:                                    # the same fault in both
            out.append((type(exc).__name__, str(exc)))
    return out


@pytest.mark.parametrize("seed", range(60 * FUZZ))
def test_thumb_programs(seed):
    cores = thumb_pair(programs.random_thumb(seed))
    rng = random.Random(seed)
    for _ in range(50):
        target = cores[0].cycles + rng.choice((1, 2, 5, 30, 200, 1000, 5000, 20000))
        inputs = rng.randrange(65536)
        for core in cores:
            core.pin_events.clear()
            core.gpio["GPIOA"].ext_in = inputs
        first, second = run_both(cores, target)
        assert first == second
        assert whole_state(cores[0]) == whole_state(cores[1])
        if first:
            break
    assert cores[1]._context


@pytest.mark.parametrize("seed", range(20 * FUZZ))
def test_breakpoints_stop_at_the_same_cycles(seed):
    rng = random.Random(seed)
    image = programs.random_thumb(seed)
    core = programs.thumb_core(image, False)
    visited = []
    while core.cycles < 6000:
        visited.append(core.regs[15])
        core.pin_events.clear()
        core.run_until(core.cycles + 1)
    places = sorted(set(visited[len(visited) // 2:]))
    chosen = {*rng.sample(places, min(3, len(places))), core.read32(0x0800003C) & ~1}
    stops = []
    for core in thumb_pair(image):
        found = []
        for end in range(2000, 30_000, 2000):
            core.breakpoints = frozenset(chosen if end > 6000 else ())
            while core.cycles < end and len(found) < 200:
                core.pin_events.clear()
                core.run_until(end)
                found.append(whole_state(core))
        stops.append(found)
    assert stops[0] == stops[1]
    assert any(state["stopped"] for state in stops[0]) or core.waiting or core.halted      # some programs sleep for ever


@pytest.mark.parametrize("control", [0, 1 << 24, 1 << 25, 3 << 22, 1 << 22, 2 << 22, 7 << 24])
def test_floating_point_with_every_kind_of_number(control, monkeypatch):
    """The program of the translator test, with the library instead of translated blocks."""
    make = programs.thumb_core

    def core(image, translate):
        out = make(image, translate)
        out.native = translate
        out.translate = translate
        return out
    monkeypatch.setattr(programs, "thumb_core", core)
    monkeypatch.setattr(CortexMCore, "blocks", None, raising=False)
    rng = random.Random(control)
    edges = [0, 1 << 31, 0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFC12345, 0x7F7FFFFF, 0xFF7FFFFF, 1, 0x807FFFFF, 0x00800000,
             0x3F800000, 0xBF800000, 0x3F000000, 0x4B000001, 0x4EFFFFFF, 0x4F000000, 0xCF000000, 0x4F7FFFFF, 0x4F800000]
    p = programs.ThumbProgram(rng)
    p.constant(0, 0xE000ED88)
    p.constant(1, 0xF << 20)
    p(0x6001)
    p.constant(1, control)
    p.constant(5, 0x20010000)
    p.label("main")
    p.constant(4, 0x20002000)
    p.constant(7, 990)
    p.label("loop")
    p(0xEEE1, 0x1A10)                                   # VMSR FPSCR, R1
    p(0xECB4, 0x0A03)                                   # VLDM R4!, {S0-S2}
    for hw, hw2 in ((0xEE30, 0x2A20), (0xEE70, 0x2A61), (0xEEA0, 0x1A20), (0xEE21, 0x3A00), (0xEEC0, 0x3A20), (0xEE00, 0x1A20), (0xEE00, 0x1A60),
                    (0xEE10, 0x1A20), (0xEEA0, 0x1A20), (0xEEA0, 0x1A60), (0xEE90, 0x0A21), (0xEEB1, 0x4AC0), (0xEEF0, 0x4AC1),
                    (0xEEB1, 0x5A41), (0xEEB8, 0x6AC0), (0xEEF8, 0x6A40), (0xEEBC, 0x7AC0), (0xEEFD, 0x7AC0), (0xEEBD, 0x8A40),
                    (0xEE21, 0x3A40), (0xEE90, 0x1A61), (0xEE90, 0x1A21), (0xEEF9, 0x3A01), (0xEEFC, 0x3AC1)):
        p(hw, hw2)
    p(0xECA5, 0x0A20)                                   # VSTM R5!, {S0-S31}
    for hw, hw2 in ((0xEEB4, 0x0A60), (0xEEF1, 0x2A10), (0xEEB5, 0x0AC0), (0xEEF1, 0x3A10), (0xEEB4, 0x0A60), (0xEEF1, 0xFA10)):
        p(hw, hw2)
    p(0xBF48)                                           # IT MI
    p(0x3601)
    p(0xE8A5, 0x004C)                                   # STM.W R5!, {R2, R3, R6}
    p(0xF425, 0x5580)                                   # BIC R5, R5, #0x1000
    p(0x3F01)
    p.jump("loop", 1)
    p.jump("main")
    image = struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link()
    cores = thumb_pair(image)
    for round_ in range(10 * FUZZ):
        table = [(rng.choice(edges) if rng.random() < 0.4 else rng.randrange(0x3E000000, 0x42000000) | rng.randrange(2) << 31
                  if rng.random() < 0.7 else rng.randrange(1 << 32)) for _ in range(3000)]
        for i, triple in enumerate(((0x7F7FFFFF, 0x73000000, 1), (0x7F7FFFFF, 0x72FFFFFF, 1), (0x3F800800, 0x3F800800, 0x0DA24260),
                                    (0x3F800800, 0x3F800800, 0x8DA24260))):
            table[30 * i:30 * i + 3] = triple
        for core in cores:
            core.sram[0x2000:0x2000 + 12000] = struct.pack("<3000I", *table)
        for _ in range(4):
            for core in cores:
                core.run_until(core.cycles + 2111 + round_)
            assert programs.thumb_state(cores[0]) == programs.thumb_state(cores[1])
            assert cores[0].sram == cores[1].sram
    assert cores[1]._context


# ------------------------------------------------------------------ one instruction with any state
FLASH, SRAM = 0x08000000, 0x20000000
NAMES = ("n", "z", "c", "v", "q", "ge", "it", "fpscr", "control", "cycles", "monitor", "primask", "waiting", "fpccr", "other_sp")
ADDRESSES = (SRAM, SRAM + 1, SRAM + 512, SRAM + 1023, SRAM + 2040, SRAM + 4092, SRAM + 4094, SRAM + 4096, SRAM - 4, FLASH, FLASH + 2,
             FLASH + 2044, FLASH + 4092, FLASH + 4096, 0, 1, 64, 4095, 0x10000000, 0x1000FFFC, 0x10010000, 0x40020014,
             0x40000000, 0x42000000, 0x22000000, 0xE000E010, 0xFFFFFFF9, 0xFFFFFFFD, 0xFFFFFFFC)
FLOATS = (0, 1 << 31, 0x7F800000, 0xFF800000, 0x7FC00000, 0x7F800001, 0xFFC12345, 0x7F7FFFFF, 1, 0x807FFFFF, 0x00800000, 0x3F800000,
          0xBF800000, 0x3F000000, 0x3FC00000, 0x3F800800, 0x0DA24260, 0x8DA24260, 0x40200000, 0x4B000001, 0x4EFFFFFF, 0x4F000000, 0xCF000000, 0x4F800000, 0x34000000)


def random_word(rng) -> int:
    kind = rng.random()
    if kind < 0.3:
        return rng.choice(ADDRESSES) + rng.choice((0, 0, 1, 2, 4, 8)) & 0xFFFFFFFF
    if kind < 0.55:
        return SRAM + rng.randrange(0, 4096, rng.choice((1, 4)))
    if kind < 0.7:
        return rng.choice((0, 1, 2, 31, 32, 33, 255, 0x7FFF, 0x8000, 0xFFFF, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF, FLASH + 65, FLASH + 129))
    return rng.randrange(1 << 32)


def random_instruction(rng) -> tuple[int, int]:
    """Any encoding, the wide ones and those of the extensions more often than at random."""
    kind, second = rng.random(), rng.randrange(65536)
    if kind < 0.35:
        return rng.randrange(0xE800), second
    if kind < 0.45:
        return rng.choice((0xEA, 0xEB, 0xE8, 0xE9)) << 8 | rng.randrange(256), second
    if kind < 0.57:
        return rng.randrange(0xF000, 0xF800), second
    if kind < 0.66:
        return rng.randrange(0xF800, 0xFA00), second
    if kind < 0.73:
        return 0xF800 | rng.randrange(128), second & 0xF000 | rng.choice((second & 0xFFF, second & 0x3F))
    if kind < 0.85:
        return rng.choice((0xFA, 0xFB, 0xF3)) << 8 | rng.randrange(256), rng.choice((second, second | 0xF000, second & 0x0FFF | 0xF000))
    if kind < 0.99:
        return rng.choice((0xEC, 0xED, 0xEE, 0xEE, 0xEE)) << 8 | rng.randrange(256), second & 0xF1FF | rng.choice((0xA00, 0xA00, 0xB00))
    return rng.randrange(65536), second


class Bench:
    """Two cores with small memories, so that whole contents can be compared."""

    def __init__(self) -> None:
        self.cores = [CortexMCore(strict_clock_gate=False, flash_size=4096, sram_size=4096) for _ in range(2)]
        self.cores[0].translate = False

    def load(self, rng, code: bytes) -> None:
        flash, sram, ccm = rng.randbytes(4096), rng.randbytes(4096), rng.randbytes(64)
        regs = [random_word(rng) for _ in range(16)]
        regs[15] = FLASH + 256
        regs[13] &= ~3
        flags = [rng.randrange(2) for _ in range(5)]
        singles = [rng.choice(FLOATS) if rng.random() < 0.6 else rng.randrange(1 << 32) for _ in range(32)]
        more = (rng.randrange(16), rng.choice((0, 0, 0, 4)), rng.choice((0, 0, 1 << 22, 2 << 22, 3 << 22, 1 << 24, 1 << 25, 7 << 24)) | rng.randrange(8),
                rng.choice((None, None, regs[0], regs[1], SRAM + 8)), rng.choice((0, 0xC0000000)), rng.random() < 0.9)
        for core in self.cores:
            core.flash[:] = flash
            core.flash[256:256 + len(code)] = code
            core.sram[:] = sram
            core.ccm[:] = ccm + bytes(len(core.ccm) - len(ccm))
            core._code.clear()
            core._code_it.clear()
            core.forget()
            core.regs[:] = regs
            core.n, core.z, core.c, core.v, core.q = flags
            core.ge, core.control, core.fpscr, core.monitor, core.fpccr, enabled = more
            core.scs[0xE000ED88] = 0xF << 20 if enabled else 0
            core.s[:] = memoryview(struct.pack("<32I", *singles)).cast("I")
            core.it, core.cycles, core.waiting, core.effects = 0, 1000, False, 0
            core.pending.clear()

    @staticmethod
    def state(core) -> tuple:
        return (core.regs[:], [getattr(core, name) for name in NAMES], bytes(core.singles), bytes(core.sram), bytes(core.ccm))


@pytest.fixture(scope="module")
def bench():
    return Bench()


@pytest.mark.parametrize("part", range(10))
def test_one_instruction_with_any_state(bench, part):
    """Whatever the library executes, the interpreter does in the same way; what it leaves, it leaves untouched."""
    rng, done = random.Random(1000 + part), 0
    reference, subject = bench.cores
    for case in range(4000 * FUZZ):
        hw, hw2 = random_instruction(rng)
        it = rng.choice((0, 0, 0, 1)) and (rng.randrange(14) << 4 | rng.randrange(1, 16))
        bench.load(rng, struct.pack("<HH", hw, hw2))
        for core in bench.cores:
            core.it = it
        before = bench.state(subject)
        context = subject.accelerator()
        why = context.run(subject, 1001, True)
        if why:
            assert bench.state(subject) == before, f"{hw:04X} {hw2:04X} case {case}: handed back with a change"
            continue
        done += 1
        try:
            reference._execute()
        except Exception as exc:
            raise AssertionError(f"{hw:04X} {hw2:04X} it={it:02X} case {case}: ran, the interpreter raises {exc!r}") from exc
        assert bench.state(reference) == bench.state(subject), f"{hw:04X} {hw2:04X} it={it:02X} case {case}"
    assert done > 1500 * FUZZ


@pytest.mark.parametrize("part", range(10))
def test_random_blocks(bench, part):
    """Streams of instructions that the library knows, with branches into the middle of them."""
    rng = random.Random(2000 + part)
    reference, subject = bench.cores
    known: list[tuple] = []
    while len(known) < 3000:
        hw, hw2 = random_instruction(rng)
        words = (hw, hw2) if hw >> 11 >= 29 else (hw,)
        bench.load(rng, struct.pack(f"<{len(words)}H", *words))
        subject.regs[0:8] = [SRAM + 1024 + 64 * i for i in range(8)]
        if not subject.accelerator().run(subject, 1001, True):
            known.append(words)
    for case in range(150 * FUZZ):
        code = b"".join(struct.pack(f"<{len(w)}H", *w) for w in rng.choices(known, k=rng.randrange(2, 60)))
        bench.load(rng, code)
        for _ in range(8):
            limit = reference.cycles + rng.choice((1, 2, 7, 40, 300))
            context = subject.accelerator()
            why = context.run(subject, limit, True)
            fault = None
            while reference.cycles < subject.cycles:
                reference._execute()
            assert bench.state(reference) == bench.state(subject), f"case {case}"
            if why:                                                 # the interpreter does the next one in both
                for core in bench.cores:
                    try:
                        core._execute()
                    except Exception as exc:
                        fault = (fault or []) + [(type(exc).__name__, str(exc))]
                assert bench.state(reference) == bench.state(subject), f"case {case} after handing back"
                if fault:
                    assert len(fault) == 2 and fault[0] == fault[1]
                    break


def test_a_loop_that_only_changes_memory():
    """The registers repeat, the memory does not: no pass may be left out."""
    p = programs.ThumbProgram(random.Random(0))
    p.constant(4, 0x20000100)
    p.label("loop")
    for word in (0x6820, 0x3001, 0x6020, 0x2000):                   # LDR R0, [R4]; ADDS R0, #1; STR R0, [R4]; MOVS R0, #0
        p(word)
    p.jump("loop")
    cores = thumb_pair(struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link())
    for end in (100, 101, 1000, 100_003):
        assert run_both(cores, end) == [None, None]
        assert whole_state(cores[0]) == whole_state(cores[1])


@pytest.mark.parametrize("address, store", [(0x60000000, False), (0x30000000, True), (0x08000000, True), (0x00000000, True)])
@pytest.mark.parametrize("in_it", [False, True])
def test_a_fault_leaves_the_same_state(address, store, in_it):
    p = programs.ThumbProgram(random.Random(0))
    p.constant(4, address)
    p(0x2800)                                                       # CMP R0, #0
    if in_it:
        p(0xBF04)                                                   # ITT EQ
    p(0x6020 if store else 0x6821)                                  # STR R0, [R4] or LDR R1, [R4]
    p(0x3001)
    p.label("end")
    p.jump("end")
    cores = thumb_pair(struct.pack("<II", 0x20002000, 0x08000101) + bytes(248) + p.link())
    first, second = run_both(cores, 1000)
    assert first and first == second
    assert whole_state(cores[0]) == whole_state(cores[1])


def test_fused_multiply_add_decides_ties(bench):
    """A product that is a tie in single precision, decided by a term far below it."""
    reference, subject = bench.cores
    for hw, hw2 in ((0xEEA0, 0x1A20), (0xEEA0, 0x1A60), (0xEE90, 0x1A20), (0xEE90, 0x1A60)):    # VFMA, VFMS, VFNMS, VFNMA
        for factor in (0x3F800800, 0xBF800800, 0x3F801800):
            for term in (0x0DA24260, 0x8DA24260, 0, 0x3F800000):
                bench.load(random.Random(factor ^ term), struct.pack("<HH", hw, hw2))
                for core in bench.cores:
                    core.scs[0xE000ED88] = 0xF << 20
                    core.fpscr = 0
                    core.s[0], core.s[1], core.s[2] = factor, 0x3F800800, term
                assert not subject.accelerator().run(subject, 1001, True)
                reference._execute()
                assert bench.state(reference) == bench.state(subject), f"{hw:04X} {hw2:04X} {factor:08X} {term:08X}"


# ------------------------------------------------------------------ the comparisons notice a deliberate error
# A copy of the C source with one small mistake is built and loaded instead of the library.
MISTAKES = {
    "carry of an addition": ("a->c = (uint32_t)(total >> 32) != 0;", "a->c = (uint32_t)(total >> 32) == 0;"),
    "cycle of a taken branch": ("            a->cycles++;\n        }\n        return 0;\n    case OP_CBZ:",
                                "        }\n        return 0;\n    case OP_CBZ:"),
    "rounding of a fused multiply-add": ("if (!(raw & 1)) {", "if (raw & 1) {"),
    "writeback of a load": ("            r[i->rn & 15] = base + (uint32_t)i->imm;\n        r[i->rd & 15] = i->rd == 15",
                            "            r[i->rn & 15] = base;\n        r[i->rd & 15] = i->rd == 15"),
    "repetition that ignores memory": ("a->changes += (uint64_t)pv_store(to, value, size);", "pv_store(to, value, size);"),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_deliberate_error_in_the_library_is_noticed(mistake, tmp_path, monkeypatch):
    import build_native
    if not build_native.find_compiler():
        pytest.skip("no C compiler")
    right, wrong = MISTAKES[mistake]
    for path in native.HERE.glob("*.[ch]"):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if path.name == "cortex_m.c":
            assert text.count(right) == 1, mistake
            text = text.replace(right, wrong)
        (tmp_path / path.name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(native, "HERE", tmp_path)
    library = build_native.build(tmp_path / native.library_name())
    monkeypatch.setenv("PYVSM_NATIVE_LIB", str(library))
    monkeypatch.setattr(native, "_loaded", {})
    assert native.library()._name == str(library)

    def compare() -> None:
        if mistake == "rounding of a fused multiply-add":
            test_fused_multiply_add_decides_ties(Bench())
        elif mistake == "repetition that ignores memory":
            test_a_loop_that_only_changes_memory()
        else:
            for seed in range(60):
                test_thumb_programs(seed)

    with pytest.raises(AssertionError):
        compare()
