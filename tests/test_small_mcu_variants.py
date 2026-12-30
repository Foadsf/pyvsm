"""The smaller MSP430G2x chips and the AT89C2051 / C4051: what they have, and what they say about what they lack."""

from __future__ import annotations

from pathlib import Path
import struct

import pytest

from pyvsm.live.session import LiveSession
from pyvsm.mcu.at89c2051_core import AT89C2051Core
from pyvsm.mcu.mcs51_core import MCS51Error
from pyvsm.model import CircuitGraph
from pyvsm.model.types import ComponentKind as K
from pyvsm.silicon.msp430_core import MSP430Error
from pyvsm.silicon.msp430_variants import CHIPS, MSP430G2Core

HERE = Path(__file__).resolve().parent
G2231 = HERE / "fixtures" / "msp430" / "g2231.elf"
G2553 = HERE.parent / "pyvsm" / "examples" / "source_debug" / "msp430_oscillator.elf"


def program(core, *words: int):
    core.load_code(struct.pack(f"<{len(words)}H", *words), 0x10000 - core.chip.flash)
    return core


def hex_text(code: bytes) -> str:
    record = bytes((len(code), 0, 0, 0)) + code
    return f":{record.hex()}{-sum(record) & 0xFF:02x}\n:00000001FF\n"


@pytest.mark.parametrize("translate", [False, True], ids=["interpreter", "translated"])
def test_g2231_firmware_runs(translate):
    core = MSP430G2Core("MSP430G2231")
    core.translate = translate
    core.load_file(G2231)
    core.adc_inputs[1] = 2.5
    seen = set()
    for _ in range(40):
        core.run_until(core.cycles + 250)
        seen.add(core.pin_drive(1, 0)[0])
    assert seen == {0, 1} and core.pin_drive(1, 6) == (1, 0) and core.notes == {}
    core.adc_inputs[1] = 0.5
    core.run_until(core.cycles + 2000)
    assert core.pin_drive(1, 6) == (0, 0)


def test_an_image_for_a_larger_chip_is_refused():
    with pytest.raises(MSP430Error, match="link it for this chip"):
        MSP430G2Core("MSP430G2231").load_file(G2553)


@pytest.mark.parametrize("translate", [False, True], ids=["interpreter", "translated"])
def test_writes_beyond_the_ram_are_lost_and_said(translate):
    # mov #0x55, &0x0200 ; mov #0x55, &0x0280 ; mov #0x0280, r5 ; mov #0x66, 0(r5) ; jmp the start
    core = MSP430G2Core("MSP430G2231")
    core.translate = translate
    program(core, 0x40B2, 0x0055, 0x0200, 0x40B2, 0x0055, 0x0280, 0x4035, 0x0280, 0x40B5, 0x0066, 0x0000, 0x3FF4)
    core.mem[0x120] = 0x80                          # the watchdog is stopped
    core.run_until(3000)
    assert core.mem[0x200] == 0x55 and core.mem[0x280] == 0
    assert "beyond the 128 bytes of RAM" in core.notes["ram"]
    assert core.regs[1] == 0x0280


def test_units_a_chip_lacks_or_the_model_lacks_are_said():
    core = MSP430G2Core("MSP430G2231")
    core.write8(0x67, 0x41)                         # UCA0TXBUF
    core.write16(0x180, 0x0210)                     # TA1CTL
    core.write8(0x59, 0x08)                         # CACTL1
    core.write8(0x79, 0x01)                         # USI
    assert core.read8(0x67) == 0 and core.read16(0x180) == 0 and core.read8(0x03) == 0
    text = " ".join(core.notes.values())
    for words in ("has no USCI", "has no Timer1_A", "has no comparator", "USI is not simulated"):
        assert words in text
    core = MSP430G2Core("MSP430G2211")
    core.write16(0x1B0, 0x0013)
    core.write8(0x79, 1)
    core.write8(0x59, 0x08)
    assert core.read16(0x1B0) == 0
    text = " ".join(core.notes.values())
    assert "has no ADC10" in text and "has no USI" in text and "Comparator_A+ is not simulated" in text


def test_crystal_pins_are_port_pins_only_when_p2sel_says_so():
    core = MSP430G2Core("MSP430G2452")
    core.write8(0x2A, 0xC0)                         # P2DIR
    core.write8(0x29, 0x80)                         # P2OUT
    assert core.pin_drive(2, 7) == (None, 0)
    core.write8(0x2E, 0x00)
    assert core.pin_drive(2, 7) == (1, 0) and core.pin_drive(2, 6) == (0, 0)


