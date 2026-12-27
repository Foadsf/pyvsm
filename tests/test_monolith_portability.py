"""Tests for cross-platform vendor-agnostic monolithic binary packaging and release workflows."""

from __future__ import annotations

import importlib.util
import platform
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_builder():
    spec = importlib.util.spec_from_file_location("pyvsm_build_monolith", ROOT / "scripts" / "build_monolith.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_release_workflow_covers_all_six_major_os_arch_targets():
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for target in (
        "linux-x86_64",
        "linux-aarch64",
        "macos-arm64",
        "macos-x64",
        "windows-x64",
        "windows-arm64",
    ):
        assert target in rel, f"Missing target {target} in release.yml"
    assert "--require-ngspice" in rel
    assert "--self-test" in rel
    assert "SHA256SUMS.txt" in rel
    assert "mingw-w64-clang-aarch64-ngspice" in rel
    assert "mingw-w64-ucrt-x86_64-ngspice" in rel


def test_ci_workflow_present_and_triggers_on_pull_requests():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pull_request:" in ci
    assert "ruff check" in ci
    assert "pytest" in ci
    assert "go vet" in ci


def test_builder_xcb_and_ngspice_staging(tmp_path):
    mod = _load_builder()
    sample_ldd = (
        "\tlibxcb-cursor.so.0 => /lib/x86_64-linux-gnu/libxcb-cursor.so.0 (0x00007f)\n"
        "\tlibxkbcommon-x11.so.0 => /lib/x86_64-linux-gnu/libxkbcommon-x11.so.0 (0x00007f)\n"
        "\tlibX11-xcb.so.1 => /lib/x86_64-linux-gnu/libX11-xcb.so.1 (0x00007f)\n"
    )
    libs = mod.xcb_libraries(sample_ldd)
    assert "libxcb-cursor.so.0" in libs
    assert "libxkbcommon-x11.so.0" in libs

    # Synthetic ngspice staging test works on any OS even without host ngspice
    fake_bin = tmp_path / "fake_ng" / "bin"
    fake_cm = tmp_path / "fake_ng" / "lib" / "ngspice"
    fake_bin.mkdir(parents=True)
    fake_cm.mkdir(parents=True)
    lib_name = "ngspice.dll" if platform.system() == "Windows" else (
        "libngspice.dylib" if platform.system() == "Darwin" else "libngspice.so.0"
    )
    fake_lib = fake_bin / lib_name
    fake_lib.write_bytes(b"FAKE_LIB")
    (fake_cm / "analog.cm").write_bytes(b"FAKE_CM")
    (fake_cm / "digital.cm").write_bytes(b"FAKE_CM")

    portable = tmp_path / "portable"
    ok = mod.carry_ngspice(portable, ngspice_path=str(fake_lib), require_ngspice=True)
    assert ok is True
    assert (portable / "native" / "libngspice" / lib_name).is_file()
    assert (portable / "native" / "libngspice" / "cm" / "analog.cm").is_file()
    assert (portable / "native" / "libngspice" / "cm" / "digital.cm").is_file()

    # If real host ngspice exists on Windows, verify PE import parsing succeeds cleanly
    real_lib = mod.find_ngspice_library()
    if real_lib is not None and platform.system() == "Windows":
        imports = mod.pe_imported_dlls(real_lib)
        assert any(d.lower() == "kernel32.dll" for d in imports)


def test_go_monolith_launcher_is_static_and_vets_cleanly(tmp_path):
    src = ROOT / "packaging" / "monolith"
    main_go = (src / "main.go").read_text(encoding="utf-8")
    assert "--self-test" in main_go
    assert "NGSPICE_LIBRARY_PATH" in main_go
    assert "NGSPICE_CODE_MODEL_DIR" in main_go
    assert ".portable" in main_go

    go = shutil.which("go")
    if go:
        copy_dir = tmp_path / "monolith"
        shutil.copytree(src, copy_dir)
        (copy_dir / "payload.tar.gz").write_bytes(b"")
        (copy_dir / "payload.sha256").write_text("0" * 64 + "\n", encoding="utf-8")
        proc = subprocess.run(
            [go, "vet", "./..."],
            cwd=str(copy_dir),
            env={**subprocess.os.environ, "CGO_ENABLED": "0"},
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout
