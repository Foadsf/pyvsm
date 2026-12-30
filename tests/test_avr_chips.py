"""The megaAVR chips besides the ATmega328P: what they have more of, and their parts in a circuit."""
from __future__ import annotations

from pathlib import Path
import re

import pytest
from avr_asm import assemble, intel_hex
from board import Bench

from pyvsm.debug.gdb_targets import _AVR
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.cores import make_core
from pyvsm.mcu.common import MCUError
from pyvsm.model import CircuitGraph, ComponentKind as K, chip_name, create_component
from pyvsm.model.catalog import chip_part
from pyvsm.netlist import NetlistCompiler
from pyvsm.silicon.avr_chips import CHIPS
from pyvsm.silicon.avr_core import DRIVE_HIGH, DRIVE_LOW, AVRError, AvrCore, load_image

FIXTURES = Path(__file__).parent / "fixtures/avr"
MAIN = 0x80                                             # word address behind the vectors of every chip
live = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def store(*pairs) -> list:
    return [item for address, value in pairs for item in (("LDI", 16, value), ("STS", address, 16))]


def boot(chip: str, *program) -> AvrCore:
    core = AvrCore(16e6, chip)
    core.load_flash(assemble(("RJMP", MAIN), MAIN, *program, "forever:", ("RJMP", "forever")))
    return core


# ------------------------------------------------------------------ the chips
@pytest.mark.parametrize("translate", [True, False])
@pytest.mark.parametrize("chip", ["ATmega1284P", "ATmega2560"])
def test_timers_usarts_interrupts_and_far_memory(chip, translate):
    """`scripts/compare_simavr.py --check-chips` compares the same program with simavr, instruction by instruction."""
    core = AvrCore(16e6, chip)
    core.translate = translate
    core.load_file(FIXTURES / f"mega_check_{chip.lower()}.hex")
    core.run_until(400_000)
    found: dict[str, list[int]] = {}
    for name, value in re.findall(r"([^0-9a-f\s]|[cef](?=[0-9a-f]))([0-9a-f]+) ", bytes(core.sent[0]).decode()):
        found.setdefault(name, []).append(int(value, 16))
    large = chip == "ATmega2560"
    assert found["e"] == [0x5A] and found["r"] == [core.chip.ram_end]
    assert found["s"] == [5, 5, 5] if large else [5, 0, 0]
    assert [bytes(s) for s in core.sent[1:]] == [b"ABCDE"] * (3 if large else 1)
    pins = found["p"]                                   # external interrupts 0..7, pin change interrupts 0..3
    assert pins == ([0, 0, 12, 0, 0, 6, 0, 6, 12, 0, 12, 0] if large else [0, 0, 12, 0, 0, 0, 0, 0, 0, 12, 12, 0])
    compares = [found["c"][k:k + 3] for k in range(0, 18, 3)]
    end = 1501 * compares[1][0]                         # cycles until the timers were stopped
    for count, period in ((compares[0][0], 800), (compares[0][1], 800), (compares[3][0], 2101)):
        assert abs(count - end / period) <= 2
    if large:
        assert abs(compares[4][0] - end / 8000) <= 1 and abs(compares[4][2] - end / 8000) <= 1
        assert abs(compares[5][1] - end / 65536) <= 1
        total = 0
        for byte in b"far table\0":
            total = total * 31 + byte & 0xFFFFFFFF
        assert total in found["f"] and int(re.search(rb" g([0-9a-f]+) ", core.sent[0])[1], 16) == 3 * 1234 + 1


def test_both_engines_agree_to_the_cycle():
    results = []
    for translate in (True, False):
        core = AvrCore(16e6, "ATmega2560")
        core.translate = translate
        core.load_file(FIXTURES / "mega_check_atmega2560.hex")
        for end in (3, 50_001, 123_456, 300_000):
            core.run_until(end)
        results.append((core.take_events(), core.registers(), bytes(core.mem), core.interrupt_count, core.cycles))
    assert results[0] == results[1]


