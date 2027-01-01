"""The further units of the STM32 parts, register by register, after RM0041 (F1) and RM0368 (F4).

There is no independent reference for them here; the expected values follow from the manuals.
"""

from __future__ import annotations

import struct

import pytest

from board import Bench
from pyvsm.model import ComponentKind as K
from pyvsm.silicon.stm32_core import make_core

SRAM = 0x20000000


def stopped(name="STM32F103C8", clock=8e6):
    """A chip in a loop, with every vector pointing at another one, and every clock on."""
    core = make_core(name, clock, strict_clock_gate=False)
    handlers = 100
    loop = 4 * handlers
    image = struct.pack("<II", SRAM + 0x1000, 0x08000000 + loop | 1) + struct.pack("<I", 0x08000000 + loop + 2 | 1) * (handlers - 2)
    core.load_binary(image + b"\xfe\xe7\xfe\xe7")
    base, registers = (0x40021000, (0x14, 0x18, 0x1C)) if core.chip.family == "F1" else (0x40023800, (0x30, 0x40, 0x44))
    for offset in registers:
        core.write32(base + offset, 0xFFFFFFFF)
    return core


def run(core, seconds=None, cycles=200):
    core.run_until(core.cycles + (round(seconds * core.clock_hz) if seconds else cycles))


def crc32(words):
    """The polynomial 0x04C11DB7 over whole words, most significant bit first, starting from all ones."""
    crc = 0xFFFFFFFF
    for word in words:
        crc ^= word
        for _ in range(32):
            crc = (crc << 1 ^ (0x04C11DB7 if crc & 0x80000000 else 0)) & 0xFFFFFFFF
    return crc


@pytest.mark.parametrize("name", ["STM32F103C8", "STM32F405RG"])
def test_crc_unit(name):
    core = stopped(name)
    words = [0x00000000, 0x12345678, 0xFFFFFFFF, 0x80000001]
    core.write32(0x40023008, 1)
    assert core.read32(0x40023000) == 0xFFFFFFFF
    for count, word in enumerate(words, 1):
        core.write32(0x40023000, word)
        assert core.read32(0x40023000) == crc32(words[:count])
    core.write32(0x40023004, 0x5A)
    core.write32(0x40023008, 1)
    assert core.read32(0x40023000) == 0xFFFFFFFF and core.read32(0x40023004) == 0x5A


@pytest.mark.parametrize(("name", "lsi", "csr"), [("STM32F103C8", 40e3, 0x40021024), ("STM32F405RG", 32e3, 0x40023874)])
def test_independent_watchdog_resets(name, lsi, csr):
    core = stopped(name)
    core.write32(0x40003000, 0x5555)
    core.write32(0x40003004, 1)                     # / 8
    core.write32(0x40003008, 99)
    core.write32(0x40003000, 0xCCCC)
    core.write32(SRAM + 0x100, 1)
    period = 100 * 8 / lsi
    run(core, 0.8 * period)
    core.write32(0x40003000, 0xAAAA)
    run(core, 0.8 * period)
    assert not core.read32(csr) & 1 << 29
    run(core, 0.4 * period)
    assert core.read32(csr) & 1 << 29
    assert any("watchdog has reset" in text for text in core.warnings)
    core.write32(csr, 1 << 24)                      # RMVF
    assert not core.read32(csr) & 1 << 29


def test_window_watchdog():
    core = stopped()
    csr = 0x40021024
    step = 4096 * 8 / 8e6                           # PCLK1, WDGTB = 8
    core.write32(0x40002C04, 3 << 7 | 0x7F)
    core.write32(0x40002C00, 0x80 | 0x7F)
    run(core, 60 * step)
    assert not core.read32(csr) & 1 << 30
    run(core, 5 * step)                             # T6 clears after 64 steps
    assert core.read32(csr) & 1 << 30
    # The reset has switched the clocks off. A refresh above the window resets at once.
    core.write32(0x4002101C, 1 << 11)
    core.write32(csr, 1 << 24)
    core.write32(0x40002C04, 0x50)
    core.write32(0x40002C00, 0x80 | 0x7F)
    core.write32(0x40002C00, 0x7F)
    run(core)
    assert core.read32(csr) & 1 << 30


