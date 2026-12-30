"""The ATtiny, the ATmega8/16/32 and the ATmega32U4: their peripherals, their differences and their parts.

The firmware in `tests/fixtures/avr/chip_check.c` uses the register names of avr-libc, so a wrong address or bit
in `avr_chips` shows here. `scripts/compare_simavr.py --check-small` compares the same program with simavr.
"""
from __future__ import annotations

from pathlib import Path
import random

import pytest
from avr_asm import assemble
from avr_random import small_program
from board import Bench

from pyvsm.debug.gdb_targets import make_target
from pyvsm.debug.program import Program
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.debugger import AvrView, CoreDebugger
from pyvsm.live.session import LiveSession
from pyvsm.model import ComponentKind as K
from pyvsm.model.peripheral_demos import mega8_voltmeter, tiny85_fade, u4_fade
from pyvsm.silicon.avr_chips import CHIPS
from pyvsm.silicon.avr_core import DRIVE_HIGH, DRIVE_LOW, AVRError, AvrCore

FIXTURES = Path(__file__).parent / "fixtures/avr"
live = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
SMALL = ("ATtiny13", "ATtiny85", "ATtiny84", "ATtiny2313", "ATtiny4313", "ATmega8", "ATmega16", "ATmega32", "ATmega32U4")
CLASSIC = ("ATmega8", "ATmega16", "ATmega32")

# For each chip: pin of a compare output that toggles: cycles between its edges.
TOGGLES = {"ATtiny13": {"PB0": 1600}, "ATtiny85": {"PB0": 1600, "PB4": 8000}, "ATtiny84": {"PB2": 1600, "PA6": 8000},
           "ATtiny2313": {"PB2": 1600, "PB3": 8000}, "ATtiny4313": {"PB2": 1600, "PB3": 8000}, "ATmega8": {"PB1": 8000, "PB3": 1600},
           "ATmega16": {"PD5": 8000, "PB3": 1600}, "ATmega32": {"PD5": 8000, "PB3": 1600}, "ATmega32U4": {"PB7": 1600, "PB5": 8000}}
# Pins with a PWM of 64 cycles high in 256.
PWM = {"ATtiny13": ("PB1",), "ATtiny85": ("PB1",), "ATtiny84": ("PA7",), "ATtiny2313": ("PD5",), "ATtiny4313": ("PD5",),
       "ATmega8": ("PB3",), "ATmega16": ("PD7",), "ATmega32": ("PD7",), "ATmega32U4": ("PD0", "PC6")}
# The two conversions of the firmware, with ADCk at 0.25 + 0.05 k volts and a supply of 5 V.
ADC = {"ATtiny13": (0.4 / 1.1, 0.4 / 5), "ATtiny85": (0.4 / 1.1, 0.4 / 2.56), "ATtiny84": (0.25 / 1.1, 1.1 / 5),
       "ATtiny2313": (0, 0), "ATtiny4313": (0, 0), "ATmega8": (0.25 / 2.56, 0.25 / 5), "ATmega16": (0.25 / 2.56, 0.25 / 5),
       "ATmega32": (0.25 / 2.56, 0.25 / 5), "ATmega32U4": (0.25 / 2.56, 0.65 / 5)}


def run_check(chip: str, translate: bool, library: bool = True) -> tuple[AvrCore, list]:
    core = AvrCore(8e6, chip)
    core.translate, core.native = translate, library
    core.load_file(FIXTURES / f"chip_check_{chip.lower()}.hex")
    core.set_analog([0.25 + 0.05 * k for k in range(len(core.chip.adc))], 5.0)
    core.run_until(900_000)
    return core, core.take_events()


def edges(core: AvrCore, events: list, pin: str) -> list[tuple[int, int]]:
    k = core.names.index(pin)
    return [(cycle, int(code == DRIVE_HIGH)) for cycle, p, code in events if p == k and code in (DRIVE_HIGH, DRIVE_LOW)]


