"""The smaller MSP430G2x chips on the core of `msp430_core.py`: their memories, and the units they lack.

A register of a unit that a chip does not have reads 0 and ignores writes, as vacant addresses do; so does RAM beyond
its end. Both are noted, as is every unit that the chip has and the simulation has not.
"""

from __future__ import annotations

from .msp430_chips import CHIPS
from .msp430_core import MSP430Core, MSP430Error, _TIMER_BASE

_USCI = frozenset((*range(0x5D, 0x70), 0x118, 0x119, 0x11A, 0x11B))
_USI = frozenset(range(0x78, 0x7E))
_ADC = frozenset((0x48, 0x49, 0x4A, 0x1B0, 0x1B1, 0x1B2, 0x1B3, 0x1B4, 0x1B5, 0x1BC, 0x1BD))
_COMPARATOR = frozenset((0x59, 0x5A, 0x5B))
_CCR2 = frozenset((0x166, 0x167, 0x176, 0x177))
_TIMER1 = frozenset((*range(0x180, 0x1A0), 0x11E, 0x11F))


class MSP430G2Core(MSP430Core):
    def __init__(self, name: str = "MSP430G2452", clock_hz: float = 1e6) -> None:
        self.chip = chip = CHIPS[name]
        self.ram_end = 0x200 + chip.ram
        self.absent: dict[int, str] = {}            # register -> the unit that would be there
        for there, registers, unit in ((chip.usci, _USCI, "USCI"), (chip.usi, _USI, "USI"), (chip.adc, _ADC, "ADC10"),
                                       (chip.comparator, _COMPARATOR, "comparator"), (chip.ta0 > 2, _CCR2, "third Timer0_A channel"),
                                       (chip.ta1, _TIMER1, "Timer1_A")):
            if not there:
                self.absent.update(dict.fromkeys(registers, unit))
        super().__init__(name, clock_hz)            # without a USCI its registers are vacant, so its units stay off

    def reset(self) -> None:
        super().reset()
        self.regs[1] = self.ram_end
        if not self.chip.usci:
            self.mem[0x03] = 0                      # IFG2 has the flags of the USCI only
        if 6 in self.chip.p2:
            self.mem[0x2E] = 0xC0                   # P2.6 and P2.7 are the crystal pins until P2SEL is cleared

    def load_file(self, path) -> None:
        super().load_file(path)
        start = 0x10000 - self.chip.flash
        low = next((i for i in range(0x1100, start) if self.mem[i]), None)
        if low is not None:
            raise MSP430Error(f"the image uses 0x{low:04X}, but the flash of the {self.chip.name} "
                              f"({self.chip.flash // 1024} KB) starts at 0x{start:04X}: link it for this chip")

    # Accesses ------------------------------------------------------------------
    def _lacks(self, addr: int) -> bool:
        unit = self.absent.get(addr)
        if unit is None:
            return False
        self.notes[unit] = f"the {self.chip.name} has no {unit}; the firmware uses its registers"
        return True

    def read8(self, addr: int) -> int:
        return 0 if addr & 0xFFFF < 0x200 and self._lacks(addr & 0xFFFF) else super().read8(addr)

    def read16(self, addr: int) -> int:
        return 0 if 0x100 <= addr & 0xFFFF < 0x200 and self._lacks(addr & 0xFFFF) else super().read16(addr)

    def write8(self, addr: int, val: int) -> None:
        addr &= 0xFFFF
        if addr < 0x200:
            if self._lacks(addr):
                return
            self._unsimulated(addr, val)
        elif self.ram_end <= addr < 0x1000:
            self.notes["ram"] = (f"write to 0x{addr:04X}, beyond the {self.chip.ram} bytes of RAM of the {self.chip.name} "
                                 f"(PC 0x{self.regs[0]:04X}): the value is lost")
            return
        super().write8(addr, val)

    def write16(self, addr: int, val: int) -> None:
        if 0x100 <= addr & 0xFFFF < 0x200:
            if self._lacks(addr & 0xFFFE):
                return
            self._unsimulated(addr & 0xFFFE, val)
        super().write16(addr, val)

    def _unsimulated(self, addr: int, val: int) -> None:
        """Note a use of the chip that this model leaves out."""
        unit = ""
        if addr in _USI:
            unit = "USI"
        elif addr == 0x59 and val & 0x08:
            unit = "Comparator_A+"
        elif addr == 0x1BC:
            unit = "the data transfer controller of the ADC10"
        elif addr == 0x1B0 and val & 0xE000 and val & 0x20:
            unit = "the internal voltage reference of the ADC10 (conversions use the supply)"
        elif _TIMER_BASE[0] + 2 <= addr < _TIMER_BASE[0] + 8 or _TIMER_BASE[1] + 2 <= addr < _TIMER_BASE[1] + 8:
            if val & 0x100:
                unit = "capture mode of the timers"
        elif addr in _TIMER_BASE and val & 0x30 and val >> 8 & 3 in (0, 3):
            unit = "an external timer clock"
        if unit:
            self.notes[unit] = f"{unit} is not simulated"

    def pin_drive(self, port: int, bit: int) -> tuple[int | None, int]:
        m, mask = self.mem, 1 << bit
        if port == 1 and not self.chip.usci and m[0x26] & m[0x41] & mask:
            return None, 0
        if port == 2:
            if bit >= 6 and m[0x2E] & mask:         # crystal pin, or TA0.1 on P2.6 once XT2 is switched off
                if not (bit == 6 and m[0x2E] & 0xC0 == 0x40 and m[0x2A] & mask):
                    return None, 0
                return self.timer_out[0][1], 0
            if not self.chip.ta1 and m[0x2E] & mask:
                return None, 0
        return super().pin_drive(port, bit)


__all__ = ["CHIPS", "MSP430G2Core"]
