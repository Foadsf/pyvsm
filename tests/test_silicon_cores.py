"""Cortex-M and MSP430 cores: QEMU reference run, arithmetic oracles, peripherals and error behaviour."""
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

from pyvsm.silicon import CortexMCore, CortexMFault, MSP430Core
from pyvsm.silicon import thumb_decode
from pyvsm.silicon.arm_cortex_m import GPIOA_BASE, RCC_BASE, SYSTICK_BASE, TIM2_BASE, USART1_BASE
from pyvsm.silicon.msp430_core import MSP430Error

ARM = Path(__file__).parent / "fixtures" / "arm"


def run_selftest():
    core = CortexMCore(strict_clock_gate=False)
    core.load_file(ARM / "selftest.elf")
    while b"done" not in core.uart_tx and b"fault" not in core.uart_tx and core.cycles < 2_000_000:
        core.run_until(core.cycles + 20_000)
    return core.uart_tx.decode().split()


def test_compiled_firmware_prints_what_qemu_printed():
    """selftest.expected was recorded with qemu-system-arm (netduinoplus2); see fixtures/arm/build.py."""
    assert run_selftest() == (ARM / "selftest.expected").read_text().split()


def test_reference_run_detects_a_single_wrong_instruction(monkeypatch):
    reverse = dict(thumb_decode._REVERSE)
    reverse[3] = lambda v: v & 0xFFFF           # REVSH without the swap
    monkeypatch.setattr(thumb_decode, "_REVERSE", reverse)
    monkeypatch.setattr(CortexMCore, "native", False)   # the compiled library has its own, see test_native.py
    assert run_selftest() != (ARM / "selftest.expected").read_text().split()


def arm(code: list[int], **kwargs) -> CortexMCore:
    core = CortexMCore(strict_clock_gate=False, **kwargs)
    core.load_vector_and_code(struct.pack(f"<{len(code)}H", *code))
    return core


def test_unsupported_instructions_and_bad_accesses_raise_with_the_address():
    with pytest.raises(CortexMFault, match=r"floating point.*0x08000040"):
        arm([0xEE30, 0x0A01]).run_cycles(5)     # VADD.F32
    with pytest.raises(CortexMFault, match="0x08000040"):
        arm([0xDE00]).run_cycles(5)             # permanently undefined
    with pytest.raises(CortexMFault, match="BusFault"):
        CortexMCore().read32(0x60000000)


def test_unclocked_peripheral_ignores_writes_and_warns_like_a_real_part():
    core = CortexMCore(strict_clock_gate=False)
    core.write32(GPIOA_BASE + 0x14, 0xFF)
    assert core.gpio["GPIOA"].odr == 0 and "GPIOA" in core.warnings[0]
    core.write32(RCC_BASE + 0x30, 1)
    core.write32(GPIOA_BASE + 0x14, 0xFF)
    assert core.gpio["GPIOA"].odr == 0xFF


def test_timer_pwm_reaches_the_pin_with_the_programmed_duty():
    core = arm([0xE7FE])                        # B .
    for reg, value in ((RCC_BASE + 0x30, 1), (RCC_BASE + 0x40, 1), (GPIOA_BASE, 2), (GPIOA_BASE + 0x20, 1),
                       (TIM2_BASE + 0x28, 3), (TIM2_BASE + 0x2C, 99), (TIM2_BASE + 0x34, 25), (TIM2_BASE + 0x18, 0x60),
                       (TIM2_BASE + 0x20, 1), (TIM2_BASE + 0x14, 1), (TIM2_BASE, 1)):
        core.write32(reg, value)
    core.pin_events.clear()
    edges = []
    while core.cycles < 4000:
        core.run_until(core.cycles + 1)
        level = core.pin_drive("GPIOA", 0)[0]
        if not edges or edges[-1][1] != level:
            edges.append((core.cycles, level))
    rises, falls = [t for t, v in edges if v][1:5], [t for t, v in edges if not v]
    assert all(abs(b - a - 400) <= 4 for a, b in zip(rises, rises[1:]))
    assert abs(next(t for t in falls if t > rises[0]) - rises[0] - 100) <= 4


def test_usart_frame_has_real_bit_timing():
    core = arm([0xE7FE])
    core.write32(RCC_BASE + 0x44, 1 << 4)
    core.write32(USART1_BASE + 8, 139)          # 16 MHz / 115200
    core.write32(USART1_BASE + 12, 0x2008)
    core.pin_events.clear()
    core.write32(USART1_BASE + 4, 0x55)
    core.run_until(2000)
    times = [t for t, name, _ in core.pin_events if name == "USART1"]
    assert [b - a for a, b in zip(times, times[1:])] == [139] * 9
    assert core.read32(USART1_BASE) & 0xC0 == 0xC0


# ---------------------------------------------------------------------------- MSP430
def msp(*words, **registers) -> MSP430Core:
    core = MSP430Core()
    core.load_code(struct.pack(f"<{len(words)}H", *words))
    for name, value in registers.items():
        core.regs[int(name[1:])] = value
    return core


@pytest.mark.parametrize("opcode,byte", [(o, b) for o in (5, 6, 7, 8, 9) for b in (0, 1)])
def test_msp430_add_sub_flags_match_arithmetic(opcode, byte):
    bits = 8 if byte else 16
    top, half = (1 << bits) - 1, 1 << bits - 1
    signed = lambda v: v - 2 * half if v & half else v
    values = [0, 1, 2, half - 1, half, half + 1, top - 1, top, 0x5A & top, 0xA5C3 & top]
    core = msp(opcode << 12 | 0x0405 | byte << 6)
    for dst in values:
        for src in values:
            for carry in (0, 1):
                core.regs[0], core.regs[2], core.regs[4], core.regs[5] = 0xC000, carry, src, dst
                core.step()
                extra = {5: 0, 6: carry, 7: carry - 1, 8: 0, 9: 0}[opcode]
                sign = 1 if opcode < 7 else -1
                exact, exact_signed = dst + sign * src + extra, signed(dst) + sign * signed(src) + extra
                sr, result = core.regs[2], exact & top
                assert core.regs[5] == (dst if opcode == 9 else result)
                assert bool(sr & 1) == (exact > top if sign > 0 else exact >= 0)
                assert (bool(sr & 2), bool(sr & 4)) == (result == 0, bool(result & half))
                assert bool(sr & 0x100) == (not -half <= exact_signed < half)


