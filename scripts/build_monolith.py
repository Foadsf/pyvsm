#!/usr/bin/env python3
"""Build a single-file monolithic portable executable for PyVSM on the host OS/arch.

Bundles a relocatable standalone Python 3.12 runtime (via uv python-build-standalone),
PySide6-Essentials, numpy, pyqtgraph, pygdbmi, pyvsm (including all MCU/MWE data files),
Linux Qt XCB helper libraries, and native libngspice + XSPICE code models inside a
static pure-Go (CGO_ENABLED=0) single-file launcher with SHA-256 verification and
content-hashed caching.
"""

from __future__ import annotations

import argparse
import glob
import os
import platform
import re
import shutil
import stat
import struct
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.12"

_WIN_SYSTEM_DLLS = frozenset({
    "advapi32.dll", "bcrypt.dll", "cfgmgr32.dll", "comctl32.dll", "comdlg32.dll",
    "crypt32.dll", "dbghelp.dll", "dnsapi.dll", "dwmapi.dll", "gdi32.dll",
    "imm32.dll", "iphlpapi.dll", "kernel32.dll", "kernelbase.dll", "mpr.dll",
    "msvcrt.dll", "netapi32.dll", "ntdll.dll", "ole32.dll", "oleaut32.dll",
    "opengl32.dll", "powrprof.dll", "psapi.dll", "rpcrt4.dll", "secur32.dll",
    "setupapi.dll", "shell32.dll", "shlwapi.dll", "ucrtbase.dll", "user32.dll",
    "userenv.dll", "uxtheme.dll", "version.dll", "winhttp.dll", "winmm.dll",
    "winspool.drv", "ws2_32.dll", "wsock32.dll", "wtsapi32.dll",
})

_LINUX_CORE_SO_PREFIXES = (
    "libc.so", "libm.so", "libdl.so", "libpthread.so", "librt.so",
    "libresolv.so", "libnsl.so", "libutil.so", "ld-linux", "linux-vdso",
)


MACOS_OLDEST = (14, 0)          # the oldest that Qt and numpy are published for


def host_target() -> tuple[str, str, str]:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    is_arm64 = machine in ("arm64", "aarch64")
    if sys_name == "windows":
        return "windows", ("arm64" if is_arm64 else "x64"), ".exe"
    if sys_name == "darwin":
        return "macos", ("arm64" if is_arm64 else "x64"), ""
    return "linux", ("aarch64" if is_arm64 else "x86_64"), ""


def read_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def remove_readonly(func, path, _exc_info) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onerror=remove_readonly)


