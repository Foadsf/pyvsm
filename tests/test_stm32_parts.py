"""Peripherals and parts of the STM32F103, F401, F405 and F411 (`silicon/stm32_core.py`).

There is no independent reference for these peripherals here: the tests state what RM0008, RM0090 and the data
sheets say, register by register.
"""

from __future__ import annotations

import struct

import pytest

from pyvsm.live.session import LiveSession
from pyvsm.model import create_component
from pyvsm.model.catalog import chip_part
from pyvsm.model.demos import stm32_blue_pill
from pyvsm.model.library_index import search
from pyvsm.model.types import ComponentKind as K
from pyvsm.silicon.stm32_core import CHIPS, make_core

RCC, APB2ENR, APB1ENR, CFGR = 0x40021000, 0x40021018, 0x4002101C, 0x40021004
GPIOA, GPIOB, GPIOC = 0x40010800, 0x40010C00, 0x40011000
CRL, CRH, IDR, ODR, BSRR, BRR = 0, 4, 8, 0x0C, 0x10, 0x14
AFIO, EXTI, ADC1, USART1, USART2 = 0x40010000, 0x40010400, 0x40012400, 0x40013800, 0x40004400
TIM1, TIM2, TIM3 = 0x40012C00, 0x40000000, 0x40000400
ALL = 1 | 0x7C | 1 << 9 | 1 << 11 | 1 << 12 | 1 << 14          # AFIO, ports, ADC1, TIM1, SPI1, USART1


def stopped(name="STM32F103C8", clock=8e6, handlers=80):
    """A chip in a loop, with every vector pointing at another one, and its clocks on."""
    core = make_core(name, clock, strict_clock_gate=False)
    loop = 4 * handlers
    image = struct.pack("<II", 0x20001000, 0x08000000 + loop | 1) + struct.pack("<I", 0x08000000 + loop + 2 | 1) * (handlers - 2)
    core.load_binary(image + b"\xfe\xe7\xfe\xe7")
    if core.chip.family == "F1":
        core.write32(APB2ENR, ALL)
        core.write32(APB1ENR, 0x003E4007)
    return core


def run(core, cycles=100):
    core.run_until(core.cycles + cycles)


def test_f1_port_configuration():
    core = stopped()
    core.write32(GPIOA + CRL, 0x44440823)        # PA0, PA1 outputs, PA2 pulled, PA3 analog
    assert core.pin_drive("GPIOA", 0) == (0, 0)  # 3: output 50 MHz, push-pull
    core.write32(GPIOA + BSRR, 1)
    assert core.pin_drive("GPIOA", 0) == (1, 0) and core.read32(GPIOA + ODR) == 1
    core.write32(GPIOA + BRR, 1)
    assert core.pin_drive("GPIOA", 0) == (0, 0)
    assert core.pin_drive("GPIOA", 2) == (None, -1)     # 8: input pulled towards ODR
    core.write32(GPIOA + BSRR, 1 << 2)
    assert core.pin_drive("GPIOA", 2) == (None, 1)
    core.write32(GPIOA + CRL, 0x44440007)        # PA0 open drain, PA2 analog
    core.write32(GPIOA + BSRR, 1)
    assert core.pin_drive("GPIOA", 0) == (None, 0)
    core.write32(GPIOA + BSRR, 1 << 16)
    assert core.pin_drive("GPIOA", 0) == (0, 0)
    core.set_port_input("GPIOA", 0xFF)
    assert core.read32(GPIOA + IDR) & 0xF == 1          # open drain reads the pin itself, analog pins read 0
    core.write32(GPIOC + CRH, 0x44244444)        # PC13 as an output
    core.write32(GPIOC + BSRR, 1 << 13)
    assert core.pin_drive("GPIOC", 13) == (1, 0)
    core.write32(GPIOC + BSRR, 1 << 29 | 1 << 13)  # set and reset at once: set wins
    assert core.read32(GPIOC + ODR) == 1 << 13


