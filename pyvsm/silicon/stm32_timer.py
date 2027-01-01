"""The timers of the STM32 parts beyond up-counting and PWM (after RM0368 chapters 12 to 14 and RM0041).

Input capture, encoder and external clock modes, the reset, gated and trigger slave modes, the complementary outputs
of TIM1 and TIM8, and the events that start ADC, DAC and DMA. Not modelled: counting down and centre-aligned
counting, dead times, input filters, connections between timers (ITRx) and DMA bursts.

An input sees an edge when the simulation looks at its pin: at once for what peripheral parts and other controllers
put out, otherwise at the next exchange with the circuit.
"""

from __future__ import annotations

from .arm_cortex_m import _NEVER, _Timer

_ENCODER = (1, 2, 3)
# DIER: the update and capture/compare DMA requests
UDE, CCDE = 0x100, 0x1E00


class ChipTimer(_Timer):
    """A timer with its counter width and, for TIM1 and TIM8, the repetition counter, MOE and complementary outputs."""

    def __init__(self, width: int = 16, advanced: bool = False, name: str = "TIM", core=None) -> None:
        self.mask, self.advanced = (1 << width) - 1, advanced
        self.name, self.core = name, core
        super().__init__()

    def __deepcopy__(self, memo):
        from copy import deepcopy
        other = object.__new__(type(self))
        for key, value in vars(self).items():
            setattr(other, key, value if key == "core" else deepcopy(value, memo))
        return other

    def reset(self) -> None:
        super().reset()
        self.arr = self._arr = self.mask
        self.rcr = self.bdtr = self.repeats = 0
        self.smcr = 0
        self.dma = 0                    # pending requests: bit 0 update, bits 1 to 4 the channels
        self.listened = False           # another unit waits for its events
        self.hooked = False             # whether compare matches and overflows are events of the simulation
        self.levels = [0, 0, 0, 0]      # the inputs TI1 to TI4 as last seen
        self.edges = [0, 0, 0, 0]       # for the prescalers of the captures

    # Events --------------------------------------------------------------------------
    def hook(self) -> None:
        self.hooked = bool(self.listened or self.dier & (UDE | CCDE) or self.advanced and self.ccer & 0x444)

    def _fire(self, event: str, bit: int) -> None:
        if self.dier & (UDE if not bit else 0x100 << bit):
            self.dma |= 1 << bit
        if self.listened:
            self.core.trigger(f"{self.name}_{event}")

    def update(self, forced: bool = False) -> None:
        if self.repeats and not forced:     # TIM1: only every RCR+1 overflows are an update event
            self.repeats -= 1
            self.cnt = 0
            return
        super().update(forced)
        self.repeats = self.rcr
        if self.hooked or self.dier & UDE:
            self._fire("UP", 0)
            # The trigger output: the update event, or a reference that rises here (PWM mode 1)
            master = self.other.get(0x04, 0) >> 4 & 7
            if self.listened and (master == 2 or master == 0 and forced or master >= 4 and self.mode(master - 4) == 6):
                self.core.trigger(f"{self.name}_TRGO")

    def mode(self, ch: int) -> int:
        return self.ccmr[ch >> 1] >> (8 * (ch & 1) + 4) & 7

    def selection(self, ch: int) -> int:
        """CCxS: 0 output, 1 input from the own pin, 2 from the partner's, 3 from TRC."""
        return self.ccmr[ch >> 1] >> 8 * (ch & 1) & 3

    @property
    def slave(self) -> int:
        return self.smcr & 7

    def advance(self, cycle: int) -> None:
        mode = self.smcr & 7
        if mode and (mode in _ENCODER or mode == 7 or mode == 5 and not self.gate()):
            self.sync = cycle               # the counter does not follow the clock
            return
        if not self.hooked:
            super().advance(cycle)
            return
        before, self.sr = self.sr, 0
        super().advance(cycle)
        seen, self.sr = self.sr, before | self.sr
        master = self.other.get(0x04, 0) >> 4 & 7
        for ch in range(4):
            if seen & 2 << ch and not self.selection(ch):
                self._fire(f"CC{ch + 1}", ch + 1)
                if self.listened and (master - 4 == ch and self.mode(ch) != 6 or master == 3 and not ch):
                    self.core.trigger(f"{self.name}_TRGO")

    def next_event(self, cycle: int, pwm: bool) -> int:
        if self.smcr & 7 in (1, 2, 3, 7) or self.smcr & 7 == 5 and not self.gate():
            return _NEVER
        return super().next_event(cycle, pwm or self.hooked)

    # Outputs -------------------------------------------------------------------------
    def output_on(self, ch: int) -> int:
        """Channels 0 to 3, and 4 to 6 for the complementary outputs CH1N to CH3N."""
        if ch >= 4:
            return self.advanced and self.ccer >> 4 * (ch - 4) + 2 & 1 and self.bdtr >> 15 & 1
        return self.ccer >> 4 * ch & 1 and not self.selection(ch) and (not self.advanced or self.bdtr >> 15 & 1)

    def pwm_level(self, ch: int) -> int | None:
        if not self.output_on(ch):
            return None
        own = ch - 4 if ch >= 4 else ch
        inverted = self.ccer >> 4 * own + (3 if ch >= 4 else 1) & 1
        negated = ch >= 4 and self.ccer >> 4 * own & 1          # alone, CHxN follows the reference (RM0368 12.3.11)
        mode = self.mode(own)
        if mode in (6, 7):
            active = (self.cnt < self._ccr[own]) == (mode == 6)
        elif mode in (4, 5):
            active = mode == 5
        else:
            return None
        return int(active) ^ negated ^ inverted

    # Inputs --------------------------------------------------------------------------
    def inputs(self) -> set[int]:
        """The channel pins (0 to 3) that the timer listens to."""
        out = set()
        for ch in range(4):
            selected = self.selection(ch)
            if selected and self.ccer >> 4 * ch & 1:
                out.add(ch if selected == 1 else ch ^ 1)
        mode = self.smcr & 7
        if mode in _ENCODER:
            out |= {0, 1}
        elif mode:
            trigger = self.smcr >> 4 & 7
            if trigger in (4, 5):
                out.add(0)
            elif trigger == 6:
                out.add(1)
        return out

    def _active(self, ch: int, level: int) -> bool:
        """Whether an edge to this level is the one that CCxP and CCxNP choose."""
        polarity = self.ccer >> 4 * ch + 1 & 5
        return bool(polarity == 5 or level != polarity & 1)

    def gate(self) -> int:
        trigger = self.smcr >> 4 & 7
        ch = 1 if trigger == 6 else 0
        return self.levels[ch] ^ self.ccer >> 4 * ch + 1 & 1

    def input(self, ti: int, level: int, cycle: int) -> None:
        """An edge on the pin of a channel."""
        if self.levels[ti] == level:
            return
        self.advance(cycle)
        self.levels[ti] = level
        mode = self.smcr & 7
        if mode in _ENCODER:
            if ti < 2 and (mode == 3 or ti == (0 if mode == 1 else 1)):
                self._encode(ti, level)
            return
        for ch in range(4):
            selected = self.selection(ch)
            if selected in (1, 2) and self.ccer >> 4 * ch & 1 and (ch if selected == 1 else ch ^ 1) == ti and self._active(ch, level):
                self._capture(ch)
        trigger = self.smcr >> 4 & 7
        if not mode or not (ti == 0 and trigger in (4, 5) or ti == 1 and trigger == 6):
            return
        if mode == 5:                                   # gated: the counter has just started or stopped
            if self.cr1 & 1:
                self.sr |= 0x40
            return
        if trigger != 4 and not self._active(ti, level):
            return
        if mode == 4:                                   # reset
            self.rest = 0
            self.update(forced=True)
            self.sr |= 0x40
        elif mode == 6 and not self.cr1 & 1:            # trigger: the counter starts
            self.cr1 |= 1
            self.sr |= 0x40
        elif mode == 7 and self.cr1 & 1:                # external clock: one count
            self.sr |= 0x40
            self._count(1)

    def _encode(self, ti: int, level: int) -> None:
        a, b = self.levels[0] ^ self.ccer >> 1 & 1, self.levels[1] ^ self.ccer >> 5 & 1
        if not self.cr1 & 1:
            return
        # Up when TI1 leads TI2 (RM0368 table "counting direction versus encoder signals")
        up = a != b if ti == 0 else a == b
        self._count(1 if up else -1)

    def _count(self, step: int) -> None:
        self.cr1 = self.cr1 & ~0x10 | (0x10 if step < 0 else 0)
        value = self.cnt + step
        if 0 <= value <= self._arr:
            self.cnt = value
            for ch in range(4):
                if value == self._ccr[ch] and not self.selection(ch):
                    self.sr |= 2 << ch
            return
        self.update()
        if step < 0:
            self.cnt = self._arr

    def _capture(self, ch: int) -> None:
        self.edges[ch] += 1
        if self.edges[ch] < 1 << (self.ccmr[ch >> 1] >> 8 * (ch & 1) + 2 & 3):
            return
        self.edges[ch] = 0
        if self.sr & 2 << ch:
            self.sr |= 0x200 << ch                      # the last capture was not read: overcapture
        self.ccr[ch] = self._ccr[ch] = self.cnt
        self.sr |= 2 << ch
        self._fire(f"CC{ch + 1}", ch + 1)
        if not ch and self.listened and self.other.get(0x04, 0) >> 4 & 7 == 3:
            self.core.trigger(f"{self.name}_TRGO")

    # Registers -------------------------------------------------------------------------
    def read(self, off: int) -> int:
        if off == 0x08:
            return self.smcr
        if off in (0x30, 0x44) and self.advanced:
            return self.rcr if off == 0x30 else self.bdtr
        if 0x34 <= off <= 0x40 and self.selection((off - 0x34) >> 2):
            ch = (off - 0x34) >> 2
            self.sr &= ~(2 << ch)                       # reading a captured value clears CCxIF
        return super().read(off)

    def write(self, off: int, val: int) -> None:
        if off in (0x24, 0x28, 0x2C) or 0x34 <= off <= 0x40:
            val &= self.mask
        if off == 0x08:
            self.smcr = val & 0xFFFF
        elif off == 0x30 and self.advanced:
            self.rcr = val & 0xFF
        elif off == 0x44 and self.advanced:
            self.bdtr = val & 0xFFFF
        elif 0x34 <= off <= 0x40 and self.selection((off - 0x34) >> 2):
            return                                      # read only while it captures
        else:
            if off == 0x0C:
                # A request that was switched off is forgotten.
                self.dma &= (val >> 8 & 0x1F)
            starts = off == 0x00 and val & 1 and not self.cr1 & 1
            super().write(off, val)
            if starts and self.listened and self.other.get(0x04, 0) >> 4 & 7 == 1:      # the trigger output is CNT_EN
                self.core.trigger(f"{self.name}_TRGO")
        if off in (0x04, 0x0C, 0x20):
            self.hook()

    def dma_pending(self, event: str) -> bool:
        return bool(self.dma >> _BITS[event] & 1)

    def dma_taken(self, event: str) -> None:
        self.dma &= ~(1 << _BITS[event])


_BITS = {"UP": 0, "CH1": 1, "CH2": 2, "CH3": 3, "CH4": 4}
