"""The 20 pin AT89C2051 and AT89C4051: an 8051 with ports 1 and 3, a comparator and no external memory.

P1.0 (+) and P1.1 (-) are the inputs of the comparator and have no pull-up; its output is read as P3.6, which has
no pin. The CPU, timers, interrupts and serial port are those of `mcs51_core.py`.
"""

from __future__ import annotations

from .mcs51_core import MCS51Core, MCS51Error, SFR_ACC, SFR_P0, SFR_P2

FLASH = {"AT89C2051": 2048, "AT89C4051": 4096}


class AT89C2051Core(MCS51Core):
    xram_there, noted_ports = False, 0b0101          # no MOVX; ports 0 and 2 are noted

    def __init__(self, clock_hz: float = 12e6, chip: str = "AT89C2051") -> None:
        self.chip, self.flash_size, self.comparator = chip, FLASH[chip], 0
        super().__init__(clock_hz, 128, False)
        for opcode in (0xE0, 0xE2, 0xE3, 0xF0, 0xF2, 0xF3):
            self._ops[opcode] = self._movx(opcode >= 0xF0)
        self.set_port_input("P3", 0xFF)

    def _movx(self, write: bool):
        def op() -> int:
            self.notes["movx"] = f"MOVX: the {self.chip} has no external data memory"
            if not write:
                self.sfr[SFR_ACC - 0x80] = 0xFF
                self.sfr[0xD0 - 0x80] &= 0xFE       # parity of 0xFF
            return 2
        return op

    def load_binary(self, code: bytes, origin: int = 0) -> None:
        if origin + len(code) > max(self.flash_size, 256):
            raise MCS51Error(f"the program needs {origin + len(code)} bytes; the {self.chip} has {self.flash_size}")
        super().load_binary(code, origin)

    def _write_sfr(self, addr: int, val: int) -> None:
        if addr in (SFR_P0, SFR_P2) and val & 0xFF != 0xFF:
            self.notes["port"] = f"the {self.chip} has no port {0 if addr == SFR_P0 else 2}"
        super()._write_sfr(addr, val)

    def set_port_input(self, port: str, value: int) -> None:
        if port == "P3":
            value = value & ~0x40 | self.comparator << 6
        super().set_port_input(port, value)

    def set_comparator(self, above: bool) -> None:
        if above != self.comparator:
            self.comparator = int(above)
            self.set_port_input("P3", self.pin_inputs["P3"])


__all__ = ["AT89C2051Core", "FLASH"]