def test_f1_debug_pins_are_held_until_the_firmware_frees_them():
    core = stopped()
    core.write32(GPIOA + CRH, 0x34444444)        # PA15 output
    core.write32(GPIOB + CRL, 0x44433444)        # PB3, PB4 outputs
    assert core.pin_drive("GPIOA", 15) == (None, 1) and core.pin_drive("GPIOB", 3) == (None, 0)
    assert any("debug port" in note for note in core.warnings)
    core.write32(AFIO + 4, 1 << 24)             # without NJTRST: PB4 is free
    assert core.pin_drive("GPIOB", 4) == (0, 0) and core.pin_drive("GPIOB", 3) == (None, 0)
    core.write32(AFIO + 4, 2 << 24)             # SWD only
    assert core.pin_drive("GPIOA", 15) == (0, 0) and core.pin_drive("GPIOB", 3) == (0, 0)
    assert core.pin_drive("GPIOA", 13) == (None, 1) and core.pin_drive("GPIOA", 14) == (None, -1)
    core.write32(AFIO + 4, 4 << 24)
    core.write32(GPIOA + CRH, 0x33344444)
    assert core.pin_drive("GPIOA", 13) == (0, 0) and core.pin_drive("GPIOA", 14) == (0, 0)


def test_f1_usart_pins_remapping_and_bus_clocks():
    core = stopped(clock=72e6)
    core.write32(CFGR, 4 << 8)                   # APB1 at half the clock
    core.write32(GPIOA + CRH, 0x444444B4)        # PA9
    core.write32(GPIOA + CRL, 0x44444B44)        # PA2
    for usart, brr in ((USART1, 625), (USART2, 312)):
        core.write32(usart + 8, brr)
        core.write32(usart + 0x0C, 0x2008)
    assert core._bit_cycles(core.usarts["USART1"]) == 625
    assert core._bit_cycles(core.usarts["USART2"]) == 624          # 312 clocks of APB1
    assert core.pin_drive("GPIOA", 9) == (1, 0) and core.pin_drive("GPIOA", 2) == (1, 0)
    core.write32(AFIO + 4, 1 << 2)              # USART1 moves to PB6
    core.write32(GPIOB + CRL, 0x4B444444)
    assert core.pin_drive("GPIOB", 6) == (1, 0) and core.pin_drive("GPIOA", 9) == (None, 0)
    core.write32(USART1 + 4, 0x00)
    run(core, 700)
    assert core.pin_drive("GPIOB", 6) == (0, 0)


def test_f1_usart_receives_on_its_pin():
    core = stopped()
    core.write32(USART1 + 8, 69)
    core.write32(USART1 + 0x0C, 0x2004)
    assert core.receiving("GPIOA", 10) == "USART1" and core.receiving("GPIOB", 7) is None
    core.write32(AFIO + 4, 1 << 2)
    assert core.receiving("GPIOB", 7) == "USART1" and core.receiving("GPIOA", 10) is None


