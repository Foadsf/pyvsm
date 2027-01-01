"""Controls a live simulation from the window: process, polling and the rolling result store."""

from __future__ import annotations

import time

from PySide6.QtCore import QEventLoop, QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from ..live import LiveClient, LiveStore
from ..live.contacts import HOLD_S

POLL_MS = 15

SPEEDS = (("1/1000 speed", 1e-3), ("1/100 speed", 1e-2), ("1/10 speed", 0.1), ("Real time", 1.0), ("10x speed", 10.0),
          ("Maximum speed", 0.0))


class LiveRun(QObject):
    updated = Signal(list)          # the new frames
    failed = Signal(str)
    message = Signal(str)
    resumed = Signal()              # another debugger has ended the pause
    gdb_ports = Signal(dict)        # controller: TCP port for GDB or LLDB; empty when they are closed

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.client: LiveClient | None = None
        self.store = LiveStore()
        self.speed = 1.0
        self.gdb = False                # open these ports with every run
        self._warm = False
        self._steps = self._shown_steps = 0
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self.poll)

    @property
    def active(self) -> bool:
        return self.client is not None

    def keep_warm(self) -> None:
        """Have a worker process ready for the next Run."""
        self._warm = True
        try:
            LiveClient.prewarm()
        except OSError:
            pass                    # Run will report it

    def start(self, circuit, base_dir, run: bool, breakpoints: tuple = ((), ())) -> None:
        self.close()
        self.store, self._steps, self._shown_steps = LiveStore(), 0, 0
        self.client = LiveClient(circuit, base_dir, run=run, speed=self.speed, breakpoints=breakpoints, source=True,
                                 only_connected=True, gdb=self.gdb, contact_s=HOLD_S)
        self._timer.start()

    def set_speed(self, speed: float) -> None:
        self.speed = speed
        if self.client:
            self.client.set_speed(speed)

    def set_gdb(self, on: bool) -> None:
        self.gdb = on
        if self.client:
            self.client.set_gdb(on)

    def step(self, dt_s: float, timeout_s: float = 60.0) -> bool:
        """One step; returns when its result is shown. The window keeps painting meanwhile."""
        client = self.client
        self._steps += 1
        client.step(dt_s)
        end = time.monotonic() + timeout_s
        while self.client is client and time.monotonic() < end:
            self.poll(0.005)
            if self._shown_steps >= self._steps:    # the timer may have handled the frame
                return True
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        if self.client is client:
            self._fail("the simulation did not finish the step in time")
        return False

    def poll(self, timeout: float = 0.0) -> None:
        """Handle what has arrived."""
        if self.client is None:
            return
        frames = []
        for message in self.client.poll(timeout):
            if message[0] == "frame":
                self.store.add(message[1])
                frames.append(message[1])
            elif message[0] == "error":
                self._fail(message[1])
                return
            elif message[0] == "gdb":
                self.gdb_ports.emit(message[1])
            elif message[0] == "resumed":
                self.resumed.emit()
            else:
                self.message.emit(message[1] if message[0] == "notice" else f"Edit not applied yet: {message[1]}")
        if frames:
            self.updated.emit(frames)
            self._shown_steps = frames[-1]["steps"]

    def _fail(self, text: str) -> None:
        self.close()
        self.failed.emit(text)

    def close(self) -> None:
        self._timer.stop()
        client, self.client = self.client, None
        if client:
            client.close(wait=False)
            if self._warm:
                QTimer.singleShot(300, self.keep_warm)


__all__ = ["LiveRun"]
