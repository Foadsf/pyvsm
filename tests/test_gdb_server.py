"""The GDB port: a small client of the Remote Serial Protocol, and the real debuggers where they are installed.

Server and client run in one thread: whoever waits for an answer keeps the simulation going, as
`GdbServer.serve` does.
"""
from __future__ import annotations

import os
from pathlib import Path
import random
import shutil
import socket
import subprocess
import sys
import time

import pytest

from avr_asm import assemble, intel_hex
from board import Bench
from pyvsm.debug import Program
from pyvsm.debug.gdb_server import GdbServer, checksum, parse_port
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live import LiveSession
from pyvsm.model import ComponentKind as K
from pyvsm.model.demos import msp430_source_debugging, stm32_source_debugging
from pyvsm.model.io import save_project
from pyvsm.silicon.avr_core import AvrCore

needs_ngspice = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "pyvsm" / "examples" / "source_debug"


def pump(server: GdbServer) -> None:
    server.poll(0.002)
    if not server.halted:
        server.advance(2e-3)


class Client:
    def __init__(self, server: GdbServer, ref: str = "U1", features: str = "swbreak+;hwbreak+;qRelocInsn+") -> None:
        self.server, self.data, self.output = server, b"", ""
        self.socket = socket.create_connection(("127.0.0.1", server.ports[ref]), timeout=5)
        self.socket.setblocking(False)
        for _ in range(20):
            server.poll(0.005)
        self.supported = self.ask(f"qSupported:{features}")

    def send(self, payload: str | bytes) -> None:
        payload = payload.encode("latin-1") if isinstance(payload, str) else payload
        self.socket.sendall(b"$" + payload + b"#" + checksum(payload))

    def receive(self, limit: float = 30) -> str:
        """The next packet; console output of the server is collected in `output`."""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            start, stop = self.data.find(b"$"), self.data.find(b"#")
            if 0 <= start < stop and len(self.data) >= stop + 3:
                packet, given = self.data[start + 1:stop], self.data[stop + 1:stop + 3]
                self.data = self.data[stop + 3:]
                assert given == checksum(packet)
                text = packet.decode("latin-1")
                if text.startswith("O") and text != "OK":
                    self.output += bytes.fromhex(text[1:]).decode()
                    continue
                return text
            pump(self.server)
            try:
                received = self.socket.recv(65536)
                assert received, "the server closed the connection"
                self.data += received
            except BlockingIOError:
                pass
        raise AssertionError("no answer")

    def ask(self, payload: str | bytes) -> str:
        self.send(payload)
        return self.receive()

    def silent(self, duration: float = 0.2) -> None:
        """Keep the simulation going and expect nothing."""
        end = time.monotonic() + duration
        while time.monotonic() < end:
            pump(self.server)
        try:
            self.data += self.socket.recv(65536)
        except BlockingIOError:
            pass
        assert b"$" not in self.data

    def interrupt(self) -> str:
        self.socket.sendall(b"\x03")
        return self.receive()

    def read(self, address: int, size: int) -> bytes:
        return bytes.fromhex(self.ask(f"m{address:x},{size:x}"))

    def register(self, n: int) -> int:
        return int.from_bytes(bytes.fromhex(self.ask(f"p{n:x}")), "little")

    def monitor(self, command: str) -> str:
        self.output = ""
        assert self.ask("qRcmd," + command.encode().hex()) == "OK"
        return self.output

    def close(self) -> None:
        self.socket.close()
        for _ in range(10):
            self.server.poll(0.005)


def symbol(path: Path, line_text: str) -> int:
    """The first address of the source line that contains `line_text`."""
    source = path.with_suffix(".c").read_text(encoding="utf-8").splitlines()
    found = [n for n, line in enumerate(source, 1) if line_text in line]
    assert len(found) == 1, (line_text, found)
    return min(Program(path).breakpoint(path.stem + ".c", found[0])[1])


# ------------------------------------------------------------------------- source examples
CASES = {"stm32": (stm32_source_debugging, 15, 0x08000214, 0x20000000), "msp430": (msp430_source_debugging, 0, 0xC000, 0x200)}


