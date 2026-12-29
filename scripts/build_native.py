#!/usr/bin/env python3
"""Build the compiled accelerator of the processor cores (pyvsm/silicon/native) with gcc, clang, cl or zig.

    python scripts/build_native.py [--compiler PATH] [--werror] [--sanitize] [--out FILE]

The library is optional: without it PyVSM simulates with its Python cores. See docs/NATIVE_CORE.md."""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyvsm.silicon import native  # noqa: E402

COMPILERS = ("gcc", "clang", "cc", "cl", "zig")


def candidates():
    """Compilers on the PATH, then those of MSYS2."""
    for name in COMPILERS:
        found = shutil.which(name)
        if found:
            yield found
    if sys.platform == "win32":
        for environment in ("ucrt64", "clangarm64", "mingw64"):
            candidate = Path("C:/msys64") / environment / "bin" / ("clang.exe" if environment == "clangarm64" else "gcc.exe")
            if candidate.is_file():
                yield str(candidate)


def fits(compiler: str) -> bool:
    """Whether it builds for this processor: a 32-bit gcc may be first on the PATH, for example that of Free Pascal."""
    kind = Path(compiler).stem.lower()
    if kind in ("cl", "zig"):
        return True
    environment = dict(os.environ)
    environment["PATH"] = str(Path(compiler).parent) + os.pathsep + environment.get("PATH", "")
    result = subprocess.run([compiler, "-dumpmachine"], capture_output=True, text=True, check=False, env=environment)
    wanted = ("aarch64", "arm64") if platform.machine().lower() in ("arm64", "aarch64") else ("x86_64", "amd64")
    return result.stdout.strip().startswith(wanted)


def find_compiler(named: str | None = None) -> str | None:
    """A compiler from the argument or CC, else the first one that builds for this processor."""
    for name in (named, os.environ.get("CC")):
        if name:
            return shutil.which(name) or name
    return next((found for found in candidates() if fits(found)), None)

def command(compiler: str, out: Path, werror: bool = False, sanitize: bool = False) -> list[str]:
    """The compiler call: optimised, with what the platform offers against memory errors, and no paths inside."""
    sources = [str(path) for path in sorted(native.HERE.glob("*.c"))]
    kind = Path(compiler).stem.lower()
    define = f'PV_SOURCES="{native.source_digest()}"'
    if kind in ("cl", "clang-cl"):
        return [compiler, "/nologo", "/O2", "/fp:precise", "/W3", *(["/WX"] if werror else []), "/GS", "/guard:cf", "/LD",
                f"/D{define}", *sources, "/link", f"/OUT:{out}", "/DYNAMICBASE", "/NXCOMPAT", "/HIGHENTROPYVA", "/guard:cf", "/Brepro"]
    start = [compiler, "cc"] if kind == "zig" else [compiler]
    machine = subprocess.run([*start, "-dumpmachine"], capture_output=True, text=True, check=False).stdout.strip()
    flags = ["-std=c99", "-O2", "-shared", "-ffp-contract=off", "-fno-fast-math", "-fvisibility=hidden", "-fstack-protector-strong",
             "-Wall", "-Wextra", *(["-Werror"] if werror else []), f"-D{define}"]
    libraries = []
    if "windows" in machine or "mingw" in machine:
        if "msvc" in machine:                           # clang with the Microsoft linker
            flags += ["-Xclang", "-cfguard", "-Wl,/guard:cf", "-Wl,/DYNAMICBASE", "-Wl,/NXCOMPAT", "-Wl,/HIGHENTROPYVA", "-Wl,/Brepro"]
        else:
            flags += ["-static", "-Wl,--dynamicbase", "-Wl,--nxcompat", "-Wl,--high-entropy-va"]
            if "clang" in kind:
                flags += ["-mguard=cf"]
    else:
        flags += ["-fPIC"]
        libraries = ["-lm"]
        if "apple" in machine or "darwin" in machine:
            flags += ["-mmacosx-version-min=11.0"]
        else:
            flags += ["-Wl,-z,relro,-z,now,-z,noexecstack"]
    if sanitize:
        flags += ["-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    else:
        flags += ["-g0", "-D_FORTIFY_SOURCE=2", *([] if "apple" in machine or "msvc" in machine else ["-s"])]
    return [*start, *flags, "-o", str(out), *sources, *libraries]


def build(out: Path | None = None, compiler: str | None = None, werror: bool = False, sanitize: bool = False) -> Path:
    """Build the library and return its path. Raises RuntimeError without a compiler or if it fails."""
    found = find_compiler(compiler)
    if not found:
        raise RuntimeError("no C compiler found (gcc, clang, cl or zig); PyVSM runs without the library")
    out = Path(out or native.HERE / native.library_name()).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ)
    environment["PATH"] = str(Path(found).parent) + os.pathsep + environment.get("PATH", "")    # MSYS2 needs its DLLs
    with tempfile.TemporaryDirectory(prefix="pyvsm_cc_") as scratch:    # cl and link leave files where they run
        made = Path(scratch) / out.name
        result = subprocess.run(command(found, made, werror, sanitize), cwd=scratch, env=environment,
                                capture_output=True, text=True, errors="replace", check=False)
        if result.returncode or not made.is_file():
            raise RuntimeError(f"{found} failed:\n{result.stdout}{result.stderr}")
        if result.stdout.strip() or result.stderr.strip():
            print(result.stdout + result.stderr)
        shutil.move(str(made), str(out))
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compiler")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--werror", action="store_true", help="warnings are errors")
    parser.add_argument("--sanitize", action="store_true", help="with AddressSanitizer and UBSan, for tests")
    args = parser.parse_args()
    try:
        out = build(args.out, args.compiler, args.werror, args.sanitize)
    except (RuntimeError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"built {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
