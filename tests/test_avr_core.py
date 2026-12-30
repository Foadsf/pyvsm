"""The built-in ATmega328P: instructions against simavr, both engines against each other, peripherals against the datasheet."""
from __future__ import annotations

import json
import random
import struct
import zlib
from pathlib import Path

import pytest
from avr_asm import assemble, intel_hex
from avr_random import random_program

from pyvsm.silicon.avr_core import DRIVE_HIGH, DRIVE_LOW, FLOATING, PIN_NAMES, PULL_UP, SP, AVRError, AvrCore, load_image

REFERENCE = Path(__file__).parent / "fixtures/avr/simavr_reference.json"
EXAMPLES = Path(__file__).parents[1] / "pyvsm/mcu/examples/ATMEGA328P"
RECORD = struct.Struct("<IIBxH32s")
MAIN = 0x40                                             # word address behind the interrupt vectors
VECTOR = {"INT0": 1, "INT1": 2, "PCINT0": 3, "WDT": 6, "T2_COMPA": 7, "T1_CAPT": 10, "T1_COMPA": 11, "T0_COMPA": 14, "T0_OVF": 16,
          "RX": 18, "UDRE": 19, "TX": 20, "ADC": 21, "EE": 22}


def boot(*program, clock: float = 16e6, translate: bool = True, **handlers) -> AvrCore:
    """A core with this program at MAIN; handlers are lists of instructions by vector name."""
    code: list = [("RJMP", "main")]
    for name in sorted(handlers, key=VECTOR.get):
        code += [2 * VECTOR[name], ("JMP", name)]
    code += [MAIN, "main:", *program]
    for name, body in handlers.items():
        code += [f"{name}:", *body, ("RETI",)]
    core = AvrCore(clock)
    core.translate = translate
    core.load_flash(assemble(*code))
    return core


def store(*pairs) -> list:
    """Write constants to registers, through r16."""
    return [item for address, value in pairs for item in (("LDI", 16, value), ("STS", address, 16))]


def edges(core: AvrCore, pin: str) -> list[tuple[int, int]]:
    index = PIN_NAMES.index(pin)
    return [(cycle, code) for cycle, at, code in core.take_events() if at == index]


FOREVER = ("forever:", ("RJMP", "forever"))


# ------------------------------------------------------------------ instructions
def checksum(core: AvrCore, cycles: int) -> tuple[int, int]:
    count = crc = 0
    while core.cycles < cycles:
        crc = zlib.crc32(RECORD.pack(2 * core.pc, core.cycles, core.sreg, core.sp, bytes(core.mem[:32])), crc)
        core.step()
        count += 1
    return count, crc


@pytest.mark.parametrize("program", json.loads(REFERENCE.read_text())["programs"], ids=lambda p: f"{p['crc32']:08x}")
def test_every_instruction_gives_the_state_and_the_cycle_of_simavr(program):
    core = AvrCore(chip=program["chip"])
    core.load_flash(bytes.fromhex(program["code"]))
    core.flags[3] = core.ram_end        # as simavr starts; the ATmega8, 16 and 32 start at 0 until the program sets it
    assert checksum(core, program["cycles"]) == (program["instructions"], program["crc32"])
    assert bytes(core.mem[:32]).hex() == program["registers"]
    assert zlib.crc32(bytes(core.mem[core.ram_start:])) == program["sram_crc32"]


def test_the_comparison_with_simavr_notices_a_wrong_flag(monkeypatch):
    monkeypatch.setattr(AvrCore, "op_SBC", lambda self, d, r: self.mem.__setitem__(
        d, self._subtract(self.mem[d], self.mem[r], 0, True)))      # without the carry
    program = json.loads(REFERENCE.read_text())["programs"][0]
    core = AvrCore()
    core.load_flash(bytes.fromhex(program["code"]))
    assert checksum(core, program["cycles"])[1] != program["crc32"]


