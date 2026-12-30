"""The compiled accelerator of the built-in processor cores, a shared library that is optional.

`library()` is None without one (not built, another platform, older than the sources, or switched off with
PYVSM_NATIVE=0), and the Python cores do all the work. `scripts/build_native.py` builds it next to this file;
PYVSM_NATIVE_LIB names another one. See docs/NATIVE_CORE.md."""

from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import struct
import sys
from pathlib import Path

ABI = 2
HERE = Path(__file__).resolve().parent


def library_name(system: str = sys.platform, machine: str = "") -> str:
    """File name of the library for a platform: a folder may hold those of several."""
    machine = (machine or platform.machine()).lower()
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine)
    if system == "win32":
        return f"pvcore-windows-{arch}.dll"
    return f"libpvcore-macos-{arch}.dylib" if system == "darwin" else f"libpvcore-linux-{arch}.so"


def source_digest() -> str:
    """What the library has to be built from."""
    digest = hashlib.sha256()
    for path in sorted([*HERE.glob("*.c"), *HERE.glob("*.h")]):
        digest.update(path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:16]


_loaded: dict[str, object] = {}


def _load() -> tuple[ctypes.CDLL | None, str]:
    if os.environ.get("PYVSM_NATIVE", "1").strip().lower() in ("0", "no", "off", "false"):
        return None, "switched off by PYVSM_NATIVE"
    if struct.calcsize("P") != 8 or sys.byteorder != "little":
        return None, "only 64-bit little-endian processors have one"
    named = os.environ.get("PYVSM_NATIVE_LIB")
    path = Path(named) if named else HERE / library_name()
    if not path.is_file():
        return None, f"not built ({path.name} is missing)"
    try:
        lib = ctypes.CDLL(str(path.resolve()))
        lib.pv_abi.restype, lib.pv_sources.restype = ctypes.c_int, ctypes.c_char_p
        if lib.pv_abi() != ABI or (not named and lib.pv_sources().decode() != source_digest()):
            return None, f"{path.name} was built from other sources; run scripts/build_native.py"
    except (OSError, AttributeError) as exc:
        return None, f"{path.name} cannot be loaded: {exc}"
    return lib, str(path)


def library() -> ctypes.CDLL | None:
    if "library" not in _loaded:
        _loaded["library"], _loaded["state"] = _load()
    return _loaded["library"]


def description() -> str:
    """One line for the self-test."""
    return f"native core: {_loaded['state']}" if library() else f"Python cores ({_loaded['state']})"


def function(name: str, result=ctypes.c_int, arguments: tuple = (ctypes.c_void_p,)):
    """A function of the library with its types."""
    found = getattr(library(), name)
    found.restype, found.argtypes = result, list(arguments)
    return found


def address_of(buffer) -> tuple[int, object]:
    """(address, holder) of a writable buffer. The holder must live as long as the address is used;
    while it does, a bytearray cannot change its size."""
    holder = (ctypes.c_char * memoryview(buffer).nbytes).from_buffer(buffer)
    return ctypes.addressof(holder), holder


__all__ = ["ABI", "address_of", "description", "function", "library", "library_name", "source_digest"]