def test_msp430_decimal_shift_swap_and_sign_extension():
    core = msp(0xA405, r4=0x0999, r5=0x0002)            # DADD R4,R5
    core.step()
    assert core.regs[5] == 0x1001
    core = msp(0x1005, 0x1105, 0x1085, 0x1185, r5=0x8003)
    core.regs[2] = 1
    core.step()
    assert (core.regs[5], core.regs[2] & 1) == (0xC001, 1)          # RRC
    core.step()
    assert (core.regs[5], core.regs[2] & 1) == (0xE000, 1)          # RRA
    core.step()
    assert core.regs[5] == 0x00E0                                   # SWPB
    core.step()
    assert core.regs[5] == 0xFFE0                                   # SXT


def test_msp430_timer_interrupt_wakes_low_power_mode_with_exact_period():
    """CCR0 = 999 in up mode from SMCLK toggles P1.0 every 1000 cycles while the CPU sleeps in LPM0."""
    main = struct.pack("<13H", 0x40B2, 0x5A80, 0x0120, 0xD3D2, 0x0022, 0x40B2, 0x0010, 0x0162, 0x40B2, 999, 0x0172, 0x40B2, 0x0210) \
        + struct.pack("<3H", 0x0160, 0xD032, 0x0018)
    core = MSP430Core()
    core.load_code(main + struct.pack("<H", 0x3FFF))
    core.mem[0xD000:0xD006] = struct.pack("<3H", 0xE3D2, 0x0021, 0x1300)        # XOR.B #1,&P1OUT ; RETI
    core.mem[0xFFF2:0xFFF4] = struct.pack("<H", 0xD000)
    core.run_until(20_000)
    times = [t for t, port, _ in core.pin_events if port == "P1"][1:]
    assert len(times) >= 18 and {b - a for a, b in zip(times, times[1:])} == {1000}
    assert core.watchdog_resets == 0


def test_msp430_watchdog_resets_firmware_that_does_not_stop_it():
    core = msp(0x3FFF)
    core.run_until(100_000)
    assert core.watchdog_resets == 3


def test_msp430_illegal_instruction_raises():
    with pytest.raises(MSP430Error, match="0xC000"):
        msp(0x0000).step()


@pytest.mark.parametrize("step", [1, 7, 1000])
def test_a_new_prescaler_counts_from_the_overflow_on(step):
    """However often somebody looks at the timer."""
    core = CortexMCore(strict_clock_gate=False)
    core.load_vector_and_code(b"\xFE\xE7")
    core.write32(RCC_BASE + 0x40, 1)
    for offset, value in ((0x2C, 99), (0x28, 9), (0x00, 1)):
        core.write32(TIM2_BASE + offset, value)
    while core.cycles < 1100:                           # 100 cycles, then 10 cycles per count
        core.run_until(min(core.cycles + step, 1100))
        core.tim2
    assert core.tim2["CNT"] == 0 and core.tim2["SR"] & 1
    core.run_until(1155)
    assert core.tim2["CNT"] == 5


@pytest.mark.parametrize("step", [1, 5, 4000])
def test_systick_on_the_eighth_of_the_clock(step):
    core = CortexMCore()
    core.load_vector_and_code(b"\xFE\xE7")
    for offset, value in ((4, 99), (8, 0), (0, 1)):
        core.write32(SYSTICK_BASE + offset, value)
    while core.cycles < 4000:
        core.run_until(min(core.cycles + step, 4000))
        assert core.read32(SYSTICK_BASE + 8) < 100
    core.run_until(4000 + 8 * 30)
    assert core.read32(SYSTICK_BASE + 8) == 70          # 500 counts are five periods


def test_msp430_i2c_goes_on_after_a_missing_acknowledge():
    """A start condition clears UCNACKIFG: firmware polls an EEPROM that is busy, or tries the next address."""
    sent = []

    class Bus:
        def written(self, value, cycle):
            sent.append(value)
            return value >> 1 != 0x22

    core = MSP430Core()
    core.load_code(b"\xB2\x40\x80\x5A\x20\x01\xFF\x3F")                    # stop the watchdog, JMP $
    core.link = SimpleNamespace(i2c=lambda scl, sda, bus=Bus(): bus, level=lambda name: 1, moved=lambda *a: None, poll=lambda now: 1 << 62)
    core.run_until(100)
    for address, value in ((0x26, 0xC0), (0x41, 0xC0), (0x69, 0x81), (0x68, 0x0F), (0x69, 0x80), (0x6A, 10)):
        core.write8(address, value)                                       # P1.6 and P1.7 as SCL and SDA, I2C master
    flags = []
    for address in (0x22, 0x50):
        core.write8(0x11A, address)
        core.write8(0x69, 0x92)                                           # transmitter, start
        core.write8(0x6F, 0xAB)
        core.run_until(core.cycles + 2000)
        flags.append(core.read8(0x6D) >> 3 & 1)
        core.write8(0x69, 0x94)                                           # stop
        core.run_until(core.cycles + 2000)
    assert sent == [0x44, 0xA0, 0xAB] and flags == [1, 0]
