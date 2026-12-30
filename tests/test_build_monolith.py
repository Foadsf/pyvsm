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
    shutil.copy2(shutil.which("where"), exe)
    assert b"consoleAllocationPolicy" not in exe.read_bytes()
    build.add_resources(exe, "1.2.3")
    data = exe.read_bytes()
    assert data.count(b">detached</consoleAllocationPolicy>") == 1 and build.pe_imported_dlls(exe)
    with pytest.raises(OSError):
        build.add_resources(tmp_path / "missing.exe", "1.2.3")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows executables only")
def test_windows_shows_icon_and_version(tmp_path):
    import ctypes
    exe = tmp_path / "program.exe"
    shutil.copy2(shutil.which("where"), exe)
    build.add_resources(exe, "1.2.3")
    api, size, length, value = ctypes.windll.version, 0, ctypes.c_uint(), ctypes.c_void_p()
    size = api.GetFileVersionInfoSizeW(str(exe), None)
    data = ctypes.create_string_buffer(size)
    assert api.GetFileVersionInfoW(str(exe), 0, size, data)
    for name, expected in (("ProductName", "PyVSM"), ("FileVersion", "1.2.3"), ("OriginalFilename", "pyvsm.exe")):
        assert api.VerQueryValueW(data, f"\\StringFileInfo\\040904b0\\{name}", ctypes.byref(value), ctypes.byref(length))
        assert ctypes.wstring_at(value) == expected
    icons = (ctypes.c_void_p * 1)()
    assert ctypes.windll.shell32.ExtractIconExW(str(exe), 0, icons, None, 1) >= 1 and icons[0]
    ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(icons[0]))


def test_icon_file_is_the_drawing_of_the_program():
    pictures, group = build.icon_resources((build.ROOT / "packaging" / "pyvsm.ico").read_bytes())
    assert len(pictures) == 9 == int.from_bytes(group[4:6], "little") and all(p.startswith(b"\x89PNG") for p in pictures)
