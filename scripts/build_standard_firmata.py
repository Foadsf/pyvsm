"""Build pyvsm/mcu/examples/ATMEGA328P/firmata/StandardFirmata.hex from the tagged sources.

    python scripts/build_standard_firmata.py [SOURCE_DIRECTORY]

Needs git and avr-gcc, neither the Arduino IDE nor arduino-cli. The sources are cloned into
SOURCE_DIRECTORY (default: _local/arduino) and are not changed.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "pyvsm/mcu/examples/ATMEGA328P/firmata/StandardFirmata.hex"
SOURCES = {
    "ArduinoCore-avr": ("https://github.com/arduino/ArduinoCore-avr", "1.8.6"),
    "Firmata": ("https://github.com/firmata/arduino", "2.5.9"),
    "Servo": ("https://github.com/arduino-libraries/Servo", "1.2.1"),
}


def run(command):
    result = subprocess.run([str(c) for c in command], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"{command[0]} failed:\n{result.stderr[-3000:]}")
    return result.stdout


def main(directory: Path) -> None:
    for name, (url, tag) in SOURCES.items():
        if not (directory / name).is_dir():
            run(["git", "clone", "-q", "--depth", "1", "--branch", tag, url, directory / name])
    core = directory / "ArduinoCore-avr/cores/arduino"
    wire = directory / "ArduinoCore-avr/libraries/Wire/src"
    firmata, servo = directory / "Firmata", directory / "Servo/src"
    include = [core, directory / "ArduinoCore-avr/variants/standard", wire, wire / "utility",
               firmata, firmata / "utility", servo]
    flags = ["-mmcu=atmega328p", "-DF_CPU=16000000UL", "-DARDUINO=10819", "-DARDUINO_AVR_UNO",
             "-DARDUINO_ARCH_AVR", "-Os", "-ffunction-sections", "-fdata-sections", "-flto", "-w",
             *(f"-I{path}" for path in include)]
    build = directory / "build"
    build.mkdir(parents=True, exist_ok=True)
    sketch = build / "StandardFirmata.cpp"
    source = (firmata / "examples/StandardFirmata/StandardFirmata.ino").read_text(encoding="utf-8")
    sketch.write_text("#include <Arduino.h>\n" + source, encoding="utf-8")  # as the Arduino IDE does

    def compile_one(path: Path) -> Path:
        output = build / f"{path.parent.name}_{path.name}.o"
        compiler = {".cpp": ["avr-g++", "-std=gnu++11", "-fpermissive", "-fno-exceptions", "-fno-threadsafe-statics"],
                    ".c": ["avr-gcc", "-std=gnu11"], ".S": ["avr-gcc", "-x", "assembler-with-cpp"]}[path.suffix]
        run([*compiler, *flags, "-c", path, "-o", output])
        return output

    files = [sketch, *sorted(core.glob("*.c")), *sorted(core.glob("*.cpp")), *sorted(core.glob("*.S")),
             *sorted(wire.glob("*.cpp")), *sorted((wire / "utility").glob("*.c")), *sorted(firmata.glob("*.cpp")),
             servo / "avr/Servo.cpp"]
    with ThreadPoolExecutor(4) as pool:
        objects = list(pool.map(compile_one, files))
    elf = build / "StandardFirmata.elf"
    run(["avr-g++", *flags, "-fuse-linker-plugin", "-Wl,--gc-sections", *objects, "-lm", "-o", elf])
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", elf, TARGET])
    TARGET.write_bytes(TARGET.read_bytes().replace(b"\r\n", b"\n"))
    print(TARGET, run(["avr-gcc", "--version"]).splitlines()[0])


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "_local/arduino")
