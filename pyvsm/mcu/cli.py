"""Reproducible native schematic captures and editable firmware examples."""
import json
from pathlib import Path

from ..model import ComponentKind as K, load_complete_circuit, save_project
from ..model.mcu_demos import mcu_led_circuit
from .circuit_runner import CircuitFirmwareRunner
from .firmware_examples import build_feedback


def create_examples(directory):
    directory = Path(directory).resolve()
    projects = []
    for kind in (K.PIC12F629, K.ATMEGA328P, K.PIC18F452):
        target = directory / kind.value
        for inverted in (False, True):
            image = build_feedback(kind.value, target / ("inverted" if inverted else "normal"), invert=inverted)
            project = target / ("inverted.json" if inverted else "high.json")
            save_project(mcu_led_circuit(kind, image.path), project)
            projects.append(str(project))
            if not inverted:
                project = target / "input-low.json"
                save_project(mcu_led_circuit(kind, image.path, input_high=False), project)
                projects.append(str(project))
    return projects


def simulate(project, duration, step, output=None):
    if output and not Path(output).resolve().parent.is_dir():       # before a long capture, not after it
        raise ValueError(f"the folder of {output} does not exist")
    circuit = load_complete_circuit(project)
    from ..live.capture import capture_runner
    runner = capture_runner(circuit)
    if isinstance(runner, CircuitFirmwareRunner):
        duration, step = duration if duration is not None else .01, step if step is not None else .001
    result = runner.run(circuit, duration_s=duration, max_step_s=step)
    from ..engine.coordinator import SimulationCoordinator
    coordinator = SimulationCoordinator(None)
    coordinator.publish_capture(circuit, result.simulation, result.extracted)
    data = {"backend": result.backend, "metadata": result.metadata,
            "time_s": result.simulation.time_s,
            "node_voltages": result.simulation.node_voltages,
            "branch_currents": result.simulation.branch_currents,
            "pin_to_node": result.extracted.pin_to_node, "cpu_trace": result.raw_trace,
            "voltage_probes": {p.label: coordinator.probe_series(circuit, p.probe_id) for p in circuit.probes.values()},
            "current_probes": {p.label: coordinator.current_probe_series(circuit, p.probe_id) for p in circuit.current_probes.values()}}
    text = json.dumps(data, indent=2, allow_nan=False)
    if output:
        Path(output).write_text(text, encoding="utf-8")
        print(f"Captured {len(data['time_s'])} samples with {result.backend}; wrote {output}")
    else:
        print(text)
    return 0