@needs_ngspice
@pytest.mark.parametrize("name", CASES)
def test_breakpoint_step_continue_interrupt_detach(name):
    demo, pc, entry, ram = CASES[name]
    firmware = EXAMPLES / f"{name}_oscillator.elf"
    control, never = symbol(firmware, "if (direction == CHARGING"), Program(firmware).function_at(entry)
    with LiveSession(demo()) as session, GdbServer(session, {"U1": 0}) as server:
        for _ in range(5):
            pump(server)
        assert session.time == 0 and server.halted                  # waits for the debugger
        client = Client(server)
        assert "PacketSize=4000" in client.supported
        assert client.ask("?").startswith("T05")
        assert client.ask("") == "" and server.halted               # an empty packet is no command
        assert client.register(pc) == entry and never is not None
        assert client.ask("qfThreadInfo") == "m1" and client.ask("qsThreadInfo") == "l"
        assert client.ask(f"Z0,{control:x},2") == "OK"
        assert "swbreak" in client.ask("vCont;c")
        assert client.register(pc) == control
        first = session.time
        assert first > 0
        for _ in range(20):                                         # halted: neither time nor the CPU moves
            pump(server)
        assert session.time == first and client.register(pc) == control
        assert client.ask("vCont;s:1").startswith("T05thread")
        assert client.register(pc) != control
        assert "swbreak" in client.ask("c") and client.register(pc) == control and session.time > first
        assert client.ask(f"z0,{control:x},2") == "OK"

        # Negative control: the reset code is not reached again. Ctrl-C ends the run.
        assert client.ask(f"Z1,{entry:x},2") == "OK"
        before = session.time
        client.send("c")
        client.silent(0.5)
        assert client.interrupt().startswith("T02")
        assert session.time > before + 1e-3
        stopped = session.time
        client.silent(0.1)
        assert session.time == stopped

        client.ask(f"M{ram + 8:x},4:11223344")
        assert client.read(ram + 8, 4) == bytes.fromhex("11223344")
        assert client.ask("m7fff0000,4" if name == "stm32" else "mfff00,4").startswith("E")
        assert client.ask(f"Z2,{ram:x},4") == ""                    # no watchpoints
        assert "reset and halted" in client.monitor("reset halt")
        assert client.register(pc) == entry and session.time == stopped
        assert client.ask("D") == "OK"
        client.close()
        assert not server.halted
        after = session.time
        for _ in range(10):
            pump(server)
        assert session.time > after and not session.cores["U1"].cpu.breakpoints


@needs_ngspice
def test_target_descriptions_and_register_widths():
    with LiveSession(stm32_source_debugging()) as session, GdbServer(session, {"U1": 0}) as server:
        client = Client(server)
        first = client.ask("qXfer:features:read:target.xml:0,100")
        assert first[0] == "m"
        rest = client.ask("qXfer:features:read:target.xml:100,3000")
        document = first[1:] + rest[1:]
        assert rest[0] == "l" and "org.gnu.gdb.arm.m-profile" in document and document.endswith("</target>")
        assert len(client.ask("g")) == 8 * (17 + 6) + 16 * 16 + 8
        values = client.ask("g")
        assert client.ask("G" + values) == "OK" and client.ask("g") == values
        assert client.ask("P0=78563412") == "OK" and client.register(0) == 0x12345678
        assert client.ask("qXfer:features:read:other.xml:0,100") == "E00"
    with LiveSession(msp430_source_debugging()) as session, GdbServer(session, {"U1": 0}) as server:
        client = Client(server)                                     # GDB: 32 bits and no description
        assert "qXfer" not in client.supported and len(client.ask("g")) == 16 * 8
        client.close()
        client = Client(server, features="swbreak+;hwbreak+")       # LLDB: as described
        assert "qXfer:features:read+" in client.supported and len(client.ask("g")) == 16 * 4


