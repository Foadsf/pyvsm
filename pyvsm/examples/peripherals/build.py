"""Builds the firmware of the demos with peripheral parts: python pyvsm/examples/peripherals/build.py (needs avr-gcc)."""
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent

for source in sorted(HERE.glob("*.c")):
    elf = source.with_suffix(".elf")
    first = source.read_text(encoding="utf-8").partition("\n")[0]
    mcu = first.removeprefix("// mcu:").strip() if first.startswith("// mcu:") else "atmega328p"
    subprocess.run(["avr-gcc", f"-mmcu={mcu}", "-Os", "-std=gnu11", "-Wall", "-Wno-unused-function", "-o", elf, source], check=True)
    subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf, source.with_suffix(".hex")], check=True)
    elf.unlink()