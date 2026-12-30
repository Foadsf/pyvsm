"""The command line as scripts use it: exit codes, messages and the encoding of redirected output."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from pyvsm.engine import best_engine
from pyvsm.model import load_project, save_project
from pyvsm.model.demos import DEMOS

needs_ngspice = pytest.mark.skipif(best_engine() is None, reason="needs ngspice")


def run(folder, *args):
    # The old code page of Windows: Python in the released programs runs isolated and does not see PYTHONUTF8.
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    return subprocess.run([sys.executable, "-m", "pyvsm", *args], cwd=folder, capture_output=True, timeout=120, env=env)


@pytest.fixture
def folder(tmp_path):
    save_project(DEMOS["Voltage Divider"](), tmp_path / "divider.json")
    return tmp_path


@needs_ngspice
def test_redirected_output_is_utf8(folder):
    data = json.loads((folder / "divider.json").read_text("utf-8"))
    data["probes"][0]["label"] = "VΩ→"
    (folder / "omega.json").write_text(json.dumps(data), "utf-8")
    saved = run(folder, "omega.json", "--save-reference")
    checked = run(folder, "omega.json", "--check-reference")
    assert (saved.returncode, checked.returncode) == (0, 0), saved.stderr
    assert "VΩ→" in saved.stdout.decode("utf-8") and "VΩ→" in checked.stdout.decode("utf-8")


@pytest.mark.parametrize("text", ["[1, 2]", '{"components": [', "", "null", '{"name": "something else"}',
                                  '{"schema": 1, "components": [{}]}', '{"schema": 1, "components": 7}'])
def test_a_file_that_is_no_project_is_not_a_deviation(folder, text):
    (folder / "other.json").write_text(text, "utf-8")
    result = run(folder, "other.json", "--check-reference")
    message = result.stderr.decode("utf-8")
    assert result.returncode == 2 and message.startswith("Reference failed: ") and "Traceback" not in message
    with pytest.raises(ValueError, match="other.json"):
        load_project(folder / "other.json")


def test_messages_name_the_program(folder):
    result = run(folder, "--nonsense")
    assert result.returncode == 2 and b"pyvsm: error:" in result.stderr


def test_a_missing_output_folder_is_told_before_the_capture(folder):
    from pyvsm.mcu.cli import simulate
    with pytest.raises(ValueError, match="does not exist"):
        simulate(folder / "not-even-read.json", None, None, str(folder / "none" / "x.json"))


def test_the_window_tells_why_a_project_does_not_open(folder, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from pyvsm.ui import main_window
    app = QApplication.instance() or QApplication([])
    told = []
    monkeypatch.setattr(main_window.QMessageBox, "warning", lambda _w, title, text: told.append((title, text)))
    window = main_window.MainWindow()
    (folder / "a").mkdir()
    (folder / "a" / "divider.json").write_text("[]", "utf-8")
    window._recent_files = [str(folder / "divider.json"), str(folder / "a" / "divider.json"), str(folder / "gone.json")]
    window._rebuild_recent_menu()
    first, wrong, gone = window.recent_menu.actions()
    assert [x.text() for x in (first, wrong, gone)] == [f"divider.json  ({folder.name})", "divider.json  (a)", "gone.json"]
    wrong.trigger()
    gone = next(x for x in window.recent_menu.actions() if x.text() == "gone.json")
    gone.trigger()
    assert [title for title, _ in told] == ["Cannot open project"] * 2
    assert "not a PyVSM project" in told[0][1] and "does not exist" in told[1][1]
    window.close()
    app.processEvents()