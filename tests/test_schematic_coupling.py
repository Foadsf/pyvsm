"""Firmware and changed electrical nets must affect a real wired LED."""
from pathlib import Path
import math
import pytest

from pyvsm.model import ComponentKind as K, load_project, save_project
from pyvsm.model.mcu_demos import mcu_led_circuit
from pyvsm.mcu.circuit_runner import CircuitFirmwareRunner
from pyvsm.mcu.firmware_examples import build_feedback
from pyvsm.mcu.common import MCUError, CaptureCancelled


KINDS = (K.PIC12F629, K.ATMEGA328P, K.PIC18F452)


def led_current(capture):
    return capture.simulation.i("Vsense_LED1")


@pytest.mark.parametrize("kind", KINDS)
def test_actual_schematic_firmware_input_and_wire_controls(tmp_path, kind):
    normal = build_feedback(kind.value, tmp_path / "normal")
    changed = build_feedback(kind.value, tmp_path / "inverted", invert=True)
    graph = mcu_led_circuit(kind, normal.path)
    runner = CircuitFirmwareRunner(temp_root=tmp_path)
    baseline = runner.run(graph, duration_s=.004, max_step_s=.001)
    current = led_current(baseline)
    assert current > .0005, baseline.raw_trace
    assert current < .012, "LED ballast must remain in series; a bypass must fail"
    assert baseline.simulation.time_s[-1] >= .004
    assert "cycles=" in baseline.raw_trace
    assert all(math.isfinite(v) for values in baseline.simulation.node_voltages.values() for v in values)
    if kind == K.PIC12F629:
        assert "XU1" in baseline.metadata["deck"]
    graph.set_param("U1", "firmware", str(changed.path))
    wrong_hex = runner.run(graph, duration_s=.004, max_step_s=.001)
    assert abs(led_current(wrong_hex)) < 1e-6
    with pytest.raises(AssertionError):
        assert led_current(wrong_hex) > .0005
    low_input = mcu_led_circuit(kind, normal.path, input_high=False)
    input_control = runner.run(low_input, duration_s=.004, max_step_s=.001)
    assert abs(led_current(input_control)) < 1e-6
    graph.set_param("U1", "firmware", str(normal.path))
    led = graph.components["LED1"]
    anode = led.pin_world("A")
    before = len(graph.wires)
    for wire_id, wire in list(graph.wires.items()):
        if anode in (wire.start, wire.end):
            graph.remove_wire(wire_id)
    assert len(graph.wires) == before - 1
    disconnected = runner.run(graph, duration_s=.004, max_step_s=.001)
    assert abs(led_current(disconnected)) < 1e-6
    with pytest.raises(AssertionError):
        assert led_current(disconnected) > .0005
    print(f"SCHEMATIC {kind.value} LED={current:.12g} A changed_HEX={led_current(wrong_hex):.12g} A "
          f"input_LOW={led_current(input_control):.12g} A wire_OPEN={led_current(disconnected):.12g} A")
    print("CONTROLS same LED-high checker rejected changed HEX and changed wire; native input LOW also turns LED off")
    if kind == K.PIC12F629:
        assert baseline.metadata["transport"] == "surfacekit.run_cli"
    # Reopen the user's editable saved project, not a standalone hidden fixture.
    save_project(low_input, tmp_path / "input-low.json")
    opened = load_project(tmp_path / "input-low.json")
    assert opened.to_dict() == low_input.to_dict()


def test_invalid_supply_missing_firmware_and_cancellation(tmp_path):
    normal = build_feedback("PIC12F629", tmp_path)
    graph = mcu_led_circuit(K.PIC12F629, normal.path)
    runner = CircuitFirmwareRunner(temp_root=tmp_path)
    with pytest.raises(CaptureCancelled):
        runner.run(graph, cancelled=lambda: True)
    graph.set_param("V1", "dc", "0")
    with pytest.raises(MCUError, match="supply"):
        runner.run(graph, duration_s=.001)
    graph.set_param("V1", "dc", "3")
    graph.set_param("U1", "firmware", str(tmp_path / "missing.hex"))
    with pytest.raises(MCUError, match="existing firmware"):
        runner.run(graph)
