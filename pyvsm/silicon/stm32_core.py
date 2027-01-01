"""The STM32F103 (Cortex-M3) and the STM32F401, F405 and F411 (Cortex-M4F) on the core of `arm_cortex_m.py`.

The CPU, the NVIC, SysTick and the units that work alike are those of `CortexMCore`; `stm32_chips.py` says what each
chip has. Here are the peripherals of the F1 family (GPIO with CRL and CRH, AFIO with pin remapping), what joins the
units (DMA requests, timer events, the edges that targets and timer inputs hear, resets by the watchdogs), and notes
about whatever a chip has and the simulation has not. The units are in `stm32_dma.py`, `stm32_adc.py`,
`stm32_timer.py`, `stm32_serial.py` and `stm32_misc.py`.
"""

from __future__ import annotations

from .arm_cortex_m import CortexMCore, GPIOPort, SRAM_BASE, _APB2, _NEVER, _PWM_PINS, _SyncNeeded, _Usart
from .stm32_chips import ADC_CHANNELS, ADDRESSES, BLOCK_NAMES, CHIPS
from .stm32_adc import F1Adc, F4Adc
from .stm32_dma import F1Dma, F4Dma
from .stm32_exti import _Exti, _Mux, _Plain
from .stm32_misc import Bkp, Crc, Dac, F1Rtc, F4Rtc, Iwdg, Pwr, Wwdg
from .stm32_serial import I2cUnit, SpiUnit
from .stm32_timer import ChipTimer

_PORTS = tuple(f"GPIO{letter}" for letter in "ABCDE")


def _port(pin: str) -> tuple[str, int, int]:
    """"PB10" or "PB10:7" -> ("GPIOB", 10, alternate function)."""
    name, _, function = pin.partition(":")
    return f"GPIO{name[1]}", int(name[2:]), int(function or 0)


def _ports(text: str) -> tuple:
    return tuple(_port(pin) for pin in text.split())


def _wires(text: str) -> tuple:
    """The pins of a serial signal: port and bit."""
    return tuple(_port(pin)[:2] for pin in text.split())


class _Afio(_Mux):
    """AFIO of the F1: the sources of EXTI, and the remapping of pins."""

    def write(self, off: int, value: int) -> None:
        super().write(off, value)
        if off == 0x04:
            self.core.remap()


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
              "DMA1": (0x14, 0), "CRC": (0x14, 6), "WWDG": (0x1C, 11), "BKP": (0x1C, 27), "PWR": (0x1C, 28), "RTC": (-1, 0), "IWDG": (-1, 0),
              "TIM1": (0x18, 11), "SPI1": (0x18, 12), "USART1": (0x18, 14), "TIM2": (0x1C, 0), "TIM3": (0x1C, 1), "TIM4": (0x1C, 2),
              "SPI2": (0x1C, 14), "USART2": (0x1C, 17), "USART3": (0x1C, 18), "I2C1": (0x1C, 21), "I2C2": (0x1C, 22),
              "EXTI": (-1, 0), "FLASH": (-1, 0)}                                        # -1: always clocked
_F4_CLOCKS = {**{name: (0x30, bit) for bit, name in enumerate(_PORTS)}, "TIM2": (0x40, 0), "TIM3": (0x40, 1), "TIM4": (0x40, 2),
              "CRC": (0x30, 12), "DMA1": (0x30, 21), "DMA2": (0x30, 22), "TIM6": (0x40, 4), "TIM7": (0x40, 5), "TIM12": (0x40, 6),
              "TIM13": (0x40, 7), "TIM14": (0x40, 8), "WWDG": (0x40, 11), "SPI2": (0x40, 14), "SPI3": (0x40, 15), "UART4": (0x40, 19),
              "UART5": (0x40, 20), "I2C2": (0x40, 22), "I2C3": (0x40, 23), "PWR": (0x40, 28), "DAC": (0x40, 29), "TIM8": (0x44, 1),
              "TIM9": (0x44, 16), "TIM10": (0x44, 17), "TIM11": (0x44, 18), "RTC": (-1, 0), "IWDG": (-1, 0),
              "TIM5": (0x40, 3), "USART2": (0x40, 17), "USART3": (0x40, 18), "I2C1": (0x40, 21), "TIM1": (0x44, 0),
              "USART1": (0x44, 4), "USART6": (0x44, 5), "ADC1": (0x44, 8), "SPI1": (0x44, 12), "SYSCFG": (0x44, 14),
              "EXTI": (-1, 0), "FLASH": (-1, 0)}
