""".LIB binary reader.

Clean-room layout convention (all fixtures synthetic; record structure beyond
the header deferred to M6):

    magic       b"DEVICE LIBRARY" | b"PACKAGE LIBRARY"
    tail        0x1a
    header      32 bytes = 8 x u32 LE record counts
"""

from __future__ import annotations

import struct
from typing import Literal

from .errors import FormatError
from .models import LibHeader


class LibReader:
    MAGICS = (b"DEVICE LIBRARY", b"PACKAGE LIBRARY")
    TAIL = b"\x1a"
    HEADER_LEN = 32
    HEADER_COUNT = 8

    @classmethod
    def header(cls, data: bytes) -> LibHeader:
        """Parse the ``.LIB`` magic + 32-byte u32 count header.

        Raises :class:`FormatError` on bad magic, missing tail byte, or a
        truncated header. Records following the header are intentionally not
        parsed (structure deferred to M6).
        """
        magic: bytes | None = None
        for candidate in cls.MAGICS:
            if data.startswith(candidate):
                magic = candidate
                break
        if magic is None:
            raise FormatError("lib.read: bad .LIB magic")
        header_start = len(magic) + len(cls.TAIL)
        if data[len(magic) : header_start] != cls.TAIL:
            raise FormatError("lib.read: bad .LIB header tail")
        if len(data) < header_start + cls.HEADER_LEN:
            raise FormatError("lib.read: truncated .LIB header")
        counts = list(struct.unpack_from("<8I", data, header_start))
        kind: Literal["DEVICE", "PACKAGE"] = "PACKAGE" if magic == b"PACKAGE LIBRARY" else "DEVICE"
        return LibHeader(kind=kind, counts=counts)