@pytest.mark.parametrize("chip", SMALL)
def test_the_peripherals_of_each_chip(chip):
    core, events = run_check(chip, True)
    result = core.mem[core.ram_start:core.ram_start + 16]
    compare_a, compare_1, low, high, stored, external, change, watchdog, woken, _, low2, high2 = result[:12]
    assert result[15] == 0xA5, "the program did not get to its end"
    assert compare_a == 101                                 # 160 000 cycles / 1600, and one while the handlers ran
    assert compare_1 == (0 if chip in ("ATtiny13", *CLASSIC) and chip == "ATtiny13" else 20)
    for value, expected in zip((low | high << 8, low2 | high2 << 8), ADC[chip]):
        assert value == int(expected * 1024)
    assert stored == 0x5A and external == 5 and woken == 1
    assert change == (3 if chip in CLASSIC else 6)          # one edge of INT1 or INT2, both edges of a pin change
    assert watchdog == (0 if chip in CLASSIC else 2)
    for pin, cycles in TOGGLES[chip].items():
        times = [cycle for cycle, _ in edges(core, events, pin)][1:-2]      # the ends belong to the switching on and off
        intervals = [b - a for a, b in zip(times, times[1:])]
        # Some of these pins are used again later by the program, for the interrupts or the PWM.
        assert intervals.count(cycles) >= (16 if cycles == 8000 else 95), pin
    for pin in PWM[chip]:
        track = edges(core, events, pin)
        widths = [(b[0] - a[0], a[1]) for a, b in zip(track, track[1:])]
        assert widths.count((64, 1)) > 60 and widths.count((192, 0)) > 60, pin
    assert bytes(core.uart_tx) == (b"ok" if core.chip.usarts else b"")
    assert not core.notes and not core.watchdog_resets


@pytest.mark.parametrize("chip", SMALL)
def test_translated_code_runs_the_peripherals_like_the_interpreter(chip):
    states = []
    for translate in (True, False):
        core, events = run_check(chip, translate, False)
        states.append((bytes(core.mem), events, core.cycles, core.interrupt_count, bytes(core.uart_tx)))
        assert bool([b for b in core.blocks.values() if b]) == translate
    assert states[0] == states[1]


@pytest.mark.parametrize("chip", [c for c in SMALL if CHIPS[c].ram_start == 0x60])
@pytest.mark.parametrize("seed", range(3))
def test_random_programs_run_alike_translated_and_interpreted(chip, seed):
    code, cores = small_program(seed, CHIPS[chip]), []
    for translate in (False, True):
        core = AvrCore(8e6, chip)
        core.translate, core.native, core.hot = translate, False, 2
        core.load_flash(code)
        cores.append(core)
    slow, fast = cores
    pieces, at = random.Random(seed), 0
    for _ in range(12):
        at += pieces.choice((1, 7, 100, 1000, 5000))
        slow.run_until(at)
        fast.run_until(at)
        assert (fast.cycles, fast.registers()) == (slow.cycles, slow.registers())
        assert fast.mem == slow.mem


# ------------------------------------------------------------------ differences
def boot(chip: str, *program, clock: float = 8e6) -> AvrCore:
    core = AvrCore(clock, chip)
    core.load_flash(assemble(*program, "forever:", ("RJMP", "forever")))
    return core


def out(*pairs) -> list:
    return [item for address, value in pairs for item in (("LDI", 16, value), ("STS", address, 16))]


def test_the_tiny_chips_have_no_multiplication_and_no_long_jumps():
    for program in ([("MUL", 1, 2)], [("JMP", 0)], [("CALL", 0)]):
        with pytest.raises(AVRError, match="illegal instruction"):
            boot("ATtiny85", *program).run_until(10)
    boot("ATmega8", ("MUL", 1, 2)).run_until(10)