# Entries of the vector table in the datasheets, the reset vector included.
_VECTORS = {"ATtiny13": 10, "ATtiny25": 15, "ATtiny45": 15, "ATtiny85": 15, "ATtiny24": 17, "ATtiny44": 17, "ATtiny84": 17,
            "ATtiny2313": 19, "ATtiny4313": 21, "ATmega8": 19, "ATmega16": 21, "ATmega32": 21, "ATmega32U4": 43, "ATmega48": 26,
            "ATmega88": 26, "ATmega168": 26, "ATmega328": 26, "ATmega164": 31, "ATmega324": 31, "ATmega644": 31, "ATmega1284": 35,
            "ATmega640": 57, "ATmega1280": 57, "ATmega2560": 57}


@pytest.mark.parametrize("chip", CHIPS)
def test_every_chip_takes_each_of_its_vectors(chip):
    """A request bit leads to the vector the table of the datasheet gives, and the vectors do not overlap."""
    core = AvrCore(16e6, chip)
    names = core.chip.vectors.split()
    assert len(set(names)) == len(names) == _VECTORS[re.sub(r"(?<=\d)P$", "", chip)]
    seen = {number for first, *_, bits in core._requests for number in ([n for _, n in bits] or [first])}
    seen |= {entry[0] for entry in core._levelled}              # external interrupts that a level can trigger
    missing = ("_", "USB", "TIMER4") if chip == "ATmega32U4" else ("_",)
    absent = {k for name, k in core.chip.numbers.items() if name == "RESET" or name.startswith(missing)}
    assert seen == set(range(len(names))) - absent


def test_receivers_adc_channels_and_references_of_the_mega():
    core = boot("ATmega2560", *store((0x132, 0), (0x131, 0x10), (0x134, 1),              # USART3 receives at 500 kbaud
                                     (0x7B, 8), (0x7C, 0xC1), (0x7A, 0xC4)))              # channel 9 against 2.56 V
    core.set_analog([0.0] * 9 + [1.28] + [0.0] * 6, 5.0)
    core.mem[0x132] = 6
    core.run_until(200)
    core.mem[0x132] = 6                                 # 8 data bits
    core.send_uart(b"\x5A", 3)
    core.run_until(4000)
    assert core.mem[0x130] & 0x80 and core.mem[0x136] == 0x5A and not core.mem[0xC0] & 0x80
    assert core.mem[0x78] | core.mem[0x79] << 8 == 512


def test_an_output_shared_by_two_timers():
    """PB7 is OC0A and OC1C: with both connected the port bit chooses between AND and OR."""
    pin = CHIPS["ATmega2560"].pin_names.index("PB7")
    for port, wanted in ((0x00, DRIVE_LOW), (0x80, DRIVE_HIGH)):
        core = boot("ATmega2560", *store((0x25, port), (0x24, 0x80), (0x44, 0x80), (0x80, 0x0C)),
                    *store((0x82, 0x20)))                # timer 1 forces its output C high; that of timer 0 stays low
        core.run_until(100)
        assert core.timers[1].level[2] == 1 and core.timers[0].level[0] == 0
        assert core.pin_codes[pin] == wanted


def test_return_addresses_of_three_bytes_and_their_cycles():
    program = (("CALL", "sub"), "back:", ("RJMP", "forever"), "sub:", ("RET",))
    small, big = boot("ATmega1280", *program), boot("ATmega2560", *program)
    for core in (small, big):
        core.step()
        core.step()
    assert (small.cycles, big.cycles) == (2 + 4, 2 + 5)
    assert small.sp == 0x21FF - 2 and big.sp == 0x21FF - 3 and big.mem[0x21FD:0x2200] == bytes((0, 0, MAIN + 2))
    small.step()
    big.step()
    assert small.pc == big.pc == MAIN + 2 and (small.cycles, big.cycles) == (10, 12) and big.sp == 0x21FF


def test_files_that_do_not_fit(tmp_path):
    file = tmp_path / "large.hex"
    file.write_text(intel_hex(bytes(40_000)))
    assert len(load_image(file, CHIPS["ATmega644P"])[0]) == 65536
    with pytest.raises(AVRError, match="exceeds the 32768 bytes of flash of the ATmega328P"):
        load_image(file)


