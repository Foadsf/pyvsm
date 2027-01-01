"""Smaller units of the STM32 parts: CRC, the two watchdogs, PWR, backup registers, RTC and DAC.

After RM0041 (F1) and RM0368 (F4); what is not modelled says so.
"""

from __future__ import annotations

import datetime

from .stm32_exti import _Plain
from .stm32_serial import NEVER

LSE = 32768.0
EPOCH = datetime.datetime(2000, 1, 1)


def _bcd(value: int) -> int:
    return value // 10 << 4 | value % 10


def _decimal(value: int) -> int:
    return (value >> 4) * 10 + (value & 15)


class Crc(_Plain):
    """CRC-32 with polynomial 0x04C11DB7 over whole words, most significant bit first (RM0368 chapter 4)."""
    name = "CRC"

    def reset(self) -> None:
        super().reset()
        self.value = 0xFFFFFFFF

    def steady(self, off: int) -> bool:
        return True

    def read(self, off: int, peek: bool) -> int:
        return self.value if off == 0 else self.regs.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0:
            crc = self.value ^ value
            for _ in range(32):
                crc = (crc << 1 ^ 0x04C11DB7 if crc & 0x80000000 else crc << 1) & 0xFFFFFFFF
            self.value = crc
        elif off == 4:
            self.regs[4] = value & 0xFF
        elif off == 8 and value & 1:
            self.value = 0xFFFFFFFF


class Iwdg(_Plain):
    """Independent watchdog: its own oscillator, and a reset when it is not fed."""
    name = "IWDG"
    lsi = 32000.0                   # 40000 on the F1

    def reset(self) -> None:
        super().reset()
        self.prescaler, self.reload, self.unlocked, self.running = 0, 0xFFF, False, False

    def _restart(self) -> None:
        if self.running:
            seconds = (self.reload + 1) * (4 << min(self.prescaler, 6)) / self.lsi
            self.end = self.core.cycles + max(1, round(seconds * self.core.clock_hz))
            self.core.event_at(self.end)

    def run(self, now: int) -> None:
        if self.end <= now:
            self.end = NEVER
            self.core.watchdog_reset("IWDG", 1 << 29)

    def read(self, off: int, peek: bool) -> int:
        return {0x04: self.prescaler, 0x08: self.reload}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            key = value & 0xFFFF
            self.unlocked = key == 0x5555
            if key == 0xCCCC:
                self.running = True
                self._restart()
            elif key == 0xAAAA:
                self._restart()
        elif self.unlocked and off == 0x04:
            self.prescaler = value & 7
        elif self.unlocked and off == 0x08:
            self.reload = value & 0xFFF


class Wwdg(_Plain):
    """Window watchdog on APB1: fed too early or too late, it resets."""
    name = "WWDG"
    irq = (0,)

    def reset(self) -> None:
        super().reset()
        self.cr, self.cfr, self.flag, self.sync = 0x7F, 0x7F, 0, 0
        self.warned = False                 # the counter has reached 0x40 since it was last written

    def _step(self) -> int:
        """CPU cycles of one count: PCLK1 / 4096 / 2^WDGTB."""
        return 4096 * (1 << (self.cfr >> 7 & 3)) * self.core.bus_divider(1)

    def _counter(self, now: int) -> int:
        return (self.cr & 0x7F) - (now - self.sync) // self._step()

    def _plan(self) -> None:
        if not self.cr & 0x80:
            self.end = NEVER
            return
        target = 0x3F if self.warned else 0x40                  # the flag goes up with its interrupt off, too
        self.end = self.sync + max(1, (self.cr & 0x7F) - target) * self._step()
        self.core.event_at(self.end)

    def request(self) -> bool:
        return bool(self.flag and self.cfr & 0x200)

    def run(self, now: int) -> None:
        if self.end > now:
            return
        if self._counter(now) < 0x40:
            self.end = NEVER
            self.core.watchdog_reset("WWDG", 1 << 30)
            return
        self.flag, self.warned = 1, True
        self.cr2 = self.cfr >> 9 & 1
        self.core._dirty = True
        self._plan()

    def steady(self, off: int) -> bool:
        return off != 0x00

    def read(self, off: int, peek: bool) -> int:
        if off == 0x00:
            if not peek:
                self.core.effects += 1
            return self.cr & 0x80 | (self._counter(self.core.cycles) & 0x7F if self.cr & 0x80 else self.cr & 0x7F)
        return {0x04: self.cfr, 0x08: self.flag}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        now = self.core.cycles
        if off == 0x00:
            early = self.cr & 0x80 and self._counter(now) > self.cfr & 0x7F
            self.cr, self.sync, self.warned = self.cr & 0x80 | value & 0xFF, now, value & 0x7F <= 0x40
            if self.cr & 0x80 and (early or not value & 0x40):
                self.core.watchdog_reset("WWDG", 1 << 30)
                return
        elif off == 0x04:
            self.cfr = value & 0x3FF
        elif off == 0x08:
            self.flag &= value & 1
        self.cr2 = self.cfr >> 9 & 1
        self._plan()