def test_f1_rtc_and_backup_registers_survive_a_watchdog_reset():
    core = stopped()
    core.write32(0x40006C04, 0x1234)                # DBP is not set: ignored
    assert core.read32(0x40006C04) == 0
    core.write32(0x40007000, 1 << 8)
    core.write32(0x40006C04, 0x1234)
    core.write32(0x40021020, 1 | 1 << 8 | 1 << 15)  # LSE, as the RTC clock
    core.write32(0x40002804, 0x10)                  # CNF
    core.write32(0x40002808, 0)
    core.write32(0x4000280C, 32767)
    core.write32(0x40002818, 0)
    core.write32(0x4000281C, 100)
    core.write32(0x40002804, 0)
    run(core, 2.5)
    assert core.read32(0x4000281C) == 102
    core.write32(0x40003000, 0xCCCC)
    run(core, 0.6)
    assert core.read32(0x40021024) & 1 << 29
    assert core.read32(0x40006C04) == 0                 # the reset has switched the clock of BKP off
    core.write32(0x4002101C, 1 << 27 | 1 << 28)
    assert core.read32(0x40006C04) == 0x1234 and core.read32(0x4000281C) == 103


def test_f4_rtc_calendar_and_alarm():
    core = stopped("STM32F405RG")
    rtc = 0x40002800
    core.write32(0x40007000, 1 << 8)
    core.write32(0x40023870, 1 | 1 << 8 | 1 << 15)
    core.write32(rtc + 0x24, 0xCA)
    core.write32(rtc + 0x24, 0x53)
    core.write32(rtc + 0x0C, 0x80)                  # INIT
    assert core.read32(rtc + 0x0C) & 0x40
    core.write32(rtc + 0x10, 127 << 16 | 255)
    core.write32(rtc + 0x00, 0x235958)              # 23:59:58
    core.write32(rtc + 0x04, 0x246231)              # Tuesday 2024-02-31 would be wrong: 29 days in that February
    core.write32(rtc + 0x04, 0x244228)              # 2024-02-28, a Wednesday (weekday 3) is not checked by the chip
    core.write32(rtc + 0x0C, 0)
    core.write32(rtc + 0x1C, 0x80808000 | 0x01)     # alarm A: seconds = 01
    core.write32(rtc + 0x08, 1 << 8)                # ALRAE
    run(core, 2.5)
    assert core.read32(rtc + 0x00) == 0x000000
    assert core.read32(rtc + 0x04) & 0xFF1F3F == 0x240229
    assert not core.read32(rtc + 0x0C) & 0x100
    run(core, 1.0)
    assert core.read32(rtc + 0x0C) & 0x100


def test_dac_output_and_trigger():
    core = stopped("STM32F405RG")
    dac = 0x40007400
    core.write32(dac, 1)                            # EN1
    core.write32(dac + 0x08, 2048)
    run(core)
    assert core.read32(dac + 0x2C) == 2048
    assert core.analog_drive("GPIOA", 4) == (pytest.approx(2048 / 4095, abs=1e-3), True)
    assert core.analog_drive("GPIOA", 5) is None
    core.write32(dac, 1 | 1 << 2 | 7 << 3)          # software trigger
    core.write32(dac + 0x08, 1000)
    run(core)
    assert core.read32(dac + 0x2C) == 2048
    core.write32(dac + 0x04, 1)
    run(core)
    assert core.read32(dac + 0x2C) == 1000


def test_f1_memory_to_memory_dma():
    core = stopped()
    dma = 0x40020000
    for i in range(4):
        core.write32(SRAM + 0x100 + 4 * i, 0x11223300 + i)
    core.write32(dma + 0x0C, 4)
    core.write32(dma + 0x10, SRAM + 0x100)
    core.write32(dma + 0x14, SRAM + 0x200)
    core.write32(dma + 0x08, 1 << 14 | 2 << 10 | 2 << 8 | 1 << 7 | 1 << 6 | 1)       # MEM2MEM, words, both increment
    run(core)
    assert [core.read32(SRAM + 0x200 + 4 * i) for i in range(4)] == [0x11223300 + i for i in range(4)]
    assert core.read32(dma + 0x0C) == 0 and core.read32(dma) & 0xF == 0x7            # GIF, TCIF, HTIF
    core.write32(dma + 0x04, 1)
    assert core.read32(dma) == 0


