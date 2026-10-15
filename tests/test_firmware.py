"""Native acceptance plus controls for the optional PIC12F629 workbench."""

import hashlib
from pathlib import Path
import sys

import pytest

from pyvsm.firmware import (FirmwareError, FirmwareRunner, FirmwareSettings,
                            PinStimulus, find_pic_runtime, validate_hex)
from pyvsm.firmware.runner import sample_firmware
from pyvsm.engine.ngspice_cli import find_ngspice_exe


@pytest.fixture
def firmware_source():
    path = sample_firmware()
    if path is None:
        pytest.skip("external PIC fixture unavailable; native firmware acceptance NOT VERIFIED")
    return path


@pytest.fixture
def native_runner(tmp_path):
    if find_pic_runtime() is None:
        pytest.skip("external PIC runtime unavailable; native firmware acceptance NOT VERIFIED")
    return FirmwareRunner(temp_root=tmp_path)


def test_native_hex_swap_changes_gpio_and_analog(native_runner, firmware_source, tmp_path):
    swapped = firmware_source.with_name("tester_swapped.hex")
    assert swapped.is_file(), "known changed HEX fixture required for native control"
    dll = find_pic_runtime()
    original_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (dll, firmware_source)}
    baseline = native_runner.run(firmware_source)
    changed = native_runner.run(swapped)
    baseline_event = next(e for e in baseline.events if e.latch == 1)
    changed_event = next(e for e in changed.events if e.latch == 2)
    assert baseline_event.cycles == changed_event.cycles == 48830
    assert baseline_event.pc == changed_event.pc == 0x016
    assert baseline_event.time_s == changed_event.time_s == pytest.approx(0.120830, abs=1e-9)
    assert baseline.voltages["GP0"][-1] == pytest.approx(2.7739004674, abs=1e-6)
    assert baseline.led_currents_a["LED_GP0"][-1] == pytest.approx(0.0022609953266, abs=1e-9)
    assert baseline.voltages["GP1"][-1] < 1e-6
    assert changed.voltages["GP1"][-1] > 2.7
    assert changed.voltages["GP0"][-1] < 1e-6
    # The exact baseline acceptance criterion must actually fail for changed HEX.
    with pytest.raises(AssertionError):
        assert changed.events[-1].latch == 1
    assert baseline.source_hex == str(firmware_source.resolve())
    assert baseline.firmware_sha256 != changed.firmware_sha256
    assert baseline.time_s[-1] == pytest.approx(0.15)
    assert not list(tmp_path.iterdir()), "private native staging must clean up"
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in original_hashes} == original_hashes
    print(f"MEASUREMENT baseline pc=0x{baseline_event.pc:03X} cycle={baseline_event.cycles} "
          f"t={baseline_event.time_s:.9f} GP0={baseline.voltages['GP0'][-1]:.9f}V "
          f"LED0={baseline.led_currents_a['LED_GP0'][-1] * 1000:.9f}mA; "
          f"swapped latch=0x{changed.events[-1].latch:02X} GP1={changed.voltages['GP1'][-1]:.9f}V")
    print("VERDICT PASS native HEX drives GPIO and analog LED; changed HEX fails baseline latch control")


def test_input_transition_and_ballast_affect_real_native_capture(native_runner, firmware_source):
    no_power = native_runner.run(firmware_source, FirmwareSettings(gp3=PinStimulus(False)))
    pulse = native_runner.run(firmware_source, FirmwareSettings(gp3=PinStimulus(False, 0.10),
                                                               led_resistance_ohm=1000))
    assert no_power.events[-1].latch == 4
    assert no_power.voltages["GP2"][-1] > 2.7
    assert pulse.events[-1].latch == 1
    assert min(pulse.voltages["GP3"]) < 0.01
    assert max(pulse.voltages["GP3"]) > 2.99
    assert 0 < pulse.led_currents_a["LED_GP0"][-1] < 0.0022609953266
    print(f"MEASUREMENT GP3 LOW gives latch=0x{no_power.events[-1].latch:02X}; "
          f"GP3 rise at 100ms gives latch=0x{pulse.events[-1].latch:02X}; "
          f"1kohm LED0={pulse.led_currents_a['LED_GP0'][-1] * 1000:.9f}mA")
    print("VERDICT PASS native stimulus and load affect captured results")


def test_malformed_hex_control(firmware_source, tmp_path):
    valid = firmware_source.read_bytes()
    assert validate_hex(valid) == 0x3FC4
    lines = valid.decode("ascii").splitlines()
    lines[0] = lines[0][:-2] + "00"
    bad = tmp_path / "bad.hex"
    bad.write_text("\n".join(lines), encoding="ascii")
    with pytest.raises(FirmwareError, match="checksum"):
        FirmwareRunner().run(bad)
    print("MEASUREMENT valid HEX accepted; corrupted checksum rejected before native launch")
    print("VERDICT PASS malformed HEX negative control")


