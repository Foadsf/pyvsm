"""The compiled library of the AVR controllers against the Python interpreter, which is the reference.

Skipped without the library (`python scripts/build_native.py`), unless PYVSM_REQUIRE_NATIVE=1."""
from __future__ import annotations

import os
from pathlib import Path
import random
import sys

import pytest
from avr_asm import assemble
from avr_random import random_program, small_program

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pyvsm.silicon import native
from pyvsm.silicon.avr_chips import ATMEGA328P, CHIPS
from pyvsm.silicon.avr_core import DIRTY, AvrCore, AVRError
from pyvsm.silicon.native import avr as accelerated

if not native.library():
    if os.environ.get("PYVSM_REQUIRE_NATIVE") == "1":
        raise RuntimeError(native.description())
    pytest.skip(native.description(), allow_module_level=True)

FUZZ = int(os.environ.get("PYVSM_FUZZ", "1"))           # 20 makes every random test twenty times as long
EXAMPLES = Path(__file__).resolve().parents[1] / "pyvsm/mcu/examples/ATMEGA328P"
FIRMWARE = ["normal/avr_feedback.elf", "inverted/avr_feedback.hex", "uno_io/uno_io.elf", "cha102_hmi/cha102_controller.hex",
            "chc102_hmi/chc102_controller.elf", "firmata/StandardFirmata.hex"]
TIMSK0, TCCR0A, TCCR0B, OCR0A, TCNT0, TIFR0 = 0x6E, 0x44, 0x45, 0x47, 0x46, 0x35
FOREVER = ("forever:", ("RJMP", "forever"))


def pair(code: bytes, chip=ATMEGA328P) -> tuple[AvrCore, AvrCore]:
    """The interpreter and the same core with the library."""
    cores = AvrCore(chip=chip), AvrCore(chip=chip)
    cores[0].translate = False
    for core in cores:
        core.load_flash(code)
    return cores


def whole_state(core: AvrCore) -> dict:
    return {"cycles": core.cycles, "pc": core.pc, "sreg": core.sreg, "sp": core.sp, "mem": bytes(core.mem), "flash": hash(bytes(core.flash)),
            "defer": core.defer, "sleeping": core.sleeping, "depth": core.interrupt_depth, "interrupts": core.interrupt_count,
            "watchdog": core.wdt_from, "resets": core.watchdog_resets, "notes": dict(core.notes), "events": list(core.pin_events),
            "stopped": (core.stopped, core.stopped_at), "state": core.state[:3], "eeprom": bytes(core.eeprom[:32]),
            "sent": [bytes(x) for x in core.sent]}


def run_both(cores, target: int) -> list:
    out = []
    for core in cores:
        try:
            core.run_until(target)
            out.append(None)
        except AVRError as exc:                         # the same in both
            out.append(str(exc))
    return out


def same(cores) -> None:
    one, two = map(whole_state, cores)
    assert one == two, {key: (one[key], two[key]) for key in one if one[key] != two[key] and key != "mem"} or [
        (f"{k:04X}", one["mem"][k], two["mem"][k]) for k in range(len(one["mem"])) if one["mem"][k] != two["mem"][k]][:8]


@pytest.mark.parametrize("chip", CHIPS)
@pytest.mark.parametrize("seed", range(3 * FUZZ))
def test_programs(chip, seed):
    part = CHIPS[chip]
    cores = pair(small_program(seed, part) if part.missing or part.sp_zero else random_program(1000 + seed, chip=part), part)
    pieces, at = random.Random(seed), 0
    for _ in range(30):
        at += pieces.choice((1, 2, 7, 100, 1000, 5000, 20000))
        assert run_both(cores, at) == [None, None]
        same(cores)
    assert cores[1]._context and not cores[0]._context