class Pwr(_Plain):
    """Power control: what matters is DBP, which opens the backup registers and the RTC."""
    name = "PWR"

    def reset(self) -> None:
        super().reset()
        name = self.core.chip.name                  # the voltage scale: RM0368 for the F401, the F411 is taken to be the same
        self.regs[0] = 0 if self.core.chip.family != "F4" else 0x4000 if name.startswith("STM32F405") else 0x8000

    def read(self, off: int, peek: bool) -> int:
        if off == 0x04:
            ready = 1 << 14 if self.core.chip.family == "F4" else 0          # VOSRDY
            return self.regs.get(4, 0) | ready
        return self.regs.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            value &= ~0xC                                                    # CWUF and CSBF read as 0
        self.regs[off] = value

    @property
    def open(self) -> bool:
        return bool(self.regs.get(0, 0) & 0x100)


def _locked(core, name: str) -> bool:
    if core.serial["PWR"].open:
        return False
    core.note(f"{name}: writing needs DBP in PWR_CR, as on the chip")
    return True


class Bkp(_Plain):
    """Backup registers of the F103; they survive a reset."""
    name = "BKP"
    keeps = True

    def write(self, off: int, value: int) -> None:
        if not _locked(self.core, self.name):
            self.regs[off] = value & 0xFFFF


class _Clocked(_Plain):
    """What both real time clocks share: the source chosen in the RCC and time counted in ticks."""
    name = "RTC"
    keeps = True

    def source_hz(self, register: int, lsi: float, hse: float) -> float:
        control = self.core.rcc.get(register, 0)
        source = control >> 8 & 3
        if source and not control & 0x8000:                 # RTCEN
            return 0.0
        return (0.0, LSE, lsi, hse)[source]

    def request(self) -> tuple:
        raise NotImplementedError


class F1Rtc(_Clocked):
    """A 32-bit counter of seconds, or of whatever the prescaler makes (after RM0041)."""
    irq = (3, 41)               # RTC, RTCAlarm (EXTI line 17)

    def reset(self) -> None:
        super().reset()
        self.crh, self.flags, self.prl, self.alarm, self.base, self.sync = 0, 0, 0x8000, 0xFFFFFFFF, 0, 0
        self.config = False

    def _period(self) -> float:
        """CPU cycles of one tick of the counter, 0 while it stands."""
        hz = self.source_hz(0x20, 40000.0, 8e6 / 128)
        return (self.prl + 1) / hz * self.core.clock_hz if hz else 0.0

    def counter(self) -> int:
        period = self._period()
        return (self.base + int((self.core.cycles - self.sync) / period)) & 0xFFFFFFFF if period else self.base

    def _settle(self) -> None:
        """Take the time that has passed into the counter, and note what it crossed."""
        period = self._period()
        if not period:
            self.sync = self.core.cycles
            return
        ticks = int((self.core.cycles - self.sync) / period)
        if ticks <= 0:
            return
        if (self.alarm - self.base) % (1 << 32) < ticks:
            self.flags |= 2
            exti = self.core.serial["EXTI"]
            if exti.rtsr & 1 << 17:
                exti.pr |= 1 << 17
        self.flags |= 1
        self.base = (self.base + ticks) & 0xFFFFFFFF
        self.sync += ticks * period

    def _plan(self) -> None:
        period, exti = self._period(), self.core.serial["EXTI"]
        alarm = self.crh & 2 or exti.cr2 & 1 << 17
        self.cr2 = 1 if self.crh or alarm else 0
        if not period or not (self.crh & 5 or alarm):
            self.end = NEVER
            return
        ticks = 1 if self.crh & 5 else (self.alarm - self.base) % (1 << 32) + 1
        self.end = int(self.sync + ticks * period) + 1
        self.core.event_at(self.end)

    def run(self, now: int) -> None:
        if self.end <= now:
            self._settle()
            self._plan()
            self.core._dirty = True

    def request(self) -> tuple:
        exti = self.core.serial["EXTI"]
        return bool(self.flags & self.crh & 7), bool(exti.pr & exti.cr2 & 1 << 17)

    def steady(self, off: int) -> bool:
        return False

    def read(self, off: int, peek: bool) -> int:
        self._settle()
        if not peek and off != 0x00:
            self.core.effects += 1
        if off == 0x04:
            return self.flags | 8 | self.config << 4 | 0x20              # RSF and RTOFF
        if off in (0x10, 0x14):
            period = self._period()
            left = self.prl - int((self.core.cycles - self.sync) % period / period * (self.prl + 1)) if period else self.prl
            return left >> 16 if off == 0x10 else left & 0xFFFF
        counter = self.base
        return {0x00: self.crh, 0x18: counter >> 16, 0x1C: counter & 0xFFFF, 0x20: self.alarm >> 16, 0x24: self.alarm & 0xFFFF}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if _locked(self.core, self.name):
            return
        self._settle()
        value &= 0xFFFF
        if off == 0x00:
            self.crh = value & 7
        elif off == 0x04:
            self.flags &= value & 7
            self.config = bool(value & 0x10)
        elif not self.config:
            self.core.note("RTC: its registers are written in configuration mode (CNF in RTC_CRL) only")
        elif off == 0x08:
            self.prl = self.prl & 0xFFFF | (value & 15) << 16
        elif off == 0x0C:
            self.prl = self.prl & ~0xFFFF | value
        elif off in (0x18, 0x1C):
            self.base = self.base & 0xFFFF | value << 16 if off == 0x18 else self.base & ~0xFFFF | value
            self.sync = self.core.cycles
        elif off in (0x20, 0x24):
            self.alarm = self.alarm & 0xFFFF | value << 16 if off == 0x20 else self.alarm & ~0xFFFF | value
        self._plan()