def test_f4_memory_to_memory_dma_packs_bytes_into_words():
    core = stopped("STM32F405RG")
    dma = 0x40026400
    core.write32(SRAM + 0x100, 0x44332211)
    core.write32(SRAM + 0x104, 0x88776655)
    core.write32(dma + 0x14, 8)                                  # NDTR counts the items of the source
    core.write32(dma + 0x18, SRAM + 0x100)
    core.write32(dma + 0x1C, SRAM + 0x200)
    core.write32(dma + 0x24, 0x7)                                # FIFO, full threshold
    core.write32(dma + 0x10, 2 << 13 | 1 << 10 | 1 << 9 | 2 << 6 | 1)                # words to memory, bytes from the source
    run(core)
    assert [core.read32(SRAM + 0x200), core.read32(SRAM + 0x204)] == [0x44332211, 0x88776655]
    assert core.read32(dma) & 0x30 == 0x30                       # TCIF0, HTIF0


def test_f4_dma_double_buffer_follows_the_timer():
    core = stopped("STM32F405RG")
    dma, tim1 = 0x40026400, 0x40010000
    for i in range(3):
        core.write32(SRAM + 0x100 + 4 * i, 10 + i)
        core.write32(SRAM + 0x140 + 4 * i, 20 + i)
    stream = dma + 0x10 + 5 * 0x18                               # DMA2 stream 5 channel 6: TIM1_UP
    core.write32(stream + 0x04, 3)
    core.write32(stream + 0x08, 0x40020414)                      # GPIOB ODR
    core.write32(stream + 0x0C, SRAM + 0x100)
    core.write32(stream + 0x10, SRAM + 0x140)
    core.write32(stream, 6 << 25 | 1 << 18 | 2 << 13 | 2 << 11 | 1 << 10 | 1 << 8 | 1 << 6 | 1)
    core.write32(tim1 + 0x2C, 999)
    core.write32(tim1 + 0x0C, 1 << 8)                            # UDE
    core.write32(tim1, 1)
    seen = []
    for _ in range(9):
        run(core, cycles=1000)
        seen.append(core.read32(0x40020414))
    assert seen == [10, 11, 12, 20, 21, 22, 10, 11, 12]
    assert core.read32(stream) & 1 << 19                         # CT: the second round was the last to end


def test_encoder_mode_counts_both_ways():
    core = stopped()
    tim2 = 0x40000000
    core.write32(tim2 + 0x18, 0x0101)                            # TI1 and TI2 as inputs
    core.write32(tim2 + 0x08, 3)
    core.write32(tim2 + 0x2C, 999)
    core.write32(tim2, 1)
    forward = [1, 3, 2, 0]                                       # PA0 leads PA1
    for level in forward * 3:
        core.set_port_input("GPIOA", level)
        run(core, cycles=50)
    assert core.read32(tim2 + 0x24) == 12 and not core.read32(tim2) & 0x10
    for level in [2, 3, 1, 0] * 4:
        core.set_port_input("GPIOA", level)
        run(core, cycles=50)
    assert core.read32(tim2 + 0x24) == 1000 - 4 and core.read32(tim2) & 0x10


def test_input_capture_and_pwm_input_reset():
    core = stopped()
    tim2 = 0x40000000
    core.write32(tim2 + 0x18, 0x0201)                            # IC1 from TI1, IC2 from TI1
    core.write32(tim2 + 0x20, 1 | 1 << 4 | 1 << 5)               # CC1 rising, CC2 falling
    core.write32(tim2 + 0x08, 5 << 4 | 4)                        # reset on TI1FP1
    core.write32(tim2 + 0x28, 7)                                 # 1 MHz
    core.write32(tim2 + 0x14, 1)
    core.write32(tim2, 1)
    run(core, cycles=100)
    for _ in range(3):                                           # 300 us high, 700 us low
        core.set_port_input("GPIOA", 1)
        run(core, 300e-6)
        core.set_port_input("GPIOA", 0)
        run(core, 700e-6)
    core.set_port_input("GPIOA", 1)
    run(core)
    assert core.read32(tim2 + 0x34) == pytest.approx(1000, abs=1)
    assert core.read32(tim2 + 0x38) == pytest.approx(300, abs=1)