# ------------------------------------------------------------------- the parts
@pytest.mark.parametrize("text, kind, chip", [
    ("ATMEGA168PA-PU", K.ATMEGA328P, "ATmega168"), ("MCU_Microchip_ATmega:ATmega2560-16A", K.ATMEGA2560, "ATmega2560"),
    ("atmega1284p", K.ATMEGA1284P, "ATmega1284P"), ("ATmega328", K.ATMEGA328P, "ATmega328P"), ("ATmega640V", K.ATMEGA2560, "ATmega640"),
    ("AT89C52-24PI", K.AT89S52, "AT89C52"), ("AT89S51", K.AT89S52, "AT89S51"),
    ("ATTINY85-20PU", K.ATTINY85, "ATtiny85"), ("ATtiny13A", K.ATTINY85, "ATtiny13"), ("ATtiny84A-PU", K.ATTINY84, "ATtiny84"),
    ("attiny2313a", K.ATTINY2313, "ATtiny2313"), ("ATmega8A-PU", K.ATMEGA328P, "ATmega8"), ("ATMEGA32A-AU", K.ATMEGA1284P, "ATmega32"),
    ("ATmega32U4-AU", K.ATMEGA32U4, "ATmega32U4"), ("80C51", K.AT89S52, "AT89C51"), ("8052", K.AT89S52, "AT89C52")])
def test_part_names_of_other_programs(text, kind, chip):
    assert chip_part(text) == (kind, {"chip": chip})


def test_unknown_part_names():
    for name in ("ATMEGA32808", "ATMEGA16U2", "ATMEGA8535", "ATTINY816", "AT89C5131"):     # not simulated, though alike in name
        assert chip_part(name) is None, name


@pytest.mark.parametrize("kind", [K.ATMEGA1284P, K.ATMEGA2560, K.ATTINY85, K.ATTINY84, K.ATTINY2313, K.ATMEGA32U4])
def test_the_symbols_have_every_pin_once(kind):
    comp = create_component(kind, "U1", (0, 0))
    places = [pin.rel for pin in comp.pins]
    assert len(set(places)) == len(places)
    chip = CHIPS[chip_name(comp)]
    assert [p.name for p in comp.pins] == ["VCC", "GND", *([] if chip.reset else ["RESET"]), *chip.pin_names]
    circuit = CircuitGraph()
    circuit.add_component(kind, (20, 30))
    compiler = NetlistCompiler()
    assert "RU1_PB0" in compiler.to_spice(circuit, compiler.extract(circuit))


def test_simavr_is_only_for_the_atmega328p(tmp_path):
    comp = create_component(K.ATMEGA328P, "U1", (0, 0))
    comp.params.update(core="simavr", chip="ATmega168")
    with pytest.raises(MCUError, match="for the ATmega328P only"):
        make_core(comp, tmp_path)


def test_the_debugger_sees_a_program_counter_beyond_64_kilobytes():
    assert next(r for r in _AVR if r.name == "pc").bits == 32


@live
@pytest.mark.parametrize("fast", [True, False])
def test_a_mega_talks_to_an_atmega1284p(tmp_path, fast):
    """USART1 of one chip to USART0 of the other, which sends everything back; a low RESET stops it."""
    letters = [item for letter in b"Mega" for item in (("LDI", 17, letter), ("RCALL", "send"))]
    mega = assemble(("RJMP", MAIN), MAIN, *store((0xCC, 1), (0xC9, 8)), *letters, "end:", ("RJMP", "end"),
                    "send:", ("LDS", 16, 0xC8), ("SBRS", 16, 5), ("RJMP", "send"), ("STS", 0xCE, 17), ("RET",))
    echo = assemble(("RJMP", MAIN), MAIN, *store((0xC4, 1), (0xC1, 0x18)),
                    "loop:", ("LDS", 16, 0xC0), ("SBRS", 16, 7), ("RJMP", "loop"), ("LDS", 17, 0xC6), ("STS", 0xC6, 17), ("RJMP", "loop"))
    for name, code in (("mega", mega), ("echo", echo)):
        (tmp_path / f"{name}.hex").write_text(intel_hex(code))
    for reset, wanted in (("VCC", b"Mega"), ("GND", b"")):
        b = Bench()
        b.supply(5)
        b.part(K.ATMEGA2560, {"VCC": "VCC", "GND": "GND", "PD3": "LINE"}, firmware=str(tmp_path / "mega.hex"))
        other = b.part(K.ATMEGA1284P, {"VCC": "VCC", "GND": "GND", "RESET": reset, "PD0": "LINE", "PD1": "BACK"}, firmware=str(tmp_path / "echo.hex"))
        with b.session(only_connected=fast) as s:
            s.advance(1e-3)
            assert bytes(s.cores[other].uart_out) == wanted
            assert s.cores[other].label == "built-in ATmega1284P"


