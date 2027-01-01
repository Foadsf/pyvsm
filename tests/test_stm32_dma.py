"""DMA of the STM32 parts: firmware that moves everything by DMA, and two controllers on one bus."""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest

from board import Bench, run_until
from pyvsm.model import ComponentKind as K

FIRMWARE = Path(__file__).parent / "fixtures" / "stm32dma"

live = pytest.mark.skipif(not (shutil.which("ngspice") or shutil.which("ngspice_con") or __import__("os").environ.get("PYVSM_BACKEND_ROOT")),
                          reason="no ngspice")


def app(chip: str) -> tuple[Bench, dict]:
    b = Bench()
    b.supply(3.3)
    b.supply(5, "V5")                                   # the MAX7219 needs 4 V
    family = "f1" if chip.startswith("STM32F1") else "f4"
    refs = {"mcu": b.part(K.STM32F103 if family == "f1" else K.STM32F4,
                          {"VDD": "VCC", "VSS": "GND", "PA0": "AIN0", "PA1": "AIN1", "PA4": "CS", "PA5": "SCK", "PA7": "MOSI", "PB6": "SCL",
                           "PB7": "SDA", "PB0": "WAVE"}, chip=chip, firmware=str(FIRMWARE / f"dma_app_{family}.elf"),
                          clock_hz="8meg" if family == "f1" else "16meg")}
    refs["source"] = b.part(K.V_SOURCE, {"+": "AIN0", "-": "GND"}, dc="1.0")
    b.resistor("VCC", "AIN1", "10k")
    b.resistor("AIN1", "GND", "30k")
    b.resistor("SCL", "VCC", "2.2k")
    b.resistor("SDA", "VCC", "2.2k")
    refs["matrix"] = b.part(K.MAX7219, {"VCC": "V5", "GND": "GND", "CS": "CS", "CLK": "SCK", "DIN": "MOSI"}, display="matrix")
    b.part(K.LM75, {"VCC": "VCC", "GND": "GND", "SCL": "SCL", "SDA": "SDA"}, address="0x49", temp_c="19.5")
    refs["oled"] = b.part(K.OLED_128X64, {"VCC": "VCC", "GND": "GND", "SCL": "SCL", "SDA": "SDA"})
    b.resistor("WAVE", "GND", "100k")
    return b, refs


@live
@pytest.mark.parametrize("chip", ["STM32F103C8", "STM32F405RG"])
def test_firmware_moves_everything_by_dma(chip):
    b, r = app(chip)
    with b.session(only_connected=True) as s:
        mcu, core = r["mcu"], s.cores[r["mcu"]]
        text = run_until(s, mcu, b"errors 0\n", 0.4, 5e-3)
        assert "lm75 13 80\n" in text
        counts = round(1.0 / 3.3 * 4095)
        line = text.split("adc ")[1].split("\n")[0].split()
        assert int(line[0]) == pytest.approx(counts, abs=2) and int(line[1]) == pytest.approx(4095 * 3 / 4, abs=3) and line[3] == "0"
        # The voltage changes while the circular transfer goes on.
        s.circuit.components[r["source"]].params["dc"] = "2.5"
        s.update(s.circuit)
        core.uart_out.clear()
        s.advance(0.05)
        core.uart_out.clear()
        text = run_until(s, mcu, b"errors", 0.4, 5e-3)
        assert int(text.split("adc ")[1].split()[0]) == pytest.approx(2.5 / 3.3 * 4095, abs=2)
        # A line to the receiver: its end is found by the idle line.
        core.uart_out.clear()
        core.send_uart(b"hello, DMA")
        assert "rx 10 hello, DMA\n" in run_until(s, mcu, b"DMA\n", 0.2, 1e-3)
        core.uart_out.clear()
        core.send_uart(b"0123456789" * 4 + b"!")        # longer than the ring of 32 bytes
        assert f"rx 41 {'0123456789' * 4}!\n" in run_until(s, mcu, b"!\n", 0.2, 1e-3)
        assert s.devices[r["matrix"]].model.segments() == bytes(1 << row for row in range(8))
        oled = s.devices[r["oled"]].model
        assert oled.display_on and oled.fb[:16] == bytes([0xFF, 0] * 4 + [0xAA, 0x55] * 4) and s.devices[r["oled"]].messages() == []
        # TIM update requests write the port: a square wave of 1 kHz without any instruction.
        s.samples()
        s.advance(4e-3)
        t, v, _ = s.samples()
        wave = v[s.ext.pin_to_node[f"{mcu}.PB0"]]
        rising = [t1 for t1, x, y in zip(t[1:], wave, wave[1:]) if x < 1.65 <= y]
        assert len(rising) in (3, 4, 5) and (rising[-1] - rising[0]) / (len(rising) - 1) == pytest.approx(1e-3, rel=0.02)
        assert core.messages() == []


