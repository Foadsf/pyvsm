"""Rebuild the example firmware with debug information.

    python pyvsm/examples/source_debug/build.py

ATmega328P: avr-gcc. STM32: clang and ld.lld. MSP430: clang writes LLVM IR, and an `llc` with the MSP430 target compiles it
(LLVM on Windows has none; there the `llc` of a WSL distribution is used). The paths in the debug
information are relative to this directory, so the files are the same on every computer.
"""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
FLAGS = ["-O0", "-ffreestanding", "-Wall", "-Wextra"]
_RECORD = re.compile(r"#dbg_declare\((.+?), (![0-9]+), (!DIExpression\(.*?\)), (![0-9]+)\)")


def run(*command: str) -> None:
    subprocess.run([shutil.which(command[0]) or command[0], *command[1:]], check=True, cwd=HERE)


def debug_flags(version: int) -> list[str]:
    """Debug information without the paths of this computer: neither the project nor the compiler headers."""
    resources = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True, check=True).stdout.strip()
    return [f"-gdwarf-{version}", "-fdebug-compilation-dir=.", f"-ffile-prefix-map={resources}=clang"]


def check_paths(elf: Path) -> None:
    found = re.findall(rb"[A-Za-z]:[\\/][ -~]+|/(?:home|mnt|usr|Users)/[ -~]+", elf.read_bytes())
    found = [text for text in found if not text.startswith(b"s://")]
    if found:
        raise SystemExit(f"{elf.name} contains absolute paths: {found}")


def build_stm32() -> None:
    run("clang", "--target=thumbv7em-none-eabi", "-mcpu=cortex-m4", "-mfloat-abi=soft", *FLAGS, *debug_flags(5), "-nostdlib", "-fuse-ld=lld",
        "-Wl,-z,max-page-size=16", "-T", "stm32.ld", "stm32_oscillator.c", "-o", "stm32_oscillator.elf")


def build_bluepill() -> None:
    run("clang", "--target=thumbv7m-none-eabi", "-mcpu=cortex-m3", *FLAGS, *debug_flags(5), "-nostdlib", "-fuse-ld=lld",
        "-Wl,-z,max-page-size=16", "-T", "bluepill.ld", "bluepill.c", "-o", "bluepill.elf")


def older_ir(text: str) -> str:
    """The debug records of LLVM 19 and later as the intrinsic calls that LLVM 18 reads."""
    text = _RECORD.sub(r"call void @llvm.dbg.declare(metadata \1, metadata \2, metadata \3), !dbg \4", text)
    text = text.replace("getelementptr inbounds nuw", "getelementptr inbounds")
    return text + "\ndeclare void @llvm.dbg.declare(metadata, metadata, metadata)\n"


def build_msp430() -> None:
    llc = [shutil.which("llc")] if shutil.which("llc") else ["wsl", "-e", "llc"]
    with tempfile.TemporaryDirectory() as work:
        ir, obj = Path(work) / "a.ll", Path(work) / "a.o"
        run("clang", "--target=msp430-none-elf", *FLAGS, *debug_flags(4), "-S", "-emit-llvm", "msp430_oscillator.c", "-o", str(ir))
        result = subprocess.run([*llc, "-march=msp430", "-filetype=obj", "-o", "-", "-"], input=older_ir(ir.read_text()).encode(),
                                stdout=subprocess.PIPE, check=True)
        obj.write_bytes(result.stdout)
        run("ld.lld", "-m", "msp430elf", "-T", "msp430.ld", str(obj), "-o", "msp430_oscillator.elf")


def build_avr() -> None:
    """The headers of avr-libc appear by name only."""
    where = subprocess.run(["avr-gcc", "-mmcu=atmega328p", "-E", "-v", "-x", "c", "-"], input="", capture_output=True, text=True, check=True).stderr
    listed = [line.strip() for line in where.split("search starts here:")[-1].splitlines() if line.startswith(" ")]
    folders = dict.fromkeys(name for folder in listed for name in (folder, Path(folder).resolve().as_posix(), str(Path(folder).resolve())))
    run("avr-gcc", "-mmcu=atmega328p", "-O0", "-std=gnu11", "-Wall", "-Wextra", "-g", "-gno-record-gcc-switches", f"-ffile-prefix-map={HERE}=.",
        *(f"-ffile-prefix-map={folder}=avr-libc" for folder in folders), "avr_oscillator.c", "-o", "avr_oscillator.elf")


if __name__ == "__main__":
    for name in sys.argv[1:] or ("stm32", "msp430", "avr", "bluepill"):
        {"stm32": build_stm32, "msp430": build_msp430, "avr": build_avr, "bluepill": build_bluepill}[name]()
        check_paths(HERE / ("bluepill.elf" if name == "bluepill" else f"{name}_oscillator.elf"))
