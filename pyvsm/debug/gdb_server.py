"""GDB Remote Serial Protocol server for the controllers of a live simulation.

One TCP port per controller, so GDB, LLDB or an IDE debugs the firmware that runs in the simulated
circuit. Time is shared: while any client has its controller halted, neither the circuit nor
another controller advances.

Everything happens in the thread that owns the session. Call `poll` for the network and `advance`
(or `LiveSession.advance` and then `report`) while `halted` is False; `serve` does both.
"""

from __future__ import annotations

import selectors
import socket
import time

from .. import __version__
from ..engine.base import SimulationError
from .gdb_targets import CoreTarget, MemoryFault, make_target

PACKET_SIZE = 0x4000
INTERRUPT = 0x03
SIGINT, SIGTRAP, SIGSEGV = 2, 5, 11


def checksum(data: bytes) -> bytes:
    return b"%02x" % (sum(data) & 0xFF)


def unescape(data: bytes) -> bytes:
    out, at = bytearray(), 0
    while at < len(data):
        if data[at] == 0x7D and at + 1 < len(data):
            out.append(data[at + 1] ^ 0x20)
            at += 2
        else:
            out.append(data[at])
            at += 1
    return bytes(out)


def escape(data: bytes) -> bytes:
    out = bytearray()
    for byte in data:
        if byte in b"#$}*":
            out += bytes((0x7D, byte ^ 0x20))
        else:
            out.append(byte)
    return bytes(out)


def number(text: str) -> int:
    value = int(text, 16)
    if value < 0:
        raise ValueError(text)
    return value


