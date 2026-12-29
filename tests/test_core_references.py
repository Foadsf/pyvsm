"""The controller cores against references that were written independently of PyVSM, recorded in fixtures."""
from __future__ import annotations

from array import array
import gzip
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pyvsm.live.cores import _CycleCore
from pyvsm.silicon.arm_cortex_m import CortexMCore, CortexMFault

FIXTURES = Path(__file__).parent / "fixtures"
spec = importlib.util.spec_from_file_location("compare_binspec", Path(__file__).parents[1] / "scripts" / "compare_binspec.py")
compare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compare)


def differences(name: str, core=None) -> list[str]:
    core = core or compare.CORES[name]()
    data = json.loads(gzip.decompress((FIXTURES / "binspec" / f"{name}.json.gz").read_bytes()))
    out = []
    for code, entry in data["programs"].items():
        program = compare.Program(entry["name"], bytes.fromhex(code))
        for given, expected in entry["runs"]:
            result = core.run(program, bytes.fromhex(given))
            if core.relevant(program, result) != core.relevant(program, bytes.fromhex(expected)):
                out.append(entry["name"])
    assert len(data["programs"]) > 300
    return out


@pytest.mark.parametrize("name", ["msp430", "8051"])
def test_every_instruction_does_what_the_binspec_model_says(name):
    """Recorded with scripts/compare_binspec.py from the processor models of Ghidra."""
    assert differences(name) == []


def test_the_comparison_notices_one_wrong_flag():
    core = compare.CORES["msp430"]()
    step = core.core.step

    def without_overflow():
        step()
        core.core.regs[2] &= ~0x100
    core.core.step = without_overflow
    assert len(differences("msp430", core)) > 50


def run_fpu(kind=CortexMCore) -> list[str]:
    core = kind(strict_clock_gate=False)
    core.load_file(FIXTURES / "arm" / "fpu.elf")
    while b"done" not in core.uart_tx and b"fault" not in core.uart_tx and core.cycles < 20_000_000:
        core.run_until(core.cycles + 100_000)
    return core.uart_tx.decode().split()


def test_floating_point_and_dsp_match_qemu():
    """fpu.expected was recorded with `python tests/fixtures/arm/build.py fpu` on QEMU's netduinoplus2."""
    expected = (FIXTURES / "arm" / "fpu.expected").read_text().split()
    assert len(expected) > 190
    assert run_fpu() == expected


def test_an_interrupt_keeps_the_floating_point_registers():
    core = CortexMCore(strict_clock_gate=False)
    core.load_vector_and_code(b"\x00\xbf" * 8)
    core.scs[0xE000ED88] = 0xF << 20
    core.vtor = 0x20000000                                  # vectors in RAM: SysTick at 0x08000040
    core.write32(0x20000000 + 4 * 15, 0x08000041)
    core.s[:] = array("I", [0x3F800000 + i for i in range(32)])
    core.fpscr, core.ge, core.control = 0x20000000, 0b1010, 4
    sp, lr = core.regs[13], core.regs[14]
    core._enter(15, 0x08000044)
    assert core.regs[13] == sp - 104 and core.regs[14] == 0xFFFFFFE9 and not core.control & 4
    core.s[:16], core.fpscr, core.ge = array("I", [0] * 16), 0, 0
    core._bx(core.regs[14])
    assert list(core.s) == [0x3F800000 + i for i in range(32)] and core.fpscr == 0x20000000 and core.ge == 0b1010
    assert (core.regs[13], core.regs[14], core.regs[15], core.control & 4) == (sp, lr, 0x08000044, 4)


def test_floating_point_needs_the_unit_enabled():
    core = CortexMCore(strict_clock_gate=False)
    core.load_vector_and_code(bytes.fromhex("30ee010a"))    # VADD.F32 S0, S0, S2
    with pytest.raises(CortexMFault, match="has not enabled.*CPACR"):
        core.run_cycles(5)
    core.reset()
    core.scs[0xE000ED88] = 0xF << 20
    core.s[0], core.s[2] = 0x3F800000, 0x40000000
    core.step()
    assert core.s[0] == 0x40400000


def test_going_back_restores_the_floating_point_registers():
    core = CortexMCore(strict_clock_gate=False)
    core.load_vector_and_code(bytes.fromhex("30ee010a") * 4)
    core.scs[0xE000ED88] = 0xF << 20
    core.s[0], core.s[2] = 0x3F800000, 0x40000000
    live = SimpleNamespace(cpu=core, constant=_CycleCore.constant, uart_out=bytearray(), _last={}, _origin=None)
    saved = _CycleCore.snapshot(live)
    core.step()
    first = core.s[0]
    core.step()
    _CycleCore.restore(live, saved)
    assert core.s[0] == 0x3F800000
    core.step()                                             # the decoded instruction still sees the same registers
    assert core.s[0] == first == 0x40400000