def _state(rng: random.Random, chip) -> dict:
    """Registers with pointers to every kind of place."""
    registers = bytearray(rng.choice((0, 1, 0x7F, 0x80, 0xFF, rng.randrange(256))) for _ in range(32))
    for low in (26, 28, 30):
        place = rng.choice((rng.randrange(chip.ram_start), rng.randrange(chip.ram_start, chip.ram_end + 1), rng.randrange(0x55, 0x66),
                            rng.randrange(0x10000), chip.ram_end, 0, 0xFFFF))
        registers[low], registers[low + 1] = place & 0xFF, place >> 8
    return {"registers": registers, "sreg": rng.randrange(256), "irq": rng.choice((0, 0, 3)), "pc": rng.randrange(chip.words - 2),
            "sp": rng.choice((chip.ram_end, chip.ram_start, chip.ram_start + 1, chip.ram_start - 1, 0, 0xFFFF, chip.ram_end - 1,
                              rng.randrange(chip.ram_start, chip.ram_end)))}


@pytest.mark.parametrize("chip", CHIPS)
def test_one_instruction_with_any_state(chip):
    """Every operation code, also those that are none, with registers that point anywhere: I/O, SRAM, nowhere."""
    part, rng, helped = CHIPS[chip], random.Random(chip), 0
    kinds = (0x0000, 0x9000, 0x9400, 0x9600, 0x9800, 0x9A00, 0xB000, 0xB800, 0xF000, 0xFC00)
    rounds = range(1000 * FUZZ)
    cores = pair(b"", part)
    for n in rounds:
        op = rng.randrange(0x10000) if n % 3 else rng.choice(kinds) | rng.randrange(0x400)
        if n % 40 == 0:                                 # no leftovers of peripherals that were started
            cores = pair(b"", part)
        given, following = _state(rng, part), rng.randrange(0x10000)
        if op & 0xFC0F == 0x9000 and rng.random() < 0.7:
            following = rng.randrange(part.ram_start + 64)
        inputs = rng.randrange(256)
        found = []
        for core in cores:
            core.pin_events.clear()
            core.notes.clear()
            core.mem[:32] = given["registers"]
            core.flags[3], core.pc, core.irq, core.defer, core.sleeping = given["sp"], given["pc"], 0, False, 0
            core.sreg, core.irq, core.state[1], core.stall = given["sreg"], given["irq"], 0, 0
            at = 2 * given["pc"]
            core.flash[at:at + 4] = op.to_bytes(2, "little") + following.to_bytes(2, "little")
            core._program_changed()
            core.set_input("B", inputs)
            core.state[1] = 0
            try:
                core._execute(core.cycles + 1)
                found.append(None)
            except AVRError as exc:
                found.append(str(exc))
        assert found[0] == found[1], f"{op:04X} {following:04X}"
        helped += cores[1]._context is not None
        try:
            same(cores)
        except AssertionError as exc:
            raise AssertionError(f"{op:04X} {following:04X} {cores[0]._decoded[given['pc']]}: {exc}") from None
        if found[0]:
            cores = pair(b"", part)
    assert helped == len(rounds)


