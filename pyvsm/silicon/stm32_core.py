"""The STM32F103 (Cortex-M3) and the STM32F401, F405 and F411 (Cortex-M4F) on the core of `arm_cortex_m.py`.

The CPU, the NVIC, SysTick and the units that work alike are those of `CortexMCore`; `stm32_chips.py` says what each
chip has. Here are the peripherals of the F1 family (GPIO with CRL and CRH, AFIO with pin remapping, its ADC), EXTI,
TIM1, clock dividers of the timers and baud rates, and notes about whatever a chip has and the simulation has not.
"""

from __future__ import annotations

from .arm_cortex_m import CortexMCore, GPIOPort, SRAM_BASE, _NEVER, _PWM_PINS, _SyncNeeded, _Timer, _Usart
from .stm32_chips import ADC_CHANNELS, ADDRESSES, BLOCK_NAMES, CHIPS
from .stm32_serial import I2cUnit, SpiUnit, _Unit

_PORTS = tuple(f"GPIO{letter}" for letter in "ABCDE")


def _port(pin: str) -> tuple[str, int, int]:
    """"PB10" or "PB10:7" -> ("GPIOB", 10, alternate function)."""
    name, _, function = pin.partition(":")
    return f"GPIO{name[1]}", int(name[2:]), int(function or 0)


def _ports(text: str) -> tuple:
    return tuple(_port(pin) for pin in text.split())


class _ChipTimer(_Timer):
    """A timer with its counter width, the clock of its APB bus and, for TIM1, the repetition counter and MOE."""

    def __init__(self, width: int = 16, advanced: bool = False) -> None:
        self.mask, self.advanced, self.slow = (1 << width) - 1, advanced, 1
        super().__init__()

    def reset(self) -> None:
        super().reset()
        self.arr = self._arr = self.mask
        self.rcr = self.bdtr = self.repeats = 0
        self._psc = self.slow - 1           # `_psc + 1` is the CPU cycles of a count

    def set_slow(self, slow: int) -> None:
        self._psc = (self._psc + 1) // self.slow * slow - 1
        self.slow = slow

    def update(self, forced: bool = False) -> None:
        if self.repeats and not forced:     # TIM1: only every RCR+1 overflows are an update event
            self.repeats -= 1
            self.cnt = 0
            return
        super().update(forced)
        self._psc = (self.psc + 1) * self.slow - 1
        self.repeats = self.rcr

    def output_on(self, ch: int) -> int:
        return self.ccer >> 4 * ch & 1 and (not self.advanced or self.bdtr >> 15 & 1)

    def pwm_level(self, ch: int) -> int | None:
        return super().pwm_level(ch) if self.output_on(ch) else None

    def read(self, off: int) -> int:
        if off in (0x30, 0x44) and self.advanced:
            return self.rcr if off == 0x30 else self.bdtr
        return super().read(off)

    def write(self, off: int, val: int) -> None:
        if off in (0x24, 0x28, 0x2C) or 0x34 <= off <= 0x40:
            val &= self.mask
        if off == 0x30 and self.advanced:
            self.rcr = val & 0xFF
        elif off == 0x44 and self.advanced:
            self.bdtr = val & 0xFFFF
        else:
            super().write(off, val)


class _Plain(_Unit):
    """A block of registers that only stores: the interface of a serial unit, without events."""
    irq: tuple = ()
    level: dict = {}

    def reset(self) -> None:
        self.regs: dict[int, int] = {}
        self.cr2, self.end = 0, _NEVER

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
    """AFIO of the F1, SYSCFG of the F4: which port each EXTI line listens to, and on the F1 the remapping of pins."""

    def write(self, off: int, value: int) -> None:
        self.regs[off] = value
        if self.core.chip.family == "F1" and off == 0x04:
            self.core.remap()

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


class _Flash(_Plain):
    """FLASH_ACR: wait states and prefetch make no difference here. The flash is not programmed."""

    def read(self, off: int, peek: bool) -> int:
        value = self.regs.get(off, 0x30 if self.core.chip.family == "F1" and not off else 0)
        if self.core.chip.family == "F1" and not off:
            value = value & ~0x20 | (value & 0x10) << 1       # PRFTBS follows PRFTBE
        return value

    def write(self, off: int, value: int) -> None:
        if off:
            self.core.note("FLASH: programming and erasing the flash are not simulated")
        self.regs[off] = value


