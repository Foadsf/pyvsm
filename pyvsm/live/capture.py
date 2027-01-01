"""Batch capture of circuits whose controllers run in the live engine, and the choice of a runner."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ..engine.base import SimulationError, SimulationResult
from ..engine.capture import CaptureResult, TransientRunner
from ..model import BUILT_IN_MCUS, DEVICE_KINDS, MCU_KINDS, CircuitGraph, ComponentKind as K, chip_name
from ..tempdirs import TemporaryDirectory
from .client import LiveClient
from .session import live_support

MAX_SAMPLES = 1_000_000


class LiveCaptureRunner:
    """Same interface as the other runners; the work is done in a process of its own."""

    def __init__(self, note: str = "") -> None:
        self.note = note                            # why this runner and not another, for the user

    def run(self, circuit: CircuitGraph, duration_s=None, max_step_s=None, progress=None, cancelled=None,
            base_dir=".") -> CaptureResult:
        circuit = circuit.for_simulation()
        duration = duration_s if duration_s is not None else circuit.simulation.get("duration_s", .15)
        if not math.isfinite(duration) or not 0 < duration <= 60:
            raise SimulationError("the capture duration must be between 0 and 60 seconds")
        if max_step_s is not None and not (math.isfinite(max_step_s) and 0 < max_step_s):
            raise SimulationError("the largest step must be finite and positive")
        reason = live_support(circuit)
        if reason:
            raise SimulationError(reason)
        client = LiveClient(circuit, base_dir, run=False, max_step=max_step_s)
        t, volts, amps, count, notes, extracted = [], {}, {}, 0, set(), None
        steps, done = max(20, math.ceil(duration / 0.05)), 0
        try:
            for k in range(steps):
                client.step(duration / steps)
            while done < steps:
                if cancelled and cancelled():
                    raise SimulationError("capture cancelled; partial data discarded")
                for message in client.poll(0.05):
                    if message[0] == "error":
                        raise SimulationError(message[1])
                    if message[0] != "frame":
                        continue
                    frame = message[1]
                    done, extracted = frame["steps"], frame["extracted"]
                    t.append(frame["t"])
                    count += len(frame["t"])
                    if count > MAX_SAMPLES:
                        raise SimulationError("the capture has more than 1000000 samples; choose a shorter duration")
                    for store, key in ((volts, "v"), (amps, "i")):
                        for name, y in frame[key].items():
                            store.setdefault(name, []).append(y)
                    notes |= {f"{ref}: {text}" for unit in (frame["cores"], frame["devices"]) for ref, state in unit.items() for text in state["messages"]}
                    if progress:
                        progress(f"built-in controller and ngspice, {100 * done / steps:.0f} %")
            result = SimulationResult(
                time_s=np.concatenate(t).tolist(),
                node_voltages={n: np.concatenate(y).tolist() for n, y in volts.items()},
                branch_currents={n: np.concatenate(y).tolist() for n, y in amps.items()},
                raw_log="\n".join(sorted(notes)))
        finally:
            client.close()
        backend = "ngspice with built-in controller, continuous transient" + (f" ({self.note})" if self.note else "")
        return CaptureResult(result, extracted, backend, result.raw_log,
                             {"analysis": "transient", "duration_s": duration, "max_step_s": max_step_s})


def simavr_works() -> bool:
    """Whether captures can use simavr. On Windows it runs in WSL, which most computers do not have."""
    from ..backends.common import BackendError
    from ..mcu.avr_build import build_avr_bridge
    try:
        with TemporaryDirectory(prefix="pyvsm_bridge_") as directory:
            build_avr_bridge(Path(directory))
    except (BackendError, OSError):
        return False
    return True


def capture_runner(circuit: CircuitGraph):
    """The runner that simulates every controller of the circuit."""
    circuit = circuit.for_simulation()
    kinds = [c.kind for c in circuit.components.values()]
    firmware = [k for k in kinds if k in MCU_KINDS]
    if any(k in BUILT_IN_MCUS or k in DEVICE_KINDS for k in kinds) or len(firmware) > 1:
        return LiveCaptureRunner()
    if firmware == [K.ATMEGA328P]:
        part = next(c for c in circuit.components.values() if c.kind == K.ATMEGA328P)
        if chip_name(part) != "ATmega328P":
            return LiveCaptureRunner()
        if part.params.get("core") != "simavr" and not simavr_works():
            return LiveCaptureRunner("simavr is not available")
    for part in circuit.components.values():
        if part.kind == K.PIC12F629 and chip_name(part) != "PIC12F629":
            return LiveCaptureRunner()
        if part.kind in (K.PIC18F452, K.PIC16F84A) and chip_name(part) != part.kind.value:
            return LiveCaptureRunner()
    if firmware:
        from ..mcu.circuit_runner import CircuitFirmwareRunner
        return CircuitFirmwareRunner()
    return TransientRunner()


__all__ = ["LiveCaptureRunner", "capture_runner"]
