"""ADC1 of the STM32F1 (after RM0041 chapter 10) and F4 (after RM0368 chapter 11): sequences, injected channels, triggers, DMA.

Conversions take their sampling and conversion time. The voltages are those of the last look at the circuit.
With DMA, nobody being asked after every conversion, they are moved in groups at most 100 us apart.
"""

from __future__ import annotations

from .stm32_exti import _Plain
from .stm32_serial import NEVER

LAG = 100e-6                # how late a conversion may reach the memory while nothing asks for it


class Adc(_Plain):
    irq = (18,)
    name = "ADC1"
    # Typical values of the data sheets: temperature sensor at 25 degrees and the reference
    INTERNAL: dict = {}
    temperature_channels: tuple[int, ...] = (16,)

    def reset(self) -> None:
        super().reset()
        self.sr = self.cr1 = self.cr2 = self.result = 0
        self.injected = [0, 0, 0, 0]
        self.pos = 0
        self.end = self.next = self.next_injected = NEVER
        self.channels: list[int] = []
        self.times: list[int] = []
        self.polled = False
        self.dma_ready = False              # a result waits for the DMA controller

    # What the family decides ----------------------------------------------------
    def clock_divider(self) -> int:
        raise NotImplementedError

    def conversion_cycles(self, channel: int) -> int:
        raise NotImplementedError

    def reference_on(self) -> bool:
        raise NotImplementedError

    def full_scale(self) -> int:
        return 4095

    def dma_on(self) -> bool:
        return bool(self.cr2 & 0x100)

    def align(self, value: int) -> int:
        return value << 4 if self.cr2 & 0x800 else value

    # Sequences -------------------------------------------------------------------
    def _rank(self, rank: int) -> int:
        regs = self.regs
        sequence = regs.get(0x34, 0) | regs.get(0x30, 0) << 30 | (regs.get(0x2C, 0) & 0xFFFFF) << 60
        return sequence >> 5 * rank & 31

    def _load_sequence(self) -> None:
        count = (self.regs.get(0x2C, 0) >> 20 & 15) + 1 if self.cr1 & 0x100 else 1
        if self.cr1 & 0x800:
            self.core.note(f"{self.name}: the discontinuous mode is not simulated, the whole sequence is converted")
        self.channels = [self._rank(i) for i in range(count)]
        self.times = [self.conversion_cycles(c) for c in self.channels]

    def volts(self, channel: int) -> float:
        core = self.core
        if channel == 18 and self.vbat_on():
            return core.vref / self.VBAT_DIVIDER
        if channel == 17 or channel in self.temperature_channels:
            return self.INTERNAL[channel] if self.reference_on() else 0.0
        if channel == 18:
            return 0.0
        return core.adc_inputs.get(channel, core.adc_volts)

    VBAT_DIVIDER = 2

    def vbat_on(self) -> bool:
        return False

    def value(self, channel: int) -> int:
        full = self.full_scale()
        return max(0, min(full, round(self.volts(channel) / self.core.vref * full)))

    # Starting ----------------------------------------------------------------------
    def start(self, at: int) -> None:
        """A start of the regular group, by software or a trigger."""
        if not self.cr2 & 1 or self.next != NEVER:
            return
        self.core.look_at_circuit()
        self._load_sequence()
        self.pos = 0
        self.next = at + self.times[0]
        self.sr = self.sr | 0x10
        self._plan()

    def start_injected(self, at: int) -> None:
        if not self.cr2 & 1 or self.next_injected != NEVER:
            return
        self.core.look_at_circuit()
        length = (self.regs.get(0x38, 0) >> 20 & 3) + 1
        self.next_injected = at + sum(self.conversion_cycles(c) for c in self._injected_channels(length))
        self.sr |= 8
        self._plan()

    def _injected_channels(self, length: int) -> list[int]:
        """With fewer than four, the last fields of JSQR count."""
        jsqr = self.regs.get(0x38, 0)
        return [jsqr >> 5 * i & 31 for i in range(4 - length, 4)]

    # Events ------------------------------------------------------------------------
    def run(self, now: int) -> None:
        if self.next_injected <= now:
            self._finish_injected()
        if self.next <= now:
            self._convert_until(now)
        if self.end <= now:
            self._plan()

    def _stream(self):
        return self.core.dma_stream(self.name) if self.dma_on() else None

    def _convert_until(self, now: int) -> None:
        stream = self._stream()
        count = len(self.channels)
        if stream is not None and self.cr2 & 2 and not self.cr1 & 0x800080 and self.pos == 0 and self.sr & 0x20 == 0:
            period = sum(self.times)
            periods = (now - self.next + self.times[0]) // period
            if periods > 1:             # all but the last whole round at once: nobody sees the values in between
                values = [self.align(self.value(c)) for c in self.channels]
                self.core.dma_push(stream, values, periods - 1)
                self.result = values[-1]
                self.next += (periods - 1) * period
        while self.next <= now:
            at = self.next
            channel = self.channels[self.pos]
            value = self.value(channel)
            self._watch(channel, value, False)
            unread = self.sr & 2 and self.dma_ready
            self.result = self.align(value)
            self.pos += 1
            last = self.pos >= count
            if last and self.cr1 & 0x400 and self.next_injected == NEVER:        # JAUTO
                self.start_injected(at)
            if last:
                self.pos = 0
                self.next = at + self.times[0] if self.cr2 & 2 else NEVER
            else:
                self.next = at + self.times[self.pos]
            self._converted(last, unread)
        self.core._dirty = True

    def _converted(self, last: bool, unread: bool) -> None:
        raise NotImplementedError

    def offer(self) -> None:
        """A result for the DMA controller, which takes it at once if a stream is ready."""
        stream = self.core.dma_stream(self.name)
        if stream is None:
            self.dma_ready = True
            return
        self.dma_ready = False
        self.sr &= ~2
        self.core.dma_push(stream, [self.result], 1)

    def dma_pending(self) -> bool:
        return self.dma_on() and self.dma_ready

    def dma_taken(self) -> None:
        self.dma_ready = False

    def _finish_injected(self) -> None:
        length = (self.regs.get(0x38, 0) >> 20 & 3) + 1
        self.next_injected = NEVER
        for i, channel in enumerate(self._injected_channels(length)):
            value = self.value(channel)
            self._watch(channel, value, True)
            result = self.align(value - (self.regs.get(0x14 + 4 * i, 0) & 0xFFF))
            if self.cr2 & 0x800:                # left-aligned, the sign takes the place above the value
                result >>= 1
            self.injected[i] = result & 0xFFFF
        self.sr |= 4
        self.core._dirty = True

    def _watch(self, channel: int, value: int, injected: bool) -> None:
        """The analog watchdog."""
        cr1 = self.cr1
        if not cr1 & (0x400000 if injected else 0x800000) or cr1 & 0x200 and channel != cr1 & 31:
            return
        if value > self.regs.get(0x24, 0xFFF) or value < self.regs.get(0x28, 0):
            self.sr |= 1

    def _plan(self) -> None:
        """The cycle of the next event that something else can see."""
        end = self.next_injected
        if self.next != NEVER:
            stream = self._stream()
            if self.cr1 & 0x800060 or self.polled and stream is None:
                end = min(end, self.next)
            else:
                items = self.core.dma_until_flag(stream) if stream is not None else None
                target = self.core.cycles + max(1, round(LAG * self.core.clock_hz))
                if items is not None:
                    target = min(target, self.next + (items - 1) * sum(self.times) // len(self.times))
                end = min(end, max(self.next, target))
        self.end = end
        if end != NEVER:
            self.core.event_at(end)

    def request(self) -> bool:
        return bool(self.sr & 2 and self.cr1 & 0x20 or self.sr & 4 and self.cr1 & 0x80 or self.sr & 1 and self.cr1 & 0x40
                    or self.sr & 0x20 and self.cr1 & 0x4000000)

    def steady(self, off: int) -> bool:
        return off != 0x4C                   # a poll of SR has planned the end of the conversion as an event

    # Registers -----------------------------------------------------------------------
    def read(self, off: int, peek: bool) -> int:
        if off == 0x00:
            if not peek and not self.polled and self.next != NEVER:
                self.polled = True
                self._plan()
            return self.sr
        if off == 0x04:
            return self.cr1
        if off == 0x08:
            return self.cr2
        if off == 0x4C:
            if not peek:
                if self.sr & 2:
                    self.core.effects += 1
                self.sr &= ~2
                self.dma_ready = False
                self.after_read()
            return self.result
        if 0x3C <= off <= 0x48:
            return self.injected[(off - 0x3C) >> 2]
        return self.regs.get(off, 0xFFF if off == 0x24 else 0)

    def after_read(self) -> None:
        pass

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            self.sr &= value
        elif off == 0x04:
            self.cr1 = value
        elif off == 0x08:
            self._control(value)
        else:
            self.regs[off] = value
        self._plan()

    def _stop(self) -> None:
        self.next = self.next_injected = self.end = NEVER
        self.dma_ready = False

    def _control(self, value: int) -> None:
        raise NotImplementedError


class F1Adc(Adc):
    """ADC1 or ADC2 of the F103."""
    SAMPLE = (1.5, 7.5, 13.5, 28.5, 41.5, 55.5, 71.5, 239.5)
    INTERNAL = {16: 1.43, 17: 1.20}
    # RM0041 tables 59 and 60; an event of a timer is named as the timer reports it
    REGULAR = ("TIM1_CC1", "TIM1_CC2", "TIM1_CC3", "TIM2_CC2", "TIM3_TRGO", "TIM4_CC4", "EXTI11", "")
    INJECTED = ("TIM1_TRGO", "TIM1_CC4", "TIM2_TRGO", "TIM2_CC1", "TIM3_CC4", "TIM4_TRGO", "EXTI15", "")

    def dma_on(self) -> bool:
        return bool(self.cr2 & 0x100) and self.name == "ADC1"

    def clock_divider(self) -> int:
        return 2 * ((self.core.rcc.get(0x04, 0) >> 14 & 3) + 1) * self.core.bus_divider(2)

    def conversion_cycles(self, channel: int) -> int:
        register, shift = (0x10, 3 * channel) if channel < 10 else (0x0C, 3 * (channel - 10))
        return round((self.SAMPLE[self.regs.get(register, 0) >> shift & 7] + 12.5) * self.clock_divider())

    def reference_on(self) -> bool:
        return bool(self.cr2 & 1 << 23)

    def _converted(self, last: bool, unread: bool) -> None:
        if last:
            self.sr |= 2
        if self.dma_on():                   # a request after every conversion, whatever EOC says
            self.offer()

    def triggers(self) -> list[str]:
        """The events of timers that the ADC waits for."""
        out = []
        if self.cr2 & 1 << 20:
            out.append(self.REGULAR[self.cr2 >> 17 & 7])
        if self.cr2 & 1 << 15:
            out.append(self.INJECTED[self.cr2 >> 12 & 7])
        return [name for name in out if name]

    def trigger(self, name: str, at: int) -> None:
        if self.cr2 & 1 << 20 and self.REGULAR[self.cr2 >> 17 & 7] == name:
            self.start(at)
        if self.cr2 & 1 << 15 and self.INJECTED[self.cr2 >> 12 & 7] == name:
            self.start_injected(at)

    def _control(self, value: int) -> None:
        old = self.cr2
        again = bool(old & 1 and value == old)              # ADON written once more, nothing else changed
        value &= ~0xC                                       # calibration and its reset take no time here
        self.cr2 = value & ~(3 << 21)
        if not value & 1:
            self._stop()
            return
        software = again
        if value & 1 << 22:                                  # SWSTART
            if old & 1 and value & 1 << 20 and value >> 17 & 7 == 7:
                software = True
            else:
                self.core.note(f"{self.name}: SWSTART does nothing without ADON, EXTTRIG and EXTSEL = 111, as on the chip")
        if value & 1 << 21:                                  # JSWSTART
            if value & 1 << 15 and value >> 12 & 7 == 7:
                self.start_injected(self.core.cycles)
            else:
                self.core.note(f"{self.name}: JSWSTART does nothing without JEXTTRIG and JEXTSEL = 111, as on the chip")
        if any(name.startswith("EXTI") for name in self.triggers()):
            self.core.note(f"{self.name}: conversions started by a pin are not simulated")
        if self.cr2 & 0x100 and self.name != "ADC1":
            self.core.note(f"{self.name} has no DMA request on the chip")
        self.core.triggers_changed()
        if software:
            self.start(self.core.cycles)


class F4Adc(Adc):
    """ADC1 of the F401, F405 and F411, with the registers that all converters share."""
    SAMPLE = (3, 15, 28, 56, 84, 112, 144, 480)
    INTERNAL = {16: 0.76, 17: 1.21, 18: 0.76}
    REGULAR = ("TIM1_CC1", "TIM1_CC2", "TIM1_CC3", "TIM2_CC2", "TIM2_CC3", "TIM2_CC4", "TIM2_TRGO", "TIM3_CC1", "TIM3_TRGO",
               "TIM4_CC4", "TIM5_CC1", "TIM5_CC2", "TIM5_CC3", "TIM8_CC1", "TIM8_TRGO", "EXTI11")
    INJECTED = ("TIM1_CC4", "TIM1_TRGO", "TIM2_CC1", "TIM2_TRGO", "TIM3_CC2", "TIM3_CC4", "TIM4_CC1", "TIM4_CC2", "TIM4_CC3",
                "TIM4_TRGO", "TIM5_CC4", "TIM5_TRGO", "TIM8_CC2", "TIM8_CC3", "TIM8_CC4", "EXTI15")

    def reset(self) -> None:
        super().reset()
        self.transferred = False            # the DMA has finished: with DDS = 0 no more requests

    @property
    def temperature_channels(self) -> tuple[int, ...]:
        """RM0368 names both 16 and 18 for the F401."""
        return {"STM32F405": (16,), "STM32F401": (16, 18)}.get(self.core.chip.name[:9], (18,))

    @property
    def VBAT_DIVIDER(self) -> int:
        """RM0368 11.10 for the F401; the F411 is taken to be the same."""
        return 2 if self.core.chip.name.startswith("STM32F405") else 4

    def clock_divider(self) -> int:
        return 2 * ((self.regs.get(0x304, 0) >> 16 & 3) + 1) * self.core.bus_divider(2)

    def bits(self) -> int:
        return (12, 10, 8, 6)[self.cr1 >> 24 & 3]

    def full_scale(self) -> int:
        return (1 << self.bits()) - 1

    def align(self, value: int) -> int:
        if not self.cr2 & 0x800:
            return value
        return value << 2 if self.bits() == 6 else value << 16 - self.bits()       # RM0368 11.4

    def conversion_cycles(self, channel: int) -> int:
        register, shift = (0x10, 3 * channel) if channel < 10 else (0x0C, 3 * (channel - 10))
        return (self.SAMPLE[self.regs.get(register, 0) >> shift & 7] + self.bits()) * self.clock_divider()

    def reference_on(self) -> bool:
        return bool(self.regs.get(0x304, 0) & 1 << 23)

    def vbat_on(self) -> bool:
        return bool(self.regs.get(0x304, 0) & 1 << 22)

    def _converted(self, last: bool, unread: bool) -> None:
        if unread and (self.cr2 & 0x200 or self.cr2 & 0x400) and not self.transferred:
            self.sr |= 0x20                     # OVR: no more requests until it is cleared
        if last or self.cr2 & 0x400:
            self.sr |= 2
        if self.cr2 & 0x100 and not self.sr & 0x20 and not self.transferred:
            self.offer()

    def offer(self) -> None:
        stream = self.core.dma_stream(self.name)
        super().offer()
        if stream is not None and not stream.cr & 1 and not self.cr2 & 0x200:
            self.transferred = True

    def dma_on(self) -> bool:
        return bool(self.cr2 & 0x100) and not self.sr & 0x20 and not self.transferred

    def after_read(self) -> None:
        pass

    def triggers(self) -> list[str]:
        out = []
        if self.cr2 & 3 << 28:
            out.append(self.REGULAR[self.cr2 >> 24 & 15])
        if self.cr2 & 3 << 20:
            out.append(self.INJECTED[self.cr2 >> 16 & 15])
        return out

    def trigger(self, name: str, at: int) -> None:
        if self.cr2 & 3 << 28 and self.REGULAR[self.cr2 >> 24 & 15] == name:
            self.start(at)
        if self.cr2 & 3 << 20 and self.INJECTED[self.cr2 >> 16 & 15] == name:
            self.start_injected(at)

    def _control(self, value: int) -> None:
        if not value & 0x100 or not self.cr2 & 0x100:
            self.transferred = False
        self.cr2 = value & ~(1 << 30 | 1 << 22)
        if not value & 1:
            self._stop()
            return
        if self.cr2 & 0x100 and self.dma_ready is False and self.sr & 2 and self.core.dma_stream(self.name) is not None:
            self.sr &= ~2
        if any(name.startswith("EXTI") for name in self.triggers()):
            self.core.note(f"{self.name}: conversions started by a pin are not simulated")
        self.core.triggers_changed()
        if value & 1 << 22:
            self.start_injected(self.core.cycles)
        if value & 1 << 30:
            self.start(self.core.cycles)

    def read(self, off: int, peek: bool) -> int:
        if off == 0x300:
            return self.sr & 0x3F
        if off >= 0x100 and off != 0x304:
            self.core.note("ADC2 and ADC3 are not simulated")
            return 0
        return super().read(off, peek)

    def write(self, off: int, value: int) -> None:
        if off >= 0x100 and off != 0x304:
            self.core.note("ADC2 and ADC3 are not simulated")
            return
        if off == 0x304 and value & 0x1F:
            self.core.note("ADC: the dual and triple modes are not simulated")
        super().write(off, value)