class _F1Adc(_Plain):
    """One of the ADCs of the F1: regular conversions, single or continuous. In scan mode without DMA the last rank."""
    irq = (18,)
    name = "ADC1"
    SAMPLE = (1.5, 7.5, 13.5, 28.5, 41.5, 55.5, 71.5, 239.5)

    def reset(self) -> None:
        super().reset()
        self.sr = self.cr1 = self.result = self.pending = 0
        self.running = False

    def request(self) -> bool:
        return bool(self.sr & 2 and self.cr1 & 0x20)

    def steady(self, off: int) -> bool:
        return off != 0x4C

    def run(self, now: int) -> None:
        if self.end <= now:
            self.end, self.result = _NEVER, self.pending
            self.sr |= 0x12                 # EOC, STRT
            self.core._dirty = True

    def _start(self) -> None:
        core = self.core
        if core.lockstep and core.pin_events:
            raise _SyncNeeded
        regs = self.regs
        length = (regs.get(0x2C, 0) >> 20 & 15) if self.cr1 & 0x100 else 0
        sequence = regs.get(0x34, 0) | regs.get(0x30, 0) << 30 | (regs.get(0x2C, 0) & 0xFFFFF) << 60
        channel = sequence >> 5 * length & 31
        if channel >= 16:                   # temperature sensor and reference, typical values
            volts = (1.43 if channel == 16 else 1.20) if self.cr2 & 1 << 23 else 0.0
        else:
            volts = core.adc_inputs.get(channel, core.adc_volts)
        value = max(0, min(4095, round(volts / core.vref * 4095)))
        self.pending = value << 4 if self.cr2 & 0x800 else value
        sample = self.SAMPLE[(regs.get(0x10, 0) >> 3 * channel if channel < 10 else regs.get(0x0C, 0) >> 3 * (channel - 10)) & 7]
        divider = 2 * ((core.rcc.get(0x04, 0) >> 14 & 3) + 1) * core.bus_divider(2)
        self.end, self.running = core.cycles + round((length + 1) * (sample + 12.5) * divider), True
        self.sr &= ~2

    def read(self, off: int, peek: bool) -> int:
        if off == 0x00:
            return self.sr
        if off == 0x04:
            return self.cr1
        if off == 0x08:
            return self.cr2
        if off == 0x4C:
            value = self.result
            if not peek:
                if self.sr & 2:
                    self.core.effects += 1
                self.sr &= ~2
                if self.cr2 & 2 and self.running and self.end == _NEVER:
                    self._start()
            return value
        return self.regs.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            self.sr &= value
        elif off == 0x04:
            self.cr1 = value
        elif off == 0x08:
            self._control(value)
        else:
            self.regs[off] = value

    def _control(self, value: int) -> None:
        old = self.cr2
        start = bool(old & 1 and value == old)              # ADON written once more, nothing else changed
        value &= ~0xC                                       # calibration and its reset take no time here
        if value & 1 << 22:                                  # SWSTART
            if value & 1 and value & 1 << 20 and value >> 17 & 7 == 7:
                start = True
            else:
                self.core.note(f"{self.name}: SWSTART does nothing without ADON, EXTTRIG and EXTSEL = 111, as on the chip")
        elif value & 1 << 20 and value >> 17 & 7 != 7:
            self.core.note(f"{self.name}: conversions started by a timer or a pin are not simulated")
        self.cr2 = value & ~(1 << 22)
        if not value & 1:
            self.running, self.end = False, _NEVER
        elif start:
            self._start()


class F1Port(GPIOPort):
    """A port of the F1: four configuration bits for each pin, in CRL and CRH."""
    IDR = 0x08
    otyper, afr = 0, (0, 0)

    moder = property(lambda self: self.crl)
    pupdr = property(lambda self: self.crh)

    def reset(self) -> None:
        self.crl = self.crh = 0x44444444    # floating inputs
        self.odr = self.alt = 0
        self._sort()

    def config(self, bit: int) -> int:
        """CNF (bits 3 and 2) and MODE (bits 1 and 0) of a pin."""
        return (self.crl if bit < 8 else self.crh) >> 4 * (bit & 7) & 15

    def _sort(self) -> None:
        configs = [self.config(i) for i in range(16)]
        self.analog = sum(1 << i for i, c in enumerate(configs) if c == 0)
        self.driven = sum(1 << i for i, c in enumerate(configs) if c & 3 and not c >> 2)        # general push-pull outputs

    def read(self, offset: int) -> int:
        if offset == 0x08:
            return self.odr & self.driven | self.ext_in & ~self.driven & ~self.analog & 0xFFFF
        return {0x00: self.crl, 0x04: self.crh, 0x0C: self.odr}.get(offset, 0)

    def write(self, offset: int, val: int) -> None:
        if offset == 0x00:
            self.crl = val
            self._sort()
        elif offset == 0x04:
            self.crh = val
            self._sort()
        elif offset == 0x0C:
            self.odr = val & 0xFFFF
        elif offset == 0x10:    # BSRR: set has priority over reset
            self.odr = self.odr & ~(val >> 16) | val & 0xFFFF
        elif offset == 0x14:
            self.odr &= ~val & 0xFFFF


