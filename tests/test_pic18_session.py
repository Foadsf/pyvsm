"""Persistent native CPU/electrical-node acceptance, opt in like MCU backends."""
import os
from pathlib import Path
import shutil

import pytest

from pyvsm.backends.common import WslRuntime, execute
from pyvsm.backends.examples import gpasm_path
from pyvsm.mcu.common import MCUError
from pyvsm.mcu.pic18_session import Pic18Session


integration = pytest.mark.skipif(os.environ.get("RUN_MCU_INTEGRATION") != "1",
    reason="Set RUN_MCU_INTEGRATION=1 to exercise actual WSL gpsim/toolchains")


def build_fixture(directory: Path, mode="follow") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    official = WslRuntime().root / "usr/share/doc/gpsim/examples/instructions_16bit/instructions_16bit.asm"
    # Preserve the native example used to derive processor/include convention.
    shutil.copyfile(official, directory / "official_instructions_16bit.asm")
    text = official.read_text()
    header = "\n".join(line for line in text.splitlines()
        if "list    p=18f452" in line or "include <p18f452.inc>" in line)
    assert "p=18f452" in header and "<p18f452.inc>" in header
    body = {"follow": """
loop:
    btfsc PORTB,1
    bsf LATB,0
    btfss PORTB,1
    bcf LATB,0
    bra loop
""", "wrong": """
loop:
    bcf LATB,0
    bra loop
""", "direction": """
    bsf LATB,0
loop:
    btfsc PORTB,1
    bsf TRISB,0
    btfss PORTB,1
    bcf TRISB,0
    bra loop
""", "ports": """
    clrf TRISA
    clrf TRISC
    clrf TRISD
    clrf TRISE
    movlw 0xff
    movwf LATA
    movwf LATB
    movwf LATC
    movwf LATD
    movwf LATE
    bcf INTCON2,7
loop:
    bra loop
"""}[mode]
    source = directory / "pic18_fixture.asm"
    source.write_text(header + """
    CONFIG WDT = OFF
    org 0
    movlw 0x0f
    movwf ADCON1
    movlw 0xfe
    movwf TRISB
""" + body + "    end\n")
    assembler = gpasm_path()
    assert assembler, "gpasm is required for native acceptance"
    result = execute([assembler, str(source.resolve())])
    assert result.returncode == 0, result.stdout + result.stderr
    image = source.with_suffix(".hex")
    assert image.is_file()
    return image


@integration
def test_native_pic18_firmware_external_input_and_retained_cycles(tmp_path):
    firmware = build_fixture(tmp_path / "follow")
    with Pic18Session(firmware, 4_000_000, tmp_path / "session") as session:
        initial = session.advance(0, {})
        assert initial.cycles == 0 and initial.pc == 0
        assert initial.pins["PB0"].level is None
        measured = []
        for voltage, expected in ((0.0, 0), (5.0, 1), (0.0, 0), (5.0, 1)):
            old = session.cycles
            result = session.advance(100, {"PB1": voltage})
            assert old + 100 <= result.cycles <= old + 101
            assert result.pins["PB0"].level == expected
            assert result.pins["PB1"].level is None
            assert session.registers["trisb"] == 0xFE
            assert bool(session.registers["portb"] & 2) == bool(voltage)
            measured.append((result.cycles, voltage, result.pins["PB0"].level))
        # Applying an electrical input alone updates native PORTB, not firmware
        # execution or its output latch. This rejects direct latch substitution.
        old_cycles, old_latch = session.cycles, session.registers["latb"]
        result = session.advance(0, {"PB1": 0})
        assert result.cycles == old_cycles and session.registers["latb"] == old_latch
        assert session.registers["portb"] & 2 == 0
        assert "attach pyvsm_node_pb1 portb1 pyvsm_ext_pb1.pin" in session.raw_log
        assert "pyvsm_ext_pb1.voltage = 5" in session.raw_log
        print(f"PIC18_INPUT_OUTPUT measured={measured} zero_step_cycles={result.cycles} verdict=PASS")
    assert session._process is None


@integration
def test_native_pic18_altered_hex_fails_same_high_output_expectation(tmp_path):
    good, bad = build_fixture(tmp_path / "good"), build_fixture(tmp_path / "bad", "wrong")
    assert good.read_bytes() != bad.read_bytes()
    measurements = []
    for name, firmware in (("follow", good), ("wrong", bad)):
        with Pic18Session(firmware, 4_000_000, tmp_path / name) as session:
            result = session.advance(100, {"PB1": 5})
            measurements.append(result.pins["PB0"].level)
    assert measurements[0] == 1
    with pytest.raises(AssertionError):
        assert measurements[1] == 1
    print(f"PIC18_HEX_CONTROL measured={measurements} same_expected_high=FAIL_FOR_WRONG_HEX verdict=PASS")


@integration
def test_native_pic18_firmware_direction_and_small_cycle_steps(tmp_path):
    firmware = build_fixture(tmp_path / "direction", "direction")
    with Pic18Session(firmware, 4_000_000, tmp_path / "session") as session:
        for increment in (1, 1, 2, 1, 3, 4, 10):
            previous = session.cycles
            result = session.advance(increment, {"PB1": 0})
            assert previous + increment <= result.cycles <= previous + increment + 1
        low = session.advance(100, {"PB1": 0})
        high = session.advance(100, {"PB1": 5})
        assert low.pins["PB0"].level == 1 and high.pins["PB0"].level is None
        assert session.registers["trisb"] & 1
        assert session.registers["latb"] & 1
        with pytest.raises(MCUError, match="unsupported PIC18 pin"):
            session.advance(1, {"PB8": 5})
        with pytest.raises(MCUError, match="not finite"):
            session.advance(1, {"PB1": float("nan")})
        print(f"PIC18_TRIS_CONTROL measured=output1->high_impedance cycles={high.cycles} verdict=PASS")


@integration
def test_native_pic18_port_matrix_open_collector_and_weak_pullup(tmp_path):
    firmware = build_fixture(tmp_path / "ports", "ports")
    with Pic18Session(firmware, 4_000_000, tmp_path / "session") as session:
        result = session.advance(100, {})
        selected = {pin: result.pins[pin] for pin in ("PA0", "PA4", "PB0", "PB1", "PC7", "PD7", "PE2")}
        for pin in ("PA0", "PB0", "PC7", "PD7", "PE2"):
            assert selected[pin].level == 1
        assert selected["PA4"].level is None
        assert selected["PB1"].level is None and selected["PB1"].pullup
        assert len(result.pins) == 34
        print(f"PIC18_PORT_MATRIX measured={selected} mapped_pins={len(result.pins)} verdict=PASS")


@pytest.mark.parametrize("clock,supply,match", [(0, 5, "clock"), (True, 5, "clock"),
    (4_000_000, float("nan"), "supply"), (4_000_000, 6, "supply")])
def test_pic18_rejects_invalid_parameters_before_native_start(tmp_path, clock, supply, match):
    with pytest.raises(MCUError, match=match):
        Pic18Session(tmp_path / "missing.hex", clock, tmp_path, supply_v=supply)