@pytest.mark.parametrize("seed", [*range(10), 80])
def test_translated_code_equals_the_interpreter(seed):
    code, cores = random_program(seed), []
    for translate in (False, True):
        core = AvrCore()
        core.translate, core.native, core.hot = translate, False, 2
        core.load_flash(code)
        cores.append(core)
    slow, fast = cores
    pieces, at = random.Random(seed), 0
    for _ in range(25):
        at += pieces.choice((1, 7, 100, 1000, 5000, 20000))
        slow.run_until(at)
        fast.run_until(at)
        assert (fast.cycles, fast.registers()) == (slow.cycles, slow.registers())
        assert fast.mem == slow.mem
    assert sum(block is not None for block in fast.blocks.values()) > 5 and not slow.blocks


@pytest.mark.parametrize("firmware", ["normal/avr_feedback.elf", "inverted/avr_feedback.hex", "uno_io/uno_io.elf", "cha102_hmi/cha102_controller.hex",
                                      "chc102_hmi/chc102_controller.elf", "firmata/StandardFirmata.hex"])
def test_both_engines_run_the_examples_alike(firmware):
    results = []
    for translate in (False, True):
        core = AvrCore()
        core.translate, core.native = translate, False
        core.load_file(EXAMPLES / firmware)
        core.set_analog([2.5] * 6, 5.0)
        core.set_input("D", 4)
        for ms in range(1, 13):
            core.run_until(ms * 16000)
        results.append((core.take_events(), bytes(core.uart_tx), core.registers(), bytes(core.mem), core.interrupt_count))
    assert results[0] == results[1]


CYCLES = [(1, ("ADD", 1, 2)), (1, ("LDI", 16, 1)), (1, ("MOVW", 2, 4)), (1, ("COM", 1)), (1, ("IN", 1, 0x25)), (1, ("OUT", 0x2A, 1)),
          (1, ("BST", 1, 1)), (1, ("LSR", 1)), (1, ("NOP",)), (1, ("WDR",)), (1, ("SEI",)), (2, ("ADIW", 24, 1)), (2, ("SBIW", 24, 1)),
          (2, ("MUL", 1, 2)), (2, ("MULS", 16, 17)), (2, ("FMULSU", 16, 17)), (2, ("SBI", 0x25, 1)), (2, ("CBI", 0x25, 1)),
          (2, ("LD", 1, "X")), (2, ("LD", 1, "X+")), (2, ("LD", 1, "-X")), (2, ("LDD", 1, "Y", 3)), (2, ("ST", "X", 1)), (2, ("STD", "Z", 3, 1)),
          (2, ("LDS", 1, 0x100)), (2, ("STS", 0x100, 1)), (2, ("PUSH", 1)), (2, ("POP", 1)), (3, ("LPM", 1)), (3, ("LPM Z+", 1)), (3, ("LPM0",)),
          (2, ("RJMP", MAIN + 5)), (3, ("JMP", MAIN + 5)), (2, ("IJMP",)), (3, ("RCALL", MAIN + 5)), (4, ("CALL", MAIN + 5)), (3, ("ICALL",)),
          (4, ("RET",)), (4, ("RETI",)), (1, ("BRCS", MAIN + 5)), (2, ("BRCC", MAIN + 5)), (1, ("CPSE", 1, 16)), (2, ("CPSE", 1, 2)),
          (2, ("SBRC", 1, 0)), (1, ("SBRS", 1, 0)), (2, ("SBIC", 0x25, 0)), (1, ("SBIS", 0x25, 0))]


@pytest.mark.parametrize("cycles,instruction", CYCLES, ids=lambda value: " ".join(map(str, value)) if isinstance(value, tuple) else None)
def test_cycles_of_the_datasheet(cycles, instruction):
    core = boot(instruction, *[("NOP",)] * 8)
    core.step()                                         # the jump to MAIN
    core.mem[16] = core.mem[27] = core.mem[29] = core.mem[31] = 1
    core.flags[SP] = 0x8F0
    assert core.step() == cycles