def test_missing_dll_control(firmware_source, tmp_path):
    with pytest.raises(FirmwareError, match="DLL unavailable"):
        FirmwareRunner(dll=tmp_path / "absent.dll").run(firmware_source)
    print("MEASUREMENT explicit nonexistent DLL raises FirmwareError")
    print("VERDICT PASS missing runtime control")


def test_execution_failure_control(firmware_source, tmp_path, native_runner):
    # Existing Python executable rejects ngspice's -b -n invocation, proving the
    # runner propagates a real subprocess failure instead of substituting data.
    with pytest.raises(FirmwareError, match="ngspice exited"):
        FirmwareRunner(exe=sys.executable, temp_root=tmp_path,
                       digital_cm=Path(find_ngspice_exe()).parent.parent / "lib/ngspice/digital.cm").run(firmware_source)
    assert not list(tmp_path.iterdir())
    print("MEASUREMENT wrong native executable exits nonzero; run raises and cleans staging")
    print("VERDICT PASS execution failure control")


def test_settings_controls():
    for settings in (FirmwareSettings(duration_s=0), FirmwareSettings(led_resistance_ohm=float("nan")),
                     FirmwareSettings(gp3=PinStimulus(True, 1.0))):
        with pytest.raises(FirmwareError):
            settings.validate()


def test_hex_extent_and_oscillator_controls(firmware_source):
    valid = firmware_source.read_bytes()
    assert validate_hex(valid) == 0x3FC4
    lines = valid.decode("ascii").splitlines()
    with pytest.raises(FirmwareError, match="EOF"):
        validate_hex("\n".join(lines[:-1]).encode("ascii"))
    config_line = next(i for i, line in enumerate(lines) if line.startswith(":02400E00"))
    record = bytearray.fromhex(lines[config_line][1:])
    record[4] = (record[4] & ~7) | 3  # EC mode instead of INTOSC
    record[-1] = (-sum(record[:-1])) & 255
    lines[config_line] = ":" + record.hex().upper()
    with pytest.raises(FirmwareError, match="external oscillator"):
        validate_hex("\n".join(lines).encode("ascii"))


def test_private_staging_handles_spaces(native_runner, firmware_source, tmp_path):
    staging_parent = tmp_path / "private native runs"
    staging_parent.mkdir()
    source = tmp_path / "user selected firmware.hex"
    source.write_bytes(firmware_source.read_bytes())
    result = FirmwareRunner(temp_root=staging_parent).run(source)
    assert result.events[-1].latch == 1
    assert result.source_hex == str(source.resolve())
    assert not list(staging_parent.iterdir())


def test_dialog_background_native_run_and_failure(native_runner, firmware_source):
    from PySide6.QtCore import QEventLoop, QTimer, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from pyvsm.ui.firmware_dialog import FirmwareDialog

    app = QApplication.instance() or QApplication([])
    dialog = FirmwareDialog(runner=native_runner)
    dialog.hex_path.setText(str(firmware_source))
    dialog.show()
    loop = QEventLoop()
    outcomes = []
    dialog.completed.connect(lambda result: outcomes.append(result))
    dialog.failed.connect(lambda message: outcomes.append(message))
    dialog.completed.connect(loop.quit)
    dialog.failed.connect(loop.quit)
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(45000)
    QTest.mouseClick(dialog.run_button, Qt.LeftButton)
    assert not dialog.run_button.isEnabled()
    assert dialog.worker.isRunning()
    loop.exec()
    assert dialog.worker.wait(5000)
    app.processEvents()
    assert len(outcomes) == 1 and not isinstance(outcomes[0], str)
    assert dialog.event_table.rowCount() == len(outcomes[0].events)
    assert "0x016" in [dialog.event_table.item(row, 1).text() for row in range(dialog.event_table.rowCount())]
    assert str(firmware_source.resolve()) in dialog.status.text()
    assert "2.2610 mA" in dialog.led_readout.text()
    assert dialog.run_button.isEnabled()
    assert len(dialog.pin_plot.listDataItems()) == 6
    assert len(dialog.current_plot.listDataItems()) == 3
    dialog.hex_path.setText("absent_firmware.hex")
    timer.start(45000)
    QTest.mouseClick(dialog.run_button, Qt.LeftButton)
    loop.exec()
    assert dialog.worker.wait(5000)
    app.processEvents()
    assert len(outcomes) == 2 and isinstance(outcomes[-1], str)
    assert dialog.last_result is None
    assert dialog.status.text().startswith("Failed:")
    assert not dialog.pin_plot.listDataItems()
    assert dialog.run_button.isEnabled()
    dialog.close()
    print("MEASUREMENT Qt Run executes native worker; six pin traces, three current traces, actual PC table; "
          "missing HEX clears capture and displays failure")
    print("VERDICT PASS dialog background execution and failure control")