@pytest.mark.parametrize(("line", "port", "irq"), [(0, "GPIOA", 6), (4, "GPIOB", 10), (7, "GPIOB", 23), (13, "GPIOC", 40)])
def test_f1_exti_takes_the_selected_port_and_edge(line, port, irq):
    core = stopped()
    core.write32(AFIO + 8 + 4 * (line // 4), "ABC".index(port[-1]) << 4 * (line % 4))
    core.write32(EXTI + 0x08, 1 << line)         # rising edge
    core.write32(EXTI + 0x00, 1 << line)
    core.write32(0xE000E100 + 4 * (irq // 32), 1 << irq % 32)
    run(core)
    other = "GPIOB" if port == "GPIOA" else "GPIOA"
    core.set_port_input(other, 1 << line)
    run(core)
    assert core.ipsr == 0 and core.read32(EXTI + 0x14) == 0
    core.set_port_input(port, 1 << line)
    run(core)
    assert core.ipsr == 16 + irq and core.read32(EXTI + 0x14) == 1 << line
    core.write32(EXTI + 0x14, 1 << line)         # writing a one clears it
    assert core.read32(EXTI + 0x14) == 0


def test_f1_adc_software_start_calibration_and_interrupt():
    core = stopped(clock=72e6)
    core.adc_inputs.update({0: 1.65, 9: 3.3})
    core.write32(ADC1 + 0x08, 1)                 # on
    core.write32(ADC1 + 0x08, 1 | 1 << 2 | 1 << 3)
    assert core.read32(ADC1 + 0x08) & 0xC == 0   # calibration is over at once
    core.write32(ADC1 + 0x10, 7)
    core.write32(ADC1 + 0x08, 1 | 1 << 22)       # SWSTART without EXTTRIG does nothing
    run(core, 1000)
    assert core.read32(ADC1) & 2 == 0 and any("SWSTART" in note for note in core.warnings)
    core.write32(ADC1 + 0x04, 0x20)
    core.write32(0xE000E100, 1 << 18)
    core.write32(ADC1 + 0x08, 1 | 7 << 17 | 1 << 20 | 1 << 22)
    assert core.read32(ADC1) & 2 == 0            # 252 ADC clocks at PCLK2/2 take time
    run(core, 600)
    assert core.ipsr == 16 + 18 and core.read32(ADC1) & 2
    assert core.read32(ADC1 + 0x4C) == 2048 and core.read32(ADC1) & 2 == 0
    core.write32(ADC1 + 0x34, 9)
    core.write32(ADC1 + 0x08, 1 | 1 << 11)       # left aligned; then ADON once more
    core.write32(ADC1 + 0x08, 1 | 1 << 11)
    run(core, 600)
    assert core.read32(ADC1 + 0x4C) == 4095 << 4


def test_tim1_needs_its_main_output_enable_and_counts_repetitions():
    core = stopped()
    core.write32(GPIOA + CRH, 0x4444444B)        # PA8: TIM1_CH1
    core.write32(TIM1 + 0x2C, 99)
    core.write32(TIM1 + 0x34, 50)
    core.write32(TIM1 + 0x18, 0x60)
    core.write32(TIM1 + 0x20, 1)
    core.write32(TIM1 + 0x30, 2)                 # an update every third overflow
    core.write32(TIM1 + 0x14, 1)
    core.write32(TIM1 + 0x10, 0)
    core.write32(TIM1 + 0x00, 1)
    run(core, 10)
    assert core.pin_drive("GPIOA", 8) == (None, 0)       # MOE is off
    core.write32(TIM1 + 0x44, 0x8000)
    run(core, 10)
    assert core.pin_drive("GPIOA", 8) == (1, 0)
    run(core, 40)
    assert core.pin_drive("GPIOA", 8) == (0, 0)
    run(core, 100)
    assert core.read32(TIM1 + 0x10) & 1 == 0
    run(core, 200)
    assert core.read32(TIM1 + 0x10) & 1 == 1


def test_timers_count_at_twice_the_clock_of_a_divided_bus():
    core = stopped()
    core.write32(TIM2 + 0x2C, 0xFFFF)
    core.write32(TIM2 + 0x00, 1)
    before = core.read32(TIM2 + 0x24)
    run(core, 1000)
    assert core.read32(TIM2 + 0x24) - before == 1000
    core.write32(CFGR, 5 << 8)                   # APB1 /4: its timers get half the clock
    before = core.read32(TIM2 + 0x24)
    run(core, 1000)
    assert core.read32(TIM2 + 0x24) - before == 500
    core.write32(TIM2 + 0x2C, 0x12345)           # 16 bits
    assert core.read32(TIM2 + 0x2C) == 0x2345


def test_what_the_chip_has_and_lacks_is_said():
    core = stopped()
    core.write32(0x40006400, 1)                  # CAN
    core.write32(0x40015000, 1)                  # nothing of the F103
    core.write32(0x40000C00, 1)                  # TIM5
    text = "\n".join(core.warnings)
    assert "CAN is not simulated" in text and "has no TIM5" in text and "0x40015000" in text
    assert core.read32(0x40000C00) == 0
    core.write32(TIM2 + 0x08, 0x4000)            # the external clock input ETR
    core.write32(USART1 + 0x14, 0x08)
    text = "\n".join(core.warnings)
    assert "TIM2: the external clock input ETR" in text and "USART1: the half duplex mode" in text
    assert core.read(0x1FFFF7E0, 2) == 64


@pytest.mark.parametrize("name", sorted(CHIPS))
def test_every_chip_has_its_memory_and_no_more(name):
    core, chip = stopped(name, 16e6), CHIPS[name]
    top = 0x20000000 + chip.sram * 1024
    core.write32(top - 4, 0x12345678)
    assert core.read32(top - 4) == 0x12345678
    with pytest.raises(RuntimeError):
        core.read32(top)
    assert core.read(0x08000000 + chip.flash * 1024 - 4, 4) == 0
    with pytest.raises(RuntimeError):
        core.read32(0x08000000 + chip.flash * 1024)
    if not chip.ccm:
        with pytest.raises(RuntimeError):
            core.read32(0x10000000)


def test_f4_variants_start_with_the_debug_pins_and_have_usart6():
    core = stopped("STM32F411CE", 16e6)
    core.write32(0x40023830, 1)                  # GPIOA
    assert core.read32(0x40020000) == 0xA8000000 and core.pin_drive("GPIOA", 13) == (None, 1)
    core.write32(0x40023844, 1 << 5)             # USART6
    core.write32(0x40020000, 0xA8000000 | 2 << 22)
    core.write32(0x40020024, 8 << 12)            # PA11: AF8
    core.write32(0x40011408, 139)
    core.write32(0x4001140C, 0x2008)
    assert core.pin_drive("GPIOA", 11) == (1, 0)


@pytest.mark.parametrize(("text", "kind", "chip"), [
    ("STM32F103C8T6", K.STM32F103, "STM32F103C8"), ("stm32f103rbt6", K.STM32F103, "STM32F103RB"),
    ("STM32F401CCU6", K.STM32F4, "STM32F401CC"), ("STM32F411CEU6", K.STM32F4, "STM32F411CE"),
    ("STM32F407VGT6", K.STM32F407, None), ("MSP430G2553", K.MSP430G2553, None), ("MSP430G2452IN20", K.MSP430G2, "MSP430G2452"),
    ("AT89C2051-24PU", K.AT89C2051, "AT89C2051"), ("ATMEGA328P", K.ATMEGA328P, "ATmega328P"), ("AT89S52", K.AT89S52, "AT89S52")])
def test_part_names_give_the_part(text, kind, chip):
    found = chip_part(text)
    assert found[0] == kind and found[1].get("chip") == chip
    assert [e for e in search(chip or kind.value) if e.kind == kind]


def test_changing_the_chip_changes_the_pins():
    small = create_component(K.STM32F103, "U1", (0, 0))
    large = create_component(K.STM32F103, "U1", (0, 0), params={"chip": "STM32F103RB"})
    assert {"PA0", "PB15", "PC13"} <= {p.name for p in small.pins} and "PC0" not in {p.name for p in small.pins}
    assert {"PC0", "PD2"} <= {p.name for p in large.pins}
    for comp in (small, large):
        assert len({p.rel for p in comp.pins}) == len(comp.pins)


def test_blue_pill_sample_blinks_measures_and_sends():
    session = LiveSession(stm32_blue_pill())
    try:
        core, levels = session.cores["U1"], set()
        for _ in range(12):
            session.advance(0.05)
            levels.add(core.pins()["PC13"])
        assert bytes(core.uart_out).startswith(b"PA0 1.6") and len(levels) == 2
        assert core.messages() == []
    finally:
        session.close()
