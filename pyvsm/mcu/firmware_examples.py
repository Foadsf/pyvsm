"""Build small editable feedback programs with installed FLOSS toolchains."""
from pathlib import Path
from ..backends.common import tool, execute
from ..backends.examples import ExampleImage, gpasm_path
from .common import MCUError


def build_feedback(target, directory, invert=False):
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    native = Path(__file__).with_name("native")
    if target == "ATMEGA328P":
        gcc, objcopy = tool("avr-gcc", "PYVSM_AVR_GCC"), tool("avr-objcopy", "PYVSM_AVR_OBJCOPY")
        if not gcc or not objcopy:
            raise MCUError("AVR example needs avr-gcc and avr-objcopy")
        source = directory / "avr_feedback.c"
        source.write_bytes((native / source.name).read_bytes())
        elf, image = source.with_suffix(".elf"), source.with_suffix(".hex")
        commands = [[gcc, "-mmcu=atmega328p", "-Os", f"-DINVERT_INPUT={2 if invert else 0}",
                     "-o", str(elf), str(source)], [objcopy, "-O", "ihex", str(elf), str(image)]]
    else:
        assembler = gpasm_path()
        if not assembler:
            raise MCUError("PIC example needs gpasm")
        filename = "pic12_gpio.asm" if target == "PIC12F629" else "pic18_feedback.asm"
        source = directory / filename
        text = (native / filename).read_text()
        if invert:
            text = text.replace("btfss", "btfsc")
        source.write_text(text)
        image = source.with_suffix(".hex")
        commands = [[assembler, str(source)]]
    for command in commands:
        result = execute(command, 20)
        if result.returncode:
            raise MCUError("native example build failed:\n" + result.stdout + result.stderr)
    if not image.is_file():
        raise MCUError("toolchain produced no firmware image")
    return ExampleImage(image, source)