class F4Rtc(_Clocked):
    """Calendar, alarm A, wake-up timer and backup registers (after RM0368)."""
    irq = (41, 3)               # Alarm (EXTI line 17), WKUP (EXTI line 22)

    def reset(self) -> None:
        super().reset()
        self.seconds, self.sync, self.cr, self.flags, self.prer, self.wutr = 0, 0, 0, 0, 0x007F00FF, 0xFFFF
        self.alarm, self.tr, self.dr = 0, 0, 0x2101
        self.unlocked, self.key, self.init = False, 0, False
        self.weekday_offset = 0
        self.wake = NEVER

    def _second(self) -> float:
        """CPU cycles of a calendar second, 0 while the clock stands."""
        hz = self.source_hz(0x70, 32000.0, 1e6)
        return ((self.prer >> 16 & 0x7F) + 1) * ((self.prer & 0x7FFF) + 1) / hz * self.core.clock_hz if hz else 0.0

    def _settle(self) -> None:
        second = self._second()
        if not second or self.init:
            self.sync = self.core.cycles
            return
        passed = int((self.core.cycles - self.sync) / second)
        if passed <= 0:
            return
        if self.cr & 0x100 and any(self._matches(self.seconds + k) for k in range(1, min(passed, 172800) + 1)):
            self._flag(0x100, 17)
        self.seconds += passed
        self.sync += passed * second

    def _flag(self, bit: int, line: int) -> None:
        self.flags |= bit
        exti = self.core.serial["EXTI"]
        if exti.rtsr & 1 << line:
            exti.pr |= 1 << line

    def _matches(self, seconds: int) -> bool:
        a, now = self.alarm, EPOCH + datetime.timedelta(seconds=seconds)
        if not a & 1 << 7 and now.second != _decimal(a & 0x7F):
            return False
        if not a & 1 << 15 and now.minute != _decimal(a >> 8 & 0x7F):
            return False
        if not a & 1 << 23 and now.hour != _decimal(a >> 16 & 0x3F):
            return False
        if a & 1 << 31:
            return True
        day = _decimal(a >> 24 & 0x3F)
        return day == ((now.weekday() + self.weekday_offset) % 7 + 1 if a & 1 << 30 else now.day)

    def _wake_cycles(self) -> int:
        choice = self.cr & 7
        hz = self.source_hz(0x70, 32000.0, 1e6)
        if not hz:
            return 0
        if choice < 4:                                  # RTCCLK / 16, 8, 4 or 2
            return max(1, round((self.wutr + 1) * (16 >> choice) / hz * self.core.clock_hz))
        count = self.wutr + 1 + (0x10000 if choice >= 6 else 0)
        return round(count * self._second())

    def _plan(self) -> None:
        exti = self.core.serial["EXTI"]
        self.cr2 = 1 if self.cr & 0x5000 else 0
        end = self.wake
        second = self._second()
        if second and not self.init and self.cr & 0x100 and (self.cr & 0x1000 or exti.cr2 & 1 << 17):
            end = min(end, int(self.sync + second) + 1)
        self.end = end
        if end != NEVER:
            self.core.event_at(end)

    def run(self, now: int) -> None:
        if self.wake <= now:
            self._flag(0x400, 22)
            cycles = self._wake_cycles()
            self.wake = self.wake + cycles if cycles else NEVER
        if self.end <= now:
            self._settle()
            self._plan()
            self.core._dirty = True

    def request(self) -> tuple:
        exti = self.core.serial["EXTI"]
        pending = exti.pr & exti.cr2
        return bool(pending & 1 << 17 and self.cr & 0x1000), bool(pending & 1 << 22 and self.cr & 0x4000)

    def steady(self, off: int) -> bool:
        return off >= 0x50

    def read(self, off: int, peek: bool) -> int:
        if off >= 0x50:
            return self.regs.get(off, 0)
        self._settle()
        if not peek:
            self.core.effects += 1
        now = EPOCH + datetime.timedelta(seconds=self.seconds)
        if off == 0x00:
            hour, pm = now.hour, 0
            if self.cr & 0x40:
                hour, pm = (now.hour - 1) % 12 + 1, now.hour >= 12
            return pm << 22 | _bcd(hour) << 16 | _bcd(now.minute) << 8 | _bcd(now.second)
        if off == 0x04:
            weekday = (now.weekday() + self.weekday_offset) % 7 + 1
            return _bcd(now.year % 100) << 16 | weekday << 13 | _bcd(now.month) << 8 | _bcd(now.day)
        if off == 0x0C:
            status = self.flags | 0x20 | self.init << 7 | self.init << 6         # RSF; INITF follows INIT at once
            status |= (not self.cr & 0x100) | (not self.cr & 0x400) << 2          # ALRAWF, WUTWF
            return status | (1 << 4 if now.year != 2000 else 0)                  # INITS
        if off == 0x28:
            second, top = self._second(), self.prer & 0x7FFF
            return top - int((self.core.cycles - self.sync) % second / second * (top + 1)) if second else top
        return {0x08: self.cr, 0x10: self.prer, 0x14: self.wutr, 0x1C: self.alarm}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if _locked(self.core, self.name):
            return
        if off >= 0x50:
            self.regs[off] = value
            return
        if off == 0x24:
            self.unlocked = self.key == 0xCA and value & 0xFF == 0x53
            self.key = value & 0xFF
            return
        self._settle()
        if off == 0x0C:
            self.flags &= value | ~0x500                 # ALRAF and WUTF are cleared by writing 0
            if self.unlocked:
                self._initialise(bool(value & 0x80))
        elif not self.unlocked:
            self.core.note("RTC: write protected; RTC_WPR takes 0xCA, then 0x53, as on the chip")
        elif off == 0x08:
            old, self.cr = self.cr, value & 0x00FFFF7F
            if value & 0x200:
                self.core.note("RTC: alarm B is not simulated")
            if (old ^ value) & 0x400:
                cycles = self._wake_cycles() if value & 0x400 else 0
                self.wake = self.core.cycles + cycles if cycles else NEVER
        elif off == 0x1C:
            self.alarm = value
        elif off == 0x14:
            self.wutr = value & 0xFFFF
        elif off == 0x10:
            self.prer = value & 0x007F7FFF
        elif off == 0x00 and self.init:
            self.tr = value
        elif off == 0x04 and self.init:
            self.dr = value
        self._plan()

    def _initialise(self, on: bool) -> None:
        if on == self.init:
            return
        now = EPOCH + datetime.timedelta(seconds=self.seconds)
        if on:
            hour = now.hour
            if self.cr & 0x40:
                hour = (now.hour - 1) % 12 + 1 | (0x40 if now.hour >= 12 else 0)
            self.tr = _bcd(hour & 0x3F) << 16 | (hour & 0x40) << 16 | _bcd(now.minute) << 8 | _bcd(now.second)
            weekday = (now.weekday() + self.weekday_offset) % 7 + 1
            self.dr = _bcd(now.year % 100) << 16 | weekday << 13 | _bcd(now.month) << 8 | _bcd(now.day)
        else:
            tr, dr = self.tr, self.dr
            hour = _decimal(tr >> 16 & 0x3F)
            if self.cr & 0x40:
                hour = hour % 12 + (12 if tr & 1 << 22 else 0)
            try:
                then = datetime.datetime(2000 + _decimal(dr >> 16 & 0xFF), _decimal(dr >> 8 & 0x1F), _decimal(dr & 0x3F),
                                         hour, _decimal(tr >> 8 & 0x7F), _decimal(tr & 0x7F))
            except ValueError:
                self.core.note("RTC: the date or time written is not valid")
                then = now
            self.seconds, self.sync = int((then - EPOCH).total_seconds()), self.core.cycles
            weekday = dr >> 13 & 7
            if weekday:
                self.weekday_offset = (weekday - 1 - then.weekday()) % 7
        self.init = on
        self._plan()


