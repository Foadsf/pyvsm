import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from pyvsm.engine import available_engines
from pyvsm.engine.fallback_solver import TestFallbackEngine


def _engines():
    found = available_engines()
    if not found and os.environ.get("NGSPICE_OPTIONAL") == "1":
        return [TestFallbackEngine()]
    return found


def pytest_generate_tests(metafunc):
    """Tests taking an `engine` argument run once per real engine found on the host (lib + cli)."""
    if "engine" in metafunc.fixturenames:
        engines = _engines()
        if not engines:  # ngspice-marked tests FAIL (not skip) when nothing is installed
            metafunc.parametrize("engine", [pytest.param(None, id="no-engine")])
        else:
            metafunc.parametrize("engine", engines, ids=[e.name for e in engines])


@pytest.fixture(autouse=True)
def _require_engine(request):
    if "engine" in request.fixturenames and request.getfixturevalue("engine") is None:
        pytest.fail("no ngspice engine found; install ngspice or set NGSPICE_OPTIONAL=1 to use the test fallback")


@pytest.fixture
def tol(engine):
    """Millivolt tolerance; looser only for the backward-Euler test fallback."""
    return 12.0 if isinstance(engine, TestFallbackEngine) else 1.0


@pytest.fixture(autouse=True)
def _own_user_data(tmp_path_factory, monkeypatch):
    """Tests never read or write the device library and shortcuts of the user."""
    monkeypatch.setenv("PYVSM_USER_DATA", str(tmp_path_factory.mktemp("userdata")))
