"""Builds the firmware of the DMA and target tests with clang and ld.lld: python tests/fixtures/stm32dma/build.py"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
LINK = "chip.ld"             # the memory of the smallest chip used, the F103C8
EXAMPLE = HERE.parents[2] / "pyvsm" / "examples" / "source_debug"
sys.path.insert(0, str(EXAMPLE))

for source in sorted(HERE.glob("*.c")):
    for family, cpu, target in (("f1", "cortex-m3", "thumbv7m-none-eabi"), ("f4", "cortex-m4", "thumbv7em-none-eabi")):
        subprocess.run(["clang", f"--target={target}", f"-mcpu={cpu}", "-mfloat-abi=soft", "-Os", "-ffreestanding", "-Wall",
                        "-Wno-unused-function", "-Wno-unused-const-variable", "-nostdlib", "-fuse-ld=lld", "-Wl,-z,max-page-size=16",
                        "-Wl,--strip-all", *(["-DF1"] if family == "f1" else []), "-T", LINK, source.name,
                        "-o", f"{source.stem}_{family}.elf"], check=True, cwd=HERE)

AVR = [("avr_controller", "avr_controller", "atmega328p", "8000000UL", []), ("avr_target", "avr_target", "atmega328p", "8000000UL", []),
       ("loopback", "loopback", "atmega328p", "8000000UL", []), ("tiny_target", "tiny_spi", "attiny85", "8000000UL", [])]
for source, name, mcu, clock, options in AVR:
    elf = HERE / "avr" / f"{name}.elf"
    subprocess.run(["avr-gcc", f"-mmcu={mcu}", f"-DF_CPU={clock}", "-Os", "-Wall", *options, "-o", elf.name, f"{source}.c"], check=True,
                   cwd=elf.parent)
    subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf.name, f"{name}.hex"], check=True, cwd=elf.parent)
    elf.unlink()

import build as example   # the MSP430 route: clang to LLVM IR, llc to the object (in WSL where clang lacks it)

llc = [shutil.which("llc")] if shutil.which("llc") else ["wsl", "-e", "llc"]
linker = shutil.which("ld.lld") or str(Path(shutil.which("clang")).resolve().with_name("ld.lld.exe"))
for name, options in (("target", ["-DTARGET"]), ("i2c", []), ("spi", ["-DSPI_MODE"])):
    with tempfile.TemporaryDirectory() as work:
        ir, obj = Path(work) / "a.ll", Path(work) / "a.o"
        subprocess.run(["clang", "--target=msp430-none-elf", "-O0", "-ffreestanding", "-Wall", "-Wno-unused-function", *options,
                        "-S", "-emit-llvm", "msp_bus.c", "-o", ir], check=True, cwd=HERE / "msp")
        obj.write_bytes(subprocess.run([*llc, "-march=msp430", "-filetype=obj", "-o", "-", "-"],
                                       input=example.older_ir(ir.read_text()).encode(), stdout=subprocess.PIPE, check=True).stdout)
        subprocess.run([linker, "-m", "msp430elf", "--strip-all", "-T", EXAMPLE / "msp430.ld", obj,
                        "-o", HERE / "msp" / f"msp_{name}.elf"], check=True)