def test_what_is_missing_is_said():
    for chip, address, note in (("ATtiny85", 0x45, "DEADTIME"), ("ATmega32U4", 0xD8, "USB"), ("ATmega32U4", 0xC0, "TIMER4")):
        core = boot(chip, *out((address, 0x21)))
        core.run_until(20)
        assert note in core.notes, (chip, hex(address))
    core = boot("ATtiny85", *out((0x27, 0x04), (0x26, 0xC0)))       # ADMUX: a differential channel
    core.run_until(1000)
    assert "differential" in core.notes["ADC"]
    core = boot("ATtiny85", *out((0x37, 0x20)))                     # DDRB5: the reset pin as an output
    core.run_until(20)
    assert "RSTDISBL" in core.notes["RESET"]
    core = boot("ATtiny85", *out((0x2D, 0x14)))                     # USI clocked by Timer0
    core.run_until(20)
    assert "Timer0" in core.notes["USI"]


def test_the_atmega8_cannot_toggle_a_port_through_pin():
    for chip, ddr, pin, port, level in (("ATmega8", 0x37, 0x36, 0x38, 0), ("ATtiny85", 0x37, 0x36, 0x38, 1)):
        core = boot(chip, *out((ddr, 1), (pin, 1)))
        core.run_until(40)
        assert core.mem[port] == level, chip


def test_ucsrc_and_ubrrh_share_an_address():
    core = boot("ATmega16", *out((0x40, 0x02), (0x40, 0xA6)), ("IN", 17, 0x40), ("IN", 18, 0x40))
    core.run_until(60)
    assert core.mem[17] == 0x02 and core.mem[18] == 0xA6 and core.formats == [0x26]


def test_the_stack_pointer_of_the_atmega8_starts_at_zero():
    assert AvrCore(8e6, "ATmega8").sp == 0 and AvrCore(8e6, "ATtiny85").sp == 0x25F
    with pytest.raises(AVRError, match="stack overflow"):
        boot("ATmega8", ("PUSH", 0), ("PUSH", 0)).run_until(20)


def test_the_watchdog_of_the_atmega8_only_resets():
    core = boot("ATmega8", ("IN", 17, 0x54), ("STS", 0x100, 17), *out((0x41, 0x48)))       # bit 6 is not WDIE here
    core.run_until(100)
    assert core.mem[0x41] == 0x08 and core.mem[0x100] == 1
    core.run_until(8 * 1000 * 20)                                   # 16 ms: reset, after which WDE is set again
    assert core.watchdog_resets == 1 and core.mem[0x100] & 8


def test_idle_until_timer1_of_the_atmega8_overflows():
    program = [("RJMP", 0x20), *[("RETI",)] * 8, 0x20, *out((0x5E, 4), (0x5D, 0x5F)),
               *out((0x59, 0x04), (0x4D, 0xFF), (0x4C, 0x00), (0x55, 0x80), (0x4E, 0x01)), ("SEI",), ("SLEEP",)]
    core = boot("ATmega8", *program)
    while not core.sleeping:
        core.step()
    start = core.cycles
    core.run_until(start + 230)
    assert core.sleeping
    core.run_until(start + 300)
    assert not core.sleeping


# ------------------------------------------------------------- Timer1 of the ATtiny85
TCCR1, GTCCR, TCNT1, OCR1A, OCR1C, PLLCSR, DDRB = 0x50, 0x4C, 0x4F, 0x4E, 0x4D, 0x47, 0x37


def test_pwm_with_the_complementary_output():
    core = boot("ATtiny85", *out((DDRB, 3), (OCR1C, 199), (OCR1A, 49), (TCCR1, 0x51)))  # PWM1A, COM1A0: PB1 and its complement PB0
    core.run_until(3000)
    events = core.take_events()
    for pin, high in (("PB1", 50), ("PB0", 150)):
        track = edges(core, events, pin)[3:]
        widths = {(b[0] - a[0], a[1]) for a, b in zip(track, track[1:])}
        assert widths == {(high, 1), (200 - high, 0)}, pin


