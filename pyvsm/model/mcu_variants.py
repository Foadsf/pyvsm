"""Palette data of the STM32, MSP430G2x and 20 pin 8051 parts whose pins depend on the chosen chip."""

from __future__ import annotations

import re

from ..silicon import msp430_chips, stm32_chips
from .types import ComponentKind as K, Pin

# The chips of each part; the last one is the default
CHIPS = {K.STM32F103: ("STM32F103RB", "STM32F103CB", "STM32F103C8"),
         K.STM32F4: ("STM32F401CC", "STM32F401RE", "STM32F405RG", "STM32F411RE", "STM32F411CE"),
         K.MSP430G2: ("MSP430G2211", "MSP430G2231", "MSP430G2253", "MSP430G2353", "MSP430G2453", "MSP430G2513", "MSP430G2452"),
         K.AT89C2051: ("AT89C4051", "AT89C2051")}


def _columns(left: list[str], right: list[str]) -> tuple[Pin, ...]:
    rows = max(len(left), len(right))
    return tuple(Pin(name, (x, 2 * i - rows + 1)) for x, names in ((-4, left), (4, right)) for i, name in enumerate(names))


def pins(chip: str) -> tuple[Pin, ...]:
    if chip.startswith("STM32"):
        every = stm32_chips.CHIPS[chip].pins
        ports = {letter: [pin for pin in every if pin[1] == letter] for letter in "ABCD"}
        few = len(ports["C"]) < 5                       # PC13 to PC15 go beside port B
        return _columns(["VDD", "VSS", *ports["A"], *([] if few else ports["C"])],
                        [*ports["B"], *(ports["C"] if few else []), *ports["D"]])
    if chip.startswith("MSP430"):
        return _columns(["VCC", "GND", *(f"P1_{i}" for i in range(8))], [f"P2_{i}" for i in msp430_chips.CHIPS[chip].p2])
    return _columns(["VCC", "GND", "RST", *(f"P1_{i}" for i in range(8))], [f"P3_{i}" for i in (0, 1, 2, 3, 4, 5, 7)])


def part_of_name(text: str) -> tuple[K, dict[str, str]] | None:
    """The part for a name such as "STM32F103C8T6", "MSP430G2452IN20" or "AT89C2051-24PU"."""
    text = text.upper()
    if found := re.search(r"STM32F(103(?:C8|CB|RB)|401(?:CC|RE)|405RG|411(?:CE|RE))", text):
        name = "STM32F" + found[1]
        return (K.STM32F103 if name in CHIPS[K.STM32F103] else K.STM32F4), {"chip": name}
    if "STM32F407" in text:
        return K.STM32F407, {}
    if found := re.search(r"MSP430G2\d{3}", text):
        return (K.MSP430G2553, {}) if found[0] == "MSP430G2553" else \
            (K.MSP430G2, {"chip": found[0]}) if found[0] in CHIPS[K.MSP430G2] else None
    if found := re.search(r"89C([24])051", text):
        return K.AT89C2051, {"chip": f"AT89C{found[1]}051"}
    return None


# kind: (title, clock, label of it, the firmware files)
_PARTS = {K.STM32F103: ("STM32F103, port pins (built-in Cortex-M3 core)", "8e6", "SYSCLK (Hz) set by the firmware; 8 MHz after reset",
                        "ARM ELF, HEX or BIN firmware"),
          K.STM32F4: ("STM32F401 / F405 / F411, port pins (built-in Cortex-M4F core)", "16e6",
                      "SYSCLK (Hz) set by the firmware; 16 MHz after reset", "ARM ELF, HEX or BIN firmware"),
          K.MSP430G2: ("MSP430G2x, 14 and 20 pins (built-in core)", "1e6", "MCLK (Hz); about 1 MHz after reset",
                       "MSP430 ELF, HEX or TI-TXT firmware"),
          K.AT89C2051: ("AT89C2051 / C4051, 20 pins (built-in MCS-51 core)", "12e6", "Clock (Hz)", "Intel HEX firmware file")}


def specs(component_spec, param_spec) -> tuple:
    out = []
    for kind, (title, clock, label, firmware) in _PARTS.items():
        chips = CHIPS[kind]
        shape = lambda params, default=chips[-1]: pins(params.get("chip", default))
        out.append(component_spec(kind, "U", title, pins(chips[-1]), (
            param_spec("firmware", "", "file", firmware), param_spec("clock_hz", clock, "number", label, positive=True),
            param_spec("chip", chips[-1], "choice", "Chip", chips)), "Microcontrollers", shape))
    return tuple(out)


__all__ = ["CHIPS", "part_of_name", "pins", "specs"]