def test_flags_of_a_wide_comparison():
    # 0x0100 against 0x0100 and 0x0200: Z survives the second instruction only if it was set before
    for low, high, zero, carry in ((0, 1, 1, 0), (0, 2, 0, 1), (1, 1, 0, 1)):
        core = boot(("LDI", 16, 0), ("LDI", 17, 1), ("LDI", 18, low), ("LDI", 19, high), ("CP", 16, 18), ("CPC", 17, 19), *FOREVER)
        core.run_until(8)
        assert (core.sreg >> 1 & 1, core.sreg & 1) == (zero, carry)


def test_a_skip_over_a_long_instruction_takes_three_cycles():
    core = boot(("SBRC", 1, 0), ("LDS", 2, 0x100), ("NOP",))
    core.step()
    assert core.step() == 3 and core.pc == MAIN + 3


# ------------------------------------------------------------------------ timers
def test_ctc_toggles_the_pin_with_the_period_of_the_datasheet():
    # Timer 1, CTC with OCR1A = 999, prescaler 8, toggle OC1A: a change every 8 * 1000 cycles
    core = boot(("SBI", 0x24, 1), *store((0x89, 999 >> 8), (0x88, 999 & 255), (0x80, 0x40), (0x81, 0x0A)), *FOREVER)
    core.run_until(100_000)
    cycles = [cycle for cycle, _ in edges(core, "PB1")][1:]
    assert len(cycles) == 12 and {b - a for a, b in zip(cycles, cycles[1:])} == {8000}


@pytest.mark.parametrize("compare", [0, 63, 128, 254])
def test_fast_pwm_has_the_duty_cycle_of_the_datasheet(compare):
    # Timer 0, fast PWM on OC0A = PD6 without prescaler: period 256, high for OCR0A + 1 cycles
    core = boot(("SBI", 0x2A, 6), *store((0x47, compare), (0x44, 0x83), (0x45, 1)), *FOREVER)
    core.run_until(20_000)
    seen = edges(core, "PD6")[-21:]
    rising = [cycle for cycle, code in seen if code == DRIVE_HIGH]
    assert {b - a for a, b in zip(rising, rising[1:])} == {256}
    assert {b[0] - a[0] for a, b in zip(seen, seen[1:]) if a[1] == DRIVE_HIGH} == {compare + 1}


def test_phase_correct_pwm_is_symmetric():
    # Timer 2, phase correct on OC2A = PB3: period 510, high for 2 * OCR2A
    core = boot(("SBI", 0x24, 3), *store((0xB3, 100), (0xB0, 0x81), (0xB1, 1)), *FOREVER)
    core.run_until(20_000)
    seen = edges(core, "PB3")[-21:]
    rising = [cycle for cycle, code in seen if code == DRIVE_HIGH]
    assert {b - a for a, b in zip(rising, rising[1:])} == {510}
    assert {b[0] - a[0] for a, b in zip(seen, seen[1:]) if a[1] == DRIVE_HIGH} == {200}


def test_the_averaged_pwm_keeps_the_duty_cycle():
    program = (("SBI", 0x2A, 6), *store((0x47, 63), (0x44, 0x83), (0x45, 1)), *FOREVER)
    core = boot(*program)
    core.average_above = 2000.0
    core.run_until(20_000)
    seen = edges(core, "PD6")
    assert len(seen) < 4 and seen[-1][1] == pytest.approx(64 / 256)
    slow = boot(*program[:1], *store((0x47, 63), (0x44, 0x83), (0x45, 5)), *FOREVER)      # 61 Hz stays exact
    slow.average_above = 2000.0
    slow.run_until(600_000)
    assert {code for _, code in edges(slow, "PD6")} == {DRIVE_LOW, DRIVE_HIGH}


@pytest.mark.parametrize("translate", [False, True])
def test_overflow_interrupts_come_at_the_right_rate(translate):
    core = boot(*store((0x45, 3), (0x6E, 1)), ("SEI",), *FOREVER, translate=translate, T0_OVF=[("INC", 20)])
    core.run_until(64 * 256 * 10 + 200)
    assert core.mem[20] == 10 and core.interrupt_count == 10