@pytest.mark.parametrize("compare, level", [(0, DRIVE_LOW), (199, DRIVE_HIGH)])
def test_pwm_at_its_ends_is_constant(compare, level):
    core = boot("ATtiny85", *out((DDRB, 2), (OCR1C, 199), (OCR1A, compare), (TCCR1, 0x61)))
    core.run_until(1000)
    core.take_events()
    core.run_until(3000)
    assert not core.take_events() and core.pin_codes[1] == level


@pytest.mark.parametrize("pll, clock_select, period", [(0, 0xB, 1024 * 256), (6, 0x1, 32), (6, 0x3, 128), (0x86, 0x1, 64)])
def test_the_prescaler_and_the_pll_of_timer1(pll, clock_select, period):
    """A PWM of 50 %: its period in CPU cycles at 8 MHz, with the timer from the CPU or from 64 or 32 MHz."""
    top = 255
    core = boot("ATtiny85", *out((DDRB, 2), (PLLCSR, pll), (OCR1C, top), (OCR1A, 127), (TCCR1, 0x60 | clock_select)))
    core.run_until(40 * period + 100)
    track = [cycle for cycle, value in edges(core, core.take_events(), "PB1")[3:] if value]
    assert (track[-1] - track[0]) / (len(track) - 1) == pytest.approx(period, rel=0.001)
    assert core.mem[PLLCSR] & 1 == bool(pll & 2)                   # in lock


def test_the_counter_of_timer1_and_its_averaged_pwm():
    core = boot("ATtiny85", *out((PLLCSR, 6), (DDRB, 2), (OCR1C, 255), (OCR1A, 63), (TCCR1, 0x61)))
    core.average_above = 2000.0
    core.run_until(5000)
    assert core.averaged == {1: 0.25}
    first = core.io_read(TCNT1)
    core.now += 1
    assert core.io_read(TCNT1) == first + 8 & 255                   # eight ticks of 64 MHz in a cycle of 8 MHz


def test_the_overflow_of_timer1_interrupts_at_the_top_of_ocr1c():
    program = [("RJMP", 0x20), 4, ("RJMP", 0x40), 0x20, *out((OCR1C, 99), (0x59, 0x04), (TCCR1, 0xC1)), ("SEI",), "wait:",
               ("RJMP", "wait"), 0x40, ("INC", 20), ("RETI",)]
    core = boot("ATtiny85", *program)
    core.run_until(100 * 50 + 60)
    assert core.mem[20] == 50


# ------------------------------------------------------------------- the parts
USI = {"ATtiny85": (K.ATTINY85, "PB0", "PB1", "PB2", "PB3"), "ATtiny84": (K.ATTINY84, "PA6", "PA5", "PA4", "PA3"),
       "ATtiny4313": (K.ATTINY2313, "PB5", "PB6", "PB7", "PB4")}


@live
@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("chip", USI)
def test_the_usi_drives_an_i2c_and_an_spi_part(chip, fast):
    kind, di, do, clock, select = USI[chip]
    b = Bench()
    b.supply(5)
    part = b.part(kind, {"VCC": "VCC", "GND": "GND", di: "SDA", do: "DO", clock: "SCL", select: "CS"},
                  firmware=str(FIXTURES / f"usi_bus_{chip.lower()}.hex"), chip=chip)
    for net in ("SDA", "SCL", "CS"):
        b.resistor("VCC", net, "4.7k")
    b.part(K.PCF8574, {"VCC": "VCC", "GND": "GND", "SCL": "SCL", "SDA": "SDA", "P0": "GND"}, address="0x27")
    b.resistor("VCC", "HALF", "10k")
    b.resistor("HALF", "GND", "10k")
    b.part(K.MCP3008, {"VCC": "VCC", "VREF": "VCC", "GND": "GND", "CLK": "SCL", "DOUT": "SDA", "DIN": "DO", "CS": "CS", "CH0": "HALF"})
    with b.session(only_connected=fast) as s:
        core = s.cores[part]
        for _ in range(6):
            s.advance(0.5e-3)
        result = core.cpu.mem[core.cpu.ram_start:core.cpu.ram_start + 16]
        assert result[15] == 0xA5
        assert list(result[:3]) == [1, 0xA4, 0]             # acknowledged; P0 is held low; nobody at 0x50
        assert (result[3], result[4]) == (result[5], result[6]) == (2, 0)          # 512 of 1024, both ways of shifting
        assert not core.messages()