def test_uart_of_a_g2253_on_its_pins():
    core = program(MSP430G2Core("MSP430G2253", 1e6), 0x3FFF)
    core.mem[0x120] = 0x80                          # no watchdog
    for address, value in ((0x61, 0x81), (0x62, 104), (0x61, 0x80), (0x26, 4), (0x41, 4)):
        core.write8(address, value)
    core.write8(0x67, 0x00)
    core.run_until(300)
    assert core.pin_drive(1, 2) == (0, 0) and core.notes == {}


def test_every_chip_loads_and_stops_its_stack_at_the_end_of_ram():
    for name, chip in CHIPS.items():
        core = program(MSP430G2Core(name), 0x3FFF)
        assert core.regs[0] == 0x10000 - chip.flash and core.regs[1] == 0x200 + chip.ram


def test_c2051_comparator_is_read_as_p3_6_and_movx_reaches_nothing():
    core = AT89C2051Core()
    core.load_binary(bytes.fromhex("A2B6 9297 7455 E2 F9 80F6".replace(" ", "")))  # MOV C,P3.6; MOV P1.7,C; MOV A,#55; MOVX A,@R0; MOV R1,A
    core.run_until(20)
    assert core.port_outputs()["P1_7"] == 0 and core.iram[1] == 0xFF and "no external data memory" in core.notes["movx"]
    core.set_comparator(True)
    core.run_until(40)
    assert core.port_outputs()["P1_7"] == 1


def test_c2051_program_memory_is_two_kilobytes():
    with pytest.raises(MCS51Error, match="has 2048"):
        AT89C2051Core(chip="AT89C2051").load_binary(bytes(3000))
    AT89C2051Core(chip="AT89C4051").load_binary(bytes(3000))


def source(circuit: CircuitGraph, at: tuple[int, int], pin: tuple[int, int], volts: str, ground: tuple[int, int]) -> None:
    ref = circuit.add_component(K.V_SOURCE, at, params={"dc": volts})
    parts = circuit.components[ref].world_pins()
    circuit.add_wire_path([parts["+"], (pin[0] - 2, parts["+"][1]), (pin[0] - 2, pin[1]), pin])
    circuit.add_wire_path([parts["-"], ground])


def bench(kind, params, supply: str, inputs: dict[str, str]) -> CircuitGraph:
    circuit = CircuitGraph()
    circuit.add_component(kind, (30, 20), params=params, ref="U1")
    pins = circuit.components["U1"].world_pins()
    circuit.add_component(K.POWER_RAIL, (pins["VCC"][0], 2), params={"voltage": supply, "drive_dc": True})
    circuit.add_wire_path([(pins["VCC"][0], 2), pins["VCC"]])
    circuit.add_component(K.GND, (pins["GND"][0] - 1, pins["GND"][1]))
    circuit.add_wire_path([pins["GND"], (pins["GND"][0] - 1, pins["GND"][1])])
    for index, (pin, volts) in enumerate(inputs.items()):
        y = 40 + 8 * index
        ref = circuit.add_component(K.V_SOURCE, (6 + 6 * index, y), params={"dc": volts})
        parts = circuit.components[ref].world_pins()
        circuit.add_component(K.NET_LABEL, parts["+"], params={"label": f"IN{index}"})
        circuit.add_component(K.NET_LABEL, pins[pin], params={"label": f"IN{index}"})
        circuit.add_component(K.GND, parts["-"])
    return circuit


@pytest.mark.parametrize(("plus", "minus", "level"), [("2", "1", "high"), ("1", "2", "low")])
def test_c2051_compares_in_a_circuit(tmp_path, plus, minus, level):
    firmware = tmp_path / "compare.hex"
    firmware.write_text(hex_text(bytes.fromhex("A2B6929780FA")))
    session = LiveSession(bench(K.AT89C2051, {"firmware": str(firmware)}, "5", {"P1_0": plus, "P1_1": minus}))
    try:
        session.advance(0.002)
        state = session.cores["U1"].pins()["P1_7"]
        assert (state.high < 1e8) == (level == "high") and (state.low < 1e8) == (level == "low")
    finally:
        session.close()


def test_g2231_runs_in_a_circuit():
    session = LiveSession(bench(K.MSP430G2, {"chip": "MSP430G2231", "firmware": str(G2231)}, "3.3", {"P1_1": "2.5"}))
    try:
        session.advance(0.01)
        core = session.cores["U1"]
        assert core.pins()["P1_6"].high < 1e8 and core.messages() == []
    finally:
        session.close()
