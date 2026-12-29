"""The program works on a computer that has nothing but PyVSM, whatever the user is called."""
from __future__ import annotations

import io
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from pyvsm import selftest
from pyvsm.backends.common import BackendError
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import capture, client
from pyvsm.model import ComponentKind as K
from pyvsm.model.demos import voltage_divider
from pyvsm.model.io import load_complete_circuit
from pyvsm.ui.counter_dock import measure_counter_waveform

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
MODELS = ("analog.cm", "digital.cm", "xtradev.cm")      # those that PyVSM loads
ATMEGA_LED = Path(capture.__file__).parents[1] / "mcu" / "examples" / "ATMEGA328P" / "high.json"


def installed_models() -> list[Path]:
    """On Linux ngspice loads its models itself, so the list of the engine is empty there."""
    LibNgspiceEngine().load_models()
    loaded = [Path(m) for m in LibNgspiceEngine._code_models]
    folder = next((d for d in Path("/usr/lib").glob("**/ngspice") if (d / "analog.cm").is_file()), None) if not loaded else None
    return [folder / name for name in MODELS if (folder / name).is_file()] if folder else loaded


@needs_ngspice
@pytest.mark.parametrize("name, short", [("Jörg Smith", True), ("Жанна Smith", True), ("Жанна Smith", False)])
def test_ngspice_works_in_the_folder_of_any_user(tmp_path, name, short):
    """Without short names as on many a second drive."""
    folder = tmp_path / name
    folder.mkdir()
    models = installed_models()
    if not models:
        pytest.skip("this ngspice has no code models")
    for model in models:
        shutil.copy2(model, folder)
    # The library is loaded once per process, so this needs a new one.
    code = "" if short else "from pyvsm.engine import ngspice_lib; ngspice_lib._short_name = lambda path: path; "
    code += "from pyvsm.selftest import check_library; import os; a = os.getcwd(); print(ascii(check_library())); assert os.getcwd() == a"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "NGSPICE_CODE_MODEL_DIR": str(folder), "PYTHONUTF8": "1"})
    assert done.returncode == 0, done.stderr[-800:]
    assert f"codemodels={len(models)}" in done.stdout


@needs_ngspice
def test_atmega_capture_without_simavr_uses_the_built_in_core(monkeypatch):
    def missing(_workdir):
        raise BackendError("could not resolve WSL home")
    monkeypatch.setattr("pyvsm.mcu.avr_build.build_avr_bridge", missing)
    circuit = load_complete_circuit(ATMEGA_LED)
    runner = capture.capture_runner(circuit)
    assert isinstance(runner, capture.LiveCaptureRunner)
    result = runner.run(circuit, duration_s=0.01)
    assert "simavr is not available" in result.backend
    assert result.simulation.time_s[-1] == pytest.approx(0.01, rel=1e-3)
    part = next(c for c in circuit.components.values() if c.kind == K.ATMEGA328P)
    assert max(max(y) for y in result.simulation.node_voltages.values()) > 2
    # Who asks for simavr gets simavr or its error, never another core.
    circuit.set_param(part.ref, "core", "simavr")
    assert not isinstance(capture.capture_runner(circuit), capture.LiveCaptureRunner)


def test_atmega_capture_uses_simavr_where_it_works(monkeypatch):
    monkeypatch.setattr("pyvsm.mcu.avr_build.build_avr_bridge", lambda _workdir: (["bridge"], {}))
    assert not isinstance(capture.capture_runner(load_complete_circuit(ATMEGA_LED)), capture.LiveCaptureRunner)


@needs_ngspice
def test_self_test_runs_a_live_simulation():
    assert selftest.check_live(voltage_divider(), 0.01) >= 0.01


def test_self_test_prints_a_folder_that_the_output_cannot_spell(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    monkeypatch.setattr(selftest, "check_library", lambda: "libngspice=C:/Жанна/ngspice.dll")
    monkeypatch.setattr(selftest, "check_live", lambda *a: 0.02)
    assert selftest.main() == 0
    sys.stdout.flush()
    assert raw.getvalue().startswith(b"SELF-TEST OK: libngspice=C:/\\u0416")


def test_self_test_fails_when_the_live_worker_does_not_start(monkeypatch):
    monkeypatch.setattr(client.LiveClient, "_spare", None)
    monkeypatch.setattr(client, "worker_command", lambda: [sys.executable, "-c", "raise SystemExit('no worker')"])
    with pytest.raises(RuntimeError, match="no worker"):
        selftest.check_live(voltage_divider(), 0.01, timeout_s=20)


def test_counter_measures_a_long_run_at_once():
    """It runs in the window at every refresh, so its time must not grow with the square of the edges."""
    t = np.linspace(0, 20, 400_001)
    begin = time.perf_counter()
    m = measure_counter_waveform(t, np.where((t * 1000) % 1 < 0.25, 5.0, 0.0))
    assert time.perf_counter() - begin < 1
    assert m.frequency_hz == pytest.approx(1000, rel=1e-3) and m.duty_pct == pytest.approx(25, abs=0.5)
    assert abs(m.rising_edges - 20_000) <= 1 and math.isclose(m.pulse_width_s, 250e-6, rel_tol=0.02)
