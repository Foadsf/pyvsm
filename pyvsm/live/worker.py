"""The process that owns ngspice and the controllers of a live simulation.

A separate process keeps the window responsive (no shared interpreter lock), and a solver crash
does not take the editor with it. Messages in both directions are pickles with a 4-byte length.
The peer is always the parent process, connected through anonymous pipes.
"""

from __future__ import annotations

import math
import os
import pickle
import queue
import struct
import sys
import threading
import time
import traceback

FRAME_S = 1 / 30        # shortest time between two result frames
BUDGET_S = 0.015        # computing time between two looks at the command queue
MAX_LAG_S = 0.1         # behind real time by more than this: slow down instead of catching up
GDB_PORT = 3333         # port of the first controller for GDB and LLDB, the usual one of hardware debuggers


def read_message(stream):
    head = stream.read(4)
    if len(head) < 4:
        return None
    size = struct.unpack("<I", head)[0]
    data = stream.read(size)
    return pickle.loads(data) if len(data) == size else None


def write_message(stream, message) -> None:
    data = pickle.dumps(message, protocol=5)
    stream.write(struct.pack("<I", len(data)))
    stream.write(data)
    stream.flush()


class Worker:
    def __init__(self, stdin, stdout) -> None:
        self.stdout = stdout
        self.commands: queue.Queue = queue.Queue()
        self.session = None
        self.running = False
        self.speed = 1.0                    # simulated seconds per second; 0 means as fast as possible
        self.awaiting_ack = False
        self.dirty = False
        self.last_frame = 0.0
        self.decoders: dict[str, tuple] = {}
        self.serial: dict[str, bytearray] = {}
        self.steps_done = 0
        self.sent_extracted = None
        self.source = False                 # send source position and variables while paused
        self.halt: dict | None = None       # the breakpoint that caused the pause, for the next frame
        self.gdb = None                     # the ports for other debuggers, see `pyvsm.debug.gdb_server`
        self.held: list[str] = []           # the controllers that such a debugger holds
        self.contacts = None                # buttons under a hand, see `contacts.Contacts`
        self.wanted = None                  # the circuit last accepted, with the contacts as they are now
        self._set_clock()
        threading.Thread(target=self._read, args=(stdin,), daemon=True).start()

    def _read(self, stdin) -> None:
        while True:
            message = read_message(stdin)
            self.commands.put(message)      # None: the window is gone
            if message is None:
                return

    def _set_clock(self) -> None:
        now = time.perf_counter()
        self.clock = (now, self.session.time if self.session else 0.0)
        self.rate_from = (now, self.session.time if self.session else 0.0)
        self.rate = None

    # ------------------------------------------------------------------ commands
    def handle(self, command) -> bool:
        name, *args = command
        if name == "start":
            self.start(*args)
        elif name == "update":
            self.update(args[0])
        elif name == "run":
            self.session.cancel_steps()
            self.go()
        elif name == "pause":
            self.running = False
            self.session.cancel_steps()
            self.dirty = True
            if self.gdb:
                self.gdb.interrupt()
        elif name == "breakpoints":
            self.set_breakpoints(*args)
        elif name == "source_step":
            self.source_step(*args)
        elif name == "speed":
            self.speed = float(args[0])
            self._set_clock()
        elif name == "step" and self.held:
            self.steps_done += 1            # the window waits for it
            self.dirty = True
            self.send("notice", self._who_holds())
        elif name == "step":
            self.session.cancel_steps()
            self.session.leave_breakpoints()
            end = self.session.time + float(args[0])
            while (left := end - self.session.time) > 1e-12:
                before = self.session.time
                self.session.advance(min(left, self.until_contact()))
                self.move_contacts()
                if self.session.halt or self.session.time == before:
                    break
            self.steps_done += 1
            self.dirty = True
            self.check_halt()
        elif name == "uart":
            ref, data = args
            self.send_uart(ref, data)
        elif name == "gdb":
            self.open_gdb() if args[0] else self.close_gdb()
        elif name == "ack":
            self.awaiting_ack = False
        elif name == "close":
            return False
        return True

    def go(self) -> None:
        self.session.leave_breakpoints()
        self.running = True
        self._set_clock()

    def set_breakpoints(self, lines: list, conditions: list) -> None:
        problems = self.session.set_breakpoints(lines, conditions)
        if problems:
            self.send("notice", "Breakpoint not set: " + "; ".join(problems))

    def source_step(self, ref: str, kind: str) -> None:
        """Run to the next source line. The step ends like a breakpoint."""
        from .debugger import DebugError
        try:
            if self.held:
                raise DebugError(self._who_holds())
            self.session.start_source_step(ref, kind)
        except DebugError as exc:
            self.halt = dict(reason="refused", ref=ref, net="", text=str(exc))
            self.dirty = True
            return
        self.go()

    # Another debugger -------------------------------------------------------------
    def open_gdb(self) -> None:
        """A port for GDB or LLDB for every controller that can have one, on this computer only."""
        from ..debug.gdb_server import GdbServer
        from ..debug.gdb_targets import make_target
        self.close_gdb()
        refs, refused = [], []
        for ref in self.session.cores:
            try:
                make_target(self.session, ref)
                refs.append(ref)
            except ValueError as exc:
                refused.append(str(exc))
        if not refs:
            self.send("notice", "; ".join(refused) or "The circuit has no controller to debug.")
            self.send("gdb", {})
            return
        log = lambda text: self.send("notice", text.removeprefix("gdb: "))
        try:
            self.gdb = GdbServer(self.session, {ref: GDB_PORT + k for k, ref in enumerate(refs)}, wait=False, log=log)
        except OSError:                             # another program has the usual ports
            self.gdb = GdbServer(self.session, dict.fromkeys(refs, 0), wait=False, log=log)
        self.send("gdb", self.gdb.ports)

    def _who_holds(self) -> str:
        return f"A debugger holds {', '.join(self.held)}, and the circuit with it. Continue or detach there."

    def close_gdb(self) -> None:
        if self.gdb:
            self.gdb.close()
            self.gdb, self.held = None, []
            self.dirty = True
            self._set_clock()

    def serve_gdb(self) -> bool:
        """Answer the debuggers; whether they let the circuit go on."""
        if not self.gdb:
            return True
        self.gdb.poll()
        if self.gdb.stopping:
            self.close_gdb()
            self.send("gdb", {})
            return True
        if self.gdb.holders != self.held:
            released = set(self.held) - set(self.gdb.holders)
            self.held, self.dirty = self.gdb.holders, True
            if not self.held and not self.running and released & set(self.gdb.clients):
                self.go()                           # a debugger says continue while the window shows a pause
                self.send("resumed")
        if self.held:
            self._set_clock()                       # time stands still meanwhile, there is nothing to catch up
        return not self.held

    def until_contact(self) -> float:
        """Simulated time until a button or key has to move."""
        return max(self.contacts.due() - self.session.time, 1e-6) if self.contacts else math.inf

    def move_contacts(self) -> None:
        if self.contacts and self.contacts.due() <= self.session.time + 1e-9:
            self.contacts.move(self.wanted, self.session.time)
            self.adopt(self.wanted)

    def advance(self, duration: float) -> None:
        try:
            self.session.advance_wall(min(duration, self.until_contact()), BUDGET_S)
            self.move_contacts()
        except Exception as exc:
            if self.session.failed or not (self.gdb and self.gdb.clients):
                raise
            self.gdb.fault(str(exc))                # the debugger shows where the firmware failed

    def check_halt(self) -> None:
        if self.gdb and self.session.halt and self.session.halt.get("ref") in self.gdb.clients:
            self.gdb.report()                       # the stop belongs to that debugger
            self.session.halt = None
            self.dirty = True
        if self.session.halt:
            self.halt, self.session.halt = self.session.halt, None
            self.running, self.dirty = False, True
            if self.gdb:
                self.gdb.interrupt()

    def start(self, circuit_dict: dict, base_dir: str, options: dict) -> None:
        from ..model import CircuitGraph
        from .contacts import Contacts
        from .session import LiveSession
        circuit = CircuitGraph()
        circuit.load_dict(circuit_dict)
        self.session = LiveSession(circuit, base_dir, coupling_s=options.get("coupling_s"), max_step=options.get("max_step"),
                                   only_connected=options.get("only_connected", False))
        self.wanted = circuit
        if options.get("contact_s"):
            self.contacts = Contacts(options["contact_s"])
            self.contacts.adopt(circuit, self.session.time)
        self.speed = float(options.get("speed", 1.0))
        self._connect_decoders()
        self.source = bool(options.get("source"))
        self.set_breakpoints(*options.get("breakpoints", ([], [])))
        if options.get("gdb"):
            self.open_gdb()
        self.running = bool(options.get("run", True))
        self.dirty = True
        self._set_clock()

    def update(self, circuit_dict: dict) -> None:
        from ..model import CircuitGraph
        circuit = CircuitGraph()
        circuit.load_dict(circuit_dict)
        if self.contacts:
            self.contacts.adopt(circuit, self.session.time)
        self.adopt(circuit)

    def adopt(self, circuit) -> None:
        old = self.session.circuit
        try:
            self.session.update(circuit)
        except Exception as exc:
            if self.session.failed:
                raise
            self.send("rejected", str(exc))
            self.session.circuit = old
            return
        self.wanted = circuit
        self._connect_decoders()
        self.dirty = True

    def _connect_decoders(self) -> None:
        from ..model import ComponentKind as K, parse_spice_value
        from .uart import UartDecoder
        old, self.decoders = self.decoders, {}
        for comp in self.session.circuit.components.values():
            if comp.kind not in (K.VIRTUAL_TERMINAL, K.LCD_16X2):
                continue
            node = self.session.ext.pin_to_node.get(f"{comp.ref}.RX", "0")
            if list(self.session.ext.pin_to_node.values()).count(node) < 2 or node == "0":
                continue
            baud = parse_spice_value(comp.params.get("baud", "9600"))
            previous = old.get(comp.ref)
            keep = previous and previous[0] == node and previous[1] == baud
            self.decoders[comp.ref] = previous if keep else (node, baud, UartDecoder(baud, 1.6))

    def send_uart(self, ref: str | None, data: bytes) -> None:
        """Deliver typed bytes to the controller on the terminal's TX net, or to the only controller."""
        cores = self.session.cores
        nodes = self.session.ext.pin_to_node
        net = nodes.get(f"{ref}.TX") if ref else None
        target = next((core for core in cores.values()
                       if any(nodes.get(f"{core.ref}.{pin}") == net for pin in core.io_pins)), None) if net else None
        if target is None and len(cores) == 1:
            target = next(iter(cores.values()))
        if target is None:
            self.send("notice", "No controller is connected to the terminal's TX pin; the text was not sent.")
            return
        target.send_uart(data)

    # ------------------------------------------------------------------- output
    def send(self, *message) -> None:
        write_message(self.stdout, message)

    def frame(self) -> dict:
        s = self.session
        t, volts, amps = s.samples()
        for ref, (node, _baud, decoder) in self.decoders.items():
            if node in volts:
                data = decoder.feed(t, volts[node])
                if data:
                    self.serial.setdefault(ref, bytearray()).extend(data)
        cores = {}
        for ref, core in s.cores.items():
            cores[ref] = {"label": core.label, "registers": core.registers(), "memory": core.memory(), "eeprom": core.eeprom(),
                          "messages": list(core.messages()), "uart": bytes(core.uart_out)}
            core.uart_out.clear()
            if self.source and not self.running and core.source_level:
                cores[ref]["source"] = s.source_state(ref)
        devices = {ref: {"status": device.status() if device.powered else "no supply", "display": device.display() if device.powered else None,
                         "messages": device.messages()} for ref, device in s.devices.items()}
        halt, self.halt = self.halt, None
        serial, self.serial = {ref: bytes(data) for ref, data in self.serial.items()}, {}
        extracted, self.sent_extracted = None if s.ext is self.sent_extracted else s.ext, s.ext
        now = time.perf_counter()
        wall, begin = self.rate_from
        if self.running and now - wall > 0.4:
            self.rate = (s.time - begin) / (now - wall)
            self.rate_from = (now, s.time)
        return {"time": s.time, "running": self.running, "rate": self.rate if self.running else None,
                "steps": self.steps_done, "extracted": extracted, "volts": s.voltages(), "currents": s.currents(),
                "t": t, "v": volts, "i": amps, "cores": cores, "devices": devices, "serial": serial, "rebuilds": s.rebuilds, "halt": halt,
                "held": self.held}

    # --------------------------------------------------------------------- loop
    def loop(self) -> None:
        while True:
            now = time.perf_counter()
            frame_due = self.dirty and not self.awaiting_ack
            if frame_due and (now - self.last_frame >= FRAME_S or not self.running):
                self.send("frame", self.frame())
                self.last_frame, self.dirty, self.awaiting_ack = now, False, True
            free = self.serve_gdb()
            wait = 0.01 if self.gdb else 3600.0
            if self.running and self.session and free:
                wall, begin = self.clock
                ahead = begin + (now - wall) * self.speed - self.session.time if self.speed else 1.0
                if self.speed and ahead > MAX_LAG_S * self.speed:
                    self.clock = (now - MAX_LAG_S, self.session.time)
                if ahead > 0:
                    self.advance(ahead)
                    self.dirty = True
                    self.check_halt()
                    wait = 0.0
                else:
                    wait = min(0.01 if self.gdb else 0.02, -ahead / self.speed + 0.002)
            if frame_due:
                wait = min(wait, FRAME_S)
            try:
                while True:
                    command = self.commands.get(timeout=wait) if wait else self.commands.get_nowait()
                    if command is None or not self.handle(command):
                        return
                    wait = 0.0
            except queue.Empty:
                pass


def main() -> int:
    if sys.platform == "win32":
        import msvcrt
        msvcrt.setmode(0, os.O_BINARY)
        msvcrt.setmode(1, os.O_BINARY)
    # ngspice prints to the C stdout; the protocol gets a private copy of the pipe.
    stdout = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    worker = Worker(os.fdopen(os.dup(0), "rb"), stdout)
    try:
        from . import session                   # noqa: F401  slow imports now, not at the first command
        worker.loop()
    except (BrokenPipeError, OSError) as exc:
        if isinstance(exc, BrokenPipeError):
            return 0
        worker.send("error", f"{type(exc).__name__}: {exc}", traceback.format_exc())
        return 1
    except Exception as exc:
        expected = type(exc).__name__ in ("LiveError", "SimulationError", "MCUError", "BackendError")
        worker.send("error", str(exc) if expected else f"{type(exc).__name__}: {exc}", traceback.format_exc())
        return 1
    finally:
        try:
            worker.close_gdb()
        except OSError:                             # the window is gone
            pass
        if worker.session:
            worker.session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