@live
def test_a_snapshot_of_a_tiny_keeps_the_usi_and_timer1():
    b = Bench()
    b.supply(5)
    part = b.part(K.ATTINY85, {"VCC": "VCC", "GND": "GND"}, firmware=str(FIXTURES / "chip_check_attiny85.hex"))
    with b.session(only_connected=False) as s:
        core = s.cores[part]
        s.advance(2e-3)
        saved = core.snapshot()
        s.advance(2e-3)
        first = bytes(core.cpu.mem), core.cpu.cycles
        core.restore(saved)
        core.cpu.run_until(first[1])
        assert core.cpu.cycles == first[1]


def test_a_pwm_on_a_pin_that_two_timers_share():
    """PB7 of the ATmega2560 (pin 13 of the Arduino Mega) is OC0A and OC1C: analogWrite uses the first alone."""
    core = boot("ATmega2560", *out((0x24, 0x80), (0x47, 63), (0x44, 0x83), (0x45, 1)), clock=16e6)
    core.run_until(20_000)
    track = edges(core, core.take_events(), "PB7")[2:]
    widths = [(b[0] - a[0], a[1]) for a, b in zip(track, track[1:])]
    assert widths.count((64, 1)) > 70 and widths.count((192, 0)) > 70


# --------------------------------------------------------------- the debuggers
def test_source_level_debugging_of_an_attiny85():
    path = FIXTURES / "tiny_debug.elf"
    source = path.with_suffix(".c").read_text(encoding="utf-8").splitlines()
    line = lambda text: next(n for n, row in enumerate(source, 1) if text in row)      # noqa: E731
    core = AvrCore(8e6, "ATtiny85")
    core.load_file(path)
    debug = CoreDebugger(AvrView(core), Program(path))

    def go() -> dict:
        core.run_until(core.cycles + 100_000)
        assert core.stopped
        debug.take_stop()
        return debug.state()

    debug.set_breakpoints([("tiny_debug.c", line("sum += value;"))])
    state = go()
    assert [name for name, _file, _line in state["stack"]] == ["twice", "main"]
    values = {name: text for _scope, name, _type, text in state["variables"]}
    assert values["sum"] == values["value"]
    debug.set_breakpoints([])
    debug.start_step("out")
    assert go()["function"] == "main"
    debug.set_breakpoints([("tiny_debug.c", line("++ticks;"))])
    state = go()
    assert [name for name, _file, _line in state["stack"]] == ["__vector_10", "main"]


@live
def test_gdb_reads_a_counter_of_a_tiny_at_its_own_address():
    b = Bench()
    b.supply(5)
    part = b.part(K.ATTINY85, {"VCC": "VCC", "GND": "GND"}, firmware=str(FIXTURES / "tiny_debug.elf"))
    with b.session() as s:
        s.advance(1e-3)
        target, cpu = make_target(s, part), s.cores[part].cpu
        cpu.now = cpu.cycles
        assert target.read_memory(0x800052, 1)[0] == cpu.timers[0].read(cpu.cycles)    # TCNT0 of the ATtiny85
        assert target.read_memory(0x80005D, 2) == bytes((cpu.sp & 0xFF, cpu.sp >> 8))


@live
@pytest.mark.parametrize("make, sent", [(mega8_voltmeter, b"U = 3.29 V"), (u4_fade, b"fade 00"), (tiny85_fade, b"")])
def test_the_samples_run(make, sent):
    with LiveSession(make(), ".") as s:
        core = s.cores["U1"]
        for _ in range(12):
            s.advance(10e-3)
        assert sent in bytes(core.uart_out) and not core.messages()
        if not sent:                                        # the duty cycle of the LED rises
            assert core.cpu.mem[0x49] > 20
