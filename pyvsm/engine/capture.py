"""A full native transient preserves time origins and internal device state."""
from dataclasses import dataclass, field
import math

from . import best_engine
from .base import SimulationError, SimulationResult
from .coordinator import SimulationCoordinator
from ..model import MCU_KINDS
from ..netlist import NetlistCompiler, ExtractedNetlist


def requires_full_transient(circuit):
    circuit = circuit.for_simulation()
    return bool(circuit.simulation) or any(
        c.kind.value in ("NE555", "LM741", "DCLOCK", "PATTERN_GEN", "SIGNAL_GEN", "CD4518", "SN7448", "DFF") or
        (c.kind.value in ("V_SOURCE", "I_SOURCE") and c.params.get("waveform", "DC") != "DC")
        for c in circuit.components.values())


@dataclass
class CaptureResult:
    simulation: SimulationResult
    extracted: ExtractedNetlist
    backend: str
    raw_trace: str = ""
    metadata: dict = field(default_factory=dict)


class TransientRunner:
    def __init__(self, engine=None):
        self.engine = engine

    def run(self, circuit, duration_s=None, max_step_s=None, uic=None, progress=None, cancelled=None):
        circuit = circuit.for_simulation()
        settings = circuit.simulation
        duration = duration_s if duration_s is not None else settings.get("duration_s", .15)
        step = max_step_s if max_step_s is not None else settings.get("max_step_s", duration / 2000)
        uic = uic if uic is not None else settings.get("uic", False)
        if not all(math.isfinite(v) and v > 0 for v in (duration, step)) or step > duration:
            raise SimulationError("transient duration/step must be finite, positive, and step <= duration")
        if duration > 60 or math.ceil(duration / step) > 200000:
            raise SimulationError("transient capture is limited to 60 seconds and 200000 requested intervals")
        if not isinstance(uic, bool):
            raise SimulationError("uic must be boolean")
        if any(c.kind in MCU_KINDS for c in circuit.components.values()):
            raise SimulationError("firmware MCU circuits require the firmware runner")
        cancelled = cancelled or (lambda: False)
        if cancelled():
            raise SimulationError("transient capture cancelled")
        compiler = NetlistCompiler()
        ext = compiler.extract(circuit)
        if not circuit.components or ext.has_errors:
            raise SimulationError("; ".join(d.message for d in ext.diagnostics if d.severity == "error") or "empty circuit")
        for probe in circuit.probes.values():
            if any(p not in ext.point_to_node for p in (probe.grid_pos, probe.reference) if p is not None):
                raise SimulationError(f"{probe.label}: unconnected or ambiguous voltage probe")
        engine = self.engine or best_engine()
        if engine is None:
            raise SimulationError("a real ngspice engine is required")
        if progress:
            progress(f"{engine.name}: full native transient, {duration:g} s")
        deck = compiler.to_spice(circuit, ext)
        result = engine.run_transient(deck, step, duration, uic=uic)
        if cancelled():
            raise SimulationError("transient capture cancelled; partial data discarded")
        SimulationCoordinator._validate_result(result, ext)
        if abs(result.time_s[-1] - duration) > max(1e-12, duration * 1e-8, 0.01 * step):        # see LibNgspiceEngine
            raise SimulationError("native transient ended before the requested stop time")
        if len(result.time_s) > 1000000:
            raise SimulationError("native transient returned more than 1000000 samples")
        return CaptureResult(result, ext, f"{engine.name}, full native transient", result.raw_log,
                             {"analysis": "transient", "duration_s": duration,
                              "max_step_s": step, "uic": uic, "deck": deck})