def test_tim1_complementary_output_is_the_opposite():
    core = stopped()
    gpioa, gpiob, tim1 = 0x40010800, 0x40010C00, 0x40012C00
    core.write32(gpioa + 4, 0x4444444B)                          # PA8 alternate push-pull
    core.write32(gpiob + 4, 0x44B44444)                          # PB13
    core.write32(tim1 + 0x2C, 999)
    core.write32(tim1 + 0x34, 250)
    core.write32(tim1 + 0x18, 0x60)                              # PWM mode 1
    core.write32(tim1 + 0x20, 0x5)                               # CC1E, CC1NE
    core.write32(tim1 + 0x44, 1 << 15)                           # MOE
    core.write32(tim1, 1)
    seen = []
    for _ in range(8):
        run(core, cycles=250)
        seen.append((core.pin_drive("GPIOA", 8)[0], core.pin_drive("GPIOB", 13)[0]))
    assert set(seen) == {(1, 0), (0, 1)} and seen.count((1, 0)) == 2
    core.write32(tim1 + 0x44, 0)
    assert core.pin_drive("GPIOB", 13)[0] != 1


def test_injected_channels_and_the_analog_watchdog():
    core = stopped()
    adc = 0x40012400
    core.adc_inputs.update({1: 1.0, 2: 2.0})
    core.write32(adc + 0x38, 1 << 20 | 1 << 10 | 2 << 15)        # two: channel 1, then channel 2
    core.write32(adc + 0x24, 2000)                               # HTR
    core.write32(adc + 0x28, 0)
    core.write32(adc + 0x04, 1 << 22 | 1 << 8)                   # JAWDEN on all, SCAN
    core.write32(adc + 0x08, 1)
    core.write32(adc + 0x08, 1 | 1 << 15 | 7 << 12 | 1 << 21)    # JSWSTART
    run(core, 1e-3)
    counts = [round(v / 3.3 * 4095) for v in (1.0, 2.0)]
    assert [core.read32(adc + 0x3C), core.read32(adc + 0x40)] == counts
    assert core.read32(adc) & 5 == 5                             # JEOC, and AWD for the second


def test_idle_waits_longer_for_frames_of_another_controller():
    """Such a frame is handed over when it has ended, so the next one of an unbroken stream is a frame behind."""
    b = Bench()
    b.supply(3.3)
    mcu = b.part(K.STM32F103, {"VDD": "VCC", "VSS": "GND"}, chip="STM32F103C8", clock_hz="8meg")
    with b.session(only_connected=True) as s:
        live = s.cores[mcu]
        core = live.cpu
        core.write32(0x40021018, 1 << 14 | 1 << 2)
        core.write32(0x40013808, 69)                                # 115200 baud
        core.write32(0x4001380C, 0x2004)
        frame = 10 * 69
        for value in (0x41, 0x42, 0x43):
            live.arrived("PA10", value)
            core._run_usart("USART1", core.usarts["USART1"])
            assert core.read32(0x40013804) == value
            core.cycles += frame + 40
            assert not core.read32(0x40013800) & 0x10
        core.cycles += 2 * frame
        assert core.read32(0x40013800) & 0x10


@pytest.mark.parametrize(("ccer", "high"), [(0x4, 1), (0x5, 0), (0xC, 0), (0xD, 1)])
def test_a_complementary_output_alone_follows_the_reference(ccer, high):
    """RM0368 12.3.11: CH1N is complemented only while CH1 is on, too; CC1NP inverts it."""
    core = stopped("STM32F405RG", 16e6)
    for offset, value in ((0x2C, 999), (0x34, 500), (0x18, 0x60), (0x44, 0x8000), (0x20, ccer), (0x00, 1)):
        core.write32(0x40010000 + offset, value)
    assert core.timers["TIM1"].cnt < 500 and core.timers["TIM1"].pwm_level(4) == high