@needs_ngspice
def test_source_breakpoints_step_aside_and_come_back():
    """The breakpoints of the source debugger rest while a client debugs the controller."""
    firmware = EXAMPLES / "stm32_oscillator.elf"
    text = "if (direction == CHARGING"
    line = next(n for n, source in enumerate(firmware.with_suffix(".c").read_text(encoding="utf-8").splitlines(), 1) if text in source)
    with LiveSession(stm32_source_debugging()) as session, GdbServer(session, {"U1": 0}, wait=False) as server:
        assert session.set_breakpoints([("U1", "stm32_oscillator.c", line)], []) == []
        cpu, address = session.cores["U1"].cpu, symbol(firmware, text)
        assert address in cpu.breakpoints
        client = Client(server)
        assert not cpu.breakpoints and session.source_state("U1")["problem"].startswith("a GDB client")
        assert session.set_breakpoints([("U1", "stm32_oscillator.c", line)], []) == ["U1: a GDB client debugs this controller"]
        client.close()
        assert address in cpu.breakpoints and cpu.watch is None
        session.advance(0.1)
        assert session.halt["reason"] == "breakpoint" and session.source_state("U1")["line"] == line


@needs_ngspice
def test_malformed_packets_do_not_harm_the_server():
    rng = random.Random(1)
    with LiveSession(stm32_source_debugging()) as session, GdbServer(session, {"U1": 0}) as server:
        client = Client(server)
        for packet in ("mzz,4", "m0", "m0,ffffffff", "M20000000,4:00", "X20000000,9:a", "Z0", "Z0,zz,2", "P999=00", "p-1",
                       "Pzz", "G0", "vCont;x", "vCont", "qRcmd,zz", "qXfer:features:read:target.xml:zz", "c zz", "\xff\x00"):
            answer = client.ask(packet)
            assert answer == "" or answer.startswith("E") or answer == "OK" or packet == "G0", (packet, answer)
            assert server.halted, packet
        client.socket.sendall(b"$m0,4#00")                          # wrong checksum: asks for it again
        for _ in range(100):
            client.socket.sendall(bytes(rng.randrange(256) for _ in range(50)).replace(b"$", b"%").replace(b"\x03", b"?"))
            server.poll(0)
        client.socket.sendall(b"$" + b"A" * 100_000)
        for _ in range(100):
            server.poll(0.002)
        client.socket.sendall(b"#00")                               # ends whatever is left of the rubbish
        for _ in range(20):
            server.poll(0.002)
        client.data = b""
        try:
            while client.socket.recv(65536):
                pass
        except BlockingIOError:
            pass
        assert client.ask("qC") == "QC1"
        assert client.ask("QStartNoAckMode") == "OK" and client.ask("qAttached") == "1"


@needs_ngspice
def test_a_fault_stops_the_client_and_reset_goes_on():
    with LiveSession(stm32_source_debugging()) as session, GdbServer(session, {"U1": 0}) as server:
        client = Client(server)
        client.ask("Pf=00000030")                                   # no memory there
        client.output = ""
        assert client.ask("c").startswith("T0b") and "0x30000000" in client.output
        client.monitor("reset")
        control = symbol(EXAMPLES / "stm32_oscillator.elf", "if (direction == CHARGING")
        client.ask(f"Z0,{control:x},2")
        assert "swbreak" in client.ask("c")


@needs_ngspice
def test_one_debugger_per_controller_and_shared_time():
    bench = Bench()
    bench.supply(3.3, "VDD")
    for _ in range(2):
        bench.part(K.STM32F407, {"VDD": "VDD", "VSS": "GND"}, firmware=str(EXAMPLES / "stm32_oscillator.elf"))
    first, second = (ref for ref, part in bench.circuit.components.items() if part.kind == K.STM32F407)
    control = symbol(EXAMPLES / "stm32_oscillator.elf", "if (direction == CHARGING")
    with bench.session() as session, GdbServer(session, {first: 0, second: 0}, wait=False) as server:
        one = Client(server, first)
        intruder = socket.create_connection(("127.0.0.1", server.ports[first]), timeout=5)
        for _ in range(10):
            server.poll(0.005)
        assert intruder.recv(10) == b""
        intruder.close()
        two = Client(server, second)
        one.ask(f"Z0,{control:x},2")
        one.send("c")
        one.silent(0.2)                                             # the other controller is halted: no time passes
        assert session.time == 0
        two.send("c")
        assert "swbreak" in one.receive()
        stopped = session.time
        two.silent(0.1)                                             # it runs, but the first one holds the time
        assert session.time == stopped > 0
        one.close()                                                 # a lost connection releases the controller
        two.silent(0.2)
        assert session.time > stopped
        assert two.interrupt().startswith("T02")


