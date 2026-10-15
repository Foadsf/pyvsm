"""Actual native firmware execution; opt in with RUN_MCU_INTEGRATION=1."""
import os
from pathlib import Path
import subprocess
import time

import pytest

from pyvsm.backends import BackendError, backend_status, run_firmware
from pyvsm.backends.examples import build_example

integration = pytest.mark.skipif(os.environ.get("RUN_MCU_INTEGRATION") != "1",
    reason="Set RUN_MCU_INTEGRATION=1 to exercise WSL simavr/gpsim and toolchains")


def build_avr(directory: Path, level=0x20):
    return build_example("ATmega328P", directory, high=bool(level)).path


def build_pic18(directory: Path, level=0x20):
    return build_example("PIC18F452", directory, high=bool(level)).path


@integration
def test_atmega328p_hex_changes_gpio_and_breakpoint_stops(tmp_path):
    assert backend_status("ATmega328P").available
    on = run_firmware("ATmega328P", build_avr(tmp_path), breakpoint=10)
    assert on.breakpoint_acknowledged and on.stopped
    assert on.registers["DDRB"] == 0x20 and on.registers["PORTB"] == 0x20
    print("AVR_ON\n" + on.raw_log)
    off = run_firmware("ATmega328P", build_avr(tmp_path, 0), breakpoint=10)
    assert off.registers["PORTB"] == 0
    with pytest.raises(AssertionError):
        assert off.registers["PORTB"] == 0x20
    print("AVR_OFF_CONTROL\n" + off.raw_log)


@integration
def test_pic18f452_hex_changes_gpio_and_breakpoint_stops(tmp_path):
    assert backend_status("PIC18F452").available
    on = run_firmware("PIC18F452", build_pic18(tmp_path), breakpoint=10)
    assert on.breakpoint_acknowledged and on.stopped
    assert on.registers["trisb"] == 0 and on.registers["latb"] == 0x20 and on.registers["portb"] == 0x20
    print("PIC18_ON\n" + on.raw_log)
    off = run_firmware("PIC18F452", build_pic18(tmp_path, 0), breakpoint=10)
    assert off.registers["latb"] == 0 and off.registers["portb"] == 0
    with pytest.raises(AssertionError):
        assert off.registers["portb"] == 0x20
    print("PIC18_OFF_CONTROL\n" + off.raw_log)


def test_missing_firmware_and_unknown_target_rejected(tmp_path):
    with pytest.raises(BackendError, match="does not exist"):
        run_firmware("ATmega328P", tmp_path / "missing.hex")
    with pytest.raises(BackendError, match="unsupported digital"):
        run_firmware("InventedMCU", tmp_path / "missing.hex")


def test_explicit_missing_debugger_override_is_not_ignored(tmp_path, monkeypatch):
    from pyvsm.backends.common import tool
    monkeypatch.setenv("PYVSM_AVR_GDB", str(tmp_path / "absent.exe"))
    assert tool("avr-gdb", "PYVSM_AVR_GDB") is None


@integration
@pytest.mark.parametrize("target,index", [("ATmega328P", 0), ("PIC18F452", 1)])
def test_dialog_real_example_and_failure_are_displayed(target, index):
    from PySide6.QtWidgets import QApplication
    from pyvsm.ui.target_dialog import BackendDialog
    app = QApplication.instance() or QApplication([])
    dialog = BackendDialog()
    dialog.target.setCurrentIndex(index)
    assert "Standalone digital" in dialog.scope.text()
    dialog._example()
    assert Path(dialog.firmware.text()).is_file()
    dialog._run()
    deadline = time.monotonic() + 30
    while dialog.worker.isRunning() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    assert not dialog.worker.isRunning(), "bounded worker failed to stop"
    app.processEvents()
    text = dialog.output.toPlainText()
    assert "Stop observed: True" in text and "Breakpoint acknowledged: True" in text
    assert "PORTB = 0x20" in text or "portb = 0x20" in text
    print(f"DIALOG_SUCCESS target={target} observed_stop=True gpio=0x20")
    dialog.firmware.setText(str(Path(dialog.firmware.text()).with_name("absent.hex")))
    dialog._run()
    deadline = time.monotonic() + 5
    while dialog.worker.isRunning() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    assert "does not exist" in dialog.output.toPlainText()
    assert "Stop observed: True" not in dialog.output.toPlainText()
    print(f"DIALOG_MISSING_FILE_CONTROL target={target} unavailable=True stale_success=False")
    dialog.close()
