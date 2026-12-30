"""Imports inside functions fail only when somebody uses the function, so all of them are looked up here."""
from __future__ import annotations

import ast
import importlib
import importlib.util
from pathlib import Path

import pytest

import pyvsm

ROOT = Path(pyvsm.__file__).parent
MODULES = sorted(p for p in ROOT.rglob("*.py") if "examples" not in p.parts)


def late_imports():
    for path in MODULES:
        parts = ("pyvsm", *path.relative_to(ROOT).with_suffix("").parts)
        package = parts[:-1]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        guarded = {id(n) for t in ast.walk(tree) if isinstance(t, ast.Try) and t.handlers for s in t.body for n in ast.walk(s)}
        for function in ast.walk(tree):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for node in ast.walk(function):
                    if isinstance(node, ast.ImportFrom) and id(node) not in guarded and (node.level or (node.module or "").startswith("pyvsm")):
                        base = package[:len(package) - node.level + 1] if node.level else ()
                        module = ".".join((*base, *([node.module] if node.module else [])))
                        for name in node.names:
                            yield f"{'.'.join(parts)}:{node.lineno}", module, name.name


def test_names_imported_inside_functions_exist():
    found, wrong = list(late_imports()), []
    assert len(found) > 100                     # the search itself works
    for where, module, name in found:
        loaded = importlib.import_module(module)
        if name != "*" and not hasattr(loaded, name) and importlib.util.find_spec(f"{module}.{name}") is None:
            wrong.append(f"{where}: {module} has no {name}")
    assert not wrong, "\n".join(wrong)


def test_a_double_click_opens_the_values_of_a_part(monkeypatch):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtWidgets import QApplication, QGraphicsSceneMouseEvent
    from pyvsm.model import ComponentKind as K
    from pyvsm.ui import palette_dock
    from pyvsm.ui.graphics_items import to_px
    from pyvsm.ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    opened = []
    monkeypatch.setattr(palette_dock.PropertyDialog, "exec", lambda self: opened.append(self.ref) or 0)
    window = MainWindow()
    window.new_project()
    ref = window.circuit.add_component(K.RESISTOR, (10, 6))
    window.show()
    app.processEvents()
    event = QGraphicsSceneMouseEvent(QEvent.GraphicsSceneMouseDoubleClick)
    event.setScenePos(QPointF(to_px((10, 6))))
    event.setButton(Qt.LeftButton)
    window.scene.mouseDoubleClickEvent(event)
    assert opened == [ref]
    window.circuit.undo()
    window.close()


if __name__ == "__main__":
    pytest.main([__file__])