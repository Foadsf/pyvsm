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


@pytest.mark.parametrize("chip", CHIPS)
def test_every_chip_takes_each_of_its_vectors(chip):
    """A request bit leads to the vector the table of the datasheet gives, and the vectors do not overlap."""
    core = AvrCore(16e6, chip)
    assert len(set(core.chip.vectors.split())) == len(core.chip.vectors.split()) == {
        (23, 3): 26, (32, 3): 31, (32, 4): 35, (86, 6): 57}[len(core.names), len(core.timers)]
    seen = {number for first, *_, bits in core._requests for number in ([n for _, n in bits] or [first])}
    assert seen == set(range(1 + len(core.chip.external), len(core.chip.numbers)))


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
    ("AT89C52-24PI", K.AT89S52, "AT89C52"), ("AT89S51", K.AT89S52, "AT89S51"), ("80C51", K.AT89S52, "AT89C51"), ("8052", K.AT89S52, "AT89C52")])
def test_part_names_of_other_programs(text, kind, chip):
    assert chip_part(text) == (kind, {"chip": chip})


def test_unknown_part_names():
    assert chip_part("ATMEGA32") is None and chip_part("ATMEGA32808") is None and chip_part("ATTINY85") is None and chip_part("AT89C5131") is None


@pytest.mark.parametrize("kind", [K.ATMEGA1284P, K.ATMEGA2560])
def test_the_symbols_have_every_pin_once(kind):
    comp = create_component(kind, "U1", (0, 0))
    places = [pin.rel for pin in comp.pins]
    assert len(set(places)) == len(places)
    assert [p.name for p in comp.pins] == ["VCC", "GND", "RESET", *CHIPS[chip_name(comp)].pin_names]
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