# ------------------------------------------------------------------ serial formats between controllers
def _start_stm32(cpu, control):
    cpu.usarts["USART1"].cr1, cpu.usarts["USART1"].brr = 0x200C | control, 1667


def _send_stm32(cpu, value):
    cpu._usart_send(cpu.usarts["USART1"], value)
    cpu._dirty = True


def _take_stm32(cpu):
    unit = cpu.usarts["USART1"]
    return unit.rxne, unit.dr, unit.wrong


def _start_msp430(cpu, control):
    cpu.mem[0x60:0x64] = bytes([control, 0x80, 104, 0])


def _send_msp430(cpu, value):
    cpu._send(value)
    cpu._dirty = True


def _take_msp430(cpu):
    return bool(cpu.mem[3] & 1), cpu.mem[0x66], bool(cpu.mem[0x65] & 0x10)


def _start_8051(cpu, control):
    for address, value in ((0x89, 0x20), (0x8D, 0xFD), (0x88, 0x40), (0x98, control)):
        cpu.write_direct(address, value)


def _send_8051(cpu, value):
    cpu.write_direct(0x98, cpu.read_direct(0x98) & ~8 | (value >> 8) << 3)
    cpu.write_direct(0x99, value & 0xFF)


def _take_8051(cpu):
    control = cpu.read_direct(0x98)
    return bool(control & 1), cpu.read_direct(0x99) | (control >> 2 & 1) << 8, False


STM32 = K.STM32F407, {"VDD": "VCC", "VSS": "GND", "TX": "A", "RX": "B"}, _start_stm32, _send_stm32, _take_stm32
MSP430 = K.MSP430G2553, {"VCC": "VCC", "GND": "GND", "TXD": "A", "RXD": "B"}, _start_msp430, _send_msp430, _take_msp430
MCS51 = K.AT89S52, {"VCC": "VCC", "GND": "GND", "P3_1": "A", "P3_0": "B"}, _start_8051, _send_8051, _take_8051


@live
@pytest.mark.parametrize("other, control, ucsrc, nine, given, taken", [
    (STM32, 0x0000, 0x06, 0, 0x41, 0x41),           # 8N1
    (STM32, 0x1400, 0x26, 0, 0x41, 0x41),           # 8E1, the parity bit of 0x41 is 0
    (STM32, 0x1400, 0x26, 0, 0x43, 0x143),          # and of 0x43 it is 1, which the STM32 shows as bit 8
    (STM32, 0x0600, 0x34, 0, 0x43, 0x43),           # 7O1
    (STM32, 0x1000, 0x06, 1, 0x155, 0x155),         # 9N1
    (STM32, 0x1000, 0x06, 1, 0x055, 0x055),
    (MSP430, 0xD0, 0x24, 0, 0x41, 0x41),            # 7E1
    (MSP430, 0x88, 0x3E, 0, 0x80, 0x80),            # 8O2
    (MCS51, 0x50, 0x06, 0, 0x5A, 0x15A),            # mode 1: RB8 is the stop bit
    (MCS51, 0xD0, 0x06, 1, 0x05A, 0x05A),           # mode 3
    (MCS51, 0xD0, 0x06, 1, 0x15A, 0x15A)])
