"""The portable build carries the X11 libraries Qt needs (scripts/build_monolith.py)."""

import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("build_monolith", Path(__file__).resolve().parents[1] / "scripts" / "build_monolith.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)

LDD = """\tlinux-vdso.so.1 (0x00007ffd)
\tlibQt6Gui.so.6 => /r/PySide6/Qt/lib/libQt6Gui.so.6 (0x00007f1)
\tlibxcb-cursor.so.0 => /lib/x86_64-linux-gnu/libxcb-cursor.so.0 (0x00007f2)
\tlibxkbcommon-x11.so.0 => not found
\tlibxcb.so.1 => /lib/x86_64-linux-gnu/libxcb.so.1 (0x00007f3)
\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f4)
"""


def test_only_the_x11_helper_libraries_are_carried():
    assert build.xcb_libraries(LDD) == {"libxcb-cursor.so.0": "/lib/x86_64-linux-gnu/libxcb-cursor.so.0", "libxkbcommon-x11.so.0": ""}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executables only")
def test_a_double_click_opens_no_console(tmp_path):
    exe = tmp_path / "program.exe"
    shutil.copy2(shutil.which("cmd"), exe)
    assert b"consoleAllocationPolicy" not in exe.read_bytes()
    build.add_manifest(exe)
    data = exe.read_bytes()
    assert data.count(b">detached</consoleAllocationPolicy>") == 1 and build.pe_imported_dlls(exe)
    with pytest.raises(OSError):
        build.add_manifest(tmp_path / "missing.exe")
