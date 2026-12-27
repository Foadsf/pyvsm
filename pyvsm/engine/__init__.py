"""Engine selection. Preference: in-process libngspice, then `ngspice -b`."""

from __future__ import annotations

from .base import (ACResult, DCSweepResult, EngineStatus, NoiseResult, SimulationEngine,
                   SimulationError, SimulationResult)
from .coordinator import SimulationCoordinator
from .ngspice_cli import CliNgspiceEngine
from .ngspice_lib import LibNgspiceEngine
from .sweeps import (ConformanceResult, FamilySweepResult, TransferFunctionResult, check_conformance,
                     run_monte_carlo, run_parametric_sweep, run_temperature_sweep, run_transfer_function)


def available_engines() -> list[SimulationEngine]:
    return [e for e in (LibNgspiceEngine(), CliNgspiceEngine()) if e.is_available()]


def best_engine() -> SimulationEngine | None:
    found = available_engines()
    return found[0] if found else None


__all__ = ["ACResult", "DCSweepResult", "NoiseResult", "FamilySweepResult", "TransferFunctionResult",
           "ConformanceResult", "EngineStatus", "SimulationEngine", "SimulationError", "SimulationResult",
           "SimulationCoordinator", "CliNgspiceEngine", "LibNgspiceEngine", "available_engines", "best_engine",
           "run_parametric_sweep", "run_monte_carlo", "run_temperature_sweep", "run_transfer_function",
           "check_conformance"]
