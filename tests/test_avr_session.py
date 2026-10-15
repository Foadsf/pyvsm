"""Real native AVR integration probes; never silently skip a missing backend."""
from pathlib import Path

import pytest

from pyvsm.backends.common import execute, tool
from pyvsm.mcu.avr_session import AvrSession
from pyvsm.mcu.common import MCUError


def firmware(tmp_path: Path, invert=False, elf=False, readback=False):
    # GPIO setup/loop adapted from the installed simavr board_ledramp example.
    source = tmp_path / ("inverted.S" if invert else "follows.S")
    program = """.global __vectors
__vectors:
    ldi r16, 1
    out 0x04, r16
    ldi r16, 4
    out 0x05, r16
loop:
    in r17, 0x03
    andi r17, 2
    breq low
    HIGH 0x05, 0
    rjmp loop
low:
    LOW 0x05, 0
    rjmp loop
""".replace("HIGH", "cbi" if invert else "sbi").replace("LOW", "sbi" if invert else "cbi")
    if readback:
        # Hold PB0 high and mirror the CPU's PB0 PIN read onto PB1.
        program = """.global __vectors
__vectors:
    ldi r16, 3
    out 0x04, r16
    ldi r16, 1
    out 0x05, r16
loop:
    in r17, 0x03
    andi r17, 1
    breq low
    sbi 0x05, 1
    rjmp loop
low:
    cbi 0x05, 1
    rjmp loop
"""
    source.write_text(program)
    compiler = tool("avr-gcc", "PYVSM_AVR_GCC")
    objcopy = tool("avr-objcopy", "PYVSM_AVR_OBJCOPY")
    assert compiler and objcopy, "real AVR toolchain required"
    image = source.with_suffix(".elf")
    result = execute([compiler, "-mmcu=atmega328p", "-nostdlib", "-o", str(image), str(source)], 20)
    assert result.returncode == 0, result.stdout + result.stderr
    if not elf:
        hex_image = source.with_suffix(".hex")
        result = execute([objcopy, "-O", "ihex", str(image), str(hex_image)], 20)
        assert result.returncode == 0, result.stdout + result.stderr
        image = hex_image
    return image


@pytest.mark.parametrize("elf", [False, True])
def test_real_gpio_feedback_and_native_cycle_persistence(tmp_path, elf):
    image = firmware(tmp_path, elf=elf)
    with AvrSession(image, 8_000_000, tmp_path / "native") as session:
        process = session._proc
        untouched = session.advance(0, {"PB1": 0.0})
        low = session.advance(100, {"PB1": 0.0})
        high = session.advance(100, {"PB1": 5.0})
        low_again = session.advance(100, {"PB1": 0.0})
        assert untouched.cycles == 0
        assert low.pins["PB0"].level == 0
        assert high.pins["PB0"].level == 1
        assert low_again.pins["PB0"].level == 0
        assert high.pins["PB1"].level is None
        assert high.pins["PB2"].level is None and high.pins["PB2"].pullup
        assert low.cycles >= 100 and high.cycles >= low.cycles + 100
        assert low_again.cycles >= high.cycles + 100
        assert low.cycles <= 103 and high.cycles <= low.cycles + 103
        assert low_again.cycles <= high.cycles + 103
        assert low.pc is not None and high.pc is not None
        print(f"MEASUREMENT {image.suffix}: cycles={low.cycles},{high.cycles},{low_again.cycles}; "
              f"PB0={low.pins['PB0'].level},{high.pins['PB0'].level},{low_again.pins['PB0'].level}; "
              f"PB2 pullup={high.pins['PB2'].pullup}")
    assert process.returncode == 0, "native bridge did not close cleanly"
    with pytest.raises(MCUError, match="closed"):
        session.advance(1, {})


def test_altered_hex_rejects_the_same_output_expectation(tmp_path):
    image = firmware(tmp_path, invert=True)
    with AvrSession(image, 16_000_000, tmp_path / "native") as session:
        high = session.advance(100, {"PB1": 5.0})
        low = session.advance(100, {"PB1": 0.0})
        assert high.pins["PB0"].level == 0 and low.pins["PB0"].level == 1
        # The very same follow-input assertion must actually fail.
        with pytest.raises(AssertionError):
            assert high.pins["PB0"].level == 1
        print("NEGATIVE CONTROL inverted HEX: follow-input assertion raised AssertionError; PB0=0,1")


def test_invalid_firmware_and_unlaunchable_bridge_are_errors(tmp_path, monkeypatch):
    with pytest.raises(MCUError, match="does not exist"):
        AvrSession(tmp_path / "missing.hex", 8_000_000, tmp_path)
    invalid = tmp_path / "invalid.hex"
    invalid.write_text(":0100000000FE\n:00000001FF\n")
    with pytest.raises(MCUError, match="checksum"):
        AvrSession(invalid, 8_000_000, tmp_path)
    invalid_elf = tmp_path / "wrong.elf"
    invalid_elf.write_bytes(b"not an ELF")
    with pytest.raises(MCUError, match="ELF"):
        AvrSession(invalid_elf, 8_000_000, tmp_path)
    image = firmware(tmp_path)
    monkeypatch.setenv("PYVSM_AVR_BRIDGE", str(tmp_path / "absent-bridge"))
    with pytest.raises(MCUError, match="bridge.*(exited|start)"):
        AvrSession(image, 8_000_000, tmp_path)
    print("NEGATIVE CONTROLS missing firmware, bad HEX checksum, invalid ELF and absent bridge rejected")


def test_invalid_steps_and_unknown_pins_are_rejected(tmp_path):
    with AvrSession(firmware(tmp_path), 8_000_000, tmp_path / "native") as session:
        for cycles in (-1, 10_000_001, 1.5, True):
            with pytest.raises(MCUError, match="cycles"):
                session.advance(cycles, {})
        for inputs in ({"PC7": 5.0}, {"banana": 0.0}, {"PB1": float("nan")}):
            with pytest.raises(MCUError, match="pin"):
                session.advance(1, inputs)
        assert session.advance(100, {"PB1": 5.0}).pins["PB0"].level == 1


def test_loaded_output_pad_cannot_turn_off_the_port_driver(tmp_path, monkeypatch):
    with AvrSession(firmware(tmp_path, readback=True), 8_000_000, tmp_path / "native") as session:
        initial = session.advance(100, {})
        assert initial.pins["PB0"].level == initial.pins["PB1"].level == 1
        responses = []
        native_response = session._response

        def observe_native_response():
            data = native_response()
            responses.append(data)
            return data

        monkeypatch.setattr(session, "_response", observe_native_response)
        shorted = session.advance(0, {"PB0": 0.0})
        ddr, port, pad = responses[-1]["ports"][0]
        assert ddr & 1 and port & 1 and not pad & 1
        assert shorted.cycles == initial.cycles
        assert shorted.pins["PB0"].level == 1
        # The old pad-as-driver interpretation must fail on this actual sample.
        with pytest.raises(AssertionError):
            assert int(bool(pad & 1)) == shorted.pins["PB0"].level
        resumed = session.advance(100, {"PB0": 0.0})
        assert resumed.pins["PB0"].level == 1
        # libsimavr v1.6 PIN reads mask output bits to PORT. PB1 proves that
        # native limitation; do not claim physically accurate output readback.
        assert resumed.pins["PB1"].level == 1
        print("MEASUREMENT loaded output: DDRB0=1 PORTB0=1 raw PINB0=0 Drive=1; "
              "NEGATIVE CONTROL pad-as-driver assertion raised AssertionError; "
              "native output PIN-read limitation observed through PB1=1")