def bus_pair(controller: str, target: str) -> tuple[Bench, str, str]:
    """Two controllers wired pin to pin over I2C and SPI, each with a terminal on a transmitter."""
    b = Bench()
    b.supply(3.3)
    refs = [part(b, chip, program, f"TX{number}") for number, (chip, program) in enumerate(((controller, "controller"), (target, "target")))]
    b.resistor("SCL", "VCC", "2.2k")
    b.resistor("SDA", "VCC", "2.2k")
    return b, *refs


def part(b: Bench, chip: str, program: str, tx: str) -> str:
    if chip.startswith("ATmega"):
        pins = {"VCC": "VCC", "GND": "GND", "PB2": "CS", "PB5": "SCK", "PB4": "MISO", "PB3": "MOSI", "PC5": "SCL", "PC4": "SDA", "PD1": tx}
        return b.part(K.ATMEGA328P, pins, chip=chip, firmware=str(FIRMWARE / "avr" / f"avr_{program}.hex"), clock_hz="8meg")
    family = "f1" if chip.startswith("STM32F1") else "f4"
    pins = {"VDD": "VCC", "VSS": "GND", "PA4": "CS", "PA5": "SCK", "PA6": "MISO", "PA7": "MOSI", "PB6": "SCL", "PB7": "SDA", "PA9": tx}
    return b.part(K.STM32F103 if family == "f1" else K.STM32F4, pins, chip=chip, firmware=str(FIRMWARE / f"{program}_{family}.elf"),
                  clock_hz="8meg" if family == "f1" else "16meg")


def expected_spi() -> list[str]:
    lines = []
    for _ in range(2):                      # mode 0, then mode 3
        last = 0x5A
        for r in range(3):
            sent = [0x40 + 16 * r + i for i in range(6)]
            lines.append("spi " + " ".join(f"{v:02X}" for v in [last, *(v + 1 for v in sent[:-1])]))
            last = sent[-1] + 1
    return lines


@live
@pytest.mark.parametrize(("controller", "target"), [("STM32F103C8", "STM32F405RG"), ("STM32F405RG", "STM32F103C8"),
                                                    ("STM32F103C8", "ATmega328P"), ("ATmega328P", "STM32F103C8")])
def test_two_controllers_talk_over_i2c_and_spi(controller, target):
    b, one, two = bus_pair(controller, target)
    with b.session(only_connected=True) as s:
        text = run_until(s, one, b"done", 0.4, 2e-3)
        lines = text.splitlines()
        assert lines[:4] == ["write 1", "read A1 11 22 33 A5", "absent 0", "again 11 22 33"]
        assert lines[4:-1] == expected_spi()
        s.advance(0.02)
        answered = s.cores[two].uart_out.decode()
        # The TWI reports a repeated start as it does a stop; the STM32 reports only the stop of a write.
        stops = "03" if target.startswith("ATmega") else "01"
        assert "memory A0 A1 11 22 33 A5" in answered and f"stops {stops} refused 02" in answered
        assert s.cores[one].messages() == [] and s.cores[two].messages() == []


def msp_pair(program: str, other: str) -> tuple[Bench, str, str]:
    """An MSP430G2553 and an STM32F103 on one bus; `program` is the MSP430's: "target", or "i2c"/"spi" as controller."""
    b = Bench()
    b.supply(3.3)
    pins = {"target": {"P1_6": "SCL", "P1_7": "SDA", "P1_4": "SCK", "P1_1": "MISO", "P1_2": "MOSI", "P1_5": "CS"},
            "i2c": {"P1_6": "SCL", "P1_7": "SDA"}, "spi": {"P1_0": "CS", "P1_5": "SCK", "P1_6": "MISO", "P1_7": "MOSI"}}[program]
    msp = b.part(K.MSP430G2553, {"VCC": "VCC", "GND": "GND", **pins}, firmware=str(FIRMWARE / "msp" / f"msp_{program}.elf"),
                 clock_hz="8meg" if program == "target" else "1meg")
    stm = part(b, "STM32F103C8", other, "TX")
    b.resistor("SCL", "VCC", "2.2k")
    b.resistor("SDA", "VCC", "2.2k")
    return b, msp, stm


