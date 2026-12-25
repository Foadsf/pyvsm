"""Word-aligned copies of Intel HEX images for gpsim.

gpsim 0.32.1 reads data records as 16-bit words. If a record begins at an odd
address, its bytes land in the wrong places, and a byte without its partner is
dropped without a message. gputils writes such records for the configuration of
the PIC18F452 (``:03000100...`` at 0x300001), so gpsim kept the watchdog enabled
although the program switches it off. Splitting the record isn't sufficient: the
single byte, for example CONFIG1H, would still be lost.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from ..tempdirs import TemporaryDirectory
from .common import BackendError

ERASED = 0xFF
RECORD_BYTES = 16


def _read(text: str) -> dict[int, int]:
    """Returns the bytes by absolute address; a later record replaces an earlier one."""
    memory: dict[int, int] = {}
    base = 0
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            record = bytes.fromhex(line[1:])
        except ValueError:
            record = b""
        if line[0] != ":" or len(record) < 5 or len(record) != record[0] + 5 or sum(record) & 255:
            raise BackendError(f"invalid Intel HEX record (length, digits or checksum) at line {number}")
        address, kind, data = int.from_bytes(record[1:3], "big"), record[3], record[4:-1]
        if kind == 0:
            memory.update((base + address + offset, value) for offset, value in enumerate(data))
        elif kind == 1:
            return memory
        elif kind in (2, 4) and len(data) == 2:
            base = int.from_bytes(data, "big") << (4 if kind == 2 else 16)
        elif kind not in (3, 5):  # start addresses have no meaning for a PIC
            raise BackendError(f"unsupported Intel HEX record at line {number}")
    raise BackendError("Intel HEX image has no end-of-file record")


def _record(address: int, kind: int, data: bytes) -> str:
    body = bytes([len(data)]) + address.to_bytes(2, "big") + bytes([kind]) + data
    return ":" + (body + bytes([-sum(body) & 255])).hex().upper()


def normalise_hex(text: str) -> str:
    """Same memory content in records of complete words; missing halves are erased bytes."""
    memory = _read(text)
    lines, upper = [], 0
    data = bytearray()
    start = 0

    def flush():
        nonlocal upper
        if not data:
            return
        if start >> 16 != upper:
            upper = start >> 16
            lines.append(_record(0, 4, upper.to_bytes(2, "big")))
        lines.append(_record(start & 0xFFFF, 0, bytes(data)))
        data.clear()

    for word in sorted({address & ~1 for address in memory}):
        if word != start + len(data) or word % RECORD_BYTES == 0:
            flush()
            start = word
        data += bytes((memory.get(word, ERASED), memory.get(word + 1, ERASED)))
    flush()
    return "\n".join([*lines, _record(0, 1, b""), ""])


@contextmanager
def gpsim_image(path: Path):
    """Yields the file gpsim shall load. The file of the user is only read.

    gpsim reads the image once at its start, so the copy may vanish afterwards.
    COD files are passed on unchanged.
    """
    if path.suffix.lower() != ".hex":
        yield path
        return
    try:
        text = path.read_text(encoding="ascii")
    except (OSError, UnicodeError) as exc:
        raise BackendError(f"could not read the HEX image {path}: {exc}") from exc
    with TemporaryDirectory(prefix="pyvsm_gpsim_", ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / "firmware.hex"
        copy.write_text(normalise_hex(text), encoding="ascii", newline="\n")
        yield copy
