"""Headless runner: load project -> build netlist -> configure simulator ->
bounded run -> export traces.

Exit codes: 0 success, 1 malformed input, 2 simulation failure.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from ..cli.export import write_waves
from ..container import ContainerError
from ..container import open as open_container
from ..errors import DeviceError, KernelError
from ..kernel.device import DeviceModel
from ..kernel.simulator import SimState, Simulator
from ..netlist.reader import extract

# Concrete default for the DEFAULT_UNKNOWN step count (U-003 convention).
DEFAULT_STEPS = 10


def run(
    project_path: str,
    duration: float | str,
    output: str,
    fmt: str = "csv",
    devices: Sequence[DeviceModel] | None = None,
) -> int:
    """Execute a bounded headless simulation and export waveforms.

    Returns an exit code: 0 success, 1 malformed input, 2 simulation failure.
    """
    # --- load container (Slice 1) -------------------------------------
    try:
        project = open_container(project_path)
    except (ContainerError, OSError) as exc:
        print(f"pyvsm: malformed input: {exc}", file=sys.stderr, flush=True)
        return 1

    # --- parse duration ------------------------------------------------
    try:
        duration_seconds = float(duration)
    except (TypeError, ValueError) as exc:
        print(f"pyvsm: invalid duration {duration!r}: {exc}", file=sys.stderr, flush=True)
        return 1
    if duration_seconds < 0:
        print("pyvsm: duration must be >= 0", file=sys.stderr, flush=True)
        return 1

    # --- build (synthetic) netlist (Slice 1; U-002 opaque) -------------
    _netlist = extract(project)

    # --- configure simulator ------------------------------------------
    steps = 0 if duration_seconds == 0 else DEFAULT_STEPS
    dt = (duration_seconds / steps) if steps > 0 else 0.0
    horizon = duration_seconds

    simulator = Simulator.create(_netlist, dt=dt, horizon=horizon)
    device_list = list(devices) if devices is not None else []
    simulator.initialize(device_list)

    # --- bounded run ---------------------------------------------------
    states: list[SimState] = []
    try:
        if steps > 0:
            states = simulator.run(steps)
        else:
            # duration == 0: no steps, initial state only.
            states = [SimState(time=0.0, ports=simulator.trace(), events=[])]
    except (KernelError, DeviceError) as exc:
        print(f"pyvsm: simulation failure: {exc}", file=sys.stderr, flush=True)
        return 2

    # --- export --------------------------------------------------------
    try:
        write_waves(output, states, fmt)
    except (OSError, ValueError) as exc:
        print(f"pyvsm: export failure: {exc}", file=sys.stderr, flush=True)
        return 2

    return 0
