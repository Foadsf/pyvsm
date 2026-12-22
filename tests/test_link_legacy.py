"""The generic server gives the same replies as the machine-specific one of PyVSM 0.1.1.

The fixtures are recorded with that version (fixtures/record_legacy_hil.py).
"""
import json
from pathlib import Path
import sys

import pytest

from pyvsm.mcu.hil_server import HilSimulation

FIXTURES = Path(__file__).with_name("fixtures")
sys.path.insert(0, str(FIXTURES))
from record_legacy_hil import SEQUENCES, record  # noqa: E402

EXAMPLES = Path(__file__).resolve().parents[1] / "pyvsm/mcu/examples/ATMEGA328P"


@pytest.mark.parametrize("name", sorted(SEQUENCES))
def test_replies_are_identical_to_version_0_1_1(name):
    expected = json.loads((FIXTURES / f"legacy_hil_{name}.json").read_text(encoding="utf-8"))
    actual = record(HilSimulation, EXAMPLES / f"{name}_hmi/{name}_hmi_plant.json", SEQUENCES[name])
    assert len(actual) == len(expected)
    for index, (got, wanted) in enumerate(zip(actual, expected)):
        # The two ngspice engines are named in `backend` and differ in the last digits.
        assert got.keys() == wanted.keys(), index
        for key in wanted.keys() - {"backend"}:
            if isinstance(wanted[key], float):
                assert got[key] == pytest.approx(wanted[key], abs=2e-3), (index, key)
            else:
                assert got[key] == wanted[key], (index, key)