def test_wrong_requests():
    assert parse_port("U1:3333") == ("U1", 3333)
    for text in ("3333", "U1:", ":1", "U1:x", "U1:70000"):
        with pytest.raises(ValueError):
            parse_port(text)


# ------------------------------------------------------------------------------ ATmega328P
# Counts in r20 and in SRAM, toggles PB5; timer 0 interrupts and counts in r21. Word addresses.
AVR_PROGRAM = (("RJMP", "start"), ("NOP",), *[("NOP",)] * 26, ("RJMP", "isr"), *[("NOP",)] * 35,
               "isr:", ("INC", 21), ("RETI",),
               "start:", ("SBI", 0x24, 5), ("LDI", 16, 2), ("OUT", 0x44, 16), ("LDI", 16, 50), ("OUT", 0x47, 16), ("LDI", 16, 2),
               ("STS", 0x6E, 16), ("OUT", 0x45, 16), ("BSET", 7),
               "loop:", ("INC", 20), ("STS", 0x100, 20), ("SBI", 0x23, 5), ("RJMP", "loop"),
               "never:", ("NOP",), ("RJMP", "never"))
AVR_ISR = 0x80                                                       # byte address
AVR_LOOP = AVR_ISR + 4 + 2 * 10
AVR_NEVER = AVR_LOOP + 10


def avr_bench(folder: Path) -> Bench:
    (folder / "count.hex").write_text(intel_hex(assemble(*AVR_PROGRAM)))
    bench = Bench()
    bench.supply(5.0)
    bench.part(K.ATMEGA328P, {"VCC": "VCC", "GND": "GND", "PB4": "OUT", "PB5": "LED"}, firmware=str(folder / "count.hex"))
    bench.resistor("LED", "GND", "1k")
    bench.resistor("OUT", "GND", "1k")
    return bench


@needs_ngspice
def test_avr_memory_spaces_steps_and_pins(tmp_path):
    bench = avr_bench(tmp_path)
    with bench.session() as session, GdbServer(session, {"U1": 0}) as server:
        client = Client(server)
        assert len(client.ask("g")) == 2 * (32 + 1 + 2 + 4)
        assert client.ask(f"Z0,{AVR_LOOP:x},2") == "OK" and client.ask(f"Z0,{AVR_NEVER:x},2") == "OK"
        for round_ in range(1, 4):
            assert "swbreak" in client.ask("c")
            assert client.register(34) == AVR_LOOP and client.register(20) == round_ - 1
        assert client.read(0x800100, 1) == b"\x02"                  # SRAM
        assert client.read(0x800014, 1) == b"\x02"                  # r20 in the data space
        assert client.read(AVR_ISR, 4) == assemble(("INC", 21), ("RETI",))       # flash
        assert client.ask("M810010,2:abcd") == "OK" and client.read(0x810010, 2) == b"\xab\xcd"    # EEPROM
        assert client.ask("m900000,1").startswith("E") and client.ask("m800900,1").startswith("E")
        client.ask("s")
        assert client.register(34) == AVR_LOOP + 2 and client.register(20) == 3
        # Steps stay in the interrupted code, also while interrupts are pending.
        client.ask(f"z0,{AVR_LOOP:x},2")
        for _ in range(400):
            assert client.ask("s").startswith("T05")
            assert client.register(34) >= AVR_LOOP
        assert client.register(21) > 0                              # they were served
        assert client.ask(f"Z0,{AVR_ISR:x},2") == "OK" and "swbreak" in client.ask("c")
        assert client.register(34) == AVR_ISR
        client.ask(f"z0,{AVR_ISR:x},2")

        # A write to the port registers from the debugger reaches the circuit without the program.
        pin = session.ext.pin_to_node["U1.PB4"]
        assert session.voltages()[pin] < 0.1
        now = session.time
        assert client.ask("M800024,2:3010") == "OK" and session.cores["U1"].pins()["PB4"].high < 1000
        client.ask(f"Z0,{AVR_LOOP:x},2")
        assert "swbreak" in client.ask("c")
        assert session.voltages()[pin] > 3 and session.time > now
        client.monitor("reset")
        assert client.register(34) == 0 and client.read(0x800024, 1) == b"\x00"
        assert "swbreak" in client.ask("c") and client.register(34) == AVR_LOOP


