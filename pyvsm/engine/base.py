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
class ACResult:
    freq_hz: list[float] = field(default_factory=list)
    node_complex: dict[str, list[complex]] = field(default_factory=dict)     # "n1" -> complex samples
    raw_log: str = ""

    def mag_db(self, node: str) -> list[float]:
        if node == "0":
            return [-240.0] * len(self.freq_hz)
        return [20.0 * math.log10(max(abs(z), 1e-12)) for z in self.node_complex[node.lower()]]

    def phase_deg(self, node: str) -> list[float]:
        if node == "0":
            return [0.0] * len(self.freq_hz)
        return [math.degrees(math.atan2(z.imag, z.real)) for z in self.node_complex[node.lower()]]


@dataclass
class DCSweepResult:
    sweep_name: str = ""
    sweep_values: list[float] = field(default_factory=list)
    node_voltages: dict[str, list[float]] = field(default_factory=dict)
    branch_currents: dict[str, list[float]] = field(default_factory=dict)
    raw_log: str = ""


@dataclass
class NoiseResult:
    freq_hz: list[float] = field(default_factory=list)
    onoise_spectrum: list[float] = field(default_factory=list)
    inoise_spectrum: list[float] = field(default_factory=list)
    raw_log: str = ""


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

    def run_ac(self, spice_deck: str, sweep_mode: str, points: int,
               f_start: float, f_stop: float) -> ACResult:
        raise SimulationError(f"{self.name} does not support AC frequency sweep analysis")

    def run_dc_sweep(self, spice_deck: str, source: str,
                     v_start: float, v_stop: float, v_step: float) -> DCSweepResult:
        raise SimulationError(f"{self.name} does not support DC transfer sweep analysis")

    def run_noise(self, spice_deck: str, out_node: str, source: str,
                  sweep_mode: str, points: int, f_start: float, f_stop: float) -> NoiseResult:
        raise SimulationError(f"{self.name} does not support noise analysis")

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


def ac_card(sweep_mode: str, points: int, f_start: float, f_stop: float) -> str:
    mode = sweep_mode.strip().lower()
    if mode in ("decades", "dec"):
        mode = "dec"
    elif mode in ("octaves", "oct"):
        mode = "oct"
    elif mode in ("linear", "lin"):
        mode = "lin"
    else:
        raise SimulationError(f"unsupported AC sweep mode {sweep_mode!r}; use dec, oct, or lin")
    if isinstance(points, bool) or not isinstance(points, int) or points < 2 or points > 10000:
        raise SimulationError("AC sweep points must be an integer between 2 and 10000")
    if not all(math.isfinite(f) and f > 0 for f in (f_start, f_stop)) or f_start >= f_stop:
        raise SimulationError("AC start and stop frequencies must be finite, positive, and f_start < f_stop")
    return f".ac {mode} {points} {f_start:.9g} {f_stop:.9g}"


def build_ac_result(vectors: list[tuple[str, str, list[complex]]], log: str = "") -> ACResult:
    res = ACResult(raw_log=log)
    lengths = {len(s) for _, _, s in vectors}
    if not vectors or len(lengths) != 1 or 0 in lengths:
        raise SimulationError("ngspice returned empty or unequal-length AC vectors")
    for raw, vtype, samples in vectors:
        n = raw.strip().lower()
        if n == "frequency" or vtype == "frequency":
            res.freq_hz = [float(z.real) for z in samples]
            continue
        norm = normalize_vector(raw, vtype)
        if norm is not None and norm[0] == "v":
            res.node_complex[norm[1]] = list(samples)
    if not res.freq_hz:
        raise SimulationError("ngspice AC analysis returned no frequency vector")
    return res


def dc_card(source: str, v_start: float, v_stop: float, v_step: float) -> str:
    src = source.strip()
    if not src:
        raise SimulationError("DC sweep requires a source name")
    if not all(math.isfinite(x) for x in (v_start, v_stop, v_step)) or v_step == 0:
        raise SimulationError("DC sweep start, stop, and non-zero step must be finite")
    if (v_stop - v_start) * v_step <= 0:
        raise SimulationError("DC sweep step sign must move from start toward stop")
    return f".dc {src} {v_start:.9g} {v_stop:.9g} {v_step:.9g}"


def noise_card(out_node: str, source: str, sweep_mode: str, points: int,
               f_start: float, f_stop: float) -> str:
    card_ac = ac_card(sweep_mode, points, f_start, f_stop).split(None, 1)[1]
    node = out_node.strip()
    src = source.strip()
    if not node or node == "0":
        raise SimulationError("Noise analysis requires a non-ground output node")
    if not src:
        raise SimulationError("Noise analysis requires an input source")
    return f".noise v({node}) {src} {card_ac}"


def build_dc_sweep_result(vectors: list[tuple[str, str, list[float]]], log: str = "") -> DCSweepResult:
    if not vectors:
        raise SimulationError("ngspice DC sweep returned no vectors")
    # The swept value is "v-sweep", "i-sweep" or similar; libngspice does not list it first.
    axis = next((k for k, v in enumerate(vectors) if "-sweep" in v[0].lower()), 0)
    sweep_name, _stype, sweep_vals = vectors[axis]
    res = DCSweepResult(sweep_name=sweep_name.strip().lower(), sweep_values=list(sweep_vals), raw_log=log)
    for raw, vtype, samples in [*vectors[:axis], *vectors[axis + 1:]]:
        norm = normalize_vector(raw, vtype)
        if norm is None:
            continue
        kind, name = norm
        if kind == "v":
            res.node_voltages[name] = list(samples)
        elif kind == "i":
            res.branch_currents[name] = list(samples)
    return res


def build_noise_result(vectors: list[tuple[str, str, list[float]]], log: str = "") -> NoiseResult:
    res = NoiseResult(raw_log=log)
    for raw, vtype, samples in vectors:
        n = raw.strip().lower()
        if n == "frequency" or vtype == "frequency":
            res.freq_hz = list(samples)
        elif "onoise" in n:
            res.onoise_spectrum = list(samples)
        elif "inoise" in n:
            res.inoise_spectrum = list(samples)
    if not res.freq_hz or not res.onoise_spectrum:
        raise SimulationError("ngspice noise analysis returned no frequency/onoise vectors")
    return res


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
