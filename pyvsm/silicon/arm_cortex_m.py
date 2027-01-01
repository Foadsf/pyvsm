"""Clean-room ARM Cortex-M4 core (ARMv7E-M with single precision floating point) with STM32F4 peripherals.

CPU: Thumb-16 and Thumb-32 instructions, IT blocks, DSP extension and FPU (`thumb_fpu.py`),
exceptions with priorities and nesting (NMI/HardFault/SVCall/PendSV/SysTick/IRQ), MSP/PSP,
PRIMASK/BASEPRI, bit banding. An instruction the core does not implement, and floating point
before the firmware has enabled the unit, raises `CortexMFault` with its address. Nothing is
skipped silently.

Peripherals: RCC with clock gating and the APB prescalers, GPIOA-E, EXTI with SYSCFG
(`stm32_exti.py`), USART1/2 with real bit timing on TX, TIM2-TIM5 with update/compare interrupts
and PWM outputs, ADC1 with channel selection, I2C1 and SPI1 as controllers (`stm32_serial.py`),
SysTick, NVIC. DMA and the further units of the STM32 parts are in `stm32_core.py`.

Code that runs often becomes Python functions (`thumb_translate.py`) with the same results. With the compiled
library of `native/` most instructions run in C instead, again with the same results.

`clock_hz` is the SYSCLK the firmware configures (16 MHz HSI after reset); the PLL itself is
not simulated. Pin changes are recorded with the CPU cycle at which they occur.
"""

from __future__ import annotations

from array import array
from collections import deque
from pathlib import Path
import shutil
import struct
import subprocess

from .block_translate import LOOK, Translator
from .native import cortex as accelerated
from .stm32_exti import _Exti, _Mux
from .stm32_serial import I2cUnit, SpiUnit
from .thumb_fpu import FloatingPoint
from .thumb_translate import ThumbGenerator

RCC_BASE = 0x40023800
GPIOA_BASE, GPIOB_BASE, GPIOC_BASE, GPIOD_BASE = 0x40020000, 0x40020400, 0x40020800, 0x40020C00
TIM2_BASE, USART1_BASE, USART2_BASE, ADC1_BASE = 0x40000000, 0x40011000, 0x40004400, 0x40012000
SYSTICK_BASE = 0xE000E010
FLASH_BASE, SRAM_BASE = 0x08000000, 0x20000000

_M = 0xFFFFFFFF
_NEVER = 1 << 62
_FRAME = struct.Struct("<8I")
_PORTS = ("GPIOA", "GPIOB", "GPIOC", "GPIOD", "GPIOE")
# IRQ number, (RCC register, bit)
_TIMERS = {"TIM2": (28, 0), "TIM3": (29, 1), "TIM4": (30, 2), "TIM5": (50, 3)}
_USARTS = {"USART1": (USART1_BASE, 37, "apb2", 4), "USART2": (USART2_BASE, 38, "apb1", 17)}
_SERIAL = {"I2C1": (0x40005400, 0x40, 21), "SPI1": (0x40013000, 0x44, 12), "SYSCFG": (0x40013800, 0x44, 14),
           "EXTI": (0x40013C00, -1, 0)}         # base, RCC register, bit; -1: always clocked
_APB2 = frozenset(("TIM1", "USART1", "USART6", "SPI1", "ADC1", "ADC2"))         # the others here are on APB1
_ADC_IRQ = 18
# Kilobyte of the address space: name, attribute with the units of its kind, RCC register, bit
_BLOCKS = {0x40020000 + 0x400 * i >> 10: (name, "gpio", 0x30, i) for i, name in enumerate(_PORTS)} | \
    {0x40000000 + 0x400 * i >> 10: (name, "timers", 0x40, bit) for i, (name, (_, bit)) in enumerate(_TIMERS.items())} | \
    {base >> 10: (name, "usarts", 0x44 if bus == "apb2" else 0x40, bit) for name, (base, _, bus, bit) in _USARTS.items()} | \
    {base >> 10: (name, "serial", register, bit) for name, (base, register, bit) in _SERIAL.items()} | {ADC1_BASE >> 10: ("ADC1", "", 0x44, 8)}
# Timer channel -> pin and alternate function (STM32F407 datasheet, table 9), limited to PA/PB.
_PWM_PINS = {("TIM2", 0): (("GPIOA", 0, 1), ("GPIOA", 5, 1), ("GPIOA", 15, 1)), ("TIM2", 1): (("GPIOA", 1, 1), ("GPIOB", 3, 1)),
             ("TIM2", 2): (("GPIOA", 2, 1), ("GPIOB", 10, 1)), ("TIM2", 3): (("GPIOA", 3, 1), ("GPIOB", 11, 1)),
             ("TIM3", 0): (("GPIOA", 6, 2), ("GPIOB", 4, 2)), ("TIM3", 1): (("GPIOA", 7, 2), ("GPIOB", 5, 2)),
             ("TIM3", 2): (("GPIOB", 0, 2),), ("TIM3", 3): (("GPIOB", 1, 2),),
             ("TIM4", 0): (("GPIOB", 6, 2),), ("TIM4", 1): (("GPIOB", 7, 2),), ("TIM4", 2): (("GPIOB", 8, 2),),
             ("TIM4", 3): (("GPIOB", 9, 2),),
             ("TIM5", 0): (("GPIOA", 0, 2),), ("TIM5", 1): (("GPIOA", 1, 2),), ("TIM5", 2): (("GPIOA", 2, 2),),
             ("TIM5", 3): (("GPIOA", 3, 2),)}
_TX_PINS = {"USART1": (("GPIOA", 9, 7), ("GPIOB", 6, 7)), "USART2": (("GPIOA", 2, 7), ("GPIOD", 5, 7))}


class CortexMFault(RuntimeError):
    """An access or instruction the real part would fault on, or one this model does not have."""


class _SyncNeeded(Exception):
    """Internal: an input read must wait for the circuit."""


class GPIOPort:
    IDR = 0x10

    def __init__(self) -> None:
        self.ext_in = 0
        self.reset()

    def reset(self) -> None:
        self.moder = self.odr = self.pupdr = self.otyper = self.ospeedr = 0
        self.afr = [0, 0]
        self.alt = 0            # levels of pins driven by a peripheral

    @property
    def idr(self) -> int:
        return self.read(0x10)

    def mode_mask(self, mode: int) -> int:
        return sum(1 << i for i in range(16) if self.moder >> 2 * i & 3 == mode)

    def read(self, offset: int) -> int:
        if offset == 0x10:
            out = self.mode_mask(1)
            pulled = sum(1 << i for i in range(16) if self.otyper >> i & 1 and self.odr >> i & 1) & out
            driven = out & ~pulled
            return self.odr & driven | self.ext_in & ~driven & 0xFFFF
        return {0x00: self.moder, 0x04: self.otyper, 0x08: self.ospeedr, 0x0C: self.pupdr, 0x14: self.odr,
                0x20: self.afr[0], 0x24: self.afr[1]}.get(offset, 0)

    def write(self, offset: int, val: int) -> None:
        if offset == 0x00:
            self.moder = val
        elif offset == 0x04:
            self.otyper = val & 0xFFFF
        elif offset == 0x08:
            self.ospeedr = val
        elif offset == 0x0C:
            self.pupdr = val
        elif offset == 0x14:
            self.odr = val & 0xFFFF
        elif offset == 0x18:    # BSRR: set has priority over reset
            self.odr = self.odr & ~(val >> 16) | val & 0xFFFF
        elif offset in (0x20, 0x24):
            self.afr[offset == 0x24] = val
        elif offset == 0x28:    # BRR of the F0/F3 families
            self.odr &= ~val & 0xFFFF