def test_the_counter_can_be_read_while_it_runs():
    core = boot(*store((0x81, 1)), ("LDS", 2, 0x84), ("LDS", 3, 0x85), ("LDS", 4, 0x84), ("LDS", 5, 0x85), *FOREVER)
    core.run_until(100)
    assert (core.mem[4] | core.mem[5] << 8) - (core.mem[2] | core.mem[3] << 8) == 4      # two instructions of two cycles


def test_input_capture_and_external_clock():
    core = boot(*store((0x81, 0x41), (0x45, 7)), *FOREVER)              # capture on a rising edge; T0 counts edges of PD4
    core.run_until(1000)
    for k in range(5):
        core.set_input("D", 0x10)
        core.run_until(1000 * k + 1500)
        core.set_input("D", 0)
        core.run_until(1000 * k + 2000)
    before = core.cycles
    core.set_input("B", 1)
    core.run_until(before + 500)
    counter = core.timers[1].read(core.cycles)
    assert core.mem[0x36] & 0x20
    assert counter - (core.mem[0x86] | core.mem[0x87] << 8) == pytest.approx(500, abs=4)
    assert core.timers[0].read(core.cycles) == 5


# -------------------------------------------------------------------------- USART
def test_uart_waveform_and_reception():
    # 38400 baud at 16 MHz: UBRR = 25, a bit takes 16 * 26 = 416 cycles
    echo = [("LDS", 20, 0xC6), ("STS", 0xC6, 20)]
    core = boot(*store((0xC4, 25), (0xC2, 6), (0xC1, 0x98)), ("SEI",), *FOREVER, RX=echo)
    core.run_until(2000)
    core.take_events()
    sent = core.cycles
    core.send_uart(b"\x55\xA0")
    core.run_until(sent + 2 * 4160 + 6000)
    assert bytes(core.uart_tx) == b"\x55\xA0"
    seen = edges(core, "PD1")
    start = seen[0][0]
    assert sent + 9 * 416 < start < sent + 10 * 416 + 100
    level, frame = {DRIVE_HIGH: 1, DRIVE_LOW: 0}, []
    for bit in range(10):
        middle = start + 416 * bit + 208
        frame.append(level[[code for cycle, code in seen if cycle <= middle][-1]])
    assert frame == [0, *(0x55 >> k & 1 for k in range(8)), 1]
    assert {(cycle - start) % 416 for cycle, _ in seen[:10]} == {0}


def test_uart_format_and_empty_register_interrupt():
    # 7 data bits, even parity, two stop bits: 11 bits per frame, double speed
    text = [("LPM Z+", 20), ("AND", 20, 20), ("BREQ", "done"), ("STS", 0xC6, 20), ("RETI",), "done:",
            ("LDI", 16, 0x08), ("STS", 0xC1, 16)]
    message = boot(("LDI", 30, 0x90 * 2 & 255), ("LDI", 31, 0x90 * 2 >> 8), *store((0xC0, 2), (0xC4, 99), (0xC2, 0x2C), (0xC1, 0x28)), ("SEI",),
                   *FOREVER, UDRE=text)
    image = bytearray(message.flash)
    image[0x120:0x124] = b"Abc\0"
    message.load_flash(bytes(image))
    message.run_until(60_000)
    assert bytes(message.uart_tx) == b"Abc"
    falls = [cycle for cycle, code in edges(message, "PD1") if code == DRIVE_LOW]
    # 'A' = 1000001 has the even parity 0: start, 1, 0 0 0 0 0, 1, 0, stop, stop, and the next start
    assert [(cycle - falls[0]) / 800 for cycle in falls[:4]] == [0, 2, 8, 11]


