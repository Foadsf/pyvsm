"""Bus clocks, analog pins and pin interrupts of the part STM32F407VG (`CortexMCore`), as RM0090 describes them."""

from __future__ import annotations

import struct

import pytest

from board import Bench
from pyvsm.live.cores import CortexLive
from pyvsm.model import create_component
from pyvsm.model.types import ComponentKind as K
from pyvsm.silicon import CortexMCore
from pyvsm.silicon.arm_cortex_m import CortexMFault
from pyvsm.silicon.stm32_core import make_core

RCC, GPIOA, GPIOB = 0x40023800, 0x40020000, 0x40020400
CFGR, AHB1ENR, APB1ENR, APB2ENR = RCC + 0x08, RCC + 0x30, RCC + 0x40, RCC + 0x44
TIM2, TIM3, USART1, USART2, ADC1 = 0x40000000, 0x40000400, 0x40011000, 0x40004400, 0x40012000
SYSCFG, EXTI, NVIC = 0x40013800, 0x40013C00, 0xE000E100
AT_168_MHZ = 5 << 10 | 4 << 13              # APB1 = HCLK / 4, APB2 = HCLK / 2
WAYS = [(False, False), (True, False), (True, True)]        # interpreter, translated, compiled
IDS = ["interpreter", "translated", "compiled"]

COUNT = 0x20000100


def firmware(address: int = EXTI + 0x14, value: int = 0xFFFF) -> bytes:
    """A loop. Every interrupt adds one to the word at COUNT and writes `value` to `address`, by default to clear EXTI_PR."""
    loop = 4 * 98
    vectors = struct.pack("<II", 0x20001000, 0x08000000 + loop | 1) + struct.pack("<I", 0x08000000 + loop + 4 | 1) * 96
    # ldr r0, =COUNT; ldr r1, [r0]; adds r1, #1; str r1, [r0]; ldr r1, =address; ldr r2, =value; str r2, [r1]; bx lr
    handler = struct.pack("<8H3I", 0x4803, 0x6801, 0x3101, 0x6001, 0x4902, 0x4A03, 0x600A, 0x4770, COUNT, address, value)
    return vectors + b"\xfe\xe7\x00\xbf" + handler

def started(core: CortexMCore, image: bytes = firmware()) -> CortexMCore:
    core.load_binary(image)
    core.write32(AHB1ENR, 0x1F)
    core.write32(APB1ENR, 0xF | 1 << 17)
    core.write32(APB2ENR, 1 << 4 | 1 << 8 | 1 << 14)
    return core


def stopped(**kwargs) -> CortexMCore:
    return started(CortexMCore(strict_clock_gate=False, **kwargs))


def run(core, cycles=200):
    core.run_until(core.cycles + cycles)


def bit_times(core, unit: str, base: int) -> set[int]:
    core.pin_events.clear()
    core.write32(base + 4, 0x55)
    run(core, 200_000)
    times = [t for t, name, _ in core.pin_events if name == unit]
    assert len(times) == 10
    return {b - a for a, b in zip(times, times[1:])}


# -------------------------------------------------------------------- bus clocks
@pytest.mark.parametrize(("unit", "base", "pclk"), [("USART1", USART1, 84e6), ("USART2", USART2, 42e6)])
def test_baud_rate_follows_the_bus_of_the_usart(unit, base, pclk):
    core = stopped(clock_hz=168e6)
    core.write32(CFGR, AT_168_MHZ)
    brr = round(pclk / 115200)
    core.write32(base + 8, brr)
    core.write32(base + 0x0C, 0x2008)
    assert bit_times(core, unit, base) == {brr * round(168e6 / pclk)}
    assert 168e6 / core._bit_cycles(core.usarts[unit]) == pytest.approx(115200, rel=2e-3)


def test_baud_rate_with_eight_samples_per_bit():
    core = stopped()
    core.write32(CFGR, AT_168_MHZ)
    core.write32(USART2 + 8, 22 << 4 | 6)               # USARTDIV = 22.75: 182 clocks of APB1
    core.write32(USART2 + 0x0C, 0xA008)
    assert bit_times(core, "USART2", USART2) == {182 * 4}


@pytest.mark.parametrize(("code", "divider"), [(0, 1), (3, 1), (4, 1), (5, 2), (6, 4), (7, 8)])
def test_timer_clock_is_twice_a_divided_bus_clock(code, divider):
    core = stopped()
    core.write32(CFGR, code << 10 | 7 << 13)            # APB2 has nothing to do with TIM2 to TIM5
    for timer in (TIM2, TIM3):
        core.write32(timer + 0x28, 9)
        core.write32(timer + 0x2C, 99)
        core.write32(timer + 0x14, 1)
        core.write32(timer + 0x10, 0)
        core.write32(timer, 1)
        begin = core.cycles
        core.run_until(begin + 1000 * divider - 5)         # the loop ends up to two cycles later
        assert core.read32(timer + 0x10) & 1 == 0 and core.read32(timer + 0x24) == 99
        core.run_until(begin + 1000 * divider)
        assert core.read32(timer + 0x10) & 1 == 1 and core.read32(timer + 0x24) == 0