# update, capture and compare
_TIMER_IRQS = {"TIM1": (25, 27), "TIM2": (28, 28), "TIM3": (29, 29), "TIM4": (30, 30), "TIM5": (50, 50), "TIM6": (54, 54),
               "TIM7": (55, 55), "TIM8": (44, 46), "TIM9": (24, 24), "TIM10": (25, 25), "TIM11": (26, 26), "TIM12": (43, 43),
               "TIM13": (44, 44), "TIM14": (45, 45)}
_USART_IRQS = {"USART1": 37, "USART2": 38, "USART3": 39, "UART4": 52, "UART5": 53, "USART6": 71}
# Identification words: the unique ID of the device and DBGMCU_IDCODE
_UNIQUE_ID = (0x00480032, 0x3238510C, 0x20393256)
_IDCODE = {"STM32F103": 0x20036410, "STM32F401": 0x10006423, "STM32F405": 0x10076413, "STM32F407": 0x10076413, "STM32F411": 0x10006431}


class _ChipCore(CortexMCore):
    CLOCKS: dict = {}
    size_register = 0                       # where the flash size in KiB can be read
    id_register = 0                         # where the unique ID begins
    csr = 0x24                              # RCC_CSR, with the causes of a reset
    backup = (0x20,)                        # RCC registers that a reset of the chip leaves alone
    dma_active = False                      # a stream is enabled
    edge_cycle = None                       # when the edge happened that the pins are being told of
    _watchers: dict | None = None           # port -> (bit, unit, signal) of the inputs that hear their edges
    _refreshing = _warm = False

    def __init__(self, name: str, clock_hz: float, strict_clock_gate: bool = True) -> None:
        self.chip = chip = CHIPS[name]
        self.ccm_size = chip.ccm << 10
        self.usart_irqs = {unit: irq for unit, irq in _USART_IRQS.items() if unit in chip.units}
        self.timer_irqs = {unit: irqs for unit, irqs in _TIMER_IRQS.items() if unit in chip.units}
        super().__init__(name, clock_hz, strict_clock_gate, chip.flash << 10, chip.sram << 10)

    # The units -----------------------------------------------------------------
    def _make_timers(self) -> None:
        wide = () if self.chip.family == "F1" else ("TIM2", "TIM5")
        self.timers = {name: ChipTimer(32 if name in wide else 16, name in ("TIM1", "TIM8"), name, self) for name in self.timer_irqs}
        self.usarts = {name: _Usart() for name in self.usart_irqs}
        for name, usart in self.usarts.items():
            usart.apb = 2 if name in _APB2 else 1

    def _map(self) -> None:
        """Kilobyte of the address space -> (name, group, RCC register, bit)."""
        groups = {**dict.fromkeys(self.gpio, "gpio"), **dict.fromkeys(self.timers, "timers"), **dict.fromkeys(self.usarts, "usarts"),
                  **dict.fromkeys(self.serial, "serial")}
        table = ADDRESSES[self.chip.family]
        self.units_map = {table[name] >> 10: (name, group, *self.CLOCKS[name]) for name, group in groups.items() if name in self.chip.units}
        self.outputs = frozenset(table[name] + off for name in self.gpio if name in self.chip.units for off in self.OUTPUTS)
        self.ticking = tuple(name for name, unit in self.serial.items() if unit.irq or type(unit).run is not _Plain.run)

    # Clocks --------------------------------------------------------------------
    def hclk(self) -> float | None:
        """HCLK that the RCC registers describe, None where it depends on a crystal that is not known."""
        raise NotImplementedError

    # Accesses ------------------------------------------------------------------
    def _write_only(self, addr: int) -> bool:
        return addr in self.write_only

    def _bus_read(self, addr: int, peek: bool = False) -> int:
        if addr == self.size_register & ~3:
            return self.chip.flash << 8 * (self.size_register & 3)
        if self.id_register <= addr < self.id_register + 12:
            return _UNIQUE_ID[(addr - self.id_register) >> 2]
        if addr == 0xE0042000:
            return _IDCODE[self.chip.name[:9]]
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
        if found is not None and (found[2] < 0 or self.rcc.get(found[2], 0) >> found[3] & 1):
            name, group, off = found[0], found[1], addr & 0x3FF
            self._check(name, group, off, value)
            # Whatever can change which inputs are listened to
            if (group == "timers" and off in (0x08, 0x18, 0x1C, 0x20) or group == "gpio" and addr not in self.outputs
                    or group == "serial" and (not off and name[:3] in ("SPI", "I2C") or name == "AFIO")):
                self._watch()

    def _check(self, name: str, group: str, off: int, value: int) -> None:
        """Say so when the firmware asks a simulated unit for something that only the chip can do."""
        missing = ""
        if group == "timers":
            timer = self.timers[name]
            if off == 0x08 and value & 7 and (value >> 4 & 7 in (0, 1, 2, 3, 7) and value & 7 > 3):
                missing = "a trigger from another timer or from ETR"
            elif off == 0x08 and value & 0x4000:
                missing = "the external clock input ETR"
            elif off == 0x00 and value & 0x70 and timer.slave not in (1, 2, 3):
                missing = "counting down and centre-aligned counting"
            elif off in (0x48, 0x4C):
                missing = "DMA bursts"
            elif off in (0x20, 0x44) and timer.advanced and timer.bdtr & 0xFF and timer.ccer & 0x444:
                missing = "dead times"
            if off in (0x20, 0x44):                 # an output may have been switched on or off
                self.pins_changed()
        elif group == "usarts":
            if off == 0x14 and value & 0x08:
                missing = "the half duplex mode"
            elif off == 0x10 and value & 0x4800:
                missing = "the LIN and synchronous modes"
        elif name == "FLASH" and off:
            missing = ""
        if missing:
            self.note(f"{name}: {missing} are not simulated" if missing.endswith("s") else f"{name}: {missing} is not simulated")

    # DMA -------------------------------------------------------------------------
    def _controllers(self):
        return [self.serial[name] for name in ("DMA1", "DMA2") if name in self.serial]

    def dma_changed(self) -> None:
        self.dma_active = any(dma.enabled(stream) for dma in self._controllers() for stream in dma.streams)

    def dma_stream(self, request: str):
        """The enabled stream that serves a request, or None."""
        if self.dma_active:
            for dma in self._controllers():
                stream = dma.stream_for(request)
                if stream is not None:
                    return stream
        return None

    def dma_left(self, request: str) -> int | None:
        stream = self.dma_stream(request)
        return stream.ndtr if stream else None

    def _controller(self, stream):
        return next(dma for dma in self._controllers() if stream in dma.streams)

    def dma_push(self, stream, values: list[int], times: int) -> None:
        self._controller(stream).push(stream, values, times)

    def dma_until_flag(self, stream) -> int | None:
        """Items until the next half or full round that somebody waits for."""
        dma = self._controller(stream)
        if not (stream.cr & (dma.IE[1] | dma.IE[2]) or stream.polled):
            return None
        half = (stream.total + 1) // 2
        return half - stream.done if stream.done < half else stream.ndtr

    def dma_pending(self, request: str) -> bool:
        name, _, event = request.partition("_")
        if name in self.timers:
            return self.timers[name].dma_pending(event)
        usart = self.usarts.get(name)
        if usart is not None:
            if event == "TX":
                return bool(usart.cr3 & 0x80 and usart.txe and usart.cr1 & 0x2008 == 0x2008)
            return bool(usart.cr3 & 0x40 and usart.rxne)
        if name.startswith("DAC") and "DAC" in self.serial:
            return self.serial["DAC"].dma_pending(name == "DAC2")
        unit = self.serial.get(name)
        if unit is None:
            return False
        return unit.dma_pending() if name.startswith("ADC") else unit.dma_pending(event)

    def dma_taken(self, request: str) -> None:
        name, _, event = request.partition("_")
        if name in self.timers:
            self.timers[name].dma_taken(event)
        elif name.startswith("DAC"):
            self.serial["DAC"].dma_taken(name == "DAC2")
        elif name.startswith("ADC"):
            self.serial[name].dma_taken()

    def _refresh(self) -> None:
        self._refreshing = True
        try:
            super()._refresh()
            for name in ("TIM1", "TIM8"):
                timer = self.timers.get(name)
                if timer is not None and timer.ccer & 0x444:            # CH1N to CH3N
                    for ch in (4, 5, 6):
                        self._drive_alternate(self.pwm_pins.get((name, ch), ()), timer.pwm_level(ch), self.cycles)
            if self.dma_active:
                for _ in range(64):             # a transfer may raise the next request at once
                    moved = False
                    for dma in self._controllers():
                        moved |= dma.serve()
                    if not moved:
                        break
                    super()._refresh()
        finally:
            self._refreshing = False

    # Events between units ------------------------------------------------------
    def event_at(self, cycle: int) -> None:
        """A unit has something to do at `cycle`, perhaps earlier than what is planned."""
        if cycle < self._due:
            self._due = cycle
            if not self._refreshing:
                self._dirty = True

    def look_at_circuit(self) -> None:
        """A voltage is about to be measured by the program: the pin changes so far have to be solved first."""
        if self.lockstep and self.pin_events and not self._refreshing:
            raise _SyncNeeded

    def pins_changed(self) -> None:
        self.pin_events.append((self.cycles, "GPIOA", 0))

    def is_input_register(self, address: int) -> bool:
        """An input data register of GPIO, whose read may wait for the circuit."""
        return self.waits(address)

    def trigger(self, event: str) -> None:
        """A timer reports an event that a converter may wait for."""
        for name in ("ADC1", "ADC2", "DAC"):
            unit = self.serial.get(name)
            if unit is not None:
                unit.trigger(event, self.cycles)

    def triggers_changed(self) -> None:
        wanted = [event for name in ("ADC1", "ADC2", "DAC") if name in self.serial for event in self.serial[name].triggers()]
        for name, timer in self.timers.items():
            timer.listened = any(event.startswith(f"{name}_") for event in wanted)
            timer.hook()

    def converting(self) -> bool:
        return any(self.serial[name].next != _NEVER for name in ("ADC1", "ADC2") if name in self.serial)

    # Edges on inputs -------------------------------------------------------------
    def _watch(self) -> None:
        """Note which pins have to tell a unit of their edges."""
        watchers: dict[str, list] = {}
        for unit in self.serial.values():
            for port, bit, role in unit.watched():
                watchers.setdefault(port, []).append((bit, unit, role))
                level = self.gpio[port].ext_in >> bit & 1
                if hasattr(unit, "target") and unit.name.startswith("I2C") and unit.target.state == "idle":
                    setattr(unit.target, role.lower(), level)
        for name, timer in self.timers.items():
            for channel in timer.inputs():
                for port, bit, function in self.pwm_pins.get((name, channel), ()):
                    if self._is_input(port, bit, function):
                        watchers.setdefault(port, []).append((bit, timer, channel))
                        timer.levels[channel] = self.gpio[port].ext_in >> bit & 1
        self._watchers = watchers

    def set_port_input(self, port_name: str, value: int) -> None:
        port = self.gpio[port_name]
        old = port.ext_in
        if value == old:
            return
        if self._watchers is None:                          # before the level changes, or this edge goes unheard
            self._watch()
        super().set_port_input(port_name, value)
        changed = old ^ value
        for bit, unit, role in self._watchers.get(port_name, ()):
            if changed >> bit & 1:
                level = value >> bit & 1
                cycle = self.cycles if self.edge_cycle is None else self.edge_cycle
                if type(role) is int:
                    unit.input(role, level, self.cycles)
                else:
                    unit.edge(role, level, cycle)
                self._dirty = True

    def targets(self) -> list[tuple[str, int]]:
        """(port, bit) of the pins of units that are set up as I2C or SPI targets."""
        out = []
        for unit in self.serial.values():
            name = getattr(unit, "name", "")
            if name.startswith("SPI") and unit.is_target and unit.on():
                out += [pin for role in ("SCK", "MISO", "MOSI") for pin in unit.pins(role)]
            elif name.startswith("I2C") and unit.on() and unit.cr1 & 0x400 and unit.oar1 & 0x3FF:
                out += [pin for role in ("SCL", "SDA") for pin in unit.pins(role)]
        return out

    # Resets ----------------------------------------------------------------------
    def watchdog_reset(self, name: str, flag: int) -> None:
        self.warm_reset(flag)
        self.note(f"{name}: the watchdog has reset the chip")

    def warm_reset(self, flag: int) -> None:
        """A reset that the chip makes itself: time, the backup domain and the causes of earlier resets stay."""
        cycles, warnings, sent = self.cycles, list(self.warnings), bytes(self.uart_tx)
        causes = self.rcc.get(self.csr, 0) & 0xFE000000
        kept = {off: self.rcc[off] for off in self.backup if off in self.rcc}
        self._warm = True
        try:
            self.reset()
        finally:
            self._warm = False
        self.cycles = self._systick_sync = cycles
        for timer in self.timers.values():
            timer.sync = cycles
        self.warnings[:] = warnings
        self.uart_tx[:] = sent
        self.rcc.update(kept)
        self.rcc[self.csr] = self.rcc.get(self.csr, 0) & 0x01FFFFFF | causes | flag
        self.pins_changed()

    def reset(self) -> None:
        keep = [unit for unit in getattr(self, "serial", {}).values() if self._warm and getattr(unit, "keeps", False)]
        saved = [dict(vars(unit)) for unit in keep]
        super().reset()
        for unit, state in zip(keep, saved):
            vars(unit).update(state)
        self.dma_active = False
        self._watchers = None

    def _rcc_write(self, off: int, value: int) -> None:
        if off == self.csr and value & 1 << 24:             # RMVF clears the causes
            value &= 0x00FFFFFF
        elif off == self.csr:
            value = value & 0x01FFFFFF | self.rcc.get(off, 0) & 0xFE000000
        super()._rcc_write(off, value)

    def _scs_write(self, addr: int, value: int) -> None:
        if addr == 0xE000ED0C and value >> 16 == 0x05FA and value & 4:          # SYSRESETREQ
            self.warm_reset(1 << 28)
            return
        super()._scs_write(addr, value)

    # Analog outputs --------------------------------------------------------------
    def analog_drive(self, port_name: str, bit: int) -> tuple[float, bool] | None:
        """(fraction of VDDA, buffered) of a pin that a DAC drives."""
        dac = self.serial.get("DAC")
        if dac is None or port_name != "GPIOA" or bit not in (4, 5):
            return None
        return dac.output(bit - 4)

    # Pins ----------------------------------------------------------------------
    def receiving(self, port_name: str, bit: int) -> str | None:
        """The USART whose receiver listens to this pin."""
        for name, pins in self.rx_pins.items():
            for port, number, function in pins:
                if (port, number) == (port_name, bit) and name in self.usarts and self.usarts[name].cr1 & 0x2004 == 0x2004 \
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