@pytest.mark.parametrize("slice_", [1, 7, 1000])
def test_avr_breakpoints_are_exact_for_a_debugger(slice_):
    """A live session runs the core in slices: a breakpoint at the first instruction of one must not be lost."""
    stops = []
    for translate in (False, True):
        core = AvrCore()
        core.translate, core.hot = translate, 2
        core.load_flash(assemble(*AVR_PROGRAM))
        core.run_until(3000)
        core.set_breakpoints([AVR_LOOP, AVR_ISR])
        core.skip = -1
        found = []
        while len(found) < 40:
            core.run_until(core.cycles + slice_)
            core.take_events()
            if core.stopped:
                found.append((core.stopped_at, core.cycles, core.mem[20]))
                core.skip = core.stopped_at
        stops.append(found)
    assert stops[0] == stops[1]
    assert {address for address, _, _ in stops[0]} == {AVR_LOOP, AVR_ISR}
    counts = [count for address, _, count in stops[0] if address == AVR_LOOP]
    assert counts == [(counts[0] + n) & 255 for n in range(len(counts))]      # every pass, none twice


# -------------------------------------------------------------------------- real debuggers
def program(name: str, *fallbacks: str) -> str | None:
    for candidate in (os.environ.get("PYVSM_" + name.upper().replace("-", "_")), shutil.which(name), *fallbacks):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


GDB = program("gdb-multiarch", "C:/msys64/ucrt64/bin/gdb-multiarch.exe")
AVR_GDB = program("avr-gdb")
AVR_GCC = program("avr-gcc")
LLDB = program("lldb")


def debug(server: GdbServer, command: list[str], folder: Path, env=None) -> str:
    log = folder / "client.log"
    with log.open("wb") as out:
        process = subprocess.Popen(command, cwd=EXAMPLES, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env)
        end = time.monotonic() + 120
        try:
            while process.poll() is None:
                assert time.monotonic() < end, log.read_text(errors="replace")
                pump(server)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    return log.read_text(errors="replace")


def gdb_session(gdb: str, server: GdbServer, folder: Path, elf: Path, commands: list[str]) -> str:
    lines = ["set pagination off", "set confirm off", f"file {elf.as_posix()}",
             f"target remote 127.0.0.1:{server.ports['U1']}", *commands, "detach"]
    (folder / "commands.gdb").write_text("\n".join(lines) + "\n")
    return debug(server, [gdb, "-nx", "-batch", "-x", str(folder / "commands.gdb")], folder)


@needs_ngspice
@pytest.mark.skipif(not GDB, reason="gdb-multiarch is not installed")
@pytest.mark.parametrize("name,demo", [("stm32", stm32_source_debugging), ("msp430", msp430_source_debugging)])
def test_gdb_multiarch(name, demo, tmp_path):
    with LiveSession(demo()) as session, GdbServer(session, {"U1": 0}) as server:
        out = gdb_session(GDB, server, tmp_path, EXAMPLES / f"{name}_oscillator.elf",
                          ["break control", "continue", "backtrace", "print limits", "stepi", "next", "finish", "delete",
                           "set var periods = 41 + 1", "print periods"])
    assert "Breakpoint 1, control (" in out and "main () at" in out, out
    assert ("low_mv = 1000" if name == "stm32" else "low = 310") in out and "= 42" in out, out