_F1_CLOCKS = {**{name: (0x18, bit) for name, bit in zip(_PORTS, range(2, 7))}, "AFIO": (0x18, 0), "ADC1": (0x18, 9), "ADC2": (0x18, 10),
              "TIM1": (0x18, 11), "SPI1": (0x18, 12), "USART1": (0x18, 14), "TIM2": (0x1C, 0), "TIM3": (0x1C, 1), "TIM4": (0x1C, 2),
              "SPI2": (0x1C, 14), "USART2": (0x1C, 17), "USART3": (0x1C, 18), "I2C1": (0x1C, 21), "I2C2": (0x1C, 22),
              "EXTI": (-1, 0), "FLASH": (-1, 0)}                                        # -1: always clocked
_F4_CLOCKS = {**{name: (0x30, bit) for bit, name in enumerate(_PORTS)}, "TIM2": (0x40, 0), "TIM3": (0x40, 1), "TIM4": (0x40, 2),
              "TIM5": (0x40, 3), "USART2": (0x40, 17), "USART3": (0x40, 18), "I2C1": (0x40, 21), "TIM1": (0x44, 0),
              "USART1": (0x44, 4), "USART6": (0x44, 5), "ADC1": (0x44, 8), "SPI1": (0x44, 12), "SYSCFG": (0x44, 14),
              "EXTI": (-1, 0), "FLASH": (-1, 0)}
_APB2 = frozenset(("TIM1", "USART1", "USART6", "SPI1", "ADC1", "ADC2"))
# update, capture and compare
_TIMER_IRQS = {"TIM1": (25, 27), "TIM2": (28, 28), "TIM3": (29, 29), "TIM4": (30, 30), "TIM5": (50, 50)}
_USART_IRQS = {"USART1": 37, "USART2": 38, "USART3": 39, "USART6": 71}