@pytest.mark.parametrize("firmware", FIRMWARE)
def test_the_examples(firmware):
    results = []
    for library in (False, True):
        core = AvrCore()
        core.translate = library
        core.load_file(EXAMPLES / firmware)
        core.set_analog([2.5] * 6, 5.0)
        found = []
        for ms in range(1, 40):
            core.set_input("D", 4 * (ms // 5 & 1))
            core.run_until(ms * 16000)
            found.append((core.take_events(), whole_state(core)))
        results.append(found)
    assert results[0] == results[1]


def _interrupted(rng: random.Random) -> bytes:
    """A main program with a timer interrupt, port accesses, critical sections and a wait for the interrupt."""
    code = [("RJMP", "main"), 28, ("JMP", "tick"), 0x100, "tick:", ("PUSH", 16), ("IN", 16, 0x5F), ("PUSH", 16),
            ("LDS", 16, 0x140), ("INC", 16), ("STS", 0x140, 16), *([("SBI", 0x23, 5)] if rng.random() < 0.5 else [("IN", 17, TCNT0)]),
            ("POP", 16), ("OUT", 0x5F, 16), ("POP", 16), ("RETI",),
            "main:", ("SBI", 0x24, 5), ("LDI", 16, 2), ("OUT", TCCR0A, 16), ("LDI", 16, rng.randrange(20, 200)), ("OUT", OCR0A, 16),
            ("LDI", 16, rng.choice((1, 2, 3))), ("OUT", TCCR0B, 16), ("LDI", 16, 2), ("STS", TIMSK0, 16), ("SEI",), "again:"]
    for k in range(rng.randrange(2, 7)):
        code += rng.choice((
            [("IN", 20, 0x5F), ("CLI",), ("LDS", 21, 0x140), ("LDS", 22, 0x141), ("OUT", 0x5F, 20)],
            [("LDI", 24, rng.randrange(1, 80)), f"wait{k}:", ("DEC", 24), ("BRNE", f"wait{k}")],
            [("LDS", 18, 0x140), f"until{k}:", ("LDS", 19, 0x140), ("CP", 18, 19), ("BREQ", f"until{k}")],
            [("SBIC", 0x29, 2), ("SBI", 0x2B, 3), ("CBI", 0x2B, 3)],
            [("WDR",), ("IN", 23, TIFR0), ("SBRC", 23, 2), ("OUT", TIFR0, 23)],
            [("CLI",), ("SEI",), ("NOP",), ("SBI", 0x24, 4), ("SBI", 0x25, 4), ("CBI", 0x25, 4)]))
    return assemble(*code, ("RJMP", "again"))


@pytest.mark.parametrize("seed", range(30 * FUZZ))
def test_interrupts_and_ports(seed):
    rng = random.Random(seed)
    cores, at = pair(_interrupted(rng)), 0
    for _ in range(40):
        at += rng.choice((1, 3, 50, 700, 4000, 20000))
        level = rng.choice((0, 4))
        for core in cores:
            core.set_input("D", level)
        assert run_both(cores, at) == [None, None]
        same(cores)
    assert cores[0].interrupt_count > 3


@pytest.mark.parametrize("seed", range(10 * FUZZ))
def test_breakpoints_stop_at_the_same_cycles(seed):
    rng = random.Random(seed)
    code = _interrupted(rng) if seed % 2 else random_program(seed)
    visited, scout = [], pair(code)[0]
    while scout.cycles < 6000:
        visited.append(2 * scout.pc)
        scout.step()
    late = sorted(set(visited[len(visited) // 2:]))
    chosen = rng.sample(late, min(3, len(late)))
    stops, scout, reached = [], pair(code)[0], False
    while scout.cycles < 28_000:
        reached = reached or scout.cycles >= 6000 and 2 * scout.pc in chosen
        scout.step()
    for core in pair(code):
        found = []
        for end in range(2000, 30_000, 2000):
            core.set_breakpoints(chosen if end > 6000 else ())
            while core.cycles < end and len(found) < 200:
                core.run_until(end)
                found.append(whole_state(core))
        stops.append(found)
    assert stops[0] == stops[1]
    assert any(state["stopped"][0] for state in stops[0]) or not reached       # a program may have left these places for good


def test_the_core_waits_when_an_input_is_read_after_an_output_changed():
    code = assemble(("SBI", 0x24, 0), ("SBI", 0x25, 0), ("IN", 20, 0x23), ("NOP",), *FOREVER)
    found = []
    for core in pair(code):
        core.lockstep = True
        core.run_until(100)
        first = whole_state(core)
        core.set_input("B", 0x02)
        core.synchronised()
        core.run_until(100)
        found.append((first, whole_state(core)))
    assert found[0] == found[1]
    assert found[1][0]["pc"] == 2 and found[1][1]["cycles"] == 100


def test_waiting_events_are_seen_after_one_instruction():
    cores = pair(assemble("l:", ("NOP",), ("NOP",), ("RJMP", "l")))
    for core in cores:
        core.state[DIRTY] = 1
        core._execute(1000)
    assert cores[0].cycles == cores[1].cycles == 1


def test_waiting_loops_are_skipped():
    """A second of waiting, with the watchdog kept quiet, takes no time; a loop that counts in the SRAM is no repetition."""
    core = pair(assemble("wait:", ("WDR",), ("LDS", 16, 0x120), ("CPI", 16, 0), ("BREQ", "wait"), *FOREVER))[1]
    calls = []
    context = core.accelerator()
    go = context.go
    context.go = lambda: calls.append(1) or go()
    core.run_until(1_600_000_000)
    assert core.cycles >= 1_600_000_000 and core.wdt_from >= core.cycles - 8 and len(calls) < 10

    counting = assemble("loop:", ("LDS", 16, 0x120), ("SUBI", 16, 1), ("STS", 0x120, 16), ("LDI", 16, 0), ("RJMP", "loop"))
    cores = pair(counting)
    run_both(cores, 50_001)
    same(cores)


# ------------------------------------------------------------------ bytes that the library queues for the SPI
SPCR, SPSR, SPDR = 0x4C, 0x4D, 0x4E


class Listeners:
    """Stands for a bus with devices that only listen. Notes every byte and every change of a pin in their order."""

    def __init__(self, together: bool) -> None:
        self.log, self.idle, self.batches = [], True, []
        if together:
            self.spi_stream = lambda pins, polarity, phase: (0xFF if self.idle else 0, self.take)

    def take(self, data, begin):
        self.batches.append(len(data))
        self.log += [(value, cycle) for value, cycle in zip(data, begin, strict=True)]

    def spi(self, pins, value, bits, polarity, phase, cycle):
        self.log.append((value, cycle))
        return 0xFF if self.idle else 0

    def drive(self, pin, code, cycle):
        self.log.append((pin, code, cycle))

    def level(self, pin):
        return self.idle

    def i2c(self, scl, sda):
        return None

    def poll(self, cycle):
        return float("inf")


def _sending(rng: random.Random) -> bytes:
    """Writes to the SPI with and without waiting, with commands by a port pin, an interrupt and changes of the clock."""
    code = [("RJMP", "main"), 28, ("JMP", "tick"), 0x100, "tick:", ("PUSH", 16), ("IN", 16, 0x5F), ("PUSH", 16), ("SBI", 0x29, 7),
            ("LDS", 16, 0x140), ("INC", 16), ("STS", 0x140, 16), *([("OUT", SPDR, 16)] if rng.random() < 0.3 else []),
            ("POP", 16), ("OUT", 0x5F, 16), ("POP", 16), ("RETI",),
            "main:", ("LDI", 16, 0x2F), ("OUT", 0x24, 16), ("LDI", 16, 0xFF), ("OUT", 0x2A, 16),
            ("LDI", 16, 0x50 | rng.randrange(3)), ("OUT", SPCR, 16), ("LDI", 16, rng.randrange(2)), ("OUT", SPSR, 16),
            ("LDI", 16, 2), ("OUT", TCCR0A, 16), ("LDI", 16, rng.randrange(60, 250)), ("OUT", OCR0A, 16), ("LDI", 16, 2), ("OUT", TCCR0B, 16),
            *([("LDI", 16, 2), ("STS", TIMSK0, 16), ("SEI",)] if rng.random() < 0.6 else []), "again:"]
    for k in range(rng.randrange(3, 9)):
        wait = [f"wait{k}:", ("IN", 18, SPSR), ("SBRS", 18, 7), ("RJMP", f"wait{k}")]
        code += rng.choice((
            [("LDI", 24, rng.randrange(2, 60)), f"send{k}:", ("OUT", SPDR, 24), *wait, *rng.choice(([], [("IN", 19, SPDR)])), ("DEC", 24),
             ("BRNE", f"send{k}")],
            [("OUT", SPDR, 20), *wait, ("IN", 20, SPDR), ("INC", 20)],
            [("OUT", SPDR, 20), *[("NOP",)] * rng.randrange(20), ("OUT", SPDR, 20), ("IN", 21, SPSR), ("IN", 22, SPDR), ("IN", 23, SPSR)],
            [("CBI", 0x2B, rng.randrange(8)), ("SBI", 0x2B, rng.randrange(8))],
            [("LDI", 19, rng.choice((0x50, 0x51, 0x5C, 0x70, 0x10, 0x40))), ("OUT", SPCR, 19), ("IN", 19, SPDR)],
            [("IN", 19, TCNT0), ("IN", 17, 0x23)],
            [("LDI", 24, rng.randrange(1, 80)), f"pause{k}:", ("DEC", 24), ("BRNE", f"pause{k}")]))
    return assemble(*code, ("RJMP", "again"))


@pytest.mark.parametrize("seed", range(40 * FUZZ))
def test_queued_bytes_are_the_same_as_single_ones(seed):
    rng = random.Random(seed)
    code = _sending(rng)
    cores, at = (*pair(code), pair(code)[1]), 0
    for core, together in zip(cores, (False, False, True)):
        core.link, core.linked = Listeners(together), frozenset(range(len(core.names)))
    for _ in range(40):
        at += rng.choice((1, 3, 50, 700, 4000, 20000))
        idle = rng.random() < 0.5
        for core in cores:
            core.link.idle = idle
            core.run_until(at)
        for other in cores[1:]:
            same((cores[0], other))
            assert other.link.log == cores[0].link.log and (other._spi_done, other._spi_done < 1 << 62 and other._spi_in) == (
                cores[0]._spi_done, cores[0]._spi_done < 1 << 62 and cores[0]._spi_in)
    assert cores[0].link.log


def test_a_long_transfer_is_handed_over_in_few_pieces():
    code = assemble(("LDI", 16, 0x2C), ("OUT", 0x24, 16), ("LDI", 16, 0x50), ("OUT", SPCR, 16), ("LDI", 16, 1), ("OUT", SPSR, 16),
                    "next:", ("OUT", SPDR, 20), ("INC", 20), "wait:", ("IN", 18, SPSR), ("SBRS", 18, 7), ("RJMP", "wait"), ("RJMP", "next"))
    cores = pair(code)
    for core, together in zip(cores, (False, True)):
        core.link = Listeners(together)
        core.run_until(400_000)
    same(cores)
    assert cores[0].link.log == cores[1].link.log
    batches = cores[1].link.batches
    assert sum(batches) > 15_000 and max(batches) == 4096 and len(batches) < 8          # a full queue is no end of the run


# ------------------------------------------------------------------ the comparisons notice a deliberate error
# A copy of the C source with one small mistake is built and loaded instead of the library.
MISTAKES = {
    "half carry of an addition": ("((x ^ y ^ t) << 1 & FH) | sign_and_zero(r, ((x ^ t) & (y ^ t)) >> 7 & 1)",
                                  "((x ^ t) << 1 & FH) | sign_and_zero(r, ((x ^ t) & (y ^ t)) >> 7 & 1)"),
    "zero flag of a chained comparison": ("if (chained && !(old & FZ))", "if (0 && chained && !(old & FZ))"),
    "cycle of a skip": ("cycles += 1 + n_;", "cycles += 1;"),
    "an interrupt right after SEI": ("            limit = stop = cycles; \\\n", "\\\n"),
    "end of a queued byte": ("spi->done = cycles + (cost) + spi->length;", "spi->done = cycles + spi->length;"),
    "collision on the SPI": ("m[spi->status] |= 0x40;", "m[spi->status] |= 0;"),
    "what a queued byte receives": ("m[spi->data] = (uint8_t)spi->incoming;", ""),
    "repetition that ignores memory": ("changes += *p_ != new_;", "changes += 0;"),
}


@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_deliberate_error_in_the_library_is_noticed(mistake, tmp_path, monkeypatch):
    import build_native
    if not build_native.find_compiler():
        pytest.skip("no C compiler")
    right, wrong = MISTAKES[mistake]
    for path in native.HERE.glob("*.[ch]"):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if path.name == "avr.c":
            assert text.count(right) == 1, mistake
            text = text.replace(right, wrong)
        (tmp_path / path.name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(native, "HERE", tmp_path)
    library = build_native.build(tmp_path / native.library_name())
    monkeypatch.setenv("PYVSM_NATIVE_LIB", str(library))
    monkeypatch.setattr(native, "_loaded", {})
    monkeypatch.setattr(accelerated, "_operations", {})
    assert native.library()._name == str(library)
    with pytest.raises(AssertionError):
        if mistake == "repetition that ignores memory":
            test_waiting_loops_are_skipped()
        elif "queued" in mistake or "SPI" in mistake:
            for seed in range(40):
                test_queued_bytes_are_the_same_as_single_ones(seed)
        else:
            test_one_instruction_with_any_state("ATmega328P")
            for seed in range(30):
                test_interrupts_and_ports(seed)
