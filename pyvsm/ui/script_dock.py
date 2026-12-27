"""Docked Python / SPICE Automation Console for live circuit scripting and verification."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

from PySide6.QtWidgets import (QDockWidget, QFileDialog, QLabel, QPlainTextEdit,
                               QPushButton, QSplitter, QVBoxLayout, QWidget)

from .flow import FlowLayout
from PySide6.QtCore import Qt


STARTER_SCRIPT = (
    "# Live PyVSM automation console (circuit, engine, coordinator, win, K)\n"
    "print('Components:', sorted(circuit.components))\n"
    "print('Wires:', len(circuit.wires), 'Probes:', len(circuit.probes))\n"
)


class ScriptingConsoleDock(QDockWidget):
    """Interactive Python/SPICE scripting console embedded inside PyVSM."""

    def __init__(self, parent=None) -> None:
        super().__init__("PYTHON / SPICE CONSOLE", parent)
        self.setObjectName("ScriptingConsoleDock")
        self._namespace_provider = None

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("scriptEditor")
        self.editor.setStyleSheet("font-family:Consolas; font-size:9pt;")
        self.editor.setPlainText(STARTER_SCRIPT)

        self.output = QPlainTextEdit()
        self.output.setObjectName("scriptOutput")
        self.output.setReadOnly(True)
        self.output.setStyleSheet("font-family:Consolas; font-size:9pt;")

        self.run_btn = QPushButton("Run Script")
        self.run_btn.setObjectName("scriptRunBtn")
        self.run_btn.clicked.connect(self.run_script)

        self.load_btn = QPushButton("Load .py...")
        self.load_btn.clicked.connect(self._load_script)

        self.save_btn = QPushButton("Save .py...")
        self.save_btn.clicked.connect(self._save_script)

        self.clear_btn = QPushButton("Clear Output")
        self.clear_btn.clicked.connect(self.output.clear)

        top = FlowLayout()
        top.addWidget(QLabel("Script:"))
        top.addStretch(1)
        top.addWidget(self.run_btn)
        top.addWidget(self.load_btn)
        top.addWidget(self.save_btn)
        top.addWidget(self.clear_btn)

        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.editor)
        splitter.addWidget(self.output)
        splitter.setSizes([140, 120])

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(top)
        lay.addWidget(splitter, 1)
        self.setWidget(body)

    def set_namespace_provider(self, fn) -> None:
        self._namespace_provider = fn

    def run_script(self, code: str | None = None) -> tuple[bool, str]:
        src = self.editor.toPlainText() if code is None else code
        ns = self._namespace_provider() if self._namespace_provider else {}
        buf = io.StringIO()
        ok = True
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                exec(compile(src, "<pyvsm-console>", "exec"), ns, ns)
        except Exception as exc:
            ok = False
            buf.write(f"ERROR: {type(exc).__name__}: {exc}\n")
        out = buf.getvalue()
        if out:
            self.output.appendPlainText(out.rstrip("\n"))
        return ok, out

    def _load_script(self) -> None:
        fn, _ = QFileDialog.getOpenFileName(self, "Load Python Script", "", "Python (*.py)")
        if fn:
            self.editor.setPlainText(Path(fn).read_text(encoding="utf-8"))

    def _save_script(self) -> None:
        fn, _ = QFileDialog.getSaveFileName(self, "Save Python Script", "pyvsm_script.py", "Python (*.py)")
        if fn:
            Path(fn).write_text(self.editor.toPlainText(), encoding="utf-8")
