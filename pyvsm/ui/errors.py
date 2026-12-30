"""Unexpected errors reach the person at the window, not only a console that nobody sees."""
from __future__ import annotations

import sys
import traceback

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QMessageBox


class ErrorReport(QObject):
    """Takes over `sys.excepthook`. Each error is shown once, however often a timer or a repaint runs into it."""

    _found = Signal(str, str)           # also from another thread

    def __init__(self, window) -> None:
        super().__init__(window)
        self._window = window
        self._seen: set[tuple] = set()
        self.box: QMessageBox | None = None
        self._found.connect(self._show)

    def install(self) -> None:
        self._next, sys.excepthook = sys.excepthook, self.report

    def report(self, kind, exc, tb) -> None:
        self._next(kind, exc, tb)
        if issubclass(kind, KeyboardInterrupt):
            return
        steps = traceback.extract_tb(tb)
        where = (kind, steps[-1].filename, steps[-1].lineno) if steps else (kind, "", 0)
        if where in self._seen:
            return
        self._seen.add(where)
        self._found.emit(f"{kind.__name__}: {exc}", "".join(traceback.format_exception(kind, exc, tb)))

    def _show(self, summary: str, details: str) -> None:
        self._window.statusBar().showMessage(f"Unexpected error. {summary}")
        if self.box is not None:            # one box at a time; it gathers what follows
            self.box.setDetailedText(f"{self.box.detailedText()}\n{details}")
            return
        self.box = box = QMessageBox(QMessageBox.Critical, "Unexpected error",
                                     "PyVSM could not finish the last action. The program keeps running; save the "
                                     "project under a new name before you go on.", QMessageBox.Close, self._window)
        box.setInformativeText(summary)
        box.setDetailedText(details)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.setModal(False)
        box.finished.connect(self._closed)
        box.show()

    def _closed(self, _result: int) -> None:
        self.box = None