def test_controllers_understand_each_other_in_every_format(tmp_path, other, control, ucsrc, nine, given, taken):
    kind, pins, start, send, take = other
    receive = [item for at in (0x200,) for item in (
        "wait:", ("LDS", 16, 0xC0), ("SBRS", 16, 7), ("RJMP", "wait"), ("STS", at, 16), ("LDS", 16, 0xC1), ("STS", at + 1, 16),
        ("LDS", 16, 0xC6), ("STS", at + 2, 16))]
    program = assemble(("RJMP", MAIN), MAIN, *store((0xC4, 103), (0xC2, ucsrc), (0xC1, 0x18 | nine << 2 | given >> 8), (0xC6, given & 0xFF)),
                       *receive, "end:", ("RJMP", "end"))
    (tmp_path / "a.hex").write_text(intel_hex(program))
    b = Bench()
    b.supply(3.3)
    avr = b.part(K.ATMEGA1284P, {"VCC": "VCC", "GND": "GND", "PD0": "A", "PD1": "B"}, firmware=str(tmp_path / "a.hex"))
    ref = b.part(kind, pins, **({"clock_hz": "11.0592e6"} if kind == K.AT89S52 else {}))
    with b.session() as s:
        cpu = s.cores[ref].cpu
        start(cpu, control)
        s.advance(1.6e-3)
        assert take(cpu) == (True, taken, False), s.cores[ref].messages()
        send(cpu, given)
        s.advance(3.2e-3)
        flags, more, data = s.cores[avr].cpu.mem[0x200:0x203]
        assert flags & 0x9C == 0x80 and data | (more >> 1 & 1) << 8 == given


@live
def test_a_wrong_parity_is_flagged_and_a_wrong_format_gets_a_message(tmp_path):
    program = assemble(("RJMP", MAIN), MAIN, *store((0xC4, 103), (0xC2, 0x26), (0xC1, 8)), ("LDI", 17, 0x41),
                       "loop:", ("LDS", 16, 0xC0), ("SBRS", 16, 5), ("RJMP", "loop"), ("STS", 0xC6, 17), ("RJMP", "loop"))
    (tmp_path / "a.hex").write_text(intel_hex(program))
    b = Bench()
    b.supply(3.3)
    b.part(K.ATMEGA1284P, {"VCC": "VCC", "GND": "GND", "PD1": "B"}, firmware=str(tmp_path / "a.hex"))
    odd, plain = (b.part(STM32[0], {"VDD": "VCC", "VSS": "GND", "RX": "B"}) for _ in range(2))
    with b.session() as s:
        _start_stm32(s.cores[odd].cpu, 0x1600)
        _start_stm32(s.cores[plain].cpu, 0)
        s.advance(12e-3)
        assert _take_stm32(s.cores[odd].cpu)[2]
        assert any("without a stop bit" in text for text in s.cores[plain].messages())


@live
@pytest.mark.parametrize("fast", [True, False])
def test_a_listening_part_on_the_line_does_not_cut_two_controllers_off(tmp_path, fast):
    program = assemble(("RJMP", MAIN), MAIN, *store((0xC4, 103), (0xC2, 6), (0xC1, 8), (0xC6, 0x4B)), "end:", ("RJMP", "end"))
    (tmp_path / "a.hex").write_text(intel_hex(program))
    b = Bench()
    b.supply(3.3)
    b.part(K.ATMEGA1284P, {"VCC": "VCC", "GND": "GND", "PD1": "B"}, firmware=str(tmp_path / "a.hex"))
    other = b.part(STM32[0], {"VDD": "VCC", "VSS": "GND", "RX": "B"})
    b.part(K.DMX512, {"VCC": "VCC", "GND": "GND", "RXD": "B"})
    with b.session(only_connected=fast) as s:
        assert "RX" in s.cores[other].port.linked           # the case in question
        _start_stm32(s.cores[other].cpu, 0)
        s.advance(1.6e-3)
        assert _take_stm32(s.cores[other].cpu) == (True, 0x4B, False)


def test_a_frame_does_not_overwrite_a_byte_that_was_not_read(tmp_path):
    (tmp_path / "a.hex").write_text(intel_hex(assemble(("RJMP", MAIN), MAIN, *store((0xC4, 103), (0xC2, 6), (0xC1, 0x10)), "end:", ("RJMP", "end"))))
    comp = create_component(K.ATMEGA1284P, "U1", (0, 0), params={"firmware": "a.hex"})
    core = make_core(comp, tmp_path)
    core.cpu.run_until(100)
    for value in (0x31, 0x32):
        core.arrived("PD0", value)
        core.cpu.run_until(core.cpu.cycles + 100)
    assert core.cpu.mem[0xC6] == 0x31 and list(core.cpu.arriving[0]) == [0x32]
