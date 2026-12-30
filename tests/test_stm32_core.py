"""The Cortex-M3 of the STM32F103, the STM32F4 variants and what their pins and units do.

The `.expected` files of `fixtures/arm` were recorded with qemu-system-arm, see build.py there. The peripherals of the
F1 have no such reference; those tests state what the reference manual RM0008 says.
"""

from __future__ import annotations

from pathlib import Path
import struct

import pytest

from pyvsm.silicon.arm_cortex_m import CortexMFault
from pyvsm.silicon.stm32_core import make_core

ARM = Path(__file__).resolve().parent / "fixtures" / "arm"
WAYS = [(False, False), (True, False), (True, True)]        # interpreter, translated, compiled
IDS = ["interpreter", "translated", "compiled"]


def core_as(name: str, translate: bool, native: bool, clock: float = 8e6):
    core = make_core(name, clock)
    core.translate, core.native = translate, native
    return core


def run_image(core, elf: str) -> list[str]:
    core.load_file(ARM / elf)
    for _ in range(40_000):
        core.run_until(core.cycles + 10_000)
        if core.uart_tx.endswith(b"done\n"):
            break
    return core.uart_tx.decode("ascii", "replace").split()


def expected(name: str) -> list[str]:
    return (ARM / name).read_text().split()


@pytest.mark.parametrize(("translate", "native"), WAYS, ids=IDS)
def test_cortex_m3_self_test_as_qemu(translate, native):
    core = core_as("STM32F103C8", translate, native)
    assert run_image(core, "selftest_f1.elf") == expected("selftest_f1.expected")
    assert core.warnings == []


@pytest.mark.parametrize("name", ["STM32F405RG", "STM32F411CE"])
def test_f4_variants_run_the_cortex_m4_self_tests_as_qemu(name):
    core = make_core(name, 16e6)
    assert run_image(core, "selftest.elf") == expected("selftest.expected")
    core = make_core(name, 16e6)
    assert run_image(core, "fpu.elf") == expected("fpu.expected")


def probes() -> list[tuple[int, bool]]:
    lines = (ARM / "m3_probes.expected").read_text().split("\n")
    return [(int(code, 16), flag == "1") for code, flag in (line.split() for line in lines if len(line.split()) == 2)]


# QEMU also runs these on its Cortex-M3. The ARMv7-M Architecture Reference Manual gives all of them to the DSP extension
# alone, which the Cortex-M3 does not have: SXTAH, UXTAH, SXTAB, UXTAB, SMUAD, SMULW, SMUSD, USAD8, SMLALD, SMLSLD, SSAT16, USAT16.
DSP_THAT_QEMU_RUNS = {f"fa{op}4f5{x}6" for op in "0145" for x in "89ab"} | \
    {f"fb{op}4{ra}5{x}6" for op in "234" for ra in "7f" for x in "01"} | {"fb747506", "fb74f506"} | \
    {f"fb{op}475{x}6" for op in "cd" for x in "cd"} | {"f3240507", "f3a40507"}
# Divisions whose bits that have to be one are not: unpredictable on the chip; QEMU refuses them.
UNPREDICTABLE = {"fb9475f6", "fbb475f6"}


@pytest.mark.parametrize(("translate", "native"), WAYS, ids=IDS)
def test_instructions_fault_on_cortex_m3_as_in_qemu(translate, native):
    """Above all nothing that QEMU refuses on a Cortex-M3 may run: the DSP extension and the FPU are not there."""
    core = core_as("STM32F103C8", translate, native)
    ran, refused = [], []
    cases = probes()
    assert len(cases) > 600 and sum(not faulted for _, faulted in cases) > 30
    for code, faulted in cases:
        # movs r4,#1 ... movs r7,#4; the instruction; then a loop, so that the translator sees it often
        body = struct.pack("<4H", 0x2401, 0x2502, 0x2603, 0x2704) + struct.pack("<2H", code >> 16, code & 0xFFFF) + b"\xf8\xe7"
        core.load_vector_and_code(body)
        try:
            core.run_until(2000 if translate else 20)
            fault = False
        except CortexMFault:
            fault = True
        if f"{code:08x}" in DSP_THAT_QEMU_RUNS:
            faulted = True
        if f"{code:08x}" in UNPREDICTABLE:
            faulted = False
        if fault != faulted:
            (ran if faulted else refused).append(f"{code:08x}")
    assert (ran, refused) == ([], [])
