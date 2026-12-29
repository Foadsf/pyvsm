"""Builds the firmware of the demos with peripheral parts: python pyvsm/examples/peripherals/build.py (needs avr-gcc)."""
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent

for source in sorted(HERE.glob("*.c")):
    elf = source.with_suffix(".elf")
    subprocess.run(["avr-gcc", "-mmcu=atmega328p", "-Os", "-std=gnu11", "-Wall", "-Wno-unused-function", "-o", elf, source], check=True)
    subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf, source.with_suffix(".hex")], check=True)
    elf.unlink()