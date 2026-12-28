"""Builds the firmware of the board tests: python tests/fixtures/parts/build.py [name ...]

*_board.c needs avr-gcc; arm_board.c clang and ld.lld; msp_board.c also an `llc` with the MSP430 target,
like pyvsm/examples/source_debug, whose linker scripts and tools are used here.
"""
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
EXAMPLE = HERE.parents[2] / "pyvsm" / "examples" / "source_debug"
sys.path.insert(0, str(EXAMPLE))
import build as example  # noqa: E402


def run(*command) -> bytes:
    return subprocess.run([str(word) for word in command], check=True, cwd=HERE, stdout=subprocess.PIPE).stdout


def avr(name: str) -> None:
    elf = HERE / f"{name}.elf"
    run("avr-gcc", "-mmcu=atmega328p", "-Os", "-std=gnu11", "-Wall", "-Wno-unused-function", "-I", EXAMPLE.parent / "peripherals", "-o", elf, f"{name}.c")
    run("avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf, f"{name}.hex")
    elf.unlink()


def arm(name: str) -> None:
    run("clang", "--target=thumbv7em-none-eabi", "-mcpu=cortex-m4", "-mfloat-abi=soft", "-Os", "-ffreestanding", "-Wall", "-nostdlib", "-fuse-ld=lld",
        "-Wl,-z,max-page-size=16", "-Wl,--strip-all", "-T", EXAMPLE / "stm32.ld", f"{name}.c", "-o", f"{name}.elf")


def msp(name: str) -> None:
    for suffix, options in (("i2c", ()), ("spi", ("-DSPI_MODE",))):
        with tempfile.TemporaryDirectory() as work:
            ir, obj = Path(work) / "a.ll", Path(work) / "a.o"
            run("clang", "--target=msp430-none-elf", "-O0", "-ffreestanding", "-Wall", *options, "-S", "-emit-llvm", f"{name}.c", "-o", ir)
            llc = [example.shutil.which("llc")] if example.shutil.which("llc") else ["wsl", "-e", "llc"]
            result = subprocess.run([*llc, "-march=msp430", "-filetype=obj", "-o", "-", "-"], input=example.older_ir(ir.read_text()).encode(),
                                    stdout=subprocess.PIPE, check=True)
            obj.write_bytes(result.stdout)
            run(example.shutil.which("ld.lld") or Path(example.shutil.which("clang")).resolve().with_name("ld.lld.exe"), "-m", "msp430elf", "--strip-all", "-T", EXAMPLE / "msp430.ld", obj, "-o", f"{name}_{suffix}.elf")


for source in [HERE / f"{name}.c" for name in sys.argv[1:]] or sorted(HERE.glob("*.c")):
    {"arm": arm, "msp": msp}.get(source.stem[:3], avr)(source.stem)