# ---------------------------------------------------------------------------- ADC
def test_adc_result_and_duration():
    # prescaler 128: the first conversion takes 25 ADC clocks, the next 13
    wait = lambda n: (f"wait{n}:", ("LDS", 20, 0x7A), ("SBRC", 20, 6), ("RJMP", f"wait{n}"))      # noqa: E731
    core = boot(*store((0x7C, 0x42), (0x7A, 0xC7)), *wait(1), ("LDS", 2, 0x78), ("LDS", 3, 0x79), ("SBI", 0x25, 0),
                *store((0x7A, 0xC7)), *wait(2), ("CBI", 0x25, 0), *FOREVER)
    core.set_analog([0, 0, 1.25, 0, 0, 0], 5.0)
    core.mem[0x24] = 1
    core.run_until(10_000)
    core.synchronised()
    core.run_until(10_000)
    assert core.mem[2] | core.mem[3] << 8 == 256
    first, second = [cycle for cycle, _ in edges(core, "PB0") if cycle > 20]
    assert first == pytest.approx(25 * 128, abs=160)
    assert second - first == pytest.approx(13 * 128, abs=160)


def test_adc_auto_trigger_and_left_adjust():
    core = boot(*store((0x7C, 0x60), (0x7A, 0xEC)), ("SEI",), *FOREVER, ADC=[("INC", 21), ("LDS", 22, 0x79)])
    core.set_analog([2.5, 0, 0, 0, 0, 0], 5.0)
    core.run_until(16 * (25 + 13 * 9) + 200)
    assert core.mem[21] == 10 and core.mem[22] == 0x80


# -------------------------------------------------------- pins and their interrupts
def test_port_pins_and_pull_ups():
    core = boot(*store((0x24, 1), (0x25, 3)), ("SBI", 0x23, 0), *FOREVER)
    core.run_until(50)
    state = dict(zip(PIN_NAMES, core.pin_codes))
    assert (state["PB0"], state["PB1"], state["PB2"]) == (DRIVE_LOW, PULL_UP, FLOATING)     # a one to PINB toggles


@pytest.mark.parametrize("sense,low_to_high,high_to_low", [(1, 1, 1), (2, 0, 1), (3, 1, 0)])
def test_external_interrupt_edges(sense, low_to_high, high_to_low):
    core = boot(*store((0x69, sense), (0x3D, 1)), ("SEI",), *FOREVER, INT0=[("INC", 20)])
    core.run_until(100)
    core.set_input("D", 4)
    core.run_until(200)
    assert core.mem[20] == low_to_high
    core.set_input("D", 0)
    core.run_until(300)
    assert core.mem[20] == low_to_high + high_to_low


def test_pin_change_interrupt_and_its_mask():
    core = boot(*store((0x68, 1), (0x6B, 2)), ("SEI",), *FOREVER, PCINT0=[("INC", 20)])
    for k, value in enumerate((1, 3, 2, 0), 1):         # only the two changes of PB1 count
        core.run_until(100 * k)
        core.set_input("B", value)
    core.run_until(500)
    assert core.mem[20] == 2


def test_interrupt_response_and_priority():
    core = boot(*store((0x69, 0x0F), (0x3D, 3)), ("SEI",), *FOREVER, INT0=[("MOV", 21, 20), ("INC", 20)], INT1=[("MOV", 22, 20), ("INC", 20)])
    core.run_until(100)
    core.set_input("D", 0x0C)
    core.step()
    assert core.pc == 2 * VECTOR["INT0"]
    begin = core.cycles
    core.run_until(200)
    assert (core.mem[21], core.mem[22]) == (0, 1)
    assert core.sreg & 0x80 and core.sp == 0x8FF and begin <= 108


