"""Builds the firmware of the DMA and target tests with clang and ld.lld: python tests/fixtures/stm32dma/build.py"""
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
LINK = "chip.ld"             # the memory of the smallest chip used, the F103C8

for source in sorted(HERE.glob("*.c")):
    for family, cpu, target in (("f1", "cortex-m3", "thumbv7m-none-eabi"), ("f4", "cortex-m4", "thumbv7em-none-eabi")):
        subprocess.run(["clang", f"--target={target}", f"-mcpu={cpu}", "-mfloat-abi=soft", "-Os", "-ffreestanding", "-Wall",
                        "-Wno-unused-function", "-Wno-unused-const-variable", "-nostdlib", "-fuse-ld=lld", "-Wl,-z,max-page-size=16",
                        "-Wl,--strip-all", *(["-DF1"] if family == "f1" else []), "-T", LINK, source.name,
                        "-o", f"{source.stem}_{family}.elf"], check=True, cwd=HERE)

for source in sorted((HERE / "avr").glob("*.c")):
    elf = source.with_suffix(".elf")
    subprocess.run(["avr-gcc", "-mmcu=atmega328p", "-DF_CPU=8000000UL", "-Os", "-Wall", "-o", elf.name, source.name], check=True, cwd=source.parent)
    subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf.name, source.stem + ".hex"], check=True, cwd=source.parent)
    elf.unlink()
