"""JSON-RPC 2.0 over standard input and output, one message per line (the MCP stdio transport).

Serves the current protocol revision (2026-07-28: every request names its version) and the older
ones that begin with an `initialize` handshake. Standard library only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import traceback

from .. import __version__
from .safety import Workspace
from .tools import Tools, UnknownTool

MODERN = "2026-07-28"
HANDSHAKE = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
_SERVER = {"name": "pyvsm", "version": __version__}
_INSTRUCTIONS = (
    "PyVSM simulates circuits with ngspice, microcontroller firmware included. Start with project_new or "
    "project_open, look up parts with parts_search and part_info, add them with component_add and join pins "
    "with connect (every circuit needs ground: connect a pin to \"GND\"). Then circuit_check, and a sim_* tool "
    "or live_start and live_step. Pins are written REF.PIN, e.g. R1.A; values as 4.7k, 10u, 1Meg (m is milli). "
    "All files are inside the workspace folder.")


class _Error(Exception):
    def __init__(self, code: int, message: str, data=None) -> None:
        super().__init__(message)
        self.code, self.data = code, data


class Server:
    def __init__(self, tools: Tools) -> None:
        self.tools = tools

    def _dispatch(self, method: str, params: dict) -> dict:
        meta = params.get("_meta")
        meta = meta if isinstance(meta, dict) else {}
        version = meta.get(_VERSION_KEY)
        modern = version is not None or method == "server/discover"
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {"protocolVersion": asked if asked in HANDSHAKE else HANDSHAKE[0], "capabilities": {"tools": {}},
                    "serverInfo": _SERVER, "instructions": _INSTRUCTIONS}
        if modern:
            if not isinstance(version, str) or not isinstance(meta.get(_CAPABILITIES_KEY), dict):
                raise _Error(-32602, f"params._meta needs {_VERSION_KEY} and {_CAPABILITIES_KEY}")
            if version != MODERN and version not in HANDSHAKE:
                raise _Error(-32022, "Unsupported protocol version",
                             {"supported": [MODERN, *HANDSHAKE], "requested": version})
        if method == "server/discover":
            result = {"supportedVersions": [MODERN, *HANDSHAKE], "capabilities": {"tools": {}},
                      "instructions": _INSTRUCTIONS, "ttlMs": 3_600_000, "cacheScope": "private"}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.tools.list()}
            if modern:
                result.update(ttlMs=3_600_000, cacheScope="private")
        elif method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments")
            arguments = {} if arguments is None else arguments
            if not isinstance(name, str) or not isinstance(arguments, dict):
                raise _Error(-32602, "tools/call needs a name and an object of arguments")
            try:
                result = self.tools.call(name, arguments)
            except UnknownTool:
                raise _Error(-32602, f"Unknown tool: {name}") from None
        else:
            raise _Error(-32601, f"Method not found: {method}")
        if modern:
            result = {"resultType": "complete", **result, "_meta": {"io.modelcontextprotocol/serverInfo": _SERVER}}
        return result

    def answer(self, message) -> dict | None:
        """The response to one message, or None for a notification or a response."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _failure(None, -32600, "Invalid request")
        if "method" not in message:
            return None if "result" in message or "error" in message else _failure(message.get("id"), -32600, "Invalid request")
        if "id" not in message:
            return None                             # a notification is never answered
        ident, method, params = message["id"], message["method"], message.get("params", {})
        if isinstance(ident, bool) or not isinstance(ident, (str, int, float)) or not isinstance(method, str):
            return _failure(None, -32600, "Invalid request")
        if not isinstance(params, dict):
            return _failure(ident, -32602, "params must be an object")
        try:
            return {"jsonrpc": "2.0", "id": ident, "result": self._dispatch(method, params)}
        except _Error as exc:
            return _failure(ident, exc.code, str(exc), exc.data)
        except Exception as exc:                    # a fault of ours must not end the session
            traceback.print_exc()
            return _failure(ident, -32603, f"Internal error: {type(exc).__name__}: {exc}")

    def line(self, data: bytes):
        """The response (or list of responses) to one line of input, or None."""
        try:
            message = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            return _failure(None, -32700, "Parse error: every line must be one JSON message in UTF-8")
        if isinstance(message, list):               # a batch, allowed by the 2025-03-26 revision
            replies = [r for r in (self.answer(m) for m in message) if r is not None]
            return replies or (None if message else _failure(None, -32600, "Invalid request"))
        return self.answer(message)


def _failure(ident, code: int, message: str, data=None) -> dict:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": ident, "error": error}


def serve(workspace: str | Path = ".", allow_scripts: bool = False) -> int:
    """Run until the client closes standard input."""
    try:
        tools = Tools(Workspace(workspace), allow_scripts)
    except ValueError as exc:
        print(f"PyVSM MCP server: {exc}", file=sys.stderr)
        return 2
    # The protocol gets private copies of the two pipes. ngspice prints to the C stdout, and a child
    # process must not read the requests: both find the null device and stderr instead.
    sys.stdout.flush()
    source, sink = os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(2, 1)
    previous, sys.stdout = sys.stdout, sys.stderr
    # `python -m` looks for modules in the current folder first: the worker processes must not start in the workspace.
    os.chdir(Path(__file__).resolve().parents[2])
    server = Server(tools)
    try:
        while line := source.readline():
            if not line.strip():
                continue
            reply = server.line(line)
            if reply is not None:
                sink.write(json.dumps(reply, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n")
                sink.flush()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        tools.close()
        sys.stdout = previous
    return 0


__all__ = ["HANDSHAKE", "MODERN", "Server", "serve"]