TRANSFERS = ["write 1", "read A1 11 22 33 A5", "absent 0", "again 11 22 33"]


@live
def test_an_msp430_is_the_target_of_an_stm32():
    b, msp, stm = msp_pair("target", "controller")
    with b.session(only_connected=True) as s:
        lines = run_until(s, stm, b"done", 0.4, 2e-3).splitlines()
        assert lines[:4] == TRANSFERS
        assert lines[4:-1] == expected_spi()
        assert s.cores[msp].messages() == [] and s.cores[stm].messages() == []


@live
@pytest.mark.parametrize("bus", ["i2c", "spi"])
def test_an_msp430_controls_an_stm32_target(bus):
    b, msp, stm = msp_pair(bus, "target")
    with b.session(only_connected=True) as s:
        lines = run_until(s, msp, b"done", 0.4, 2e-3).splitlines()
        assert lines[:-1] == (TRANSFERS if bus == "i2c" else expected_spi())
        assert s.cores[msp].messages() == [] and s.cores[stm].messages() == []


@live
def test_an_attiny_with_a_usi_is_the_spi_target():
    """The I2C transfers, which the controller does first, go to an ATmega328P beside it."""
    b = Bench()
    b.supply(3.3)
    stm = part(b, "STM32F103C8", "controller", "TX")
    mega = b.part(K.ATMEGA328P, {"VCC": "VCC", "GND": "GND", "PC5": "SCL", "PC4": "SDA"}, chip="ATmega328P",
                  firmware=str(FIRMWARE / "avr" / "avr_target.hex"), clock_hz="8meg")
    tiny = b.part(K.ATTINY85, {"VCC": "VCC", "GND": "GND", "PB0": "MOSI", "PB1": "MISO", "PB2": "SCK", "PB3": "CS"}, chip="ATtiny85",
                  firmware=str(FIRMWARE / "avr" / "tiny_spi.hex"), clock_hz="8meg")
    b.resistor("SCL", "VCC", "2.2k")
    b.resistor("SDA", "VCC", "2.2k")
    with b.session(only_connected=True) as s:
        lines = run_until(s, stm, b"done", 0.4, 2e-3).splitlines()
        assert lines[:4] == TRANSFERS
        assert lines[4:-1] == expected_spi()
        assert all(s.cores[ref].messages() == [] for ref in (stm, mega, tiny))


@live
def test_a_target_does_not_spoil_the_pins_of_another_program():
    """While a controller is a target, all take short turns. A program that drives a pin and reads it back through
    the circuit still has to see the new level."""
    b = Bench()
    b.supply(5)
    one = b.part(K.ATMEGA328P, {"VCC": "VCC", "GND": "GND", "PB0": "LOOP", "PB1": "LOOP", "PC5": "SCL", "PC4": "SDA"}, chip="ATmega328P",
                 firmware=str(FIRMWARE / "avr" / "loopback.hex"), clock_hz="8meg")
    two = b.part(K.ATMEGA328P, {"VCC": "VCC", "GND": "GND", "PC5": "SCL", "PC4": "SDA"}, chip="ATmega328P",
                 firmware=str(FIRMWARE / "avr" / "avr_target.hex"), clock_hz="8meg")
    b.resistor("SCL", "VCC", "2.2k")
    b.resistor("SDA", "VCC", "2.2k")
    b.resistor("LOOP", "GND", "100k")
    with b.session(only_connected=True) as s:
        assert run_until(s, one, b"\n", 0.2, 1e-3).strip() == "bad 0000"
        assert s._targets() == [two]


@live
@pytest.mark.parametrize("pin", ["PB6", "PA5"])
def test_a_net_breakpoint_within_a_transfer_changes_nothing(pin):
    b, one, two = bus_pair("STM32F103C8", "STM32F405RG")
    with b.session(only_connected=True) as s:
        assert not s.set_breakpoints([], [(f"{one}.{pin}", "falling", 3.3)])
        hits = []
        while len(hits) < 2 and s.time < 0.1:
            s.advance(1e-3)
            if s.halt:
                hits.append(s.time)
        assert len(hits) == 2
        s.set_breakpoints([], [])
        lines = run_until(s, one, b"done", 0.4, 2e-3).splitlines()
        assert lines[:4] == ["write 1", "read A1 11 22 33 A5", "absent 0", "again 11 22 33"]
        assert lines[4:-1] == expected_spi()
