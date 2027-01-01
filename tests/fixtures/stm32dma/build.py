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