def test_gated_mode_flags_the_start_and_the_stop():
    core = stopped("STM32F405RG", 16e6)
    tim3 = 0x40000400
    for offset, value in ((0x2C, 0xFFFF), (0x18, 1), (0x08, 0x55), (0x00, 1)):          # gated by TI1
        core.write32(tim3 + offset, value)
    timer = core.timers["TIM3"]
    for level in (1, 0):
        core.write32(tim3 + 0x10, 0)
        timer.input(0, level, core.cycles)
        assert core.read32(tim3 + 0x10) & 0x40, level
    core.write32(tim3, 0)
    core.write32(tim3 + 0x10, 0)
    timer.input(0, 1, core.cycles)                  # the counter is off and does not start
    assert not core.read32(tim3 + 0x10) & 0x40


def test_the_early_warning_of_the_window_watchdog_needs_no_interrupt():
    core = stopped("STM32F405RG", 16e6)
    core.write32(0x40002C04, 0x7F)
    core.write32(0x40002C00, 0x80 | 0x42)
    run(core, cycles=4096)
    assert core.read32(0x40002C08) == 0
    run(core, cycles=4200)
    assert core.read32(0x40002C00) & 0x7F == 0x40 and core.read32(0x40002C08) == 1
    core.write32(0x40002C08, 0)
    run(core, cycles=100)
    assert core.read32(0x40002C08) == 0             # once for each time that the counter comes by
    core.write32(0x40002C00, 0x80 | 0x42)
    run(core, cycles=8400)
    assert core.read32(0x40002C08) == 1


@pytest.mark.parametrize(("name", "channels", "divider"), [("STM32F405RG", (16,), 2), ("STM32F401CC", (16, 18), 4), ("STM32F411CE", (18,), 4)])
def test_temperature_and_battery_channels(name, channels, divider):
    core = stopped(name, 16e6)
    adc, common = core.serial["ADC1"], 0x40012304
    sensor = round(0.76 / core.vref * 4095)
    core.write32(common, 1 << 23)
    assert all(abs(adc.value(channel) - sensor) < 2 for channel in channels)
    for both in (1 << 22, 3 << 22):                 # the battery wins
        core.write32(common, both)
        assert adc.value(18) == round(4095 / divider)
    core.write32(common, 0)
    assert adc.value(16) == adc.value(18) == 0


@pytest.mark.parametrize("name", ["STM32F103C8", "STM32F401CC"])
def test_left_aligned_injected_results_leave_room_for_the_sign(name):
    core = stopped(name)
    adc = core.serial["ADC1"]
    adc.cr2, core.adc_inputs[0] = 0x801, core.vref
    adc._finish_injected()
    assert adc.injected[0] == 0x7FF8
    core.adc_inputs[0], adc.regs[0x14] = 0.0, 1     # one below zero
    adc._finish_injected()
    assert adc.injected[0] == 0xFFF8


@pytest.mark.parametrize(("name", "request_of"), [
    ("STM32F405RG", {}), ("STM32F401CC", {("DMA1", 1, 1): "I2C3_RX", ("DMA1", 5, 6): "I2C3_TX"}),
    ("STM32F411CE", {("DMA1", 1, 1): "I2C3_RX", ("DMA1", 5, 6): "I2C3_TX", ("DMA2", 2, 2): "SPI1_TX"})])
def test_requests_that_only_the_later_chips_have(name, request_of):
    core = stopped(name, 16e6)
    for unit, stream, channel in (("DMA1", 1, 1), ("DMA1", 5, 6), ("DMA2", 2, 2)):
        part = type("Stream", (), {"cr": channel << 25})()
        wanted = request_of.get((unit, stream, channel))
        assert core.serial[unit].requests(stream, part) == ((wanted,) if wanted else ())
    assert core.read32(0x40007000) == (0x4000 if name.startswith("STM32F405") else 0x8000)


def test_a_compare_pulse_starts_the_converter():
    """MMS = 011: the trigger output is a pulse whenever CC1IF is set."""
    core = stopped("STM32F405RG", 16e6)
    adc, tim3 = core.serial["ADC1"], 0x40000400
    core.write32(0x40012008, 1 | 1 << 28 | 8 << 24)                         # ADON, rising edge, TIM3_TRGO
    for offset, value in ((0x04, 3 << 4), (0x2C, 9999), (0x34, 5000), (0x00, 1)):
        core.write32(tim3 + offset, value)
    run(core, cycles=4900)
    assert not adc.sr & 0x10
    run(core, cycles=300)
    assert adc.sr & 0x10