class _ChipCore(CortexMCore):
    CLOCKS: dict = {}
    CFGR = 0x08
    size_register = 0                       # where the flash size in KiB can be read

    def __init__(self, name: str, clock_hz: float, strict_clock_gate: bool = True) -> None:
        self.chip = chip = CHIPS[name]
        self.ccm_size = chip.ccm << 10
        self.usart_irqs = {unit: irq for unit, irq in _USART_IRQS.items() if unit in chip.units}
        self.timer_irqs = {unit: irqs for unit, irqs in _TIMER_IRQS.items() if unit in chip.units}
        super().__init__(name, clock_hz, strict_clock_gate, chip.flash << 10, chip.sram << 10)

    # The units -----------------------------------------------------------------
    def _make_timers(self) -> None:
        wide = () if self.chip.family == "F1" else ("TIM2", "TIM5")
        self.timers = {name: _ChipTimer(32 if name in wide else 16, name == "TIM1") for name in self.timer_irqs}
        self.usarts = {name: _Usart() for name in self.usart_irqs}
        for name, usart in self.usarts.items():
            usart.apb = 2 if name in _APB2 else 1

    def _map(self) -> None:
        """Kilobyte of the address space -> (name, group, RCC register, bit)."""
        groups = {**dict.fromkeys(self.gpio, "gpio"), **dict.fromkeys(self.timers, "timers"), **dict.fromkeys(self.usarts, "usarts"),
                  **dict.fromkeys(self.serial, "serial")}
        if self.chip.family == "F4":
            groups["ADC1"] = ""             # the ADC of `CortexMCore`
        table = ADDRESSES[self.chip.family]
        self.units_map = {table[name] >> 10: (name, group, *self.CLOCKS[name]) for name, group in groups.items() if name in self.chip.units}
        self.outputs = frozenset(table[name] + off for name in self.gpio if name in self.chip.units for off in self.OUTPUTS)

    # Clocks --------------------------------------------------------------------
    def _rcc_write(self, off: int, value: int) -> None:
        self.rcc[off] = value
        if off == self.CFGR:                # a timer counts at twice the clock of a divided bus
            for name, timer in self.timers.items():
                divider = self.bus_divider(2 if name in _APB2 else 1)
                timer.advance(self.cycles)
                timer.set_slow(max(1, divider // 2))

    def hclk(self) -> float | None:
        """HCLK that the RCC registers describe, None where it depends on a crystal that is not known."""
        raise NotImplementedError

    def _bit_cycles(self, usart: _Usart) -> int:
        return max((usart.brr & 0xFFFF) * self.bus_divider(usart.apb), 8)

    # Accesses ------------------------------------------------------------------
    def _write_only(self, addr: int) -> bool:
        return addr in self.write_only

    def _bus_read(self, addr: int, peek: bool = False) -> int:
        if addr == self.size_register & ~3:
            return self.chip.flash << 8 * (self.size_register & 3)
        return super()._bus_read(addr, peek)

    def _unmodelled(self, addr: int) -> int:
        name = BLOCK_NAMES[self.chip.family].get(addr >> 10)
        if name is None:
            return super()._unmodelled(addr)
        there = name in self.chip.units
        text = f"{name} is not simulated" if there else f"the {self.chip.name} has no {name}"
        if not any(warning.startswith(text) for warning in self.warnings):
            self.note(f"{text} (register 0x{addr:08X})")
        return self.scs.get(addr, 0) if there else 0

    def _bus_write(self, addr: int, value: int) -> None:
        super()._bus_write(addr, value)
        found = self.units_map.get(addr >> 10)
        if found is not None and self.rcc.get(found[2], 0) >> found[3] & 1:
            self._check(found[0], found[1], addr & 0x3FF, value)

    def _check(self, name: str, group: str, off: int, value: int) -> None:
        """Say so when the firmware asks a simulated unit for something that only the chip can do."""
        missing = ""
        if group == "timers":
            if off == 0x08 and value & 0x4007:
                missing = "slave, encoder and external clock modes"
            elif off in (0x18, 0x1C) and value & 0x0303:
                missing = "input capture"
            elif off == 0x00 and value & 0x70:
                missing = "counting down and centre-aligned counting"
            elif off == 0x0C and value & 0x7F00:
                missing = "DMA requests"
            elif off == 0x20 and name == "TIM1" and value & 0x444:
                missing = "complementary outputs and dead times"
            if off in (0x20, 0x44):                 # an output may have been switched on or off
                self.pin_events.append((self.cycles, "GPIOA", 0))
        elif group == "usarts":
            if off == 0x14 and value & 0xC0:
                missing = "DMA requests"
            elif off == 0x14 and value & 0x08:
                missing = "the half duplex mode"
            elif off == 0x10 and value & 0x4800:
                missing = "the LIN and synchronous modes"
        elif name.startswith("I2C") and off == 0x04 and value & 0x800 or name.startswith("SPI") and off == 0x04 and value & 3:
            missing = "DMA requests"
        elif name.startswith("ADC") and off == 0x08 and value & 0x100:
            missing = "DMA requests"
        if missing:
            self.note(f"{name}: {missing} are not simulated" if missing.endswith("s") else f"{name}: {missing} is not simulated")

    # EXTI ----------------------------------------------------------------------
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

    def _refresh(self) -> None:
        super()._refresh()
        exti = self.serial["EXTI"]
        if exti.pr & exti.cr2:              # a device may have made an edge just now
            for number, wanted in zip(exti.irq, exti.request()):
                if wanted:
                    self._request(16 + number)

    def receiving(self, port_name: str, bit: int) -> str | None:
        """The USART whose receiver listens to this pin."""
        for name, pins in self.rx_pins.items():
            for port, number, function in pins:
                if (port, number) == (port_name, bit) and self.usarts[name].cr1 & 0x2004 == 0x2004 \
                        and self._is_input(port_name, bit, function):
                    return name
        return None


# Signals of the F1 with every setting of their bits in AFIO_MAPR: (lowest bit, mask) and the pins for each value
_F1_REMAP = {
    "USART1": ((2, 1), {0: ("PA9", "PA10"), 1: ("PB6", "PB7")}),
    "USART2": ((3, 1), {0: ("PA2", "PA3"), 1: ("PD5", "PD6")}),
    "USART3": ((4, 3), {0: ("PB10", "PB11"), 1: ("PC10", "PC11"), 3: ("PD8", "PD9")}),
    "SPI1": ((0, 1), {0: ("PA5", "PA6", "PA7"), 1: ("PB3", "PB4", "PB5")}),
    "I2C1": ((1, 1), {0: ("PB6", "PB7"), 1: ("PB8", "PB9")}),
    "TIM1": ((6, 3), {0: ("PA8", "PA9", "PA10", "PA11"), 1: ("PA8", "PA9", "PA10", "PA11")}),
    "TIM2": ((8, 3), {0: ("PA0", "PA1", "PA2", "PA3"), 1: ("PA15", "PB3", "PA2", "PA3"), 2: ("PA0", "PA1", "PB10", "PB11"),
                      3: ("PA15", "PB3", "PB10", "PB11")}),
    "TIM3": ((10, 3), {0: ("PA6", "PA7", "PB0", "PB1"), 2: ("PB4", "PB5", "PB0", "PB1"), 3: ("PC6", "PC7", "PC8", "PC9")}),
    "TIM4": ((12, 1), {0: ("PB6", "PB7", "PB8", "PB9"), 1: ("PD12", "PD13", "PD14", "PD15")}),
}
# Pins that the debug port holds after a reset: (pull, signal, values of SWJ_CFG that free them)
_DEBUG_PINS = {("GPIOA", 13): (1, "SWDIO", (4,)), ("GPIOA", 14): (-1, "SWCLK", (4,)), ("GPIOA", 15): (1, "JTDI", (2, 4)),
               ("GPIOB", 3): (0, "JTDO", (2, 4)), ("GPIOB", 4): (1, "NJTRST", (1, 2, 4))}


class STM32F1Core(_ChipCore):
    m3, cpuid = True, 0x411FC231
    CLOCKS, CFGR, MUX = _F1_CLOCKS, 0x04, "AFIO"
    OUTPUTS = (0x0C, 0x10, 0x14)
    size_register = 0x1FFFF7E0
    rcc_base = 0x40021000
    rcc_reset = {0x00: 0x83, 0x14: 0x14, 0x24: 0x0C000000, -1: 1}
    write_only = frozenset((*(0x40010800 + 0x400 * i + off for i in range(5) for off in (0x10, 0x14)), 0x40010414))

    def __init__(self, name: str = "STM32F103C8", clock_hz: float = 8e6, strict_clock_gate: bool = True) -> None:
        super().__init__(name, clock_hz, strict_clock_gate)

    def _make_units(self) -> None:
        self.gpio = {name: F1Port() for name in _PORTS}
        self._make_timers()
        no_pins = {"SCK": (), "MISO": (), "MOSI": ()}
        self.serial = {
            "I2C1": I2cUnit(self, PINS={"SCL": (), "SDA": ()}, pin_hint="an alternate function open-drain output"),
            "I2C2": I2cUnit(self, name="I2C2", PINS={"SCL": (("GPIOB", 10),), "SDA": (("GPIOB", 11),)}, irq=(33, 34),
                            pin_hint="an alternate function open-drain output"),
            "SPI1": SpiUnit(self, PINS=no_pins, pin_hint="an alternate function output"),
            "SPI2": SpiUnit(self, name="SPI2", PINS={"SCK": (("GPIOB", 13),), "MISO": (("GPIOB", 14),), "MOSI": (("GPIOB", 15),)},
                            irq=(36,), apb=1, pin_hint="an alternate function output"),
            "ADC1": _F1Adc(self), "ADC2": _F1Adc(self, name="ADC2"), "AFIO": _Mux(self), "EXTI": _Exti(self), "FLASH": _Flash(self)}
        self._map()

    def reset(self) -> None:
        super().reset()
        self.remap()

    def remap(self) -> None:
        """Give every signal its pins, as AFIO_MAPR says."""
        mapr = self.serial["AFIO"].regs.get(0x04, 0)
        pins = {}
        for name, ((low, mask), choices) in _F1_REMAP.items():
            value = mapr >> low & mask
            if value not in choices:
                self.note(f"AFIO: {name} has no remapping number {value}")
            pins[name] = choices.get(value, choices[0])
        self.tx_pins = {name: _ports(pins[name][0]) for name in self.usarts}
        self.rx_pins = {name: _ports(pins[name][1]) for name in self.usarts}
        self.pwm_pins = {(name, ch): (_port(pin),) for name in self.timers for ch, pin in enumerate(pins[name])}
        self.serial["SPI1"].PINS = {role: (_port(pin)[:2],) for role, pin in zip(("SCK", "MISO", "MOSI"), pins["SPI1"])}
        self.serial["I2C1"].PINS = {role: (_port(pin)[:2],) for role, pin in zip(("SCL", "SDA"), pins["I2C1"])}
        debug = mapr >> 24 & 7
        self.held = {pin for pin, (_, _, free) in _DEBUG_PINS.items() if debug not in free}
        if self.cycles:
            self.pin_events.append((self.cycles, "GPIOA", 0))

    # Clocks --------------------------------------------------------------------
    def bus_divider(self, apb: int) -> int:
        factor = self.rcc.get(0x04, 0) >> (8 if apb == 1 else 11) & 7
        return 1 if factor < 4 else 2 << factor - 4

    def _rcc_read(self, off: int) -> int:
        value = self.rcc.get(off, 0)
        if off == 0x00:
            return value | (value & 0x01010001) << 1
        if off == 0x04:
            return value & ~0xC | (value & 3) << 2
        if off in (0x20, 0x24):             # LSERDY, LSIRDY
            return value | (value & 1) << 1
        return value

    def hclk(self) -> float:
        """With the 8 MHz crystal of the usual boards."""
        cfgr = self.rcc.get(0x04, 0)
        source = cfgr & 3
        if source == 2:
            multiplier = min(16, (cfgr >> 18 & 15) + 2)
            sysclk = ((4e6 if cfgr >> 17 & 1 else 8e6) if cfgr >> 16 & 1 else 4e6) * multiplier
        else:
            sysclk = 8e6
        prescaler = cfgr >> 4 & 15
        return sysclk / (1 if prescaler < 8 else (2, 4, 8, 16, 64, 128, 256, 512)[prescaler - 8])

    def waits(self, address: int) -> bool:
        return 0x40010800 <= address < 0x40011C00 and address & 0x3FC == 0x08 or 0x40012400 <= address < 0x40012C00

    # Pins ----------------------------------------------------------------------
    def selects(self, port_name: str, bit: int, function: int, unit, role: str) -> bool:
        config = self.gpio[port_name].config(bit)
        if role == "MISO":                  # an input, not an alternate function
            return config in (4, 8)
        return bool(config & 3 and config & 8)

    def _is_input(self, port_name: str, bit: int, function: int) -> bool:
        return self.gpio[port_name].config(bit) in (4, 8)

    def _drive_alternate(self, pins, level: int | None, at: int) -> bool:
        used = False
        for port_name, bit, _ in pins:
            port = self.gpio[port_name]
            config = port.config(bit)
            if config & 3 and config & 8 and (port_name, bit) not in self.held:
                used = True
                if level is not None and port.alt >> bit & 1 != level:
                    port.alt ^= 1 << bit
                    self.pin_events.append((at, port_name, 0))
        return used

    def pin_drive(self, port_name: str, bit: int) -> tuple[int | None, int]:
        port = self.gpio[port_name]
        config = port.config(bit)
        if (port_name, bit) in self.held:
            pull, signal, _ = _DEBUG_PINS[port_name, bit]
            if config & 3:
                self.note(f"P{port_name[-1]}{bit} belongs to the debug port ({signal}) after a reset; "
                          "it becomes a port pin when SWJ_CFG in AFIO_MAPR says so")
            return None, pull
        if not config & 3:                  # an input; analog, floating, or pulled towards ODR
            return None, (1 if port.odr >> bit & 1 else -1) if config == 8 else 0
        level = port.odr >> bit & 1 if not config & 8 else self._alternate(port_name, bit)
        if level is None or level and config & 4:       # open drain
            return None, 0
        return level, 0

    def _alternate(self, port_name: str, bit: int) -> int | None:
        for name, pins in self.tx_pins.items():
            usart = self.usarts[name]
            if (port_name, bit, 0) in pins and usart.cr1 & 0x2008 == 0x2008:
                return usart.level
        for (timer, ch), pins in self.pwm_pins.items():
            if (port_name, bit, 0) in pins and self.timers[timer].output_on(ch):
                return self.gpio[port_name].alt >> bit & 1
        for unit in self.serial.values():
            for role, level in unit.level.items():
                if (port_name, bit) in unit.PINS[role] and unit.on():
                    return level
        return None


class STM32F4Core(_ChipCore):
    """F401, F405 and F411. GPIO, RCC and ADC are those of `CortexMCore`; they have EXTI, TIM1 and USART6 besides."""
    CLOCKS, MUX = _F4_CLOCKS, "SYSCFG"
    OUTPUTS = (0x14, 0x18)
    size_register = 0x1FFF7A22
    rcc_reset = {0x00: 0x83, 0x04: 0x24003010, -1: 1}
    write_only = frozenset((*(0x40020000 + 0x400 * i + 0x18 for i in range(5)), 0x40013C14))

    def __init__(self, name: str = "STM32F411CE", clock_hz: float = 16e6, strict_clock_gate: bool = True) -> None:
        super().__init__(name, clock_hz, strict_clock_gate)

    def _make_units(self) -> None:
        self.gpio = {name: GPIOPort() for name in _PORTS}
        self._make_timers()
        self.serial = {"I2C1": I2cUnit(self), "SPI1": SpiUnit(self), "SYSCFG": _Mux(self), "EXTI": _Exti(self), "FLASH": _Flash(self)}
        more = self.chip.name[:9] != "STM32F405"            # USART6 on PA11 and PA12 is for the F401 and F411 only
        self.tx_pins = {"USART1": _ports("PA9:7 PB6:7"), "USART2": _ports("PA2:7 PD5:7"), "USART3": _ports("PB10:7 PC10:7 PD8:7"),
                        "USART6": _ports("PC6:8 PA11:8" if more else "PC6:8")}
        self.rx_pins = {"USART1": _ports("PA10:7 PB7:7"), "USART2": _ports("PA3:7 PD6:7"), "USART3": _ports("PB11:7 PC11:7 PC5:7 PD9:7"),
                        "USART6": _ports("PC7:8 PA12:8" if more else "PC7:8")}
        self.tx_pins = {name: pins for name, pins in self.tx_pins.items() if name in self.usarts}
        self.rx_pins = {name: pins for name, pins in self.rx_pins.items() if name in self.usarts}
        self.pwm_pins = {**{key: pins for key, pins in _PWM_PINS.items() if key[0] in self.timers},
                         **{("TIM1", ch): _ports(f"PA{8 + ch}:1") for ch in range(4)}}
        self._map()

    def reset(self) -> None:
        super().reset()
        for name, moder, pupdr, ospeedr in (("GPIOA", 0xA8000000, 0x64000000, 0x0C000000), ("GPIOB", 0x280, 0x100, 0xC0)):
            port = self.gpio[name]          # the debug pins start in their alternate function
            port.moder, port.pupdr, port.ospeedr = moder, pupdr, ospeedr

    def _bit_cycles(self, usart: _Usart) -> int:
        divider = usart.brr & 0xFFFF
        if usart.cr1 & 0x8000:              # OVER8
            divider = (divider >> 4 << 3) + (divider & 7)
        return max(divider * self.bus_divider(usart.apb), 8)

    def _rcc_read(self, off: int) -> int:
        if off in (0x70, 0x74):             # LSERDY, LSIRDY
            value = self.rcc.get(off, 0)
            return value | (value & 1) << 1
        return super()._rcc_read(off)

    def hclk(self) -> float | None:
        """Only for the internal oscillator: the crystal of a board is not known."""
        cfgr = self.rcc.get(0x08, 0)
        if cfgr & 3 or cfgr >> 4 & 15 >= 8:
            return None
        return 16e6

    def _is_input(self, port_name: str, bit: int, function: int) -> bool:
        port = self.gpio[port_name]
        return port.moder >> 2 * bit & 3 == 2 and port.afr[bit >> 3] >> 4 * (bit & 7) & 15 == function


def make_core(name: str, clock_hz: float, strict_clock_gate: bool = True) -> CortexMCore:
    return (STM32F1Core if CHIPS[name].family == "F1" else STM32F4Core)(name, clock_hz, strict_clock_gate)


__all__ = ["ADC_CHANNELS", "F1Port", "STM32F1Core", "STM32F4Core", "SRAM_BASE", "make_core"]
