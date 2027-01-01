"""The STM32 chips of `stm32_core.py`: memories, bonded pins, units and where each unit is.

Facts from the data sheets, RM0368 (F401) and RM0041 (F100, for what the F103 shares with it), and for the addresses of
the F103, F405 and F411 from ST's device headers.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Chip:
    name: str
    family: str                     # "F1" or "F4"
    flash: int                      # KiB
    sram: int
    ccm: int
    pins: tuple[str, ...]           # "PA0", ...: what the package brings out
    units: frozenset[str]           # what the chip has, whether it is simulated or not
    mhz: int                        # highest SYSCLK


def _pins(**ports: str) -> tuple[str, ...]:
    """PA="0-15", PB="0-10 12-15" """
    out = []
    for port, spans in ports.items():
        for span in spans.split():
            first, _, last = span.partition("-")
            out += [f"{port}{i}" for i in range(int(first), int(last or first) + 1)]
    return tuple(out)


def _units(text: str) -> frozenset[str]:
    return frozenset(text.split())


_F103 = _units("TIM1 TIM2 TIM3 TIM4 USART1 USART2 USART3 I2C1 I2C2 SPI1 SPI2 ADC1 ADC2 AFIO EXTI GPIOA GPIOB GPIOC GPIOD GPIOE "
               "DMA1 RTC IWDG WWDG BKP PWR CRC CAN USB FLASH")
_F401 = _units("TIM1 TIM2 TIM3 TIM4 TIM5 TIM9 TIM10 TIM11 USART1 USART2 USART6 I2C1 I2C2 I2C3 SPI1 SPI2 SPI3 SPI4 ADC1 SYSCFG EXTI "
               "GPIOA GPIOB GPIOC GPIOD GPIOE DMA1 DMA2 RTC IWDG WWDG PWR CRC SDIO USB FLASH")
_F405 = _F401 - {"SPI4"} | _units("TIM6 TIM7 TIM8 TIM12 TIM13 TIM14 USART3 UART4 UART5 DAC CAN1 CAN2 RNG")

_SMALL = _pins(PA="0-15", PB="0-15", PC="13-15")                        # 48 pins
_SMALL_F4 = _pins(PA="0-15", PB="0-10 12-15", PC="13-15")               # PB11 gives way to a capacitor pin
_MEDIUM = _pins(PA="0-15", PB="0-15", PC="0-15", PD="2")                # 64 pins
_MEDIUM_F4 = _pins(PA="0-15", PB="0-10 12-15", PC="0-15", PD="2")

CHIPS = {chip.name: chip for chip in (
    Chip("STM32F103C8", "F1", 64, 20, 0, _SMALL, _F103, 72),
    Chip("STM32F103CB", "F1", 128, 20, 0, _SMALL, _F103, 72),
    Chip("STM32F103RB", "F1", 128, 20, 0, _MEDIUM, _F103, 72),
    Chip("STM32F401CC", "F4", 256, 64, 0, _SMALL_F4, _F401, 84),
    Chip("STM32F401RE", "F4", 512, 96, 0, _MEDIUM_F4, _F401, 84),
    Chip("STM32F405RG", "F4", 1024, 128, 64, _MEDIUM, _F405, 168),
    Chip("STM32F411CE", "F4", 512, 128, 0, _SMALL_F4, _F401 | {"SPI5"}, 100),
    Chip("STM32F411RE", "F4", 512, 128, 0, _MEDIUM_F4, _F401 | {"SPI5"}, 100),
)}

# Base address of every unit, whether it is simulated or not, so that a note can name it
_F1_AT = {"TIM2": 0x40000000, "TIM3": 0x40000400, "TIM4": 0x40000800, "TIM5": 0x40000C00, "TIM6": 0x40001000, "TIM7": 0x40001400,
          "RTC": 0x40002800, "WWDG": 0x40002C00, "IWDG": 0x40003000, "SPI2": 0x40003800, "SPI3": 0x40003C00, "USART2": 0x40004400,
          "USART3": 0x40004800, "UART4": 0x40004C00, "UART5": 0x40005000, "I2C1": 0x40005400, "I2C2": 0x40005800, "USB": 0x40005C00,
          "CAN": 0x40006400, "BKP": 0x40006C00, "PWR": 0x40007000, "DAC": 0x40007400, "AFIO": 0x40010000, "EXTI": 0x40010400,
          **{f"GPIO{port}": 0x40010800 + 0x400 * i for i, port in enumerate("ABCDEFG")}, "ADC1": 0x40012400, "ADC2": 0x40012800,
          "TIM1": 0x40012C00, "SPI1": 0x40013000, "TIM8": 0x40013400, "USART1": 0x40013800, "ADC3": 0x40013C00, "SDIO": 0x40018000,
          "DMA1": 0x40020000, "DMA2": 0x40020400, "FLASH": 0x40022000, "CRC": 0x40023000}
_F4_AT = {"TIM2": 0x40000000, "TIM3": 0x40000400, "TIM4": 0x40000800, "TIM5": 0x40000C00, "TIM6": 0x40001000, "TIM7": 0x40001400,
          "TIM12": 0x40001800, "TIM13": 0x40001C00, "TIM14": 0x40002000, "RTC": 0x40002800, "WWDG": 0x40002C00, "IWDG": 0x40003000,
          "SPI2": 0x40003800, "SPI3": 0x40003C00, "USART2": 0x40004400, "USART3": 0x40004800, "UART4": 0x40004C00, "UART5": 0x40005000,
          "I2C1": 0x40005400, "I2C2": 0x40005800, "I2C3": 0x40005C00, "CAN1": 0x40006400, "CAN2": 0x40006800, "PWR": 0x40007000,
          "DAC": 0x40007400, "TIM1": 0x40010000, "TIM8": 0x40010400, "USART1": 0x40011000, "USART6": 0x40011400, "ADC1": 0x40012000,
          "SDIO": 0x40012C00, "SPI1": 0x40013000, "SPI4": 0x40013400, "SYSCFG": 0x40013800, "EXTI": 0x40013C00, "TIM9": 0x40014000,
          "TIM10": 0x40014400, "TIM11": 0x40014800, "SPI5": 0x40015000, **{f"GPIO{port}": 0x40020000 + 0x400 * i for i, port in enumerate("ABCDEFGHI")},
          "CRC": 0x40023000, "FLASH": 0x40023C00, "DMA1": 0x40026000, "DMA2": 0x40026400, "USB": 0x50000000, "RNG": 0x50060800}
ADDRESSES = {"F1": _F1_AT, "F4": _F4_AT}
# Kilobyte of the address space -> name of the unit there
BLOCK_NAMES = {family: {base >> 10: name for name, base in table.items()} for family, table in ADDRESSES.items()}

# ADC channel of each analog pin; the same on all of these chips
ADC_CHANNELS = {**{f"PA{i}": i for i in range(8)}, "PB0": 8, "PB1": 9, **{f"PC{i}": 10 + i for i in range(6)}}

__all__ = ["ADC_CHANNELS", "ADDRESSES", "BLOCK_NAMES", "CHIPS", "Chip"]
