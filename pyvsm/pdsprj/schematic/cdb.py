"""ROOT.CDB binary reader.

Clean-room layout convention (all fixtures synthetic; record-internal
structure beyond refdes/type/value/properties/pins deferred to M6):

    u32 record length LE  (bytes of this record after the length field)
      u8 refdes length + refdes
      u8 type length + type
      u8 value length + value
      u8 property count; per property: u8 key length + key, u8 value length + value
      u8 pin name count; per pin name: u8 length + name
    (records repeat back-to-back until end of file)
"""

from __future__ import annotations

import struct

from .errors import FormatError
from .models import CdbRecord

__all__ = ["CdbRecord", "CdbReader"]


class _Cursor:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def take(self, n: int) -> bytes:
        if n < 0 or self._pos + n > len(self._data):
            raise FormatError("cdb.read: unexpected end of ROOT.CDB data")
        chunk = self._data[self._pos : self._pos + n]
        self._pos += n
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def u32(self) -> int:
        return int(struct.unpack("<I", self.take(4))[0])

    def string(self) -> str:
        length = self.u8()
        return self.take(length).decode("utf-8")


class CdbReader:
    @classmethod
    def read(cls, data: bytes) -> list[CdbRecord]:
        """Parse ``ROOT.CDB`` bytes into a list of :class:`CdbRecord`.

        Raises :class:`FormatError` when a length prefix exceeds the remaining
        data or a record's field run ends before its length prefix.
        """
        cur = _Cursor(data)
        records: list[CdbRecord] = []
        while cur._pos < len(cur._data):
            record_len = cur.u32()
            end = cur._pos + record_len
            if record_len > len(cur._data) - cur._pos:
                raise FormatError("cdb.read: length prefix exceeds remaining data")
            refdes = cur.string()
            type_ = cur.string()
            value = cur.string()
            prop_count = cur.u8()
            properties: dict[str, str] = {}
            for _ in range(prop_count):
                # CPython 3.13 evaluates obj[key] = value RHS-first; cur.string()
                # advances the shared cursor, so read key and value into locals
                # before assigning to keep key/value order deterministic.
                key = cur.string()
                prop_value = cur.string()
                properties[key] = prop_value
            pin_count = cur.u8()
            pins = [cur.string() for _ in range(pin_count)]
            if cur._pos != end:
                raise FormatError("cdb.read: record length prefix inconsistent with fields")
            records.append(
                CdbRecord(
                    refdes=refdes,
                    type=type_,
                    value=value,
                    properties=properties,
                    pins=pins,
                )
            )
        return records