@needs_ngspice
@pytest.mark.skipif(not (AVR_GDB and AVR_GCC), reason="avr-gdb or avr-gcc is not installed")
@pytest.mark.parametrize("chip,kind", [("atmega328p", K.ATMEGA328P), ("attiny85", K.ATTINY85), ("atmega8", K.ATMEGA328P)])
def test_avr_gdb(chip, kind, tmp_path):
    (tmp_path / "t.c").write_text("""#include <avr/io.h>
volatile unsigned passes;
__attribute__((noinline)) void never(void) { PORTB = 0; }
__attribute__((noinline)) void drive(unsigned char level) {
    PORTB = level << 1;
    ++passes;
}
int main(void) {
    DDRB = 2;
    for (unsigned char level = 0;; level = !level)
        drive(level);
}
""")
    subprocess.run([AVR_GCC, f"-mmcu={chip}", "-Og", "-g", "-gdwarf-4", "-o", "t.elf", "t.c"], cwd=tmp_path, check=True)
    bench = Bench()
    bench.supply(5.0)
    bench.part(kind, {"VCC": "VCC", "GND": "GND"}, firmware=str(tmp_path / "t.elf"),
               chip={"atmega328p": "ATmega328P", "attiny85": "ATtiny85", "atmega8": "ATmega8"}[chip])
    with bench.session() as session, GdbServer(session, {"U1": 0}) as server:
        out = gdb_session(AVR_GDB, server, tmp_path, tmp_path / "t.elf",
                          ["break never", "break drive", "continue", "continue", "backtrace", "print passes", "finish"])
    assert "Breakpoint 2, drive (level=" in out and "in main () at t.c" in out and "$1 = 1" in out, out
    assert "Breakpoint 1, never" not in out, out


def lldb_environment():
    """LLDB for Windows needs the DLL of a Python on the PATH."""
    env = dict(os.environ)
    if sys.platform == "win32":
        env["PATH"] = sys.base_prefix + os.pathsep + env.get("PATH", "")
    return env


@needs_ngspice
@pytest.mark.skipif(not LLDB, reason="lldb is not installed")
@pytest.mark.parametrize("name,demo", [("stm32", stm32_source_debugging), ("msp430", msp430_source_debugging)])
def test_lldb(name, demo, tmp_path):
    env = lldb_environment()
    if subprocess.run([LLDB, "--version"], env=env, capture_output=True).returncode:
        pytest.skip("this lldb does not start")
    elf = EXAMPLES / f"{name}_oscillator.elf"
    with LiveSession(demo()) as session, GdbServer(session, {"U1": 0}) as server:
        lines = [f'target create "{elf.as_posix()}"', f"gdb-remote 127.0.0.1:{server.ports['U1']}", "breakpoint set --name control",
                 "process continue", "bt", "frame variable", "thread step-inst", "thread step-out", "process detach"]
        (tmp_path / "commands.lldb").write_text("\n".join(lines) + "\n")
        out = debug(server, [LLDB, "--batch", "--no-lldbinit", "-s", str(tmp_path / "commands.lldb")], tmp_path, env)
    assert "stop reason = breakpoint 1.1" in out and "(int) " in out and "stop reason = step out" in out, out


# ----------------------------------------------------------------------------- command line
@needs_ngspice
def test_command_line(tmp_path):
    save_project(stm32_source_debugging(), tmp_path / "p.json")
    command = [sys.executable, "-u", "-m", "pyvsm", str(tmp_path / "p.json"), "--gdb", "U1:0", "--exit-with-stdin"]
    process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        line = process.stdout.readline()
        assert line.startswith("gdb: U1 listening on 127.0.0.1:"), line
        connection = socket.create_connection(("127.0.0.1", int(line.split()[4].rsplit(":", 1)[1])), timeout=20)
        connection.sendall(b"$qC#b4")
        received = b""
        while b"QC1" not in received:
            received += connection.recv(100)
        connection.close()
        process.communicate(timeout=30)                             # closes stdin
        assert process.returncode == 0
    finally:
        if process.poll() is None:
            process.kill()
    bad = subprocess.run([sys.executable, "-m", "pyvsm", str(tmp_path / "p.json"), "--gdb", "R1:0"], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2 and "not a controller" in bad.stderr