class Dac(_Plain):
    """The two 12-bit converters of the F405 on PA4 and PA5 (after the DAC of RM0041)."""
    name = "DAC"
    irq = (54,)
    TRIGGERS = ("TIM6_TRGO", "TIM8_TRGO", "TIM7_TRGO", "TIM5_TRGO", "TIM2_TRGO", "TIM4_TRGO", "EXTI9", "")

    def reset(self) -> None:
        super().reset()
        self.cr = self.sr = 0
        self.hold, self.out = [0, 0], [0, 0]
        self.asked = [False, False]

    def triggers(self) -> list[str]:
        return [name for ch in (0, 1) if self.cr >> 16 * ch & 5 == 5 for name in (self.TRIGGERS[self.cr >> 16 * ch + 3 & 7],) if name]

    def trigger(self, name: str, at: int) -> None:
        for ch in (0, 1):
            control = self.cr >> 16 * ch
            if control & 5 == 5 and self.TRIGGERS[control >> 3 & 7] == name:
                self._convert(ch)
                if control & 0x1000:
                    self.asked[ch] = True

    def _convert(self, ch: int) -> None:
        if self.out[ch] != self.hold[ch]:
            self.out[ch] = self.hold[ch]
            self.core.pins_changed()

    def output(self, ch: int) -> tuple[float, bool] | None:
        """(fraction of VDDA, buffered) while the channel is on."""
        control = self.cr >> 16 * ch
        return (self.out[ch] / 4095, not control & 2) if control & 1 else None

    def dma_pending(self, ch: int) -> bool:
        return self.asked[ch]

    def dma_taken(self, ch: int) -> None:
        self.asked[ch] = False

    def _set(self, ch: int, value: int) -> None:
        self.hold[ch] = value & 0xFFF
        if not self.cr >> 16 * ch & 4:                  # no trigger: on the output at once
            self._convert(ch)

    def read(self, off: int, peek: bool) -> int:
        if off in (0x2C, 0x30):
            return self.out[off == 0x30]
        if 0x08 <= off <= 0x28:
            hold = self.hold
            return {0x08: hold[0], 0x0C: hold[0] << 4, 0x10: hold[0] >> 4, 0x14: hold[1], 0x18: hold[1] << 4, 0x1C: hold[1] >> 4,
                    0x20: hold[0] | hold[1] << 16, 0x24: hold[0] << 4 | hold[1] << 20, 0x28: hold[0] >> 4 | hold[1] >> 4 << 8}[off]
        return {0x00: self.cr, 0x34: self.sr}.get(off, 0)

    def write(self, off: int, value: int) -> None:
        if off == 0x00:
            if value & 0x0FC00FC0:
                self.core.note("DAC: the noise and triangle waves are not simulated")
            if any(value >> 16 * ch & 4 and value >> 16 * ch + 3 & 7 == 6 for ch in (0, 1)):
                self.core.note("DAC: a trigger from a pin is not simulated")
            self.cr = value & 0x3FFF3FFF
            self.asked = [self.asked[ch] and bool(value >> 16 * ch & 0x1000) for ch in (0, 1)]
            self.core.pins_changed()
            self.core.triggers_changed()
        elif off == 0x04:
            for ch in (0, 1):
                if value >> ch & 1 and self.cr >> 16 * ch & 0x3C == 0x3C:       # TEN with the software trigger
                    self._convert(ch)
                    if self.cr >> 16 * ch & 0x1000:
                        self.asked[ch] = True
        elif off in (0x08, 0x14):
            self._set(off == 0x14, value)
        elif off in (0x0C, 0x18):
            self._set(off == 0x18, value >> 4)
        elif off in (0x10, 0x1C):
            self._set(off == 0x1C, value << 4)
        elif off in (0x20, 0x24, 0x28):
            low, high = {0x20: (value, value >> 16), 0x24: (value >> 4, value >> 20), 0x28: (value << 4, value >> 4 & 0xFF0)}[off]
            self._set(0, low)
            self._set(1, high)