class _Port:
    """One controller: its listening socket and at most one client."""

    def __init__(self, server: "GdbServer", ref: str, port: int) -> None:
        self.server, self.ref = server, ref
        self.target: CoreTarget = make_target(server.session, ref)
        self.listener = socket.socket()
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):              # Windows would let a second program take the port
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.listener.bind((server.host, port))
            self.listener.listen(1)
        except (OSError, OverflowError):
            self.listener.close()
            raise
        self.listener.setblocking(False)
        self.port = self.listener.getsockname()[1]
        self.client: socket.socket | None = None
        self.halted = False
        self.reset_state()

    def reset_state(self) -> None:
        self.buffer = bytearray()
        self.ack = True
        self.swbreak = self.hwbreak = False
        self.signal, self.reason = SIGTRAP, "signal"
        self.widths = [register.bits for register in self.target.registers]
        self.describe = True                                    # send a target description
        self.hardware: set[int] = set()
        self.software: set[int] = set()

    # Connection -----------------------------------------------------------------
    def accept(self) -> None:
        try:
            client, _ = self.listener.accept()
        except OSError:
            return
        if self.client is not None:
            client.close()                                      # one debugger per controller
            return
        client.settimeout(5)
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.server.session.cores.get(self.ref) is not self.target.core:
            try:
                self.target = make_target(self.server.session, self.ref)
            except ValueError as exc:
                self.server.log(f"gdb: {exc}")
                client.close()
                return
        self.client = client
        self.reset_state()
        self.server.selector.register(client, selectors.EVENT_READ, self.receive)
        self.server.session.attach_debugger(self.ref, self.target)
        self.halted = True                                      # as GDB expects of a target it connects to
        self.server.waiting = False
        self.server.log(f"gdb: {self.ref}: connected, halted at t = {self.server.session.time:.6g} s")

    def drop(self) -> None:
        if self.client is None:
            return
        self.server.selector.unregister(self.client)
        self.client.close()
        self.client = None
        self.halted = False
        self.target.release()
        self.server.session.detach_debugger(self.ref, self.target)
        self.server.log(f"gdb: {self.ref}: disconnected")

    def send_raw(self, data: bytes) -> None:
        if self.client is None:
            return
        try:
            self.client.sendall(data)
        except OSError:
            self.drop()

    def send(self, payload: bytes | str) -> None:
        if isinstance(payload, str):
            payload = payload.encode("latin-1")
        self.last = b"$" + payload + b"#" + checksum(payload)
        self.send_raw(self.last)

    last = b""

    # Input ------------------------------------------------------------------------
    def receive(self) -> None:
        try:
            data = self.client.recv(65536)
        except OSError:
            data = b""
        if not data:
            self.drop()
            return
        self.buffer += data
        while self.client is not None and self.buffer:
            first = self.buffer[0]
            if first == ord("$"):
                end = self.buffer.find(b"#")
                if end < 0 or len(self.buffer) < end + 3:
                    if len(self.buffer) > 2 * PACKET_SIZE + 16:
                        self.buffer.clear()                     # no packet is that long
                    return
                payload, given = bytes(self.buffer[1:end]), bytes(self.buffer[end + 1:end + 3])
                del self.buffer[:end + 3]
                if b"$" in payload:                             # the rest of a broken packet before a good one
                    payload = payload[payload.rindex(b"$") + 1:]
                if given.lower() != checksum(payload):
                    if self.ack:
                        self.send_raw(b"-")
                    continue
                if self.ack:
                    self.send_raw(b"+")
                self.packet(payload)
                continue
            del self.buffer[:1]
            if first == INTERRUPT:
                self.interrupt()
            elif first == ord("-") and self.ack:
                self.send_raw(self.last)

    def packet(self, payload: bytes) -> None:
        if not self.halted and payload != b"?":
            return                                              # all-stop: only the interrupt is valid now
        try:
            answer = self.handle(payload)
        except MemoryFault:
            answer = "E0e"
        except Exception as exc:                                # a malformed packet must not end the server
            self.server.log(f"gdb: {self.ref}: cannot handle {payload[:60]!r}: {type(exc).__name__}: {exc}")
            answer = "E01"
        if answer is not None:
            self.send(answer)

    def interrupt(self) -> None:
        if self.halted:
            return
        self.target.cancel_step()
        self.stop(SIGINT, "signal")

    # Stops --------------------------------------------------------------------------
    def stop(self, signal: int, reason: str) -> None:
        self.halted, self.signal, self.reason = True, signal, reason
        self.send(self.stop_reply())

    def stop_reply(self) -> str:
        extra = ""
        if self.reason == "breakpoint":
            if self.target.pc in self.hardware and self.hwbreak:
                extra = "hwbreak:;"
            elif self.target.pc in self.software and self.swbreak:
                extra = "swbreak:;"
        return f"T{self.signal:02x}{extra}thread:1;reason:{self.reason};"

    def resume(self, step: bool, address: int | None = None) -> None:
        if address is not None:
            pc = next(n for n, register in enumerate(self.target.registers) if register.generic == "pc")
            self.target.write_register(pc, address)
        self.target.resume(step)
        self.halted = False

    # Packets ------------------------------------------------------------------------
    def register_hex(self, n: int) -> str:
        bits = self.widths[n]
        return (self.target.read_register(n) & (1 << bits) - 1).to_bytes(bits // 8, "little").hex()

    def handle(self, payload: bytes) -> str | bytes | None:
        """The answer, or None if there is none now."""
        if payload.startswith(b"X"):
            head, _, data = payload[1:].partition(b":")
            address, size = (number(part) for part in head.decode("ascii").split(","))
            data = unescape(data)
            if len(data) != size:
                return "E01"
            if size:
                self.target.write_memory(address, data)
            return "OK"
        text = payload.decode("ascii")
        kind, rest = text[:1], text[1:]
        target = self.target
        if text == "?":
            if not self.halted:
                return None
            return self.stop_reply()
        if kind == "g" and not rest:
            return "".join(self.register_hex(n) for n in range(len(target.registers)))
        if kind == "G":
            data, at = bytes.fromhex(rest), 0
            for n, register in enumerate(target.registers):
                size = self.widths[n] // 8
                if at + size > len(data):
                    break
                value = int.from_bytes(data[at:at + size], "little")
                if value != target.read_register(n) & (1 << register.bits) - 1:
                    target.write_register(n, value)
                at += size
            return "OK"
        if kind == "p":
            n = number(rest)
            return self.register_hex(n) if n < len(self.widths) else "E01"
        if kind == "P":
            name, _, value = rest.partition("=")
            n = number(name)
            if n >= len(target.registers) or len(value) != self.widths[n] // 4:
                return "E01"
            target.write_register(n, int.from_bytes(bytes.fromhex(value), "little"))
            return "OK"
        if kind == "m":
            address, size = (number(part) for part in rest.split(","))
            if size > PACKET_SIZE // 2:
                return "E01"
            return target.read_memory(address, size).hex() if size else ""
        if kind == "M":
            head, _, body = rest.partition(":")
            address, size = (number(part) for part in head.split(","))
            data = bytes.fromhex(body)
            if len(data) != size:
                return "E01"
            if size:
                target.write_memory(address, data)
            return "OK"
        if kind in ("c", "s"):
            self.resume(kind == "s", number(rest) if rest else None)
            return None
        if kind in ("C", "S"):                                        # with a signal, which a controller has not
            _, _, address = rest.partition(";")
            self.resume(kind == "S", number(address) if address else None)
            return None
        if kind in ("Z", "z"):
            return self.point(kind == "Z", rest)
        if kind == "H" or kind == "T":
            return "OK"
        if kind == "D":
            self.send("OK")
            self.drop()
            return None
        if kind == "k":
            self.drop()
            return None
        if kind == "v":
            return self.verbose(text)
        if kind in ("q", "Q"):
            return self.query(text)
        return ""

    def point(self, on: bool, rest: str) -> str:
        kind, address, _length = rest.split(";")[0].split(",")
        if kind not in ("0", "1"):
            return ""                                           # no watchpoints: the cores cannot watch memory
        address = number(address)
        (self.software if kind == "0" else self.hardware).add(address) if on else \
            (self.software if kind == "0" else self.hardware).discard(address)
        self.target.set_point(address, address in self.software or address in self.hardware)
        return "OK"

    def verbose(self, text: str) -> str | None:
        if text == "vCont?":
            return "vCont;c;C;s;S"
        if text.startswith("vCont;"):
            for action in text.split(";")[1:]:
                what, _, thread = action.partition(":")
                if thread in ("", "1", "-1", "0", "p1.1", "p1.-1") and what[:1] in "cCsS" and what:
                    self.resume(what[0] in "sS")
                    return None
            return "E01"
        if text.startswith("vKill"):
            self.send("OK")
            self.drop()
            return None
        return ""

    def query(self, text: str) -> str | None:
        target = self.target
        if text.startswith("qSupported"):
            offered = text.partition(":")[2].split(";")
            self.swbreak, self.hwbreak = "swbreak+" in offered, "hwbreak+" in offered
            gdb = "qRelocInsn+" in offered                      # LLDB does not say this
            if gdb and not target.gdb_takes_description:        # GDB knows these registers itself
                self.describe = False
                if target.gdb_register_bits:
                    self.widths = [target.gdb_register_bits] * len(self.widths)
            description = "qXfer:features:read+;" if self.describe else ""
            return f"PacketSize={PACKET_SIZE:x};{description}QStartNoAckMode+;vContSupported+;swbreak+;hwbreak+"
        if text == "QStartNoAckMode":
            self.send("OK")
            self.ack = False
            return None
        if text.startswith("qXfer:features:read:"):
            name, _, span = text[len("qXfer:features:read:"):].partition(":")
            if name != "target.xml" or not self.describe:
                return "E00"
            offset, size = (number(part) for part in span.split(","))
            document = target.description().encode()
            chunk = document[offset:offset + min(size, PACKET_SIZE - 8)]
            more = b"m" if offset + len(chunk) < len(document) else b"l"
            return more + escape(chunk)
        if text == "qfThreadInfo":
            return "m1"
        if text == "qsThreadInfo":
            return "l"
        if text == "qC":
            return "QC1"
        if text == "qAttached":
            return "1"                                          # so GDB detaches when it quits, and does not kill
        if text.startswith("qThreadStopInfo"):
            return self.stop_reply()
        if text.startswith("qThreadExtraInfo"):
            return f"{self.ref} {target.core.label}".encode().hex()
        if text == "qSymbol::":
            return "OK"
        if text == "qHostInfo":
            return f"triple:{target.triple.encode().hex()};ptrsize:{target.pointer_size};endian:little;"
        if text == "qProcessInfo":
            return f"pid:1;triple:{target.triple.encode().hex()};ptrsize:{target.pointer_size};endian:little;"
        if text.startswith("qRcmd,"):
            return self.monitor(bytes.fromhex(text[6:]).decode("utf-8", "replace"))
        return ""

    def monitor(self, command: str) -> str:
        words = command.lower().split()
        session = self.server.session
        if words[:1] == ["reset"] and words[1:] in ([], ["halt"]):
            self.target.reset()
            output = f"{self.ref} is reset and halted. The circuit keeps its state.\n"
        elif words == ["halt"]:
            output = f"{self.ref} is halted. The circuit stands at t = {session.time:.9g} s.\n"
        elif words == ["time"]:
            output = f"t = {session.time:.9g} s, {self.target.cpu.cycles} cycles of {self.ref}\n"
        elif words == ["shutdown"]:
            self.server.stopping = True
            output = "The simulation ends.\n"
        else:
            output = "monitor commands: reset [halt], halt, time, shutdown, help\n"
        self.send("O" + output.encode().hex())
        return "OK"


class GdbServer:
    """`ports` maps controller references to TCP ports (0: any free port; see `ports` afterwards).

    With `wait`, the circuit does not start before the first client has connected and said continue.
    """

    def __init__(self, session, ports: dict[str, int], host: str = "127.0.0.1", wait: bool = True, log=None) -> None:
        if not ports:
            raise ValueError("no controller to debug")
        self.session, self.host = session, host
        self.log = log or (lambda text: None)
        self.waiting = wait
        self.stopping = False
        self.selector = selectors.DefaultSelector()
        self._ports: dict[str, _Port] = {}
        try:
            for ref, port in ports.items():
                entry = self._ports[ref] = _Port(self, ref, port)
                self.selector.register(entry.listener, selectors.EVENT_READ, entry.accept)
        except Exception:
            self.close()
            raise

    @property
    def ports(self) -> dict[str, int]:
        return {ref: entry.port for ref, entry in self._ports.items()}

    @property
    def halted(self) -> bool:
        """The circuit must not advance now."""
        return self.waiting or any(entry.halted for entry in self._ports.values())

    @property
    def holders(self) -> list[str]:
        """The controllers that a debugger holds."""
        return [ref for ref, entry in self._ports.items() if entry.halted]

    @property
    def clients(self) -> list[str]:
        """The controllers with a debugger."""
        return [ref for ref, entry in self._ports.items() if entry.client is not None]

    def poll(self, timeout: float = 0.0) -> None:
        """Handle what the clients have sent; wait up to `timeout` seconds for it."""
        for entry in self._ports.values():
            if entry.client is not None and self.session.cores.get(entry.ref) is not entry.target.core:
                entry.drop()                                    # an edit of the circuit replaced the controller
        for key, _ in self.selector.select(timeout):
            if key.fileobj.fileno() >= 0:                       # not closed by an earlier one of this round
                key.data()

    def interrupt(self) -> None:
        """Stop for all debuggers, as their own Ctrl-C does: somebody else has paused the circuit."""
        for entry in self._ports.values():
            if entry.client is not None and not entry.halted:
                entry.target.cancel_step()
                entry.stop(SIGINT, "signal")

    def report(self) -> None:
        """Tell the client about a breakpoint or step that ended the last advance of the session."""
        halt = self.session.halt
        if not halt:
            return
        entry = self._ports.get(halt.get("ref", ""))
        if entry is not None and entry.client is not None and not entry.halted:
            entry.stop(SIGTRAP, "breakpoint" if halt["reason"] == "breakpoint" else "trace")

    def fault(self, text: str) -> None:
        """A controller or the circuit cannot go on: stop all clients and tell them why."""
        self.log(f"gdb: {text}")
        for entry in self._ports.values():
            if entry.client is not None and not entry.halted:
                entry.target.cancel_step()
                entry.send("O" + f"{text}\n".encode().hex())
                entry.stop(SIGSEGV, "exception")

    def advance(self, duration: float, budget_s: float = 0.02) -> None:
        """Advance the session by up to `duration` and report a stop. Call only while not `halted`."""
        try:
            self.session.advance_wall(duration, budget_s)
        except (SimulationError, RuntimeError, ValueError) as exc:
            if self.session.failed or not any(entry.client for entry in self._ports.values()):
                raise
            self.fault(str(exc))
            return
        self.session.samples()                                  # nobody plots them: do not pile them up
        self.report()

    def serve(self, speed: float = 1.0, stop=None) -> None:
        """Run until `monitor shutdown`, or `stop()` is true. `speed`: simulated per real time, 0 without limit."""
        anchor = None
        while not self.stopping and not (stop and stop()):
            if self.halted:
                anchor = None
                self.poll(0.1)
                continue
            now = time.perf_counter()
            if anchor is None:                                  # a little ahead: a step is answered at once
                anchor = now - (0.01 / speed if speed > 0 else 0), self.session.time
            behind = 0.05
            if speed > 0:
                behind = anchor[1] + (now - anchor[0]) * speed - self.session.time
                if behind <= 0:
                    self.poll(min(0.01, -behind / speed + 0.001))
                    continue
                if behind > 0.2 * speed:                        # slower than asked: do not catch up later
                    anchor = now, self.session.time
                    behind = 0.01 * speed
            self.poll(0)
            if not self.halted:
                self.advance(behind)

    def close(self) -> None:
        for entry in self._ports.values():
            entry.drop()
            self.selector.unregister(entry.listener)
            entry.listener.close()
        self._ports.clear()
        self.selector.close()

    def __enter__(self) -> "GdbServer":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def parse_port(text: str) -> tuple[str, int]:
    """`U1:3333` as ("U1", 3333)."""
    ref, separator, port = text.rpartition(":")
    if not separator or not ref or not port.isdigit() or int(port) > 65535:
        raise ValueError(f"expected REF:PORT, for example U1:3333, not {text!r}")
    return ref, int(port)


def serve_project(path: str, ports: list[str], host: str = "127.0.0.1", speed: float = 1.0, wait: bool = True,
                  firmware: str | None = None, exit_with_stdin: bool = False) -> None:
    """The command `pyvsm project.json --gdb U1:3333`."""
    import sys
    import threading
    from pathlib import Path

    from ..live.session import LiveSession
    from ..model.io import load_project

    wanted = dict(parse_port(text) for text in ports)
    circuit = load_project(path)
    if firmware:
        if len(wanted) != 1 or next(iter(wanted)) not in circuit.components:
            raise ValueError("--firmware needs exactly one --gdb controller of the circuit")
        circuit.components[next(iter(wanted))].params["firmware"] = str(Path(firmware).resolve())
    ended = threading.Event()
    if exit_with_stdin:
        threading.Thread(target=lambda: (sys.stdin.buffer.read(), ended.set()), daemon=True).start()

    def log(text: str) -> None:
        print(text, flush=True)

    with LiveSession(circuit, Path(path).resolve().parent) as session, GdbServer(session, wanted, host, wait, log) as server:
        for ref, port in server.ports.items():
            log(f"gdb: {ref} listening on {host}:{port} (PyVSM {__version__}, {session.cores[ref].label})")
        if wait:
            log("gdb: the circuit starts when a debugger says continue")
        try:
            server.serve(speed, ended.is_set)
        except KeyboardInterrupt:
            pass
