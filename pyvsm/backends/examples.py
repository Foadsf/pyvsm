"""Build the shipped, editable GPIO demonstrations with real native toolchains."""
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import tempfile

from .common import BackendError, execute, tool


@dataclass(frozen=True)
class ExampleImage:
    path: Path
    source: Path
    breakpoint: int = 10


def gpasm_path() -> str | None:
    configured = os.environ.get("PYVSM_GPASM") or os.environ.get("GPASM") or shutil.which("gpasm")
    if configured and Path(configured).is_file():
        return str(configured)
    if os.name == "nt":  # Windows-only MSYS2 toolchain locations.
        for subsystem in ("ucrt64", "mingw64", "clang64"):
            candidate = Path("C:/msys64") / subsystem / "bin/gpasm.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def build_example(target: str, output_dir: str | Path | None = None, high: bool = True) -> ExampleImage:
    directory = Path(output_dir) if output_dir else Path(tempfile.mkdtemp(prefix="pyvsm_mcu_example_"))
    directory.mkdir(parents=True, exist_ok=True)
    examples = Path(__file__).with_name("examples")
    level = "high" if high else "low"
    if target == "ATmega328P":
        compiler = tool("avr-gcc", "PYVSM_AVR_GCC")
        objcopy = tool("avr-objcopy", "PYVSM_AVR_OBJCOPY")
        if not compiler or not objcopy:
            raise BackendError("AVR example requires avr-gcc and avr-objcopy")
        source = directory / f"atmega328p_{level}.S"
        source.write_bytes((examples / "atmega328p_gpio.S").read_bytes())
        elf, image = source.with_suffix(".elf"), source.with_suffix(".hex")
        commands = [[compiler, "-mmcu=atmega328p", "-nostdlib", f"-DGPIO_LEVEL={32 if high else 0}",
                     "-o", str(elf), str(source)], [objcopy, "-O", "ihex", str(elf), str(image)]]
    elif target == "PIC18F452":
        assembler = gpasm_path()
        if not assembler:
            raise BackendError("PIC18 example requires gpasm; set PYVSM_GPASM")
        source = directory / f"pic18f452_{level}.asm"
        text = (examples / "pic18f452_gpio.asm").read_text()
        source.write_text(text.replace("OUTPUT_LEVEL equ 0x20", f"OUTPUT_LEVEL equ 0x{32 if high else 0:x}"))
        image = source.with_suffix(".hex")
        commands = [[assembler, str(source)]]
    else:
        raise BackendError(f"no standalone example for {target}")
    for command in commands:
        result = execute(command, 20)
        if result.returncode:
            raise BackendError("example compilation failed:\n" + result.stdout + result.stderr)
    if not image.is_file():
        raise BackendError("toolchain produced no firmware image")
    return ExampleImage(image, source)