def find_uv() -> str:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is required to fetch the relocatable standalone Python runtime (https://docs.astral.sh/uv/)")
    return uv


def find_go() -> str:
    go = shutil.which("go")
    if not go:
        raise SystemExit("Go 1.21+ is required to compile the monolithic executable")
    return go


def pe_imported_dlls(pe_path: Path) -> list[str]:
    """Return DLL names imported by a Windows PE32/PE32+ binary using stdlib only."""
    data = pe_path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        return []
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 26 > len(data) or data[pe_off:pe_off + 4] != b"PE\x00\x00":
        return []
    n_sec = struct.unpack_from("<H", data, pe_off + 6)[0]
    opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
    magic = struct.unpack_from("<H", data, pe_off + 24)[0]
    if magic not in (0x10B, 0x20B):
        return []
    dd_off = pe_off + 24 + (112 if magic == 0x20B else 96)
    if dd_off + 16 > len(data):
        return []
    imp_rva, imp_sz = struct.unpack_from("<II", data, dd_off + 8)
    if imp_rva == 0 or imp_sz == 0:
        return []
    sec_off = pe_off + 24 + opt_sz
    sections: list[tuple[int, int, int]] = []
    for i in range(n_sec):
        o = sec_off + i * 40
        if o + 40 > len(data):
            break
        vsz, vrva, rsz, rptr = struct.unpack_from("<IIII", data, o + 8)
        sections.append((vrva, max(vsz, rsz), rptr))

    def rva_to_off(rva: int) -> int | None:
        for vrva, sz, rptr in sections:
            if vrva <= rva < vrva + sz:
                off = rptr + (rva - vrva)
                return off if off < len(data) else None
        return None

    off = rva_to_off(imp_rva)
    dlls: list[str] = []
    while off is not None and off + 20 <= len(data):
        name_rva = struct.unpack_from("<I", data, off + 12)[0]
        if name_rva == 0:
            break
        name_off = rva_to_off(name_rva)
        if name_off is None:
            break
        end = data.find(b"\x00", name_off)
        if end < 0:
            break
        dlls.append(data[name_off:end].decode("ascii", errors="replace"))
        off += 20
    return dlls


def _is_windows_system_dll(name: str) -> bool:
    low = name.lower()
    return low in _WIN_SYSTEM_DLLS or low.startswith(("api-ms-win-", "ext-ms-win-"))


def find_ngspice_library(explicit: str | None = None) -> Path | None:
    """Locate a host libngspice shared library matching the current OS/arch."""
    candidates: list[str] = []
    for raw in (explicit, os.environ.get("NGSPICE_LIBRARY_PATH")):
        if raw:
            p = Path(raw)
            if p.is_file():
                return p.resolve()
            if p.is_dir():
                for fname in ("ngspice.dll", "libngspice-0.dll", "libngspice.so.0", "libngspice.so", "libngspice.dylib"):
                    if (p / fname).is_file():
                        return (p / fname).resolve()

    sys_name = platform.system().lower()
    is_arm64 = platform.machine().lower() in ("arm64", "aarch64")
    if sys_name == "windows":
        msys_roots = (
            [r"C:\msys64\clangarm64\bin", r"C:\msys64\ucrt64\bin"]
            if is_arm64
            else [r"C:\msys64\ucrt64\bin", r"C:\msys64\mingw64\bin", r"C:\msys64\clang64\bin"]
        )
        for d in msys_roots:
            candidates.extend([os.path.join(d, "libngspice-0.dll"), os.path.join(d, "ngspice.dll")])
        for d in os.environ.get("PATH", "").split(os.pathsep):
            if d:
                candidates.extend([os.path.join(d, "ngspice.dll"), os.path.join(d, "libngspice-0.dll")])
        candidates.extend([
            os.path.join(os.environ.get("CONDA_PREFIX", ""), "Library", "bin", "ngspice.dll"),
            os.path.expanduser(r"~\scoop\apps\ngspice\current\Spice64\bin\ngspice.dll"),
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\KiCad\*\bin\ngspice.dll"),
            r"C:\Program Files\KiCad\*\bin\ngspice.dll",
            r"C:\Program Files\Spice64\bin\ngspice.dll",
        ])
    elif sys_name == "darwin":
        candidates.extend([
            "/opt/homebrew/opt/libngspice/lib/libngspice.dylib",
            "/opt/homebrew/lib/libngspice.dylib",
            "/usr/local/opt/libngspice/lib/libngspice.dylib",
            "/usr/local/lib/libngspice.dylib",
        ])
    else:
        candidates.extend([
            "/usr/lib/aarch64-linux-gnu/libngspice.so.0",
            "/usr/lib/x86_64-linux-gnu/libngspice.so.0",
            "/usr/lib64/libngspice.so.0",
            "/usr/lib/libngspice.so.0",
            "/usr/lib/aarch64-linux-gnu/libngspice.so",
            "/usr/lib/x86_64-linux-gnu/libngspice.so",
        ])

    for pat in candidates:
        if not pat:
            continue
        hits = sorted(glob.glob(pat))
        for hit in reversed(hits):
            hp = Path(hit)
            if hp.is_file():
                return hp.resolve()
    return None


def find_ngspice_codemodels(lib_path: Path) -> Path | None:
    """Locate the directory holding ngspice XSPICE *.cm code models."""
    search_dirs: list[Path] = []
    env_cm = os.environ.get("NGSPICE_CODE_MODEL_DIR")
    if env_cm:
        search_dirs.append(Path(env_cm))
    search_dirs.extend([
        lib_path.parent / "ngspice",
        lib_path.parent.parent / "lib" / "ngspice",
        lib_path.parent / "cm",
        lib_path.parent,
    ])
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        search_dirs.extend([
            Path("/opt/homebrew/opt/libngspice/lib/ngspice"),
            Path("/opt/homebrew/lib/ngspice"),
            Path("/usr/local/opt/libngspice/lib/ngspice"),
            Path("/usr/local/lib/ngspice"),
        ])
    elif sys_name == "linux":
        search_dirs.extend([
            Path("/usr/lib/aarch64-linux-gnu/ngspice"),
            Path("/usr/lib/x86_64-linux-gnu/ngspice"),
            Path("/usr/lib64/ngspice"),
            Path("/usr/lib/ngspice"),
        ])
    for d in search_dirs:
        if d.is_dir() and (d / "analog.cm").is_file():
            return d.resolve()
    return None


def _copy_windows_ngspice_deps(entry_files: list[Path], src_bin: Path, dst_dir: Path) -> None:
    queue = list(entry_files)
    seen: set[str] = {p.name.lower() for p in entry_files}
    while queue:
        cur = queue.pop(0)
        for dll in pe_imported_dlls(cur):
            low = dll.lower()
            if low in seen or _is_windows_system_dll(dll):
                continue
            seen.add(low)
            cand = src_bin / dll
            if cand.is_file():
                shutil.copy2(cand, dst_dir / cand.name)
                queue.append(cand)


def _copy_linux_ngspice_deps(entry_files: list[Path], dst_dir: Path) -> None:
    seen: set[str] = {p.name for p in entry_files}
    for ef in entry_files:
        try:
            out = subprocess.check_output(["ldd", str(ef)], text=True, stderr=subprocess.DEVNULL)
        except Exception:
            continue
        for name, where in re.findall(r"^\s*(\S+)\s+=>\s+(\S+)", out, re.M):
            if where == "not" or name in seen or name.startswith(_LINUX_CORE_SO_PREFIXES):
                continue
            src = Path(where)
            if src.is_file():
                seen.add(name)
                shutil.copy2(src.resolve(), dst_dir / name)


def _copy_macos_ngspice_deps(entry_files: list[Path], dst_dir: Path) -> None:
    copied: dict[str, Path] = {}
    queue: list[Path] = []
    for ef in entry_files:
        copied[ef.name] = ef                 # already at its final place; the code models lie in cm/
        queue.append(ef)

    while queue:
        cur = queue.pop(0)
        try:
            out = subprocess.check_output(["otool", "-L", str(cur)], text=True)
        except Exception:
            continue
        to_libraries = "@loader_path/" + ("" if cur.parent == dst_dir else "../")
        for line in out.splitlines()[1:]:
            dep = line.strip().split(" ", 1)[0]
            if not dep or dep.startswith(("/usr/lib/", "/System/", "@loader_path/", "@rpath/")):
                continue
            src = Path(dep)
            if not src.is_file():
                continue
            base = src.name
            dst = dst_dir / base
            if base not in copied:
                shutil.copy2(src.resolve(), dst)
                os.chmod(dst, 0o755)
                copied[base] = dst
                queue.append(dst)
            subprocess.call(["install_name_tool", "-change", dep, f"{to_libraries}{base}", str(cur)])

    for base, dst in copied.items():
        if dst.suffix == ".dylib":
            subprocess.call(["install_name_tool", "-id", f"@loader_path/{base}", str(dst)])
        subprocess.check_call(["codesign", "--force", "--sign", "-", str(dst)])     # the changes above broke the signature


def macos_needed(path: Path, arch: str) -> tuple[int, int]:
    """Oldest macOS on which a Mach-O file loads, (0, 0) for any other file; `arch` is arm64 or x64."""
    with path.open("rb") as f:
        head = f.read(8)
        start = 0
        if head[:4] == b"\xca\xfe\xba\xbe":            # one file for several processors
            wanted = 0x0100000C if arch == "arm64" else 0x01000007
            slices = struct.iter_unpack(">IIIII", f.read(20 * struct.unpack(">I", head[4:])[0]))
            start = next((offset for cpu, _sub, offset, _size, _align in slices if cpu == wanted), -1)
            if start < 0:
                return 0, 0
        f.seek(start)
        header = f.read(32)
        if header[:4] != b"\xcf\xfa\xed\xfe":
            return 0, 0
        count, size = struct.unpack_from("<II", header, 16)
        commands = f.read(size)
    at = 0
    for _ in range(count):
        command, length = struct.unpack_from("<II", commands, at)
        if command in (0x32, 0x24):                       # LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX
            version = struct.unpack_from("<I", commands, at + (12 if command == 0x32 else 8))[0]
            return version >> 16, version >> 8 & 0xFF
        at += length
    return 0, 0


def check_macos_needed(portable_dir: Path, arch: str) -> tuple[int, int]:
    """Stop the build when Python or ngspice was built for a newer macOS.

    The Python packages are left out: Qt marks its files macOS 26 although it publishes them for 14, and they load on 15.
    For those, uv picks by the macOS their publisher names.
    """
    needed = {p: macos_needed(p, arch) for p in portable_dir.rglob("*")
              if p.is_file() and not p.is_symlink() and "site-packages" not in p.parts}
    too_new = [f"{p.relative_to(portable_dir)} needs macOS {v[0]}.{v[1]}" for p, v in needed.items() if v > MACOS_OLDEST]
    if too_new:
        raise SystemExit(f"Must run on macOS {MACOS_OLDEST[0]}, but: " + "; ".join(too_new[:10]))
    oldest = max(needed.values(), default=(0, 0))
    print(f"Python and ngspice are built for macOS {oldest[0]}.{oldest[1]} and later")
    return oldest


def carry_ngspice(portable_dir: Path, ngspice_path: str | None = None, require_ngspice: bool = False) -> bool:
    """Bundle native libngspice + XSPICE *.cm code models + non-OS shared libraries."""
    lib_src = find_ngspice_library(ngspice_path)
    if lib_src is None:
        if require_ngspice:
            raise SystemExit("libngspice was not found on the build host (pass --ngspice-path or install libngspice)")
        print("Warning: libngspice not found on build host; building monolith without bundled ngspice.")
        return False

    native_dir = portable_dir / "native" / "libngspice"
    cm_dst = native_dir / "cm"
    native_dir.mkdir(parents=True, exist_ok=True)

    sys_name = platform.system().lower()
    if sys_name == "linux":
        dst_name = "libngspice.so.0"
    elif sys_name == "darwin":
        dst_name = "libngspice.dylib"
    else:
        dst_name = lib_src.name

    lib_dst = native_dir / dst_name
    shutil.copy2(lib_src, lib_dst)
    if sys_name != "windows":
        os.chmod(lib_dst, 0o755)

    copied_entries = [lib_dst]
    cm_src = find_ngspice_codemodels(lib_src)
    cm_count = 0
    if cm_src is not None:
        cm_dst.mkdir(parents=True, exist_ok=True)
        for cm in sorted(cm_src.glob("*.cm")):
            target_cm = cm_dst / cm.name
            shutil.copy2(cm.resolve(), target_cm)
            if sys_name != "windows":
                os.chmod(target_cm, 0o755)
            copied_entries.append(target_cm)
            cm_count += 1
    elif require_ngspice:
        raise SystemExit(f"ngspice XSPICE code models (analog.cm) not found near {lib_src}")

    if sys_name == "windows":
        _copy_windows_ngspice_deps([lib_src] + ([p for p in cm_src.glob("*.cm")] if cm_src else []), lib_src.parent, native_dir)
    elif sys_name == "linux":
        _copy_linux_ngspice_deps(copied_entries, native_dir)
    elif sys_name == "darwin":
        _copy_macos_ngspice_deps(copied_entries, native_dir)

    print(f"Bundled native libngspice ({lib_src} -> {lib_dst.name}, {cm_count} XSPICE code models)")
    return True


def stage_portable_runtime(
    uv: str,
    portable_dir: Path,
    uv_py_dir: Path,
    ngspice_path: str | None = None,
    require_ngspice: bool = False,
    cc: str | None = None,
    require_native: bool = False,
) -> tuple[Path, bool]:
    rmtree(portable_dir)
    portable_dir.mkdir(parents=True, exist_ok=True)
    uv_py_dir.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["UV_PYTHON_INSTALL_DIR"] = str(uv_py_dir)
    env["UV_PYTHON_PREFERENCE"] = "only-managed"
    env["UV_PYTHON_INSTALL_REGISTRY"] = "0"      # a build must not register its Python with Windows

    print(f"Installing relocatable standalone Python {PYTHON_VERSION} via uv...")
    subprocess.check_call([uv, "python", "install", PYTHON_VERSION, "--no-bin"], env=env)
    py_exe = Path(
        subprocess.check_output(
            [uv, "python", "find", PYTHON_VERSION],
            env=env,
            text=True,
        ).strip()
    )
    if not py_exe.is_file():
        raise SystemExit(f"Managed Python executable not found: {py_exe}")

    py_root = py_exe.parent if platform.system().lower() == "windows" else py_exe.parent.parent
    runtime_dir = portable_dir / "runtime"
    print(f"Copying standalone Python runtime from {py_root} -> {runtime_dir}...")
    shutil.copytree(py_root, runtime_dir, symlinks=True)

    bundled_py = runtime_dir / ("python.exe" if platform.system().lower() == "windows" else "bin/python3")
    if not bundled_py.exists():
        raise SystemExit(f"Bundled Python missing at {bundled_py}")

    # Into the source folder, so that installing PyVSM takes it along as package data.
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_native
    try:
        print(f"Built the compiled processor core: {build_native.build(compiler=cc)}")
    except (RuntimeError, OSError) as exc:
        if require_native:
            raise SystemExit(f"The compiled processor core cannot be built: {exc}") from exc
        print(f"Warning: without the compiled processor core: {exc}")

    print("Installing PySide6-Essentials, numpy, pyqtgraph, pygdbmi, and pyvsm...")
    deps = ["PySide6-Essentials>=6.6", "numpy", "pyqtgraph", "pygdbmi"]
    wheels_for = []
    if platform.system() == "Darwin":            # not whatever macOS the build machine has
        env["MACOSX_DEPLOYMENT_TARGET"] = f"{MACOS_OLDEST[0]}.{MACOS_OLDEST[1]}"
        wheels_for = ["--python-platform", f"{'aarch64' if host_target()[1] == 'arm64' else 'x86_64'}-apple-darwin"]
    subprocess.check_call(
        [uv, "pip", "install", "--python", str(bundled_py), "--break-system-packages", "--no-cache", *wheels_for, *deps],
        env=env,
    )
    subprocess.check_call(
        [uv, "pip", "install", "--python", str(bundled_py), "--break-system-packages", "--no-cache", "--no-deps", str(ROOT)],
        env=env,
    )

    trim_runtime(runtime_dir)
    if platform.system() == "Linux":
        carry_xcb_libraries(runtime_dir)

    has_ngspice = carry_ngspice(portable_dir, ngspice_path=ngspice_path, require_ngspice=require_ngspice)

    for fname in ("LICENSE", "THIRD_PARTY_NOTICES.md", "README.md"):
        src = ROOT / fname
        if src.is_file():
            shutil.copy2(src, portable_dir / fname)

    return bundled_py, has_ngspice


def xcb_libraries(ldd_output: str) -> dict[str, str]:
    """The X11 helper libraries Qt's xcb plugin needs beyond the X11 client itself, and where they lie."""
    found = {}
    for name, where in re.findall(r"^\s*(lib(?:xcb-|xkbcommon|X11-xcb)[\w.+-]*) => (not found|\S+)", ldd_output, re.M):
        found[name] = "" if where == "not found" else where
    return found


def carry_xcb_libraries(runtime_dir: Path) -> None:
    """Qt 6.5+ opens no window without libxcb-cursor0, which many desktops omit from base images."""
    qt_lib = next(runtime_dir.glob("lib/python3*/site-packages/PySide6/Qt/lib"))
    listing = subprocess.check_output(["ldd", str(qt_lib / "libQt6XcbQpa.so.6")], text=True)
    libraries = xcb_libraries(listing)
    missing = sorted(name for name, where in libraries.items() if not where)
    if missing or "libxcb-cursor.so.0" not in libraries:
        raise SystemExit(f"Install the X11 libraries Qt needs on the build machine first: {', '.join(missing) or 'libxcb-cursor.so.0'}")
    for name, where in libraries.items():
        if not (qt_lib / name).exists():
            shutil.copy2(where, qt_lib / name)


def remove(folder: Path, *patterns: str) -> list[str]:
    """Delete what matches in a folder, files and folders alike. Returns the names."""
    names = []
    for pattern in patterns:
        for p in list(folder.glob(pattern)):
            if p.is_dir() and not p.is_symlink():
                rmtree(p)
            else:
                p.unlink(missing_ok=True)
            names.append(p.name)
    return names


# PyVSM draws with Qt's widgets. Qt's other user interface (QML), its designer, help and databases are never loaded.
QT_UNUSED = ("Qml", "Quick", "Labs", "Designer", "Help", "Lottie", "Sql", "UiTools", "VirtualKeyboard",
             "WaylandCompositor", "WaylandEglCompositor")


def trim_qt(pyside: Path) -> None:
    """Take away what no window of PyVSM loads, two thirds of the files; stop when a kept file needs a removed one."""
    for sub in ("examples", "include", "typesystems", "translations", "metatypes", "resources", "qml", "glue", "scripts", "doc",
                "Qt/translations", "Qt/metatypes", "Qt/resources", "Qt/qml", "Qt/libexec"):
        rmtree(pyside / sub)
    remove(pyside, "*.pyi", "*.pdb", "*.lib", "*.exe", "*.app", "Assistant*", "Designer*", "Linguist*", "assistant", "balsam*",
           "designer", "linguist", "lrelease", "lupdate", "qmlcachegen", "qmlformat", "qmlimportscanner", "qmllint", "qmlls",
           "qmltyperegistrar", "qsb", "rcc", "svgtoqml", "uic", "opengl32sw.dll")
    for plugins in (pyside / "plugins", pyside / "Qt" / "plugins"):
        remove(plugins, "designer", "qmltooling", "qmllint", "qmlls", "scxmldatamodel", "sqldrivers", "vectorimageformats",
               "wayland-graphics-integration-server", "imageformats/*qpdf.*", "platforminputcontexts/*virtualkeyboard*")
    gone = []
    for part in QT_UNUSED:
        gone += remove(pyside, f"Qt6{part}*", f"Qt{part}*") + remove(pyside / "Qt" / "lib", f"libQt6{part}*", f"Qt{part}*")
    gone += remove(pyside, "*pyside6qml*")

    names = sorted({n.split(".framework")[0] + ".framework/" if ".framework" in n else n for n in gone if not n.endswith(".prl")})
    for p in pyside.rglob("*"):
        if p.is_file() and not p.is_symlink() and (p.suffix in (".dll", ".pyd", ".dylib") or ".so" in p.name or ".framework" in str(p)):
            data = p.read_bytes()
            needs = [n for n in names if n.encode() in data]
            if needs:
                raise SystemExit(f"{p.relative_to(pyside)} needs {', '.join(needs)}, which trim_qt removes")


def trim_runtime(runtime_dir: Path) -> None:
    """Strip dev headers, test suites, bytecode caches, and unused Qt tools to keep binary lean."""
    is_win = platform.system().lower() == "windows"
    stdlib_dir = runtime_dir / ("Lib" if is_win else "lib/python3.12")
    site_dir = stdlib_dir / "site-packages"

    for rel in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data", "lib2to3"):
        rmtree(stdlib_dir / rel)
    rmtree(runtime_dir / "include")
    rmtree(runtime_dir / "share")
    if is_win:
        for rel in ("tcl", "libs", "Scripts"):
            rmtree(runtime_dir / rel)
        remove(runtime_dir / "DLLs", "tcl8*", "tk8*", "_tkinter*", "_test*", "_ctypes_test*")
    else:
        remove(runtime_dir / "lib", "tcl*", "tk*", "itcl*", "thread*", "libtcl*", "libtk*")
        remove(stdlib_dir / "lib-dynload", "_tkinter*", "_test*", "_ctypes_test*", "xxlimited*")
    remove(site_dir, "pip", "pip-*.dist-info")

    if (site_dir / "PySide6").is_dir():
        trim_qt(site_dir / "PySide6")

    for p in list(runtime_dir.rglob("__pycache__")):
        if p.is_dir():
            rmtree(p)
    for p in list(site_dir.glob("numpy/*/tests")) + list(site_dir.glob("numpy/tests")):
        if p.is_dir():
            rmtree(p)
    rmtree(site_dir / "pyqtgraph" / "examples")


CONSOLE_MANIFEST = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <application xmlns="urn:schemas-microsoft-com:asm.v3">
    <windowsSettings>
      <consoleAllocationPolicy xmlns="http://schemas.microsoft.com/SMI/2024/WindowsSettings">detached</consoleAllocationPolicy>
    </windowsSettings>
  </application>
</assembly>
"""


def icon_resources(ico: bytes) -> tuple[list[bytes], bytes]:
    """The pictures of an icon file, and the group that names them by their numbers from 1 on."""
    count = struct.unpack_from("<H", ico, 4)[0]
    pictures, group = [], ico[:6]
    for k in range(count):
        entry = ico[6 + 16 * k:22 + 16 * k]
        size, offset = struct.unpack_from("<II", entry, 8)
        pictures.append(ico[offset:offset + size])
        group += entry[:12] + struct.pack("<H", k + 1)
    return pictures, group


def version_resource(version: str, name: str, description: str) -> bytes:
    """VS_VERSIONINFO, which Windows shows under Properties > Details."""
    def block(key: str, value: bytes, words: int, text: bool, children: bytes = b"") -> bytes:
        def pad(data: bytes) -> bytes:              # blocks begin at multiples of four
            return data + bytes(-len(data) % 4)
        body = pad(b"\0" * 6 + (key + "\0").encode("utf-16-le")) + value
        if children:
            body = pad(body) + children
        return struct.pack("<HHH", len(body), words, int(text)) + body[6:]
    def joined(blocks: list[bytes]) -> bytes:
        return b"".join(b + bytes(-len(b) % 4) for b in blocks)
    parts = [int(n) for n in re.findall(r"\d+", version)[:4]]
    parts += [0] * (4 - len(parts))
    high, low = parts[0] << 16 | parts[1], parts[2] << 16 | parts[3]
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, high, low, high, low, 0x3F, 0, 0x40004, 1, 0, 0, 0)
    texts = {"FileDescription": description, "FileVersion": version, "InternalName": name, "LegalCopyright": "GPL-3.0-or-later",
             "OriginalFilename": f"{name.lower()}.exe", "ProductName": name, "ProductVersion": version}
    strings = joined([block(k, (v + "\0").encode("utf-16-le"), len(v) + 1, True) for k, v in texts.items()])
    table = block("StringFileInfo", b"", 0, True, block("040904b0", b"", 0, True, strings))
    language = block("VarFileInfo", b"", 0, True, block("Translation", struct.pack("<HH", 0x409, 1200), 4, False))
    return block("VS_VERSION_INFO", fixed, len(fixed), False, joined([table, language]))


def add_resources(exe: Path, version: str, name: str = "PyVSM", description: str = "Circuit and microcontroller simulator",
                  ico: Path = ROOT / "packaging" / "pyvsm.ico", manifest: bytes = CONSOLE_MANIFEST) -> None:
    """Icon and version details, and a manifest that keeps Windows 11 24H2 and later from opening a console at a double click."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
    kernel32.BeginUpdateResourceW.restype = wintypes.HANDLE
    kernel32.UpdateResourceW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wintypes.WORD,
                                         ctypes.c_char_p, wintypes.DWORD]
    kernel32.EndUpdateResourceW.argtypes = [wintypes.HANDLE, wintypes.BOOL]
    handle = kernel32.BeginUpdateResourceW(str(exe), False)
    pictures, group = icon_resources(ico.read_bytes())
    # RT_MANIFEST, RT_GROUP_ICON, RT_VERSION and RT_ICON, each with its number
    entries = [(24, 1, manifest), (14, 1, group), (16, 1, version_resource(version, name, description)),
               *((3, k + 1, picture) for k, picture in enumerate(pictures))]
    if (not handle or not all(kernel32.UpdateResourceW(handle, kind, number, 0x409 if kind == 16 else 0, data, len(data))
                              for kind, number, data in entries)
            or not kernel32.EndUpdateResourceW(handle, False)):
        raise ctypes.WinError(ctypes.get_last_error())