# CH1N to CH3N of TIM1 for the values of TIM1_REMAP
_F1_COMPLEMENTS = {0: ("PB13", "PB14", "PB15"), 1: ("PA7", "PB0", "PB1")}


class STM32F1Core(_ChipCore):
    m3, cpuid = True, 0x411FC231
    CLOCKS, CFGR, MUX = _F1_CLOCKS, 0x04, "AFIO"
    OUTPUTS = (0x0C, 0x10, 0x14)
    size_register = 0x1FFFF7E0
    id_register = 0x1FFFF7E8
    rcc_base = 0x40021000
    rcc_reset = {0x00: 0x83, 0x14: 0x14, 0x24: 0x0C000000, -1: 1}
    write_only = frozenset((*(0x40010800 + 0x400 * i + off for i in range(5) for off in (0x10, 0x14)), 0x40010414))

    def __init__(self, name: str = "STM32F103C8", clock_hz: float = 8e6, strict_clock_gate: bool = True) -> None:
        super().__init__(name, clock_hz, strict_clock_gate)

    def _make_units(self) -> None:
        self.gpio = {name: F1Port() for name in _PORTS}
        self._make_timers()
        no_pins = {"SCK": (), "MISO": (), "MOSI": (), "NSS": ()}
        self.serial = {
            "I2C1": I2cUnit(self, PINS={"SCL": (), "SDA": ()}, pin_hint="an alternate function open-drain output"),
            "I2C2": I2cUnit(self, name="I2C2", PINS={"SCL": (("GPIOB", 10),), "SDA": (("GPIOB", 11),)}, irq=(33, 34),
                            pin_hint="an alternate function open-drain output"),
            "SPI1": SpiUnit(self, PINS=no_pins, pin_hint="an alternate function output"),
            "SPI2": SpiUnit(self, name="SPI2", PINS={"SCK": (("GPIOB", 13),), "MISO": (("GPIOB", 14),), "MOSI": (("GPIOB", 15),),
                                                     "NSS": (("GPIOB", 12),)},
                            irq=(36,), apb=1, pin_hint="an alternate function output"),
            "ADC1": F1Adc(self), "ADC2": F1Adc(self, name="ADC2"), "AFIO": _Afio(self), "EXTI": _Exti(self), "FLASH": _Flash(self),
            "CRC": Crc(self), "IWDG": Iwdg(self, lsi=40000.0), "WWDG": Wwdg(self), "PWR": Pwr(self), "BKP": Bkp(self),
            "RTC": F1Rtc(self), "DMA1": F1Dma(self)}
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
        self.pwm_pins = {(name, ch): (_port(pin),) for name in self.timers for ch, pin in enumerate(pins.get(name, ()))}
        complements = _F1_COMPLEMENTS.get(mapr >> 6 & 3, ())
        self.pwm_pins.update({("TIM1", 4 + ch): (_port(pin),) for ch, pin in enumerate(complements)})
        spi = dict(zip(("SCK", "MISO", "MOSI"), pins["SPI1"]), NSS="PA15" if mapr & 1 else "PA4")
        self.serial["SPI1"].PINS = {role: (_port(pin)[:2],) for role, pin in spi.items()}
        self.serial["I2C1"].PINS = {role: (_port(pin)[:2],) for role, pin in zip(("SCL", "SDA"), pins["I2C1"])}
        debug = mapr >> 24 & 7
        self.held = {pin for pin, (_, _, free) in _DEBUG_PINS.items() if debug not in free}
        if self.cycles:
            self.pin_events.append((self.cycles, "GPIOA", 0))

    # Clocks --------------------------------------------------------------------
    def bus_divider(self, apb: int) -> int:
        factor = self.rcc.get(0x04, 0) >> (8 if apb == 1 else 11) & 7
        return 1 if factor < 4 else 2 << factor - 4

    def _bit_cycles(self, usart: _Usart) -> int:            # without OVER8
        return max((usart.brr & 0xFFFF) * self.bus_divider(usart.apb), 8)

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
        if role in unit.input_roles():      # an input, not an alternate function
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
    """F401, F405 and F411. GPIO, RCC and ADC are those of `CortexMCore`; they have TIM1 and USART6 besides."""
    CLOCKS = _F4_CLOCKS
    OUTPUTS = (0x14, 0x18)
    size_register = 0x1FFF7A22
    id_register = 0x1FFF7A10
    csr, backup = 0x74, (0x70,)
    rcc_reset = {**CortexMCore.rcc_reset, 0x74: 0x0E000000}
    write_only = frozenset((*(0x40020000 + 0x400 * i + 0x18 for i in range(5)), 0x40013C14))

    def __init__(self, name: str = "STM32F411CE", clock_hz: float = 16e6, strict_clock_gate: bool = True) -> None:
        super().__init__(name, clock_hz, strict_clock_gate)

    def _make_units(self) -> None:
        self.gpio = {name: GPIOPort() for name in _PORTS}
        self._make_timers()
        spi2 = {"SCK": _wires("PB10 PB13"), "MISO": _wires("PB14 PC2"), "MOSI": _wires("PB15 PC3"), "NSS": _wires("PB12 PB9")}
        spi3 = {"SCK": _wires("PB3 PC10"), "MISO": _wires("PB4 PC11"), "MOSI": _wires("PB5 PC12"), "NSS": _wires("PA4 PA15")}
        units = {"I2C1": I2cUnit(self), "I2C2": I2cUnit(self, name="I2C2", PINS={"SCL": _wires("PB10"), "SDA": _wires("PB11")}, irq=(33, 34)),
                 "I2C3": I2cUnit(self, name="I2C3", PINS={"SCL": _wires("PA8"), "SDA": _wires("PC9")}, irq=(72, 73)),
                 "SPI1": SpiUnit(self), "SPI2": SpiUnit(self, name="SPI2", PINS=spi2, irq=(36,), apb=1),
                 "SPI3": SpiUnit(self, name="SPI3", PINS=spi3, irq=(51,), apb=1, FUNCTION=6, pin_hint="the alternate function AF6"),
                 "SYSCFG": _Mux(self), "EXTI": _Exti(self), "FLASH": _Flash(self), "ADC1": F4Adc(self), "CRC": Crc(self), "IWDG": Iwdg(self),
                 "WWDG": Wwdg(self), "PWR": Pwr(self), "RTC": F4Rtc(self), "DAC": Dac(self), "DMA1": F4Dma(self),
                 "DMA2": F4Dma(self, name="DMA2", irq=(56, 57, 58, 59, 60, 68, 69, 70))}
        self.serial = {name: unit for name, unit in units.items() if name in self.chip.units}
        more = self.chip.name[:9] not in ("STM32F405", "STM32F407")     # USART6 on PA11 and PA12 is for the F401 and F411 only
        self.tx_pins = {"USART1": _ports("PA9:7 PB6:7"), "USART2": _ports("PA2:7 PD5:7"), "USART3": _ports("PB10:7 PC10:7 PD8:7"),
                        "USART6": _ports("PC6:8 PA11:8" if more else "PC6:8"), "UART4": _ports("PA0:8 PC10:8"), "UART5": _ports("PC12:8")}
        self.rx_pins = {"USART1": _ports("PA10:7 PB7:7"), "USART2": _ports("PA3:7 PD6:7"), "USART3": _ports("PB11:7 PC11:7 PC5:7 PD9:7"),
                        "USART6": _ports("PC7:8 PA12:8" if more else "PC7:8"), "UART4": _ports("PA1:8 PC11:8"), "UART5": _ports("PD2:8")}
        self.tx_pins = {name: pins for name, pins in self.tx_pins.items() if name in self.usarts}
        self.rx_pins = {name: pins for name, pins in self.rx_pins.items() if name in self.usarts}
        more_pins = {("TIM1", ch): f"PA{8 + ch}:1" for ch in range(4)}
        more_pins |= {("TIM8", ch): f"PC{6 + ch}:3" for ch in range(4)}
        more_pins |= {("TIM9", 0): "PA2:3", ("TIM9", 1): "PA3:3", ("TIM10", 0): "PB8:3", ("TIM11", 0): "PB9:3", ("TIM12", 0): "PB14:9",
                      ("TIM12", 1): "PB15:9", ("TIM13", 0): "PA6:9", ("TIM14", 0): "PA7:9", ("TIM1", 4): "PA7:1 PB13:1",
                      ("TIM1", 5): "PB0:1 PB14:1", ("TIM1", 6): "PB1:1 PB15:1", ("TIM8", 4): "PA5:3 PA7:3", ("TIM8", 5): "PB0:3 PB14:3",
                      ("TIM8", 6): "PB1:3 PB15:3"}
        pins = {**_PWM_PINS, **{key: _ports(text) for key, text in more_pins.items()}}
        self.pwm_pins = {key: places for key, places in pins.items() if key[0] in self.timers}
        self._map()

    def reset(self) -> None:
        super().reset()
        self._watchers = None
        for name, moder, pupdr, ospeedr in (("GPIOA", 0xA8000000, 0x64000000, 0x0C000000), ("GPIOB", 0x280, 0x100, 0xC0)):
            port = self.gpio[name]          # the debug pins start in their alternate function
            port.moder, port.pupdr, port.ospeedr = moder, pupdr, ospeedr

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
