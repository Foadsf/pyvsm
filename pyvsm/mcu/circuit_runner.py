"""Run firmware against the user's extracted schematic, with explicit capture scope."""
from dataclasses import dataclass, field
import math
from pathlib import Path

from ..engine import best_engine
from ..engine.base import SimulationResult
from ..model import MCU_KINDS, parse_spice_value
from ..netlist import ExtractedNetlist
from ..tempdirs import TemporaryDirectory
from .common import MCUError, CaptureCancelled
from .networks import extract_circuit


@dataclass
class CircuitRunResult:
    simulation: SimulationResult
    extracted: ExtractedNetlist
    raw_trace: str
    backend: str
    metadata: dict = field(default_factory=dict)


class CircuitFirmwareRunner:
    def __init__(self, engine=None, temp_root=None):
        self.engine = engine
        self.temp_root = temp_root

    def run(self, circuit, duration_s=.15, max_step_s=.001, progress=None, cancelled=None):
        circuit = circuit.for_simulation()
        if not all(math.isfinite(x) and x > 0 for x in (duration_s, max_step_s)):
            raise MCUError("capture duration and step must be finite and positive")
        if duration_s > 2 or math.ceil(duration_s / max_step_s) > 5000:
            raise MCUError("capture is limited to 2 seconds and 5000 coupling intervals")
        mcus = [c for c in circuit.components.values() if c.kind in MCU_KINDS]
        if len(mcus) != 1:
            raise MCUError("this MVP capture requires exactly one firmware MCU")
        comp = mcus[0]
        source = Path(comp.params.get("firmware", "")).expanduser()
        if not source.is_file():
            raise MCUError(f"{comp.ref}: select an existing firmware file in device properties")
        compiler, ext = extract_circuit(circuit)
        # Same rule as the analog transient: a probe must identify exactly one net,
        # otherwise its trace would silently vanish from the published capture.
        for probe in circuit.probes.values():
            if any(p not in ext.point_to_node for p in (probe.grid_pos, probe.reference) if p is not None):
                raise MCUError(f"{probe.label}: unconnected or ambiguous voltage probe")
        clock =parse_spice_value(comp.params["clock_hz"])
        if not math.isfinite(clock) or clock <= 0 or int(clock) != clock:
            raise MCUError("MCU clock must be a positive integer frequency")
        callback = progress or (lambda message: None)
        stop = cancelled or (lambda: False)
        if stop():
            raise CaptureCancelled("MCU capture cancelled")
        callback(f"Compiling {comp.ref}: {comp.kind.value}, actual schematic nets")
        with TemporaryDirectory(prefix="pyvsm_circuit_", dir=self.temp_root) as directory:
            workdir = Path(directory)
            if comp.kind.value == "PIC12F629":
                from .pic12_capture import run_pic12
                result = run_pic12(circuit, comp, source, int(clock), compiler, ext,
                                   duration_s, min(max_step_s, 1e-5), workdir, callback, stop)
            else:
                from .digital_capture import run_digital
                engine = self.engine or best_engine()
                if engine is None:
                    raise MCUError("a real ngspice engine is required for the schematic")
                result = run_digital(circuit, comp, source, int(clock), compiler, ext,
                                     duration_s, max_step_s, workdir, engine, callback, stop)
            if stop():
                raise CaptureCancelled("MCU capture cancelled; partial data was discarded")
            from ..engine.coordinator import SimulationCoordinator
            SimulationCoordinator._validate_result(result.simulation, ext)
            if result.simulation.time_s[-1] + max_step_s < duration_s:
                raise MCUError("native capture ended before the requested duration")
            callback(f"Complete: {len(result.simulation.time_s)} real samples")
            return result
