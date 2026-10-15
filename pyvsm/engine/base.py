"""Engine-neutral types shared by every ngspice adapter. No Qt imports."""

from __future__ import annotations

import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class SimulationError(RuntimeError):
    pass


@dataclass
class SimulationResult:
    time_s: list[float] = field(default_factory=list)
    node_voltages: dict[str, list[float]] = field(default_factory=dict)      # "n1" -> samples
    branch_currents: dict[str, list[float]] = field(default_factory=dict)    # "i(v1)" -> samples
    raw_log: str = ""

    def v(self, node: str, index: int = -1) -> float:
        """Voltage of `node` at sample `index` (default: last). Ground is always 0."""
        if node == "0":
            return 0.0
        return self.node_voltages[node.lower()][index]

    def i(self, name: str, index: int = -1) -> float:
        key = name.lower()
        if not key.startswith("i("):
            key = f"i({key})"
        return self.branch_currents[key][index]


@dataclass
class EngineStatus:
    name: str
    available: bool
    detail: str = ""


class SimulationEngine(ABC):
    """Takes decks WITHOUT an analysis card; the engine appends .op / .tran itself."""

    name = "engine"

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def run_dc_op(self, spice_deck: str) -> SimulationResult: ...

    @abstractmethod
    def run_transient(self, spice_deck: str, t_step: float, t_stop: float,
                      uic: bool | None = None) -> SimulationResult: ...

    def status(self) -> EngineStatus:
        return EngineStatus(self.name, self.is_available())


def with_analysis(deck: str, analysis: str) -> str:
    """Insert an analysis card just before .end (decks must end in .end)."""
    lines = [ln for ln in deck.splitlines() if ln.strip().lower() != ".end"]
    return "\n".join(lines + [analysis, ".end"]) + "\n"


def tran_card(t_step: float, t_stop: float, uic: bool) -> str:
    if not all(math.isfinite(t) and t > 0 for t in (t_step, t_stop)) or t_step > t_stop:
        raise SimulationError("transient step and stop must be finite, positive, and step <= stop")
    # tmax = t_step keeps the adaptive stepper from skipping over fast switching inside a slice.
    return f".tran {t_step:.9g} {t_stop:.9g} 0 {t_step:.9g}" + (" uic" if uic else "")


_BRANCH = re.compile(r"^(.+)#branch$")
_V_OF = re.compile(r"^v\((.+)\)$")
_I_OF = re.compile(r"^i\((.+)\)$")


def normalize_vector(name: str, vtype: str) -> tuple[str, str] | None:
    """Map a raw ngspice vector name to ('time'|'v'|'i', canonical name); None for ignorable ones."""
    n = name.strip().lower()
    if n == "time" or vtype == "time":
        return ("time", "time")
    m = _BRANCH.match(n)
    if m:
        return ("i", f"i({m.group(1)})")
    m = _I_OF.match(n)
    if m:
        return ("i", f"i({m.group(1)})")
    m = _V_OF.match(n)
    if m:
        n = m.group(1)
    if vtype == "current":
        return ("i", f"i({n})")
    if n in ("0", "gnd") or n.startswith("@"):
        return None
    return ("v", n)


def build_result(vectors: list[tuple[str, str, list[float]]], log: str = "") -> SimulationResult:
    """vectors: (raw_name, type_name, samples)."""
    res = SimulationResult(raw_log=log)
    lengths = {len(s) for _, _, s in vectors}
    if not vectors or len(lengths) != 1 or 0 in lengths:
        raise SimulationError("ngspice returned empty or unequal-length vectors")
    if any(not math.isfinite(value) for _, _, values in vectors for value in values):
        raise SimulationError("ngspice returned non-finite samples")
    length = next(iter(lengths))
    for raw, vtype, samples in vectors:
        norm = normalize_vector(raw, vtype)
        if norm is None:
            continue
        kind, name = norm
        if kind == "time":
            res.time_s = list(samples)
        elif kind == "v":
            res.node_voltages[name] = list(samples)
        else:
            res.branch_currents[name] = list(samples)
    if not res.time_s:  # .op has no time axis
        res.time_s = [0.0] * length
    elif any(b <= a for a, b in zip(res.time_s, res.time_s[1:])):
        raise SimulationError("ngspice returned a non-increasing time axis")
    return res