@pytest.mark.parametrize(("translate", "native"), WAYS, ids=IDS)
def test_timer_interrupts_come_at_the_programmed_rate(translate, native):
    core = started(CortexMCore(strict_clock_gate=False, clock_hz=168e6), firmware(TIM3 + 0x10, 0))
    core.translate, core.native = translate, native
    core.write32(CFGR, AT_168_MHZ)
    core.write32(TIM3 + 0x28, 83)                       # 84 MHz / 84 / 100: 10 kHz, 16800 cycles
    core.write32(TIM3 + 0x2C, 99)
    core.write32(TIM3 + 0x14, 1)
    core.write32(TIM3 + 0x10, 0)
    core.write32(TIM3 + 0x0C, 1)
    core.write32(NVIC, 1 << 29)
    core.write32(TIM3, 1)
    begin = core.cycles
    for i in range(1, 6):
        core.run_until(begin + 16_800 * i - 5)
        assert core.read32(COUNT) == i - 1
        core.run_until(begin + 16_800 * i + 100)        # entry and handler
        assert core.read32(COUNT) == i

def test_a_new_bus_prescaler_changes_a_running_timer():
    core = stopped()
    core.write32(TIM2, 1)
    before = core.read32(TIM2 + 0x24)
    run(core, 1000)
    assert core.read32(TIM2 + 0x24) - before == 1000
    core.write32(CFGR, 5 << 10)
    before = core.read32(TIM2 + 0x24)
    run(core, 1000)
    assert core.read32(TIM2 + 0x24) - before == 500


@pytest.mark.parametrize("make", [lambda: CortexMCore(strict_clock_gate=False), lambda: make_core("STM32F411CE", 16e6, False)],
                         ids=["F407", "F411"])
def test_a_system_reset_resets_the_timer_clock_too(make):
    core = started(make())
    core.write32(CFGR, 7 << 10)
    core.write32(0xE000ED0C, 0x05FA0004)
    assert core.read32(CFGR) == 0
    core.write32(APB1ENR, 1)
    core.write32(TIM2, 1)
    before = core.read32(TIM2 + 0x24)
    run(core, 1000)
    assert core.read32(TIM2 + 0x24) - before == 1000


# ------------------------------------------------------------------- analog pins
def live(tmp_path, **params) -> CortexLive:
    path = tmp_path / "loop.bin"
    path.write_bytes(firmware())
    part = CortexLive(create_component(K.STM32F407, "U1", (0, 0), params={"firmware": str(path), **params}), tmp_path)
    started(part.cpu)
    return part


def test_only_pins_with_an_analog_input_reach_the_adc(tmp_path):
    part = live(tmp_path)
    pins = [pin for pin in part.io_pins if pin[0] == "P"]
    volts = {pin: 0.1 + 0.15 * i for i, pin in enumerate(pins)}
    part.advance(0.0, 1e-6, volts, 3.3)
    names = {**{i: f"PA{i}" for i in range(8)}, 8: "PB0", 9: "PB1"}
    for channel in range(16):                           # 10 to 15 are PC0 to PC5, which this part does not bring out
        part.cpu.write32(ADC1 + 0x34, channel)
        part.cpu.write32(ADC1 + 0x08, 1 | 1 << 30)
        run(part.cpu, 1000)
        assert part.cpu.read32(ADC1 + 0x4C) == (round(volts[names[channel]] / 3.3 * 4095) if channel in names else 0)


# ---------------------------------------------------------------- pin interrupts
@pytest.mark.parametrize(("line", "port", "irq"), [(0, "GPIOA", 6), (0, "GPIOB", 6), (1, "GPIOB", 7), (4, "GPIOA", 10), (7, "GPIOB", 23),
                                                   (12, "GPIOE", 40)])
