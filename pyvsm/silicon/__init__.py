"""Clean-room silicon MCU cores: ARM Cortex-M0/M3/M4 (STM32), Atmel ATmega328P, TI MSP430, Intel 8086, and QEMU runner."""

from .arm_cortex_m import (ADC1_BASE, FLASH_BASE, GPIOA_BASE, GPIOB_BASE, GPIOC_BASE, GPIOD_BASE,
                           RCC_BASE, SRAM_BASE, SYSTICK_BASE, TIM2_BASE, USART1_BASE, CortexMCore,
                           CortexMFault, QemuArmRunner)
from .avr_core import AvrCore, AVRError
from .i8086_core import I8086Core, PPI8255
from .msp430_core import MSP430Core
from .stm32_core import make_core as _stm32

SILICON_REGISTRY = {
    "STM32F103C8": lambda: _stm32("STM32F103C8", 72e6),
    "STM32F407VG": lambda: CortexMCore(variant="STM32F407VG", clock_hz=168e6),
    "STM32F411CE": lambda: _stm32("STM32F411CE", 100e6),
    "CORTEX_M0": lambda: CortexMCore(variant="CORTEX_M0", clock_hz=48e6),
    "MSP430G2553": lambda: MSP430Core(variant="MSP430G2553", clock_hz=16e6),
    "MSP430F5529": lambda: MSP430Core(variant="MSP430F5529", clock_hz=25e6),
    "I8086": lambda: I8086Core(clock_hz=5e6),
}

__all__ = [
    "AvrCore", "AVRError", "CortexMCore", "CortexMFault", "QemuArmRunner", "MSP430Core", "I8086Core", "PPI8255",
    "SILICON_REGISTRY", "RCC_BASE", "GPIOA_BASE", "GPIOB_BASE", "GPIOC_BASE", "GPIOD_BASE",
    "TIM2_BASE", "USART1_BASE", "ADC1_BASE", "SYSTICK_BASE", "FLASH_BASE", "SRAM_BASE",
]
