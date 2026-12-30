"""Rebuild the firmware of the MSP430G2x tests.

    python tests/fixtures/msp430/build.py

clang writes LLVM IR, an `llc` with the MSP430 target compiles it (on Windows the one of a WSL distribution).
"""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("example_build", HERE.parents[2] / "pyvsm" / "examples" / "source_debug" / "build.py")
example = importlib.util.module_from_spec(spec)
spec.loader.exec_module(example)

llc = [shutil.which("llc")] if shutil.which("llc") else ["wsl", "-e", "llc"]
with tempfile.TemporaryDirectory() as work:
    ir, obj = Path(work) / "a.ll", Path(work) / "a.o"
    subprocess.run(["clang", "--target=msp430-none-elf", "-O0", "-ffreestanding", "-Wall", "-S", "-emit-llvm", "g2231.c", "-o", str(ir)],
                   check=True, cwd=HERE)
    result = subprocess.run([*llc, "-march=msp430", "-filetype=obj", "-o", "-", "-"], input=example.older_ir(ir.read_text()).encode(),
                            stdout=subprocess.PIPE, check=True)
    obj.write_bytes(result.stdout)
    linker = shutil.which("ld.lld") or str(Path(shutil.which("clang")).resolve().with_name("ld.lld.exe"))
    subprocess.run([linker, "-m", "msp430elf", "--strip-all", "-T", "g2231.ld", str(obj), "-o", "g2231.elf"], check=True, cwd=HERE)
