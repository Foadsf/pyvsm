"""Buttons and keys that a hand operates during a live run.

A click can be over before the simulation has computed anything, and a slow simulation sees only a small
part of a longer one. Every position of a contact therefore lasts a minimum of simulated time, as that of a
real one does, and quick presses follow each other instead of cancelling out.
"""

from __future__ import annotations

from collections import deque
import math

from ..model import ComponentKind as K

MOMENTARY = {K.PUSHBUTTON: "pressed", K.KEYPAD_4X4: "pressed_key", K.ROTARY_ENCODER: "pressed", K.JOYSTICK: "pressed"}
HOLD_S = 0.05           # firmware that debounces wants to see a contact closed for 5 to 30 ms
QUEUE = 20              # positions that may wait; more means that the simulation cannot follow


class Contacts:
    def __init__(self, hold_s: float = HOLD_S) -> None:
        self.hold_s = hold_s
        self._shown: dict[str, object] = {}
        self._since: dict[str, float] = {}
        self._waiting: dict[str, deque] = {}

    def adopt(self, circuit, now: float) -> None:
        """Take the wanted positions from an edited circuit and put in those that hold at present."""
        parts = {ref: comp for ref, comp in circuit.components.items() if comp.kind in MOMENTARY}
        for ref in self._shown.keys() - parts.keys():
            del self._shown[ref], self._since[ref], self._waiting[ref]
        for ref, comp in parts.items():
            wanted = comp.params[MOMENTARY[comp.kind]]
            if ref not in self._shown:
                self._shown[ref], self._since[ref], self._waiting[ref] = wanted, -math.inf, deque()
                continue
            waiting = self._waiting[ref]
            if wanted != (waiting[-1] if waiting else self._shown[ref]):
                if len(waiting) >= QUEUE:           # the last position stays right, the presses before it are dropped
                    waiting.clear()
                if wanted != (waiting[-1] if waiting else self._shown[ref]):
                    waiting.append(wanted)
        self.move(circuit, now)

    def move(self, circuit, now: float) -> None:
        """Let the contacts whose time is over take their next position."""
        for ref, waiting in self._waiting.items():
            if waiting and now - self._since[ref] >= self.hold_s - 1e-9:
                self._shown[ref], self._since[ref] = waiting.popleft(), now
            comp = circuit.components.get(ref)
            if comp is None or comp.kind not in MOMENTARY:      # of an edit that was refused
                continue
            comp.params[MOMENTARY[comp.kind]] = self._shown[ref]

    def due(self) -> float:
        """Simulated time at which the next contact moves, infinite if none waits."""
        return min((self._since[ref] + self.hold_s for ref, waiting in self._waiting.items() if waiting), default=math.inf)


__all__ = ["Contacts", "HOLD_S", "MOMENTARY"]
