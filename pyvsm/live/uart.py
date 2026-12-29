"""Incremental decoder of asynchronous serial data (8N1, idle high) from an analog waveform."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


class UartDecoder:
    """Feed it consecutive pieces of one waveform; a frame may span any number of pieces."""

    def __init__(self, baud: float, threshold: float = 2.5) -> None:
        self.bit = 1.0 / baud
        self.threshold = threshold
        self.framing_errors = 0
        self._level: bool | None = None
        self._edges: list[tuple[float, bool]] = []      # (time, level from here on)
        self._idle_level = True

    def feed(self, t: np.ndarray, v: np.ndarray) -> bytes:
        if not len(t):
            return b""
        high = np.asarray(v) > self.threshold
        if self._level is None:
            self._level = self._idle_level = bool(high[0])
        changed = np.flatnonzero(high != np.concatenate(([self._level], high[:-1])))
        self._edges += [(float(t[k]), bool(high[k])) for k in changed]
        self._level = bool(high[-1])
        return self._decode(float(t[-1]))

    def _decode(self, now: float) -> bytes:
        out = bytearray()
        edges, k = self._edges, 0
        before = self._idle_level
        while k < len(edges):
            start, level = edges[k]
            if level or not before:             # a start bit is a falling edge of an idle line
                before = level
                k += 1
                continue
            if now < start + 9.6 * self.bit:
                break
            value, j, state = 0, k, False
            for n in range(1, 10):
                at = start + (n + 0.5) * self.bit
                while j + 1 < len(edges) and edges[j + 1][0] <= at:
                    j += 1
                    state = edges[j][1]
                if n < 9:
                    value |= state << (n - 1)
            if state:
                out.append(value)
            else:
                self.framing_errors += 1
            before, k = state, j + 1
        self._idle_level = before
        del edges[:k]
        return bytes(out)


@dataclass
class SerialLine:
    """The line at a hardware receiver and how much of its waveform has been decoded."""
    node: str
    start: int
    read: int
    decoder: UartDecoder = field(default_factory=lambda: UartDecoder(9600))
