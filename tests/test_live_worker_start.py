"""The simulation process uses the PyVSM of the window, whatever lies in the current folder."""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

import pyvsm
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.client import LiveClient, worker_command
from pyvsm.model.demos import voltage_divider


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """A folder with another `pyvsm` and with files named as modules of Python that the worker imports."""
    (tmp_path / "pyvsm" / "live").mkdir(parents=True)
    trap = f"open({str(tmp_path / 'was run')!r}, 'w').close()\nraise ImportError('the wrong module')\n"
    for name in ("pyvsm/__init__.py", "pyvsm/live/__init__.py", "pyvsm/live/worker.py", "pickle.py", "numpy.py"):
        (tmp_path / name).write_text(trap)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(LiveClient, "_spare", None)
    return tmp_path


@pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
def test_a_run_ignores_modules_in_the_current_folder(planted):
    client, end, reached = LiveClient(voltage_divider(), speed=0), time.monotonic() + 60, 0.0
    try:
        while not reached and time.monotonic() < end:
            for kind, *rest in client.wait_frame(timeout=60):
                assert kind != "error", rest
                if kind == "frame":
                    reached = rest[0]["time"]
    finally:
        client.close()
    assert reached > 0 and not (planted / "was run").exists()


@pytest.mark.parametrize("options", [[], ["-I"]])
def test_the_worker_has_the_same_package_with_and_without_isolation(planted, options):
    code = worker_command()[-1].split("from pyvsm.live.worker")[0] + "import pickle; print(pyvsm.__file__)"
    done = subprocess.run([sys.executable, *options, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == pyvsm.__file__, done.stderr
    assert not (planted / "was run").exists()
