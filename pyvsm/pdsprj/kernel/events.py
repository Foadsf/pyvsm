"""Digital event queue: FIFO priority queue ordered by (time, sequence)."""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field


@dataclass(frozen=True, order=True)
class Event:
    """A digital transition event.

    Ordered by ``(time, sequence)`` so the queue is FIFO within a time step.
    ``pin``, ``level`` and ``strength`` are payload only and do not take part
    in the ordering (they come after ``sequence`` in the comparison).
    """

    time: float
    sequence: int
    pin: str = field(compare=False)
    level: float = field(compare=False)
    strength: float = field(compare=False)


class EventQueue:
    """FIFO priority queue of digital transition events."""

    def __init__(self) -> None:
        self._heap: list[Event] = []
        self._counter = 0

    def push(self, time: float, pin: str, level: float, strength: float) -> None:
        """Push an event, assigning the next sequence number."""
        event = Event(
            time=time,
            sequence=self._counter,
            pin=pin,
            level=level,
            strength=strength,
        )
        self._counter += 1
        heapq.heappush(self._heap, event)

    def pop(self) -> Event | None:
        """Pop the earliest event, or ``None`` when empty."""
        if not self._heap:
            return None
        return heapq.heappop(self._heap)

    def __len__(self) -> int:
        return len(self._heap)

    def clear(self) -> None:
        self._heap.clear()
        self._counter = 0