# ------------------------------------------------------- EEPROM, sleep and watchdog
def test_eeprom_write_takes_its_time_and_survives_a_reset():
    core = boot(*store((0x41, 5), (0x40, 0xA7)), ("SBI", 0x3F, 2), ("SBI", 0x3F, 1), "busy:", ("SBIC", 0x3F, 1), ("RJMP", "busy"),
                ("SBI", 0x25, 0), *store((0x40, 0)), ("SBI", 0x3F, 0), ("IN", 20, 0x40), *FOREVER)
    core.mem[0x24] = 1
    core.run_until(100_000)
    assert core.eeprom[5] == 0xA7 and core.mem[20] == 0xA7
    done = [cycle for cycle, code in edges(core, "PB0") if cycle > 100][0]
    assert done / 16e6 == pytest.approx(3.4e-3, rel=0.05)
    core.reset()
    assert core.eeprom[5] == 0xA7


def test_eeprom_needs_the_master_enable():
    core = boot(*store((0x40, 0xA7)), ("SBI", 0x3F, 1), *FOREVER)
    core.run_until(100_000)
    assert core.eeprom[0] == 0xFF


def test_sleep_ends_with_an_interrupt():
    core = boot(*store((0x69, 0), (0x3D, 1), (0x53, 5)), ("SEI",), ("SLEEP",), ("INC", 21), *FOREVER, INT0=store((0x3D, 0)))
    core.set_input("D", 4)
    core.run_until(50_000)
    assert core.sleeping and core.mem[21] == 0          # power down
    core.set_input("D", 0)                              # a low level wakes it up
    core.run_until(50_000 + 16_000)
    assert core.mem[21] == 0                            # the crystal oscillator needs 16384 cycles to start
    core.run_until(50_000 + 16_500)
    assert not core.sleeping and core.mem[21] == 1


def test_timer_wakes_the_cpu_from_idle_but_not_from_power_down():
    for mode, count in ((1, 3), (5, 0)):
        core = boot(*store((0x45, 3), (0x6E, 1), (0x53, mode)), ("SEI",), "again:", ("SLEEP",), ("INC", 21), ("RJMP", "again"), T0_OVF=[("NOP",)])
        core.run_until(3 * 16384 + 200)
        assert core.mem[21] == count


def test_watchdog_reset_and_interrupt():
    arm = lambda value: [*store((0x60, 0x18)), *store((0x60, value))]       # noqa: E731
    core = boot(("INC", 20), *arm(0x08), *FOREVER)
    core.run_until(int(16e6 * 0.040))                   # 16 ms each
    assert core.watchdog_resets == 2 and core.mem[0x54] & 8 and core.mem[20] == 3
    core = boot(*arm(0x40), ("SEI",), *FOREVER, WDT=[("INC", 20)])
    core.run_until(int(16e6 * 0.040))
    assert core.watchdog_resets == 0 and core.mem[20] == 2
    core = boot(*arm(0x08), "serve:", ("WDR",), ("RJMP", "serve"))
    core.run_until(int(16e6 * 0.040))
    assert core.watchdog_resets == 0


def test_reset_pin_stops_the_cpu():
    core = boot(("INC", 20), ("SBI", 0x24, 0), ("SBI", 0x25, 0), *FOREVER)
    core.run_until(100)
    core.hold_reset(True)
    core.run_until(1000)
    assert core.pin_codes[PIN_NAMES.index("PB0")] == FLOATING and core.pc == 0
    core.hold_reset(False)
    core.run_until(1100)
    assert core.pin_codes[PIN_NAMES.index("PB0")] == DRIVE_HIGH


def test_comparator_and_spi_output():
    core = boot(*store((0x50, 0)), "wait:", ("IN", 20, 0x50), ("SBRS", 20, 5), ("RJMP", "wait"), ("LDI", 21, 1), *FOREVER)
    core.run_until(200)
    assert core.mem[21] == 0
    core.set_comparator(True)
    core.run_until(300)
    assert core.mem[21] == 1
    core = boot(*store((0x24, 0x2C), (0x4C, 0x50), (0x4E, 0xA5)), *FOREVER)      # clock / 4, most significant bit first
    core.run_until(200)
    events, data, level = core.take_events(), [], 0
    for _, pin, code in events:
        if PIN_NAMES[pin] == "PB3":
            level = int(code == DRIVE_HIGH)
        elif PIN_NAMES[pin] == "PB5" and code == DRIVE_HIGH:
            data.append(level)
    assert data == [1, 0, 1, 0, 0, 1, 0, 1] and core.mem[0x4D] & 0x80


