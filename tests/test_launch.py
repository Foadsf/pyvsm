"""Exercise the real package entry point, including failure and visual launch."""
from pathlib import Path
import json
import subprocess
import sys


def test_backend_cli_reports_real_engine_and_bad_path_fails():
    status = subprocess.run([sys.executable, "-m", "pyvsm", "--check-backends"],
                            capture_output=True, text=True, timeout=60)
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["ngspice"]
    broken = subprocess.run([sys.executable, "-m", "pyvsm", "__missing_project__.json"],
                            capture_output=True, text=True, timeout=60)
    assert broken.returncode == 2
    assert "Cannot open project:" in broken.stderr


def test_actual_entry_point_shows_readable_workspace(tmp_path):
    image = tmp_path / "entry-point.png"
    # Auto-close only after the actual entry point has shown the real window.
    script = """
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
from pyvsm.__main__ import main
app = QApplication([])
def capture():
    from pyvsm.ui.main_window import MainWindow
    windows = [w for w in app.topLevelWidgets() if isinstance(w, MainWindow)]
    assert len(windows) == 1 and windows[0].isVisible()
    window = windows[0]
    assert window.engine is not None
    assert len(window.circuit.components) == 4
    assert QFontDatabase.families(), 'Entry point must load readable fonts'
    window.suppress_dialogs = True
    window.step()
    assert len(window.coordinator.history_t), window.statusBar().currentMessage()
    assert abs(window.coordinator.probe_voltage(window.circuit, 'P1') - 2.5) < 1e-3
    assert window.grab().save(IMAGE)
    print('ENTRY_POINT visible=1 engine=' + window.engine.name + ' components=4 fonts=' + str(len(QFontDatabase.families())))
    app.quit()
QTimer.singleShot(200, capture)
raise SystemExit(main([]))
""".replace("IMAGE", repr(str(image)))
    run = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "ENTRY_POINT visible=1" in run.stdout
    assert image.is_file() and image.stat().st_size > 10000