class _Timer:
    """General purpose up-counting timer, advanced lazily from the CPU cycle counter.

    `slow` is the CPU cycles per timer clock, which the prescaler of its APB decides."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.cr1 = self.dier = self.sr = self.ccer = self.cnt = self.psc = 0
        self.slow, self._psc = 1, 0         # `_psc + 1` is the CPU cycles of a count
        self.arr = self._arr = 0xFFFFFFFF
        self.ccmr, self.ccr, self._ccr = [0, 0], [0] * 4, [0] * 4
        self.sync = self.rest = 0
        self.polled = False         # the program reads the flags, so their changes are events
        self.other: dict[int, int] = {}

    def set_slow(self, slow: int) -> None:
        self._psc = (self._psc + 1) // self.slow * slow - 1
        self.slow = slow

    def advance(self, cycle: int) -> None:
        elapsed, self.sync = cycle - self.sync, cycle
        if not self.cr1 & 1 or elapsed <= 0:
            return
        ticks, self.rest = divmod(self.rest + elapsed, self._psc + 1)
        while ticks > 0:
            left = self._arr + 1 - self.cnt if self.cnt <= self._arr else 1
            step = min(ticks, left)
            for ch in range(4):
                if self.cnt < self._ccr[ch] <= self.cnt + step - (step == left):
                    self.sr |= 2 << ch
            self.cnt += step
            ticks -= step
            if step == left:
                clocks = ticks * (self._psc + 1) + self.rest
                self.update()
                if self._arr == 0 or not self.cr1 & 1:
                    break
                ticks, self.rest = divmod(clocks, self._psc + 1)        # a new prescaler counts from here

    def update(self, forced: bool = False) -> None:
        self.cnt = 0
        self._psc, self._arr, self._ccr = (self.psc + 1) * self.slow - 1, self.arr, list(self.ccr)
        if not self.cr1 & 2 and not (forced and self.cr1 & 4):
            self.sr |= 1
        if self.cr1 & 8 and not forced:     # one-pulse mode
            self.cr1 &= ~1

    def next_event(self, cycle: int, pwm: bool) -> int:
        """Cycle of the next overflow or compare that is visible outside of the registers."""
        pwm = pwm or self.polled
        if not self.cr1 & 1 or not (self.dier & 0x1F or pwm):
            return _NEVER
        targets = [self._arr + 1]
        for ch in range(4):
            if self._ccr[ch] > self.cnt and (pwm or self.dier >> ch + 1 & 1):
                targets.append(self._ccr[ch])
        ticks = max(1, min(targets) - self.cnt)
        return cycle + ticks * (self._psc + 1) - self.rest

    def output_on(self, ch: int) -> int:
        return self.ccer >> 4 * ch & 1

    def pwm_level(self, ch: int) -> int | None:
        """Output level of a channel, None while its output is off."""
        if not self.ccer >> 4 * ch & 1:
            return None
        mode = self.ccmr[ch >> 1] >> (8 * (ch & 1) + 4) & 7
        if mode in (6, 7):
            active = self.cnt < self._ccr[ch]
            active = active if mode == 6 else not active
        elif mode in (4, 5):
            active = mode == 5
        else:
            return None
        return int(active) ^ (self.ccer >> 4 * ch + 1 & 1)

    def read(self, off: int) -> int:
        if 0x34 <= off <= 0x40:
            return self.ccr[(off - 0x34) >> 2]
        return {0x00: self.cr1, 0x0C: self.dier, 0x10: self.sr, 0x18: self.ccmr[0], 0x1C: self.ccmr[1],
                0x20: self.ccer, 0x24: self.cnt, 0x28: self.psc, 0x2C: self.arr}.get(off, self.other.get(off, 0))

    def write(self, off: int, val: int) -> None:
        if off == 0x00:
            self.cr1 = val & 0x3FF
        elif off == 0x0C:
            self.dier = val & 0xFFFF
        elif off == 0x10:
            self.sr &= val
        elif off == 0x14:
            if val & 1:
                self.rest = 0
                self.update(forced=True)
            self.sr |= val & 0x1E
        elif off in (0x18, 0x1C):
            self.ccmr[off == 0x1C] = val
        elif off == 0x20:
            self.ccer = val
        elif off == 0x24:
            self.cnt = val
        elif off == 0x28:
            self.psc = val & 0xFFFF
        elif off == 0x2C:
            self.arr = val
            if not self.cr1 & 0x80:
                self._arr = val
        elif 0x34 <= off <= 0x40:
            ch = (off - 0x34) >> 2
            self.ccr[ch] = val
            if not self.ccmr[ch >> 1] >> (8 * (ch & 1) + 3) & 1:
                self._ccr[ch] = val
        else:
            self.other[off] = val


class _Usart:
    apb = 1

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.cr1 = self.cr2 = self.cr3 = self.brr = 0
        self.txe, self.tc, self.rxne, self.wrong, self.dr = True, True, False, False, 0
        self.shift_end = _NEVER
        self.holding: int | None = None
        self.level = 1
        self.edges: deque[tuple[int, int]] = deque()
        self.rx: deque[int] = deque()
        self.rx_due = _NEVER
        self.idle, self.idle_due = False, _NEVER        # the line has been quiet for a frame after a byte
        self.idle_read = self.late = False

    def status(self) -> int:
        return self.txe << 7 | self.tc << 6 | self.rxne << 5 | self.idle << 4 | self.wrong

    def frame_bits(self) -> int:
        return 2 + self.data_bits() + (self.cr2 >> 13 & 1)

    def data_bits(self) -> int:
        """Between start and stop; with PCE the last one is the parity."""
        return 8 + (self.cr1 >> 12 & 1)

    def parity_error(self, value: int) -> bool:
        return bool(self.cr1 & 0x400) and value.bit_count() & 1 != self.cr1 >> 9 & 1


class CortexMCore(Translator):
    """ARMv7E-M core. Instructions are decoded once per address into closures."""
    generator, PC = ThumbGenerator, 15
    native = True               # use the compiled library where there is one
    _context = None             # its view of this core
    # What differs between the chips; `stm32_core.py` has the others
    m3 = False                  # Cortex-M3: neither FPU nor DSP extension
    cpuid = 0x410FC241
    ccm_size = 64 << 10
    rcc_base, rcc_reset = RCC_BASE, {0x00: 0x83, 0x04: 0x24003010, -1: 1}
    CFGR, MUX = 0x08, "SYSCFG"  # the RCC register with the bus prescalers; the unit that selects the ports of EXTI
    units_map = _BLOCKS
    usart_irqs = {name: irq for name, (_, irq, _, _) in _USARTS.items()}
    timer_irqs = {name: (irq, irq) for name, (irq, _) in _TIMERS.items()}        # update, compare
    pwm_pins, tx_pins = _PWM_PINS, _TX_PINS
    outputs = frozenset(0x40020000 + 0x400 * i + off for i in range(len(_PORTS)) for off in (0x14, 0x18))

    def __init__(self, variant: str = "STM32F407VG", clock_hz: float = 16e6, strict_clock_gate: bool = True,
                 flash_size: int = 1 << 20, sram_size: int = 128 << 10) -> None:
        self.variant, self.clock_hz, self.strict_clock_gate = variant, clock_hz, strict_clock_gate
        self.link = None            # the digital nets of a live session (`pyvsm.live.wiring.Port`)
        self.flash, self.sram = bytearray(flash_size), bytearray(sram_size)
        self.ccm = bytearray(self.ccm_size)
        self.views = {name: memoryview(memory).cast(kind) if kind else memory for name, memory, kind in
                      (("m", self.sram, ""), ("h", self.sram, "H"), ("w", self.sram, "I"),
                       ("a", self.flash, ""), ("b", self.flash, "H"), ("d", self.flash, "I"))}
        self._make_units()
        self.uart_tx = bytearray()
        self.adc_volts = 0.0
        self.adc_inputs: dict[int, float] = {}
        self.vref = 3.3
        self.lockstep = False
        # Debugger: `watch(pc)` is asked before every instruction; True ends `run_until` with `stopped`.
        # The instruction at `skip` runs once without asking, so that a run leaves a breakpoint.
        # `breakpoints` does the same for a set of addresses, without asking.
        self.watch = None
        self.begin()
        self.pin_events: list[tuple[int, str, int]] = []   # cycle, port, -
        self.regs = [0] * 16
        self.singles = bytearray(128)                       # the registers of the FPU,
        self.s, self.f = (memoryview(self.singles).cast(kind) for kind in "If")     # as bit patterns and as numbers
        self.fp = FloatingPoint(self)
        self._code: dict[int, tuple] = {}
        self._code_it: dict[int, tuple] = {}
        self.reset()

    def _make_units(self) -> None:
        self.gpio = {name: GPIOPort() for name in _PORTS}
        self.timers = {name: _Timer() for name in _TIMERS}
        self.usarts = {name: _Usart() for name in _USARTS}
        for name, usart in self.usarts.items():
            usart.apb = 2 if name in _APB2 else 1
        self.serial = {"I2C1": I2cUnit(self), "SPI1": SpiUnit(self), "SYSCFG": _Mux(self), "EXTI": _Exti(self)}

    # --------------------------------------------------------------- lifecycle
    def reset(self) -> None:
        self.n = self.z = self.c = self.v = self.q = self.ge = 0
        self.singles[:] = bytes(128)
        self.fpscr, self.fpccr = 0, 0xC0000000
        self.it = self.ipsr = self.primask = self.basepri = self.faultmask = self.control = 0
        self.cycles = 0
        self.warnings: list[str] = []
        self.halted = False
        self.waiting = self._event = False
        self.rcc: dict[int, int] = dict(self.rcc_reset)
        for port in self.gpio.values():
            port.reset()
        for unit in (*self.timers.values(), *self.usarts.values(), *self.serial.values()):
            unit.reset()
        self.uart_tx.clear()
        self.pin_events.clear()
        self.adc = {0x08: 0, 0x34: 0}
        self.adc_eoc = _NEVER
        self.adc_result = 0
        self.systick = {"CTRL": 0, "LOAD": 0, "VAL": 0}
        self._systick_sync, self._systick_polled = 0, False
        self.nvic_enable, self.pending, self.active = 0, set(), []
        self.priority: dict[int, int] = {}
        self.vtor = FLASH_BASE
        self.scs: dict[int, int] = {}
        self.monitor: int | None = None
        self._dirty = True
        self._due = 0
        self.other_sp = 0
        self._code.clear()          # whether the FPU is on was asked when an instruction was decoded
        self._code_it.clear()
        self.forget()
        self.regs[:] = [0] * 16
        sp, pc = struct.unpack_from("<II", self.flash, 0)
        self.regs[13] = (sp or SRAM_BASE + len(self.sram)) & ~3
        self.regs[14] = _M
        self.regs[15] = pc & ~1 if pc else FLASH_BASE

    def load_binary(self, image: bytes, base_addr: int = FLASH_BASE) -> None:
        off = base_addr - FLASH_BASE
        if off < 0 or off + len(image) > len(self.flash):
            raise ValueError("binary image exceeds flash bounds")
        self.flash[:] = bytes(len(self.flash))
        self.flash[off:off + len(image)] = image
        self._code.clear()
        self._code_it.clear()
        self.forget()
        self.reset()

    def load_vector_and_code(self, code: bytes, sp: int = SRAM_BASE + 0x4000, entry_offset: int = 0x40) -> None:
        """Write a minimal vector table followed by Thumb code."""
        image = bytearray(entry_offset + len(code))
        struct.pack_into("<II", image, 0, sp, FLASH_BASE + entry_offset | 1)
        image[entry_offset:] = code
        self.load_binary(bytes(image))

    def load_file(self, path: str | Path) -> None:
        """Load an ELF, Intel HEX or raw binary image."""
        path = Path(path)
        data = path.read_bytes()
        if data[:4] == b"\x7fELF":
            self.load_binary(elf_flash_image(data))
        elif path.suffix.lower() in (".hex", ".ihex"):
            self.load_binary(hex_flash_image(data.decode("ascii")))
        else:
            self.load_binary(data)

    @property
    def xpsr(self) -> int:
        return (self.n << 31 | self.z << 30 | self.c << 29 | self.v << 28 | self.q << 27 | 1 << 24 | self.ge << 16
                | (self.it & 3) << 25 | (self.it >> 2) << 10 | self.ipsr)

    def _set_apsr(self, value: int) -> None:
        self.n, self.z, self.c, self.v, self.q = (value >> b & 1 for b in (31, 30, 29, 28, 27))
        self.ge = value >> 16 & 15

    @property
    def rcc_ahb1enr(self) -> int:
        return self.rcc.get(0x30, 0)

    @property
    def tim2(self) -> dict[str, int]:
        t = self.timers["TIM2"]
        t.advance(self.cycles)
        return {"CR1": t.cr1, "PSC": t.psc, "ARR": t.arr, "CNT": t.cnt, "SR": t.sr}

    # ------------------------------------------------------------------ memory
    def _region(self, addr: int, size: int):
        if SRAM_BASE <= addr <= SRAM_BASE + len(self.sram) - size:
            return self.sram, addr - SRAM_BASE
        if FLASH_BASE <= addr <= FLASH_BASE + len(self.flash) - size:
            return self.flash, addr - FLASH_BASE
        if addr <= len(self.flash) - size:                  # flash aliased at 0
            return self.flash, addr
        if 0x10000000 <= addr <= 0x10000000 + len(self.ccm) - size:
            return self.ccm, addr - 0x10000000
        return None, 0

    def read(self, addr: int, size: int) -> int:
        mem, off = self._region(addr, size)
        if mem is not None:
            return int.from_bytes(mem[off:off + size], "little")
        if 0x22000000 <= addr < 0x24000000 or 0x42000000 <= addr < 0x44000000:
            word = addr - 0x22000000 if addr < 0x24000000 else addr - 0x42000000
            base = SRAM_BASE if addr < 0x24000000 else 0x40000000
            return self.read(base + (word >> 5 & ~3), 4) >> (word >> 2 & 31) & 1
        return self._bus_read(addr & ~3) >> 8 * (addr & 3) & (1 << 8 * size) - 1

    def write(self, addr: int, value: int, size: int) -> None:
        mem, off = self._region(addr, size)
        if mem is not None:
            if mem is self.flash:
                raise CortexMFault(f"write to flash at 0x{addr:08X} (PC 0x{self.regs[15]:08X}); flash programming is not simulated")
            mem[off:off + size] = (value & (1 << 8 * size) - 1).to_bytes(size, "little")
            return
        if 0x22000000 <= addr < 0x24000000 or 0x42000000 <= addr < 0x44000000:
            word = addr - 0x22000000 if addr < 0x24000000 else addr - 0x42000000
            target = (SRAM_BASE if addr < 0x24000000 else 0x40000000) + (word >> 5 & ~3)
            bit = 1 << (word >> 2 & 31)
            old = self.read(target, 4)
            self.write(target, old | bit if value & 1 else old & ~bit, 4)
            return
        if size < 4:
            shift = 8 * (addr & 3)
            mask = (1 << 8 * size) - 1 << shift
            keep = 0 if self._write_only(addr & ~3) else self._bus_read(addr & ~3, peek=True) & ~mask
            value = keep | value << shift & mask
        self._bus_write(addr & ~3, value & _M)

    def _write_only(self, addr: int) -> bool:
        return 0x40020000 <= addr < 0x40021400 and addr & 0x3FF == 0x18 or addr == 0x40013C14       # BSRR, EXTI_PR

    def waits(self, address: int) -> bool:
        """Whether a read of this register may wait for the circuit: GPIO inputs and the ADC."""
        return address & 0xFFFF03FC == 0x40020010 or address >> 12 == 0x40012

    def selects(self, port_name: str, bit: int, function: int, unit, role: str) -> bool:
        """Whether the firmware has given this pin to a signal of a serial unit."""
        port = self.gpio[port_name]
        return port.moder >> 2 * bit & 3 == 2 and port.afr[bit >> 3] >> 4 * (bit & 7) & 15 == function

    def read32(self, addr: int) -> int:
        return self.read(addr & _M, 4)

    def write32(self, addr: int, val: int) -> None:
        self.write(addr & _M, val & _M, 4)

    # ------------------------------------------------------------- peripherals
    def _clocked(self, name: str, register: int, bit: int) -> bool:
        if self.rcc.get(register, 0) >> bit & 1:
            return True
        text = f"{name} accessed before its clock was enabled (RCC offset 0x{register:02X} bit {bit})"
        if self.strict_clock_gate:
            raise CortexMFault(f"BusFault: {text}")
        if text not in self.warnings:
            self.warnings.append(text)
        return False

    def _peripheral(self, addr: int):
        """(name, unit, offset, clocked) of an APB/AHB peripheral, or None."""
        found = self.units_map.get(addr >> 10)
        if found is None:
            return None
        name, group, register, bit = found
        return (name, getattr(self, group)[name] if group else None, addr & 0x3FF,
                self.rcc.get(register, 0) >> bit & 1 or self._clocked(name, register, bit))

    def _bus_read(self, addr: int, peek: bool = False) -> int:
        if self.rcc_base <= addr < self.rcc_base + 0x100:
            return self._rcc_read(addr - self.rcc_base)
        if addr >= 0xE0000000:
            return self._scs_read(addr)
        unit = self._peripheral(addr)
        if unit is None:
            if 0x40000000 <= addr < 0x60000000:
                return self._unmodelled(addr)
            raise CortexMFault(f"BusFault: read from 0x{addr:08X} (PC 0x{self.regs[15]:08X})")
        name, obj, off, clocked = unit
        if not clocked:
            return 0
        if isinstance(obj, GPIOPort):
            if off == obj.IDR and self.lockstep and self.pin_events and not peek:
                raise _SyncNeeded
            return obj.read(off)
        if isinstance(obj, _Timer):
            obj.advance(self.cycles)
            if obj.cr1 & 1 and not peek:
                if off == 0x24:
                    self.effects += 1                       # another value next time
                elif off in (0x00, 0x10) and not obj.polled:
                    obj.polled = self._dirty = True
            return obj.read(off)
        if isinstance(obj, _Usart):
            self._run_usart(name, obj)
            if off == 0x04 and not peek:
                obj.rxne = obj.wrong = False
                if obj.idle_read:                           # reading SR, then DR clears IDLE
                    obj.idle = obj.idle_read = False
                self._dirty = True
            elif off == 0x00 and not peek:
                obj.idle_read = obj.idle
            return {0x00: obj.status(), 0x04: obj.dr, 0x08: obj.brr, 0x0C: obj.cr1, 0x10: obj.cr2,
                    0x14: obj.cr3}.get(off, 0)
        if obj is not None:
            obj.run(self.cycles)
            if not peek and not obj.steady(off):
                self._dirty = True
            return obj.read(off, peek)
        if off == 0x00:
            return 2 if self._adc_done() else 0
        if off == 0x4C:
            if not peek:
                if self.adc_eoc != _NEVER:
                    self.effects += 1
                done, self.adc_eoc = self._adc_done(), _NEVER
                if not done and self.adc_result == 0 and not self.adc[0x08] & 1:
                    return self._convert()          # firmware without a start: the current level
            return self.adc_result
        return self.adc.get(off, 0)

    def _rcc_read(self, off: int) -> int:
        value = self.rcc.get(off, 0)
        if off == 0x00:         # oscillators are ready as soon as they are enabled
            return value | (value & 0x05050001) << 1
        if off == 0x08:         # SWS follows SW
            return value & ~0xC | (value & 3) << 2
        return value

    def _rcc_write(self, off: int, value: int) -> None:
        self.rcc[off] = value
        if off == self.CFGR:                # a timer counts at twice the clock of a divided bus
            for name, timer in self.timers.items():
                divider = self.bus_divider(2 if name in _APB2 else 1)
                timer.advance(self.cycles)
                timer.set_slow(max(1, divider // 2))

    def note(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def bus_divider(self, apb: int) -> int:
        """CPU cycles per clock of APB1 or APB2."""
        factor = self.rcc.get(0x08, 0) >> (10 if apb == 1 else 13) & 7
        return 1 if factor < 4 else 2 << factor - 4

    def _unmodelled(self, addr: int) -> int:
        text = f"peripheral register 0x{addr:08X} is not simulated (reads as written)"
        if text not in self.warnings and len(self.warnings) < 100:
            self.warnings.append(text)
        return self.scs.get(addr, 0)

    def _bus_write(self, addr: int, value: int) -> None:
        before = self._dirty
        if addr in self.outputs:
            self.effects += 1                               # an output moves no event of the peripherals
        else:
            self._dirty = True
        if self.rcc_base <= addr < self.rcc_base + 0x100:
            self._rcc_write(addr - self.rcc_base, value)
            return
        if addr >= 0xE0000000:
            self._scs_write(addr, value)
            return
        unit = self._peripheral(addr)
        if unit is None:
            if not 0x40000000 <= addr < 0x60000000:
                raise CortexMFault(f"BusFault: write to 0x{addr:08X} (PC 0x{self.regs[15]:08X})")
            self._unmodelled(addr)
            self.scs[addr] = value
            return
        name, obj, off, clocked = unit
        if not clocked:
            return
        if isinstance(obj, GPIOPort):
            before = obj.moder, obj.odr, obj.pupdr, obj.otyper, obj.afr[0], obj.afr[1]
            obj.write(off, value)
            if before != (obj.moder, obj.odr, obj.pupdr, obj.otyper, obj.afr[0], obj.afr[1]):
                self.pin_events.append((self.cycles, name, 0))
        elif isinstance(obj, _Timer):
            obj.advance(self.cycles)
            obj.write(off, value)
        elif isinstance(obj, _Usart):
            self._run_usart(name, obj)
            if off == 0x04:
                self._usart_send(obj, value & 0x1FF)
            elif off == 0x00:
                obj.tc, obj.rxne = obj.tc and bool(value & 0x40), obj.rxne and bool(value & 0x20)
            elif off in (0x08, 0x0C, 0x10, 0x14):
                setattr(obj, {0x08: "brr", 0x0C: "cr1", 0x10: "cr2", 0x14: "cr3"}[off], value)
                self._usart_rx_schedule(obj)
        elif obj is not None:
            obj.run(self.cycles)
            obj.write(off, value)
        else:
            self.adc[off] = value & ~(1 << 30) if off == 0x08 else value
            if off == 0x08 and value & 1 and value & (1 << 30 | 2):
                self.adc_result = self._convert()
                self.adc_eoc = self.cycles + 30 * 2          # 15 ADC clocks at PCLK2 / 2
            self._due = min(self._due, self.adc_eoc)        # the only event that this can move
            self._dirty = before or LOOK

    def _adc_done(self) -> bool:
        return self.cycles >= self.adc_eoc

    def _convert(self) -> int:
        if self.lockstep and self.pin_events:
            raise _SyncNeeded
        channel = self.adc.get(0x34, 0) & 31
        volts = self.adc_inputs.get(channel, self.adc_volts)
        return max(0, min(4095, round(volts / self.vref * 4095)))

    # USART -------------------------------------------------------------------
    def _bit_cycles(self, usart: _Usart) -> int:
        """CPU cycles per bit: BRR counts clocks of the bus."""
        divider = usart.brr & 0xFFFF
        if usart.cr1 & 0x8000:              # OVER8: three bits of fraction
            divider = (divider >> 4 << 3) + (divider & 7)
        return max(divider * self.bus_divider(usart.apb), 8)

    def send_uart(self, data: bytes, unit: str = "USART1") -> int:
        usart = self.usarts[unit]
        usart.rx.extend(data)
        self._usart_rx_schedule(usart)
        self._dirty = True
        return len(data)

    @property
    def uart_rx(self) -> deque:
        return self.usarts["USART1"].rx

    def _usart_rx_schedule(self, u: _Usart) -> None:
        if u.rx and u.rx_due == _NEVER and u.cr1 & 0x2004 == 0x2004:
            u.rx_due = self.cycles + u.frame_bits() * self._bit_cycles(u)

    def _usart_start(self, u: _Usart, value: int, at: int) -> None:
        bit, count, parity = self._bit_cycles(u), u.data_bits(), u.cr1 >> 10 & 1
        value &= (1 << count - parity) - 1
        self.uart_tx.append(value & 0xFF)
        if parity:
            value |= (value.bit_count() + (u.cr1 >> 9 & 1) & 1) << count - 1
        for i, level in enumerate((0, *(value >> k & 1 for k in range(count)), 1)):
            u.edges.append((at + i * bit, level))
        u.shift_end = at + u.frame_bits() * bit

    def _usart_send(self, u: _Usart, value: int) -> None:
        u.tc = False
        if not u.cr1 & 0x2008 == 0x2008:
            self.uart_tx.append(value & 0xFF)       # transmitter not enabled: visible, but no waveform
            u.tc = True
            return
        if u.shift_end == _NEVER:
            self._usart_start(u, value, self.cycles)
        else:
            u.holding, u.txe = value, False

    def _run_usart(self, name: str, u: _Usart) -> None:
        now = self.cycles
        if u.shift_end <= now:
            if u.holding is not None:
                value, at = u.holding, u.shift_end
                u.holding, u.txe = None, True
                self._usart_start(u, value, at)
            else:
                u.shift_end, u.tc = _NEVER, True
            self._dirty = True
        while u.edges and u.edges[0][0] <= now:
            at, level = u.edges.popleft()
            if level != u.level:
                u.level = level
                self.pin_events.append((at, name, level))
        if u.rx_due <= now:
            u.rx_due = _NEVER
            if u.rx and not u.rxne:
                value = u.rx.popleft()
                u.dr, u.wrong, u.rxne = value & 0x1FF, bool(value >> 9), True
                # A byte decoded from the waveform of another controller arrives late: wait a frame longer.
                u.idle_due = now + u.frame_bits() * self._bit_cycles(u) * (2 if u.late else 1)
                self._dirty = True
            if u.rx:
                u.rx_due = now + (u.frame_bits() * self._bit_cycles(u) if u.rxne and (not u.holding or u.cr3 & 0x40) else 64)
        if u.idle_due <= now:
            u.idle_due = _NEVER
            if not u.rx:
                u.idle, self._dirty = True, True

    # EXTI --------------------------------------------------------------------
    def set_port_input(self, port_name: str, value: int) -> None:
        """Levels the circuit puts on a port; edges that EXTI listens to become requests."""
        port = self.gpio[port_name]
        old = port.ext_in
        if value == old:
            return
        port.ext_in = value
        exti, mux = self.serial["EXTI"], self.serial[self.MUX]
        if not self.cycles or not exti.rtsr | exti.ftsr:
            return
        index, lines = ord(port_name[-1]) - ord("A"), 0
        for line in range(16):
            if (old ^ value) >> line & 1 and mux.source(line) == index and (exti.rtsr if value >> line & 1 else exti.ftsr) >> line & 1:
                lines |= 1 << line
        if lines:
            exti.pr |= lines
            self._dirty = True

    # System control space ------------------------------------------------------
    def _run_systick(self) -> None:
        elapsed, self._systick_sync = self.cycles - self._systick_sync, self.cycles
        st = self.systick
        if not st["CTRL"] & 1 or elapsed <= 0 or not st["LOAD"]:
            return
        if not st["CTRL"] & 4:                              # HCLK / 8
            elapsed, rest = divmod(elapsed, 8)
            self._systick_sync -= rest
            if not elapsed:
                return
        value = st["VAL"] or st["LOAD"] + 1
        if elapsed >= value:
            st["CTRL"] |= 1 << 16
            if st["CTRL"] & 2:
                self.pending.add(15)
                self._dirty = True
            rest = (elapsed - value) % (st["LOAD"] + 1)
            st["VAL"] = st["LOAD"] + 1 - rest if rest else 0
        else:
            st["VAL"] = value - elapsed

    def _scs_read(self, addr: int) -> int:
        if SYSTICK_BASE <= addr < SYSTICK_BASE + 0x10:
            self._run_systick()
            st, off = self.systick, addr - SYSTICK_BASE
            if off == 0:
                value = st["CTRL"]
                if value >> 16:
                    self.effects += 1
                if not self._systick_polled:                # its flag becomes an event
                    self._systick_polled = self._dirty = True
                st["CTRL"] &= ~(1 << 16)
                return value
            if off == 8 and st["CTRL"] & 1:
                self.effects += 1
            return {4: st["LOAD"], 8: st["VAL"]}.get(off, 0)
        off = addr - 0xE000E000
        if 0x100 <= off < 0x120 or 0x180 <= off < 0x1A0:
            return self.nvic_enable >> 8 * (off & 0x1C) & _M
        if 0x200 <= off < 0x220 or 0x280 <= off < 0x2A0:
            first = 16 + 8 * (off & 0x1C)
            return sum(1 << i for i in range(32) if first + i in self.pending)
        if 0x400 <= off < 0x4F0:
            return sum(self.priority.get(16 + off - 0x400 + i, 0) << 8 * i for i in range(4))
        if 0xD18 <= off < 0xD24:
            return sum(self.priority.get(4 + off - 0xD18 + i, 0) << 8 * i for i in range(4))
        if off == 0xD00:
            return self.cpuid
        if off == 0xD04:
            return self.ipsr | (1 << 28 if 14 in self.pending else 0) | (1 << 26 if 15 in self.pending else 0)
        if off == 0xD08:
            return self.vtor
        if addr == 0xE0001004:
            self.effects += 1
            return self.cycles & _M
        if off == 0xF34:
            return self.fpccr
        return self.scs.get(addr, 0)

    def _scs_write(self, addr: int, value: int) -> None:
        if SYSTICK_BASE <= addr < SYSTICK_BASE + 0x10:
            self._run_systick()
            st, off = self.systick, addr - SYSTICK_BASE
            if off == 0:
                st["CTRL"] = value & 7
            elif off == 4:
                st["LOAD"] = value & 0xFFFFFF
            elif off == 8:
                st["VAL"] = 0
                st["CTRL"] &= ~(1 << 16)
            return
        off = addr - 0xE000E000
        shift = 8 * (off & 0x1C)
        if 0x100 <= off < 0x120:
            self.nvic_enable |= value << shift
        elif 0x180 <= off < 0x1A0:
            self.nvic_enable &= ~(value << shift)
        elif 0x200 <= off < 0x220:
            self.pending |= {16 + shift + i for i in range(32) if value >> i & 1}
        elif 0x280 <= off < 0x2A0:
            self.pending -= {16 + shift + i for i in range(32) if value >> i & 1}
        elif 0x400 <= off < 0x4F0:
            for i in range(4):
                self.priority[16 + off - 0x400 + i] = value >> 8 * i & 0xF0
        elif 0xD18 <= off < 0xD24:
            for i in range(4):
                self.priority[4 + off - 0xD18 + i] = value >> 8 * i & 0xF0
        elif off == 0xD04:
            for bit, number in ((28, 14), (26, 15)):
                if value >> bit & 1:
                    self.pending.add(number)
                if value >> bit - 1 & 1:
                    self.pending.discard(number)
        elif off == 0xD08:
            self.vtor = value & ~0x7F
        elif off == 0xD0C and value >> 16 == 0x05FA and value & 4:
            cycles = self.cycles
            self.reset()
            self.cycles = self._systick_sync = cycles
            for timer in self.timers.values():
                timer.sync = cycles
        elif off == 0xD88 and self.m3:          # there is no coprocessor to enable
            return
        elif off == 0xF34:
            self.fpccr = value & 0xC0000000
        else:
            self.scs[addr] = value

    # ---------------------------------------------------------------- exceptions
    def _exception_priority(self, number: int) -> int:
        return {1: -3, 2: -2, 3: -1}.get(number, self.priority.get(number, 0))

    def _execution_priority(self) -> int:
        level = min(self._exception_priority(n) for n in self.active) if self.active else 256
        if self.basepri:
            level = min(level, self.basepri)
        if self.primask:
            level = min(level, 0)
        return min(level, -1) if self.faultmask else level

    ticking: tuple = ()         # names of the serial units with events or interrupts, where not all of them have

    def _refresh(self) -> None:
        """Bring the peripherals to the current cycle, collect requests, find the next event."""
        self._dirty = False
        now, due = self.cycles, self.adc_eoc
        if due <= now:                                      # the ADC has finished
            due = _NEVER
            if self.adc.get(0x04, 0) & 0x20:
                self._request(16 + _ADC_IRQ)
        st = self.systick
        if st["CTRL"] & 1:
            self._run_systick()
            if st["LOAD"] and (st["CTRL"] & 2 or self._systick_polled):
                due = min(due, self._systick_sync + (st["VAL"] or st["LOAD"] + 1) * (1 if st["CTRL"] & 4 else 8))
        for name, timer in self.timers.items():
            if not timer.cr1 & 1 and not timer.sr & timer.dier:
                continue
            timer.advance(now)
            flags = timer.sr & timer.dier & 0x1F
            if flags:
                update, compare = self.timer_irqs[name]
                if flags & 1:
                    self._request(16 + update)
                if flags & ~1:
                    self._request(16 + compare)
            if timer.cr1 & 1:
                pwm = False
                if timer.ccer & 0x1111:
                    for ch in range(4):
                        pwm |= self._drive_alternate(self.pwm_pins.get((name, ch), ()), timer.pwm_level(ch), now)
                due = min(due, timer.next_event(now, pwm))
        for name, usart in self.usarts.items():
            if usart.shift_end <= now or usart.rx_due <= now or usart.idle_due <= now or usart.edges and usart.edges[0][0] <= now:
                self._run_usart(name, usart)
            if usart.cr1 or usart.shift_end != _NEVER:
                if usart.cr1 & 0x20 and usart.rxne or usart.cr1 & 0x80 and usart.txe or usart.cr1 & 0x40 and usart.tc \
                        or usart.cr1 & 0x10 and usart.idle:
                    self._request(16 + self.usart_irqs[name])
                due = min(due, usart.shift_end, usart.rx_due, usart.idle_due, usart.edges[0][0] if usart.edges else _NEVER)
        serial = self.serial
        for name in self.ticking or serial:
            unit = serial[name]
            if unit.end <= now:
                unit.run(now)
            if unit.cr2:
                asked = unit.request()
                for number, wanted in zip(unit.irq, asked if isinstance(asked, tuple) else (asked,)):
                    if wanted:
                        self._request(16 + number)
            if unit.end < due:
                due = unit.end
        if self.link is not None:
            due = min(due, self.link.poll(now))
            exti = self.serial["EXTI"]
            if exti.pr & exti.cr2:                          # a device may have made an edge just now
                for number, wanted in zip(exti.irq, exti.request()):
                    if wanted:
                        self._request(16 + number)
        self._dirty = False
        self._due = max(due, now + 1)

    def _request(self, number: int) -> None:
        """A peripheral asks. While its handler runs that is no new request: the line is looked at again after it."""
        if number not in self.active:
            self.pending.add(number)

    def _drive_alternate(self, pins, level: int | None, at: int) -> bool:
        used = False
        for port_name, bit, function in pins:
            port = self.gpio[port_name]
            if port.moder >> 2 * bit & 3 == 2 and port.afr[bit >> 3] >> 4 * (bit & 7) & 15 == function:
                used = True
                if level is not None and port.alt >> bit & 1 != level:
                    port.alt ^= 1 << bit
                    self.pin_events.append((at, port_name, 0))
        return used

    def _enabled(self, number: int) -> bool:
        return number < 16 or bool(self.nvic_enable >> number - 16 & 1)

    def _take_exception(self) -> bool:
        candidates = [n for n in self.pending if (n < 16 or self.nvic_enable >> n - 16 & 1) and n not in self.active]
        if not candidates:
            return False
        number = candidates[0] if len(candidates) == 1 else min(candidates, key=lambda n: (self._exception_priority(n), n))
        if self._exception_priority(number) >= self._execution_priority():
            return False
        self.pending.discard(number)
        self._enter(number, self.regs[15])
        return True

    def _enter(self, number: int, return_address: int) -> None:
        r = self.regs
        floating = self.control >> 2 & 1                    # the interrupted code uses the FPU
        aligned = r[13] >> 2 & 1
        r[13] = r[13] - 4 * aligned - (104 if floating else 32)
        frame = (r[0], r[1], r[2], r[3], r[12], r[14], return_address, self.xpsr | aligned << 9)
        offset = r[13] - SRAM_BASE
        if 0 <= offset <= len(self.sram) - 32:
            _FRAME.pack_into(self.sram, offset, *frame)
        else:
            for i, value in enumerate(frame):
                self.write(r[13] + 4 * i, value, 4)
        psp = bool(self.control & 2)
        r[14] = 0xFFFFFFF1 if self.active else 0xFFFFFFFD if psp else 0xFFFFFFF9
        if floating:                                        # stored at once, not when the handler needs it
            for i, value in enumerate((*self.s[:16], self.fpscr)):
                self.write(r[13] + 32 + 4 * i, value, 4)
            self.control &= ~4
            r[14] &= ~0x10
        if psp:
            r[13], self.other_sp = self.other_sp, r[13]
            self.control &= ~2
        self.active.append(number)
        self.ipsr, self.it = number, 0
        r[15] = self.read(self.vtor + 4 * number, 4) & ~1
        self.waiting = False
        self.cycles += 12

    def _return(self, code: int) -> None:
        r = self.regs
        if not self.active:
            raise CortexMFault(f"exception return outside of a handler (LR 0x{code:08X})")
        number = self.active.pop()
        if code & 0xF == 0xD:
            r[13], self.other_sp = self.other_sp, r[13]
            self.control |= 2
        offset = r[13] - SRAM_BASE
        if 0 <= offset <= len(self.sram) - 32:
            values = _FRAME.unpack_from(self.sram, offset)
        else:
            values = [self.read(r[13] + 4 * i, 4) for i in range(8)]
        if code & 0x10:
            self.control &= ~4
            r[13] += 32
        else:
            saved = [self.read(r[13] + 32 + 4 * i, 4) for i in range(17)]
            self.s[:16], self.fpscr = array("I", saved[:16]), saved[16]
            self.control |= 4
            r[13] += 104
        r[13] += 4 * (values[7] >> 9 & 1)
        r[0], r[1], r[2], r[3], r[12], r[14] = values[:6]
        r[15] = values[6] & ~1
        self._set_apsr(values[7])
        self.ipsr = values[7] & 0x1FF
        self.it = (values[7] >> 25 & 3) | (values[7] >> 10 & 0x3F) << 2
        self.faultmask = 0
        self.cycles += 10
        self._dirty = True if number >= 16 else self._dirty or LOOK     # a peripheral may still ask

    def _bx(self, target: int) -> None:
        if target >= 0xFFFFFFE0 and self.active:
            self._return(target)
            return
        if not target & 1:
            raise CortexMFault(f"UsageFault: branch to ARM state (0x{target:08X})")
        self.regs[15] = target & ~1

    # ----------------------------------------------------------------- execution
    def _cond(self, cond: int) -> bool:
        base = cond >> 1
        if base == 0:
            result = self.z
        elif base == 1:
            result = self.c
        elif base == 2:
            result = self.n
        elif base == 3:
            result = self.v
        elif base == 4:
            result = self.c and not self.z
        elif base == 5:
            result = self.n == self.v
        elif base == 6:
            result = self.n == self.v and not self.z
        else:
            return True
        return bool(result) != bool(cond & 1)

    def _decode(self, pc: int, in_it: bool) -> tuple:
        from .thumb_decode import decode
        hw = self.read(pc, 2)
        entry = decode(self, pc, hw, self.read(pc + 2, 2) if hw >> 11 in (29, 30, 31) else 0, in_it)
        if FLASH_BASE <= pc < FLASH_BASE + len(self.flash) or pc < len(self.flash):
            (self._code_it if in_it else self._code)[pc] = entry
        return entry

    def _execute(self) -> None:
        r = self.regs
        pc = r[15]
        if self.it:
            fn, size, cost = self._code_it.get(pc) or self._decode(pc, True)
            it = self.it
            r[15] = pc + size
            self.it = 0 if not it & 7 else it & 0xE0 | it << 1 & 0x1F
            if self._cond(it >> 4):
                try:
                    fn()
                except _SyncNeeded:
                    r[15], self.it = pc, it
                    raise
                self.cycles += cost
            else:
                self.cycles += 1
            return
        fn, size, cost = self._code.get(pc) or self._decode(pc, False)
        r[15] = pc + size
        try:
            fn()
        except _SyncNeeded:
            r[15] = pc
            raise
        self.cycles += cost

    def forget(self) -> None:
        super().forget()
        self._context = None

    def accelerator(self):
        """The compiled core for this one, or None; `translate = False` asks for the interpreter alone."""
        if not (self.native and self.translate):
            return None
        context = self._context
        if context is None or context is not False and not context.fits(self):
            context = self._context = accelerated.context(self) or False
        return context or None

    def run_native(self, context, limit: int) -> None:
        """``run_blocks`` with the compiled library.

        It runs what it can. For a load or store outside of memory it asks: the registers stay over there meanwhile,
        only the cycle counter and the PC are brought up to date for the peripheral. The interpreter does the rest."""
        r, stops, flash = self.regs, self._breakpoints, len(self.flash)
        go, fresh = context.go, True
        while self.cycles < limit and not self._dirty:
            pc = r[15]
            if not (FLASH_BASE <= pc < FLASH_BASE + flash or pc < flash):
                return self.run_blocks(limit)           # code in the RAM is for Python alone
            context.store(self, limit, fresh)
            why = go()
            while why >= accelerated.LOAD:
                address, size, value, after = context.access()
                self.cycles, r[15] = context.cycles(), after
                effects = self.effects
                try:
                    plain = size == 4 and not address & 3 and address >= 0x40000000 and not 0x42000000 <= address < 0x44000000
                    if why == accelerated.LOAD:         # a whole peripheral register goes to the bus at once
                        value, changed = self._bus_read(address) if plain else self.read(address, size), False
                    else:
                        if plain:
                            self._bus_write(address, value)
                        else:
                            self.write(address, value, size)
                        changed = True
                except _SyncNeeded:
                    context.load(self)                  # the state is that before the instruction
                    raise
                except Exception:
                    context.load(self)
                    self._execute()                     # the fault again, with the state the interpreter leaves
                    raise
                context.reply(value, bool(self._dirty))
                # A load that changed nothing leaves a waiting loop a waiting loop.
                context.keep(changed or self.effects != effects)
                why = go()
            context.load(self)
            if why == accelerated.LIMIT:
                return
            pc = r[15]
            if stops and pc in stops and pc != self.skip:
                self.skip, self.stopped = pc, True
                return
            self._execute()
            if pc == self.skip:
                self.skip = -1
            fresh = True

    def step(self) -> int:
        """Execute one instruction, or accept one exception; returns the cycles used."""
        start = self.cycles
        self._refresh()
        if self.halted or self._take_exception():
            return self.cycles - start
        if self.waiting:
            self.cycles += 1
            return 1
        try:
            self._execute()
        except _SyncNeeded:
            pass
        self.halted = self.halted or self.waiting and not self._can_wake()
        return self.cycles - start

    def one(self):
        self._execute()

    def look(self):
        return (self.effects, self.n, self.z, self.c, self.v, self.q, self.ge, self.fpscr, self.control, self.monitor, *self.regs, *self.s)

    def memory_image(self):
        return self.sram + self.ccm

    def _can_wake(self) -> bool:
        return bool(self.nvic_enable or self.systick["CTRL"] & 2 or self.pending)

    def run_until(self, target: int) -> int:
        """Run to CPU cycle `target`; earlier only for lockstep. Returns the cycle reached."""
        r, watch = self.regs, self.watch
        self.stopped, self._dirty = False, True
        while self.cycles < target and not self.stopped:
            if self._dirty is True or self.cycles >= self._due:
                self._refresh()
            self._dirty = False
            if self.pending and self._take_exception():
                continue
            limit = min(target, self._due)
            if self.waiting or self.halted:
                if self.waiting and (self._event or any(self._enabled(n) for n in self.pending)):
                    self.waiting = self._event = False      # also wakes with PRIMASK set
                else:
                    self.cycles = limit
                    continue
            try:
                if watch is None:
                    context = self.accelerator()
                    if context is None:
                        self.run_blocks(limit)
                    else:
                        self.run_native(context, limit)
                    continue
                while self.cycles < limit and not self._dirty:
                    pc = r[15]
                    if pc != self.skip and watch(pc):
                        self.skip, self.stopped = pc, True
                        break
                    self._execute()
                    if pc == self.skip:
                        self.skip = -1
            except _SyncNeeded:
                break
        self._refresh()
        return self.cycles

    def run_cycles(self, count: int) -> int:
        """Run for `count` cycles; returns early when the CPU sleeps with nothing to wake it."""
        start = self.cycles
        while self.cycles - start < count and not self.halted:
            self.run_until(min(start + count, self.cycles + 1000))
            if self.waiting and not self._can_wake():
                self.halted = True
        return self.cycles - start

    # ---------------------------------------------------------------- inspection
    @property
    def interrupt_depth(self) -> int:
        return len(self.active)

    def peek(self, addr: int, size: int) -> bytes | None:
        """Memory contents without side effects; None outside of flash and RAM."""
        mem, off = self._region(addr, size) if size > 0 else (None, 0)
        return bytes(mem[off:off + size]) if mem is not None else None

    def pin_drive(self, port_name: str, bit: int) -> tuple[int | None, int]:
        """(level or None if not driven, pull: 1 up, -1 down, 0 none)."""
        port = self.gpio[port_name]
        mode, pull = port.moder >> 2 * bit & 3, {1: 1, 2: -1}.get(port.pupdr >> 2 * bit & 3, 0)
        if mode == 1:
            level = port.odr >> bit & 1
            return (None if level and port.otyper >> bit & 1 else level), pull
        if mode == 2:
            function = port.afr[bit >> 3] >> 4 * (bit & 7) & 15
            for name, pins in self.tx_pins.items():
                if (port_name, bit, function) in pins:
                    return self.usarts[name].level, pull
            for (timer, ch), pins in self.pwm_pins.items():
                if (port_name, bit, function) in pins and self.timers[timer].output_on(ch):
                    return port.alt >> bit & 1, pull
            for unit in self.serial.values():
                for role, level in unit.level.items():
                    if function == unit.FUNCTION and (port_name, bit) in unit.PINS[role]:
                        released = level and (port.otyper >> bit & 1)
                        return None if released else level, pull
        return None, 0 if mode == 3 else pull

    def registers(self) -> dict[str, int]:
        out = {f"R{i}": self.regs[i] for i in range(13)}
        return {**out, "SP": self.regs[13], "LR": self.regs[14], "PC": self.regs[15], "xPSR": self.xpsr}


# -------------------------------------------------------------------- image files
def elf_flash_image(data: bytes) -> bytes:
    """Flash contents of an ARM ELF executable, placed by physical (load) address."""
    if data[:7] != b"\x7fELF\x01\x01\x01" or struct.unpack_from("<H", data, 18)[0] != 40:
        raise ValueError("not a 32-bit little-endian ARM ELF file")
    phoff, = struct.unpack_from("<I", data, 28)
    phentsize, phnum = struct.unpack_from("<HH", data, 42)
    image = bytearray()
    for i in range(phnum):
        kind, offset, _vaddr, paddr, filesz = struct.unpack_from("<5I", data, phoff + i * phentsize)
        if kind != 1 or not filesz:
            continue
        start = paddr - FLASH_BASE if paddr >= FLASH_BASE else paddr
        if not 0 <= start <= 2 << 20:
            raise ValueError(f"ELF segment at 0x{paddr:08X} is outside of the flash")
        image.extend(bytes(max(0, start + filesz - len(image))))
        image[start:start + filesz] = data[offset:offset + filesz]
    if not image:
        raise ValueError("ELF file has no loadable flash segment")
    return bytes(image)


def hex_flash_image(text: str) -> bytes:
    """Flash contents of an Intel HEX file linked at 0x08000000 or 0."""
    chunks, base = {}, 0
    for number, line in enumerate(text.split(), 1):
        raw = bytes.fromhex(line[1:])
        if line[0] != ":" or len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 0xFF:
            raise ValueError(f"HEX line {number}: bad length or checksum")
        if raw[3] == 0:
            chunks[base + (raw[1] << 8 | raw[2])] = raw[4:-1]
        elif raw[3] in (2, 4):
            base = int.from_bytes(raw[4:6], "big") << (4 if raw[3] == 2 else 16)
        elif raw[3] == 1:
            break
    if not chunks:
        raise ValueError("HEX file contains no data")
    origin = FLASH_BASE if min(chunks) >= FLASH_BASE else 0
    image = bytearray(max(a + len(d) for a, d in chunks.items()) - origin)
    for addr, chunk in chunks.items():
        image[addr - origin:addr - origin + len(chunk)] = chunk
    return bytes(image)


class QemuArmRunner:
    """Runs a Cortex-M ELF in an installed `qemu-system-arm`, as an independent reference."""

    def __init__(self, qemu_exe: str | None = None) -> None:
        self.exe = qemu_exe or shutil.which("qemu-system-arm")

    def is_available(self) -> bool:
        return bool(self.exe)

    def version(self) -> str:
        if not self.exe:
            return ""
        result = subprocess.run([self.exe, "--version"], capture_output=True, text=True, timeout=10)
        return result.stdout.splitlines()[0] if result.stdout else ""

    def run_elf(self, elf_path: str | Path, machine: str = "lm3s6965evb", timeout_s: float = 5.0) -> str:
        if not self.exe:
            raise RuntimeError("qemu-system-arm is not installed on PATH")
        cmd = [self.exe, "-M", machine, "-nographic", "-semihosting", "-kernel", str(elf_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, stdin=subprocess.DEVNULL)
            return proc.stdout + proc.stderr
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout or b""
            return out.decode("utf-8", errors="replace") if isinstance(out, bytes) else str(out)
