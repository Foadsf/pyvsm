"""Trigger conditions of the logic analyser, on a sampled 8-bit bus with unequal time steps."""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

RATES = (300, 1200, 2400, 4800, 9600, 14400, 19200, 28800, 31250, 38400, 57600, 74880, 76800, 115200, 230400, 250000, 460800,
         500000, 921600, 1000000)


@dataclass(frozen=True)
class Pattern:
    """Levels and edges of D7 ... D0 that have to be there at the same moment."""
    mask: int
    value: int
    rising: int
    falling: int
    either: int

    @classmethod
    def parse(cls, text: str) -> "Pattern":
        """Eight characters, D7 first: 0, 1, X (any), / (rises), \\ (falls), * (changes). Blanks do not count.

        Fewer characters are the low channels. `=0x3F` or `=63` is a value of all eight; 0X1 is a pattern."""
        text = "".join(text.split()).upper()
        if text.startswith("="):
            try:
                number = int(text[1:], 0)
            except ValueError:
                number = -1
            if not 0 <= number <= 255:
                raise ValueError(f"{text[1:]} is not a value of eight channels")
            text = f"{number:08b}"
        if not 1 <= len(text) <= 8 or set(text) - set("01X/\\*"):
            raise ValueError("a pattern has up to eight characters, D7 first: 0 1 X / \\ * or a value such as =0x3F")
        bits = {char: sum(1 << k for k, c in enumerate(reversed(text)) if c == char) for char in "01/\\*"}
        pattern = cls(bits["0"] | bits["1"], bits["1"], bits["/"], bits["\\"], bits["*"])
        if not pattern.mask | pattern.edges:
            raise ValueError("the pattern has to name at least one level or edge")
        return pattern

    @property
    def edges(self) -> int:
        return self.rising | self.falling | self.either

    def holding(self, t: np.ndarray, bus: np.ndarray, known: tuple[float, float] | None = None) -> tuple[float, float] | None:
        """(since when the levels hold at the end of the data, that end), None if they do not or it is not known.

        `known` is the result for older data: a level that began before these data keeps its beginning."""
        if not len(t) or self.edges:
            return None
        holds = bus & self.mask == self.value
        if not holds[-1]:
            return None
        gaps = np.flatnonzero(~holds)
        if len(gaps):
            return float(t[gaps[-1] + 1]), float(t[-1])
        return (known[0], float(t[-1])) if known and known[0] <= t[0] <= known[1] else None

    def find(self, t: np.ndarray, bus: np.ndarray, longer: float = 0.0, shorter: float = math.inf,
             known: tuple[float, float] | None = None) -> np.ndarray:
        """Times at which the condition is met.

        Levels alone: when they begin to hold; with `longer` when they have held for that time; with `shorter`
        when they end before it. A condition that holds from the first sample on has no known beginning, unless
        `known` tells it (see `holding`)."""
        if len(t) < 2:
            return np.empty(0)
        t, bus = np.asarray(t, dtype=float), np.asarray(bus, dtype=np.uint8)
        holds = bus & self.mask == self.value
        if self.edges:
            if longer > 0 or shorter < math.inf:
                raise ValueError("a length needs a pattern of levels, without edges")
            before, after = bus[:-1], bus[1:]
            up, down = ~before & after, before & ~after
            met = (up & self.rising == self.rising) & (down & self.falling == self.falling) & ((up | down) & self.either == self.either)
            return t[1:][met & holds[1:]]
        change = np.diff(holds.astype(np.int8))
        begins, ends = np.flatnonzero(change == 1) + 1, np.flatnonzero(change == -1) + 1
        start = t[begins]
        if holds[0] and known and known[0] <= t[0] <= known[1] and (longer > 0 or shorter < math.inf):
            start = np.insert(start, 0, known[0])
        elif holds[0]:
            ends = ends[1:]
        if longer <= 0 and shorter == math.inf:
            return start
        end = np.append(t[ends], [t[-1]] * (len(start) - len(ends)))
        finished = np.arange(len(start)) < len(ends)
        length = end - start
        if shorter < math.inf:
            return end[finished & (length >= longer) & (length < shorter)]
        at = (start + longer)[length >= longer]
        return at[at >= t[0]]


def estimate_baud(t: np.ndarray, bits: np.ndarray) -> float:
    """Usual baud rate that fits the shortest pulse of a serial line, 0 if there is none."""
    edges = np.asarray(t, dtype=float)[np.flatnonzero(np.diff(np.asarray(bits, dtype=np.int8))) + 1]
    if len(edges) < 2:
        return 0.0
    shortest = float(np.min(np.diff(edges)))
    if shortest <= 0:
        return 0.0
    nearest = min(RATES, key=lambda rate: abs(math.log(rate * shortest)))
    return float(nearest) if abs(nearest * shortest - 1) < 0.1 else 0.0


__all__ = ["Pattern", "RATES", "estimate_baud"]
