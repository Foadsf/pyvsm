"""The MSP430G2x chips besides the G2553 of `msp430_core.py`: memories, pins and units.

Facts from the data sheets SLAS694 (G2x11), SLAS695 (G2x31), SLAS722 (G2x52) and SLAS735 (G2x53, G2x13).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Chip:
    name: str
    flash: int                  # bytes, at the top of the address space
    ram: int                    # bytes from 0x200
    p2: tuple[int, ...]         # bits of port 2 that have a pin; port 1 is complete
    ta0: int                    # capture/compare units of Timer0_A
    ta1: bool = False           # Timer1_A3
    usci: bool = False          # USCI_A0 and B0
    usi: bool = False           # universal serial interface, not simulated
    adc: bool = False
    comparator: bool = False    # Comparator_A+, not simulated


_FEW, _ALL = (6, 7), tuple(range(8))            # 14 and 20 pin packages

CHIPS = {chip.name: chip for chip in (
    Chip("MSP430G2211", 2048, 128, _FEW, 2, comparator=True),
    Chip("MSP430G2231", 2048, 128, _FEW, 2, usi=True, adc=True),
    Chip("MSP430G2452", 8192, 256, _ALL, 3, usi=True, adc=True, comparator=True),
    Chip("MSP430G2253", 2048, 256, _ALL, 3, True, True, adc=True, comparator=True),
    Chip("MSP430G2353", 4096, 256, _ALL, 3, True, True, adc=True, comparator=True),
    Chip("MSP430G2453", 8192, 512, _ALL, 3, True, True, adc=True, comparator=True),
    Chip("MSP430G2513", 16384, 512, _ALL, 3, True, True, comparator=True),
)}

__all__ = ["CHIPS", "Chip"]
