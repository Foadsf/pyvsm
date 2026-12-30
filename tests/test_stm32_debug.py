"""Source-level debugging and the GDB port on the STM32F103 and an F4 variant."""

from __future__ import annotations

from pathlib import Path

from pyvsm.debug import Program
from pyvsm.debug.gdb_server import GdbServer
from pyvsm.live import LiveSession
from pyvsm.live.debugger import CoreDebugger
from pyvsm.model.demos import stm32_blue_pill
from pyvsm.silicon.stm32_core import make_core

from test_gdb_server import Client, needs_ngspice, pump
from test_source_debug import go, line_of, step, values

BLUEPILL = Path(__file__).resolve().parents[1] / "pyvsm" / "examples" / "source_debug" / "bluepill.elf"


def test_blue_pill_breakpoints_steps_and_variables():
    core = make_core("STM32F103C8", 72e6, False)
    core.load_file(BLUEPILL)
    core.adc_inputs[0] = 1.65
    debug = CoreDebugger(core, Program(BLUEPILL))
    debug.set_breakpoints([("bluepill.c", line_of(BLUEPILL, "report(read_adc());"))])
    assert go(debug)["function"] == "Reset_Handler"
    debug.set_breakpoints([("bluepill.c", line_of(BLUEPILL, "const unsigned millivolts"))])
    state = go(debug)
    assert state["function"] == "report" and values(state)["value"] == "2048"
    assert values(step(debug, "over"))["millivolts"] == "1650"
    assert step(debug, "out")["function"] == "Reset_Handler"


@needs_ngspice
def test_gdb_port_of_a_cortex_m3_has_no_fpu_registers():
    with LiveSession(stm32_blue_pill()) as session, GdbServer(session, {"U1": 0}) as server:
        for _ in range(5):
            pump(server)
        client = Client(server)
        document = client.ask("qXfer:features:read:target.xml:0,3000")
        assert "m-profile" in document and "arm.vfp" not in document
        control = min(Program(BLUEPILL).breakpoint("bluepill.c", line_of(BLUEPILL, "report(read_adc());"))[1])
        assert client.ask(f"Z0,{control:x},2") == "OK"
        assert "swbreak" in client.ask("vCont;c") and client.register(15) == control
        assert client.read(0x40011004, 4) == (0x44244444).to_bytes(4, "little")        # GPIOC_CRH
        assert client.read(0x08000000, 4) == (0x20005000).to_bytes(4, "little")