# ----------------------------------------------------------- control from outside
def test_the_core_waits_when_an_input_is_read_after_an_output_changed():
    core = boot(("SBI", 0x24, 0), ("SBI", 0x25, 0), ("NOP",), ("IN", 20, 0x23), *FOREVER)
    core.lockstep = True
    reached = core.run_until(1000)
    assert reached < 20 and core.mem[20] == 0           # the circuit has to answer first
    core.take_events()
    core.set_input("B", 0x81)
    core.synchronised()
    assert core.run_until(1000) == 1000 and core.mem[20] == 0x81


@pytest.mark.parametrize("translate", [False, True])
def test_breakpoints(translate):
    core = boot("loop:", ("INC", 20), ("NOP",), "here:", ("INC", 21), ("RJMP", "loop"), translate=translate)
    core.run_until(5000)                                # hot by now
    core.set_breakpoints([2 * (MAIN + 2)])
    for _ in range(3):
        core.run_until(100_000)
        assert core.stopped_at == 2 * (MAIN + 2) and core.registers()["PC"] == core.stopped_at
        assert core.mem[20] == (core.mem[21] + 1) & 255
    core.set_breakpoints([])
    assert core.run_until(100_000) >= 100_000 and core.stopped_at is None


def test_a_delay_is_skipped_also_when_it_was_interrupted_midway():
    """An exchange with the circuit ends at any instruction of `_delay_ms`; the rest must not run pass by pass."""
    program = ("loop:", ("INC", 20), ("LDI", 24, 0xFF), ("LDI", 25, 0xF9), ("LDI", 18, 1), "wait:", ("SUBI", 24, 1), ("SBCI", 25, 0), ("SBCI", 18, 0),
               ("BRNE", "wait"), ("RJMP", "loop"))
    states = []
    for translate in (True, False):
        core = boot(*program, translate=translate)
        core.native, core.hot = False, 2
        for step in range(400):
            core.run_until(core.cycles + 4001 + step % 7)
        states.append((core.cycles, core.pc, bytes(core.mem[:32]), core.sreg))
        if translate:
            head = MAIN + 4
            assert core.blocks.get(head) and not any(core.blocks.get(head + k) for k in (1, 2, 3))
    assert states[0] == states[1]


def test_illegal_instruction_names_the_place():
    core = boot(("NOP",), b"\xFF\xFF")
    with pytest.raises(AVRError, match="0xFFFF at 0x0082"):
        core.run_until(100)


# ------------------------------------------------------------------ firmware files
def test_hex_and_elf_of_one_program_give_the_same_image():
    folder = EXAMPLES / "cha102_hmi"
    assert load_image(folder / "cha102_controller.hex")[0] == load_image(folder / "cha102_controller.elf")[0]


def test_firmware_errors(tmp_path):
    def attempt(name: str, data: bytes):
        path = tmp_path / name
        path.write_bytes(data)
        with pytest.raises(AVRError) as error:
            load_image(path)
        return str(error.value)

    good = intel_hex(assemble(("NOP",), ("RJMP", 0)))
    assert load_image(_file(tmp_path / "good.hex", good.encode()))[0][:4] == assemble(("NOP",), ("RJMP", 0))
    attempt("sum.hex", good.replace("CF", "CE", 1).encode())
    attempt("text.hex", b"hello\n")
    attempt("end.hex", good.replace(":00000001FF", "").encode())
    attempt("empty.hex", b"")
    elf = bytearray((EXAMPLES / "uno_io/uno_io.elf").read_bytes())
    attempt("cut.elf", bytes(elf[:300]))
    elf[18] = 40                                        # ARM
    attempt("arm.elf", bytes(elf))
    attempt("big.hex", b":0480000000000000" + b"7C\n:00000001FF\n")


def _file(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path