def build_monolith(
    version: str,
    out_dir: Path,
    ngspice_path: str | None = None,
    require_ngspice: bool = False,
    cc: str | None = None,
    require_native: bool = False,
) -> Path:
    uv = find_uv()
    go = find_go()
    os_tag, arch_tag, ext = host_target()

    build_root = ROOT / "build"
    portable_dir = build_root / "portable"
    uv_py_dir = build_root / "uv-python"
    monolith_src = build_root / "monolith-src"
    out_dir.mkdir(parents=True, exist_ok=True)

    _py, has_ngspice = stage_portable_runtime(
        uv, portable_dir, uv_py_dir, ngspice_path=ngspice_path, require_ngspice=require_ngspice,
        cc=cc, require_native=require_native,
    )

    rmtree(monolith_src)
    shutil.copytree(ROOT / "packaging" / "monolith", monolith_src)

    go_env = dict(os.environ)
    go_env["CGO_ENABLED"] = "0"

    if os_tag == "macos":
        check_macos_needed(portable_dir, arch_tag)

    print("Packing portable bundle into payload.tar.gz...")
    subprocess.check_call(
        [
            go, "run", "./cmd/pack",
            "-src", str(portable_dir),
            "-out", str(monolith_src / "payload.tar.gz"),
            "-sha", str(monolith_src / "payload.sha256"),
        ],
        cwd=str(monolith_src),
        env=go_env,
    )

    out_bin = out_dir / f"pyvsm-{version}-{os_tag}-{arch_tag}{ext}"
    ldflags = f"-s -w -X main.appName=PyVSM -X main.appVersion={version}"
    print(f"Building static monolithic executable (CGO_ENABLED=0): {out_bin}...")
    subprocess.check_call(
        [go, "build", "-trimpath", "-buildvcs=false", "-ldflags", ldflags, "-o", str(out_bin), "."],
        cwd=str(monolith_src),
        env=go_env,
    )

    if os_tag == "windows":
        add_resources(out_bin, version)

    subprocess.check_call([str(out_bin), "--version"])
    subprocess.check_call([str(out_bin), "--verify"])
    if has_ngspice:
        # Unpack below build/, not into the cache of whoever builds.
        check_dir = build_root / "self-test"
        rmtree(check_dir)
        subprocess.check_call([str(out_bin), "--self-test"], env={**os.environ, "PYVSM_CACHE_DIR": str(check_dir)})
        rmtree(check_dir)
    size_mb = out_bin.stat().st_size / (1024 * 1024)
    print(f"Monolithic portable binary created & verified: {out_bin} ({size_mb:.1f} MB)")
    return out_bin


def main() -> int:
    parser = argparse.ArgumentParser(description="Build single-file monolithic PyVSM executable")
    parser.add_argument("--version", default=read_version(), help="Release version string")
    parser.add_argument("--out-dir", default=str(ROOT / "build" / "monolith"), help="Output directory")
    parser.add_argument("--ngspice-path", default=None, help="Explicit path to libngspice shared library or directory")
    parser.add_argument("--require-ngspice", action="store_true", help="Fail the build if libngspice cannot be bundled")
    parser.add_argument("--cc", default=None, help="C compiler for the processor core (default: see scripts/build_native.py)")
    parser.add_argument("--require-native", action="store_true", help="Fail the build if the processor core cannot be compiled")
    args = parser.parse_args()
    build_monolith(
        args.version,
        Path(args.out_dir),
        ngspice_path=args.ngspice_path,
        require_ngspice=args.require_ngspice,
        cc=args.cc,
        require_native=args.require_native,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
