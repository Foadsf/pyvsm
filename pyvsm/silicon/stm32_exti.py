"""EXTI, the external interrupts of the STM32F1 and F4, and the registers that connect its lines to pins."""

from __future__ import annotations

from .stm32_serial import NEVER, _Unit


class _Plain(_Unit):
    """A block of registers that only stores: the interface of a serial unit, without events."""
    irq: tuple = ()
    level: dict = {}

    def reset(self) -> None:
        self.regs: dict[int, int] = {}
        self.cr2, self.end = 0, NEVER

    def steady(self, off: int) -> bool:
        return True

    def run(self, now: int) -> None:
        pass

    def on(self) -> bool:
        return False

    def read(self, off: int, peek: bool) -> int:
        return self.regs.get(off, 0)

    def write(self, off: int, value: int) -> None:
        self.regs[off] = value


class _Mux(_Plain):
    """SYSCFG of the F4, and the same registers in the AFIO of the F1: which port each EXTI line listens to."""

    def source(self, line: int) -> int:
        return self.regs.get(0x08 + 4 * (line // 4), 0) >> 4 * (line % 4) & 15


class _Exti(_Plain):
    irq = (6, 7, 8, 9, 10, 23, 40)          # lines 0 to 4, 5 to 9, 10 to 15

    def reset(self) -> None:
        super().reset()
        self.emr = self.rtsr = self.ftsr = self.swier = self.pr = 0

    @property
    def imr(self) -> int:
        return self.cr2

    def request(self) -> tuple:
        pending = self.pr & self.cr2
        return (*(pending >> i & 1 for i in range(5)), pending & 0x3E0, pending & 0xFC00)

    def read(self, off: int, peek: bool) -> int:
        return {0x00: self.cr2, 0x04: self.emr, 0x08: self.rtsr, 0x0C: self.ftsr, 0x10: self.swier, 0x14: self.pr}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0x14:                     # cleared by writing ones
            self.pr &= ~value
            self.swier &= ~value
        elif off == 0x10:
            self.pr |= value & ~self.swier
            self.swier = value
        elif off in (0x00, 0x04, 0x08, 0x0C):
            setattr(self, {0x00: "cr2", 0x04: "emr", 0x08: "rtsr", 0x0C: "ftsr"}[off], value)