def test_exti_takes_the_selected_port_and_edge(line, port, irq):
    core = stopped()
    core.write32(SYSCFG + 8 + 4 * (line // 4), "ABCDE".index(port[-1]) << 4 * (line % 4))
    core.write32(EXTI + 0x0C, 1 << line)                # falling edge
    core.write32(EXTI, 1 << line)
    core.write32(NVIC + 4 * (irq // 32), 1 << irq % 32)
    assert core.warnings == []
    run(core)
    count = lambda: core.read32(COUNT)
    for name in core.gpio:                              # rising edges everywhere, falling ones on the other ports
        core.set_port_input(name, 1 << line)
        run(core)
        if name != port:
            core.set_port_input(name, 0)
            run(core)
    assert count() == 0 and core.read32(EXTI + 0x14) == 0
    core.set_port_input(port, 0)
    run(core)
    assert count() == 1 and core.read32(EXTI + 0x14) == 0           # the handler has cleared it
    run(core, 2000)
    assert count() == 1


def test_a_masked_line_is_pending_without_an_interrupt_and_software_can_ask():
    core = stopped()
    core.write32(EXTI + 0x08, 1 << 2)
    core.write32(NVIC, 1 << 8)
    run(core)
    core.set_port_input("GPIOA", 1 << 2)
    run(core)
    assert core.read32(EXTI + 0x14) == 1 << 2 and core.read32(COUNT) == 0
    core.write32(EXTI + 0x14, 1 << 2)
    assert core.read32(EXTI + 0x14) == 0
    core.write32(EXTI, 1 << 2)
    core.write32(EXTI + 0x10, 1 << 2)                   # SWIER
    run(core)
    assert core.read32(COUNT) == 1 and core.read32(EXTI + 0x10) == 0


@pytest.mark.parametrize("make", [lambda: CortexMCore(strict_clock_gate=False), lambda: make_core("STM32F411CE", 16e6, False)],
                         ids=["F407", "F411"])
def test_a_short_write_to_the_pending_register_clears_only_its_ones(make):
    core = started(make())
    core.write32(EXTI + 0x08, 7)
    run(core)
    core.set_port_input("GPIOA", 7)
    core.write(EXTI + 0x14, 1, 2)
    assert core.read32(EXTI + 0x14) == 6


def test_syscfg_needs_its_clock_and_exti_does_not():
    core = CortexMCore()
    core.write32(EXTI, 1)
    assert core.read32(EXTI) == 1
    with pytest.raises(CortexMFault, match="SYSCFG"):
        core.write32(SYSCFG + 8, 1)


@pytest.mark.parametrize(("pin", "irq", "source"), [("PA0", 6, 0), ("PB1", 7, 1 << 4)])
def test_a_level_on_the_pin_of_the_part_interrupts(tmp_path, pin, irq, source):
    """Both ways in: the circuit between two steps, and another part in the digital nets."""
    part = live(tmp_path)
    core, bit = part.cpu, int(pin[2])
    core.write32(SYSCFG + 8, source)
    core.write32(EXTI + 0x08, 1 << bit)
    core.write32(EXTI, 1 << bit)
    core.write32(NVIC, 1 << irq)
    low, high = dict.fromkeys(part.io_pins, 0.0), dict.fromkeys(part.io_pins, 0.0) | {pin: 3.3}
    counts = []
    for step, volts in enumerate((low, low, high, high, low, high)):
        part.advance(step * 1e-4, (step + 1) * 1e-4, volts, 3.3)
        counts.append(core.read32(COUNT))
    assert counts == [0, 0, 1, 1, 1, 2]
    part.vdd = 3.3
    part.input_moved(pin, 0.0)
    part.input_moved(pin, 3.3)
    run(core)
    assert core.read32(COUNT) == 3


def test_a_level_that_is_there_from_the_start_is_no_edge(tmp_path):
    part = live(tmp_path)
    part.cpu.write32(EXTI + 0x08, 1)
    part.advance(0.0, 1e-4, dict.fromkeys(part.io_pins, 0.0) | {"PA0": 3.3}, 3.3)
    assert part.cpu.read32(EXTI + 0x14) == 0


def test_pin_interrupt_in_a_circuit(tmp_path):
    """A square wave of 100 Hz on PB0: one interrupt for each rising edge."""
    path = tmp_path / "loop.bin"
    path.write_bytes(firmware())
    b = Bench()
    b.supply(3.3)
    b.part(K.V_SOURCE, {"+": "IN", "-": "GND"}, waveform="PULSE", low="0", high="3.3", delay="2.5m", width="5m", period="10m")
    ref = b.part(K.STM32F407, {"VDD": "VCC", "VSS": "GND", "PB0": "IN"}, firmware=str(path))
    with b.session() as session:
        core = started(session.cores[ref].cpu)
        core.write32(SYSCFG + 8, 1)
        core.write32(EXTI + 0x08, 1)
        core.write32(EXTI, 1)
        core.write32(NVIC, 1 << 6)
        for _ in range(50):
            session.advance(1e-3)
        assert core.read32(COUNT) == 5 and session.cores[ref].messages() == []
