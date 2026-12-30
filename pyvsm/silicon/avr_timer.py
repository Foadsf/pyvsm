"""The timers of the AVR chips, computed from event to event instead of tick by tick.

A timer is a position within its period. Counting up only (normal, CTC, fast PWM) a period has
TOP + 1 positions; in the phase correct modes it has 2 TOP. `marks` are the positions where
something happens: a flag is set, an output changes or a buffered compare value takes effect.
All of them lie one timer clock after the counter value they belong to (datasheet, timing diagrams).
"""

from __future__ import annotations

NEVER = 1 << 62
_PRESCALE, _PRESCALE2 = (0, 1, 8, 64, 256, 1024, 0, 0), (0, 1, 8, 32, 64, 128, 256, 1024)      # of timer 2
# mode: (slopes, top, when a new compare value takes effect); a top of "A" is OCRnA, "I" is ICR1
_MODES8 = {0: (1, 0xFF, ""), 1: (2, 0xFF, "top"), 2: (1, "A", ""), 3: (1, 0xFF, "end"), 5: (2, "A", "top"), 7: (1, "A", "end")}
_MODES16 = {0: (1, 0xFFFF, ""), 1: (2, 0xFF, "top"), 2: (2, 0x1FF, "top"), 3: (2, 0x3FF, "top"), 4: (1, "A", ""),
            5: (1, 0xFF, "end"), 6: (1, 0x1FF, "end"), 7: (1, 0x3FF, "end"), 8: (2, "I", "end"), 9: (2, "A", "end"),
            10: (2, "I", "top"), 11: (2, "A", "top"), 12: (1, "I", ""), 14: (1, "I", "end"), 15: (1, "A", "end")}


class Timer:
    def __init__(self, core, spec, pins: tuple[int, ...]) -> None:
        """`spec` is a `TimerSpec` of the chip, `pins` are the numbers of its compare outputs."""
        self.core, self.spec, self.number, self.kind = core, spec, spec.number, spec.kind
        self.wide = spec.wide                       # 16 bits
        self.channels = range(len(pins))
        self.max = 0xFFFF if self.wide else 0xFF
        self.control, self.clock_register, self.cnt, self.compare, self.icr = spec.a, spec.b, spec.cnt, spec.ocr, spec.icr
        self.mask, self.flags, self.pins = spec.mask, spec.flags, pins
        self.tov, self.ocf, self.icf, self.psr = spec.tov, spec.ocf, spec.icf, spec.psr
        self.compare_bits = sum(spec.ocf)
        self.bits = self.tov | self.icf | self.compare_bits             # all that this timer owns in its registers
        self.slot = 3 + core.chip.timer_flags.index(spec.flags)         # where core.state says that they are watched
        # Every address whose reading or writing is a matter for the timer.
        words = [a for a in (spec.cnt, spec.icr, *spec.ocr) if a >= 0]
        self.registers = frozenset((*words, *([a + 1 for a in words] if self.wide else ()),
                                    *(a for a in (spec.a, spec.b, spec.force, spec.top) if a >= 0)))
        self.reset()

    def reset(self) -> None:
        self.origin = self.core.cycles          # phase of the prescaler
        self.divider = 0
        self.ticks = 0                          # prescaled clocks since `origin` that are accounted for
        self.position, self.period = 0, self.max + 1
        self.ocr, self.level = [0] * len(self.pins), [0] * len(self.pins)   # compare values in effect; states of the waveform generators
        self.active = [False] * len(self.pins)       # output pins under control of the timer
        self.core.state[self.slot] = 0
        self.watch = 0                          # flags the program polls or that trigger the ADC
        self.blocked = False                    # a write to the counter blocks the next compare match
        self.pending = False                    # a buffered compare value waits
        self.frozen_at: int | None = None
        self.switching = False
        self.due = NEVER
        self.configure()

    # ------------------------------------------------------------ registers
    def _compare_registers(self) -> list[int]:
        m = self.core.mem
        return [m[at] | m[at + 1] << 8 for at in self.compare] if self.wide else [m[at] for at in self.compare]

    def _mode(self) -> tuple:
        """(slopes, top, update) of the waveform generation mode."""
        m, value = self.core.mem, self.core.mem[self.control]
        if self.wide:
            return _MODES16.get(value & 3 | m[self.clock_register] >> 1 & 12, _MODES16[0])
        if self.kind == "m8":
            return _MODES8.get(value & 3 | m[self.clock_register] >> 1 & 4, _MODES8[0])
        return _MODES8[value >> 2 & 2 | value >> 6 & 1] if self.channels else _MODES8[0]     # one register: WGM01, WGM00

    def _com(self) -> tuple[int, ...]:
        value = self.core.mem[self.control]
        if self.kind == "c8":
            return (value >> 4 & 3,) * len(self.pins)
        return tuple(value >> 6 - 2 * k & 3 for k in self.channels)

    @property
    def counter(self) -> int:
        return self.position if self.slopes == 1 or self.position <= self.top else 2 * self.top - self.position

    def set_counter(self, value: int) -> None:
        self.position = value
        self.blocked = True
        self.configure(value)

    def configure(self, counter: int | None = None) -> None:
        """Derive the marks from the registers. The timer has to be at the present cycle."""
        m = self.core.mem
        down = False
        if counter is None and hasattr(self, "top"):
            counter = self.counter
            down = self.slopes == 2 and self.position > self.top
        counter = counter or 0
        self.slopes, top, self.update = self._mode()
        wanted = self._compare_registers()
        if not self.update:
            self.ocr = wanted
        self.pending = wanted != self.ocr
        self.icr_top = top == "I"
        self.top_is_a = top == "A"
        if self.icr_top:
            top = m[self.icr] | m[self.icr + 1] << 8
        elif self.top_is_a:
            top = self.ocr[0]
        self.over = self.slopes == 1 and counter > top      # it has to run to its maximum first
        self.top = top = self.max if self.over else max(top, 1) if self.slopes == 2 else top
        if self.slopes == 1:
            self.period, self.position = top + 1, counter
        else:
            counter = min(counter, top)
            self.period = 2 * top
            self.position = (2 * top - counter if down else counter) % self.period
        com = self._com()
        pwm = bool(self.update)
        for channel in self.channels:
            toggles = channel == 0 and (self.top_is_a or self.wide and self.icr_top)
            now = bool(com[channel]) and (not pwm or com[channel] > 1 or toggles)
            if now != self.active[channel]:
                self.active[channel] = now
                self.core.drive_changed(self.pins[channel], self.core.now)
        self.com, self.pwm = com, pwm
        self._build_marks()
        self.schedule()

    def _build_marks(self) -> None:
        marks: dict[int, list] = {}                         # position: [flags, actions]

        def add(position: int, flag: int, action=None) -> None:
            entry = marks.setdefault((position - 1) % self.period + 1, [0, []])
            entry[0] |= flag
            if action:
                entry[1].append(action)

        top, period = self.top, self.period
        for channel, flag in zip(self.channels, self.ocf):
            ocr, com = self.ocr[channel], self.com[channel] if self.active[channel] else 0
            if self.over and self.slopes == 1 and ocr > self.max:
                continue
            up = {0: None, 1: "toggle", 2: 0, 3: 1}[com]
            if self.slopes == 1:
                if ocr <= top:
                    add(ocr + 1, flag, None if up is None else (channel, up))
                if self.pwm and com > 1:
                    add(period, 0, (channel, 1 - up))       # after the match: a compare value of TOP never switches
            else:
                down = up if up in (None, "toggle") else 1 - up
                if ocr >= top:
                    add(top + 1, flag if ocr == top else 0, None if up is None else (channel, up if up == "toggle" else down))
                elif ocr == 0:
                    add(1, flag, None if up is None else (channel, up))
                else:
                    add(ocr + 1, flag, None if up is None else (channel, up))
                    add(period - ocr + 1, flag, None if up is None else (channel, down))
        if self.slopes == 2:
            add(1, self.tov)
        elif self.pwm or top == self.max:
            add(period, self.tov)
        if self.icr_top and not self.over:
            add(top + 1, self.icf)
        self.latch_at = 0
        if self.pwm:
            self.latch_at = top + 1 if self.update == "top" else period
            add(self.latch_at, 0)
        add(period, 0)                                      # the search for the next mark always ends
        self._set_marks(marks)

    def _set_marks(self, marks: dict) -> None:
        self.marks = [(p, entry[0], tuple(entry[1])) for p, entry in sorted(marks.items())]
        self.all_flags = 0
        for _, flag, _ in self.marks:
            self.all_flags |= flag
        self.switching = any(actions for _, _, actions in self.marks)
        self.core.outputs_changed()
        self._average()

    def _average(self) -> None:
        """Offer the duty cycles of the outputs to the core, which may use them instead of the edges."""
        limit = self.core.average_above
        fast = limit is not None and self.pwm and self.divider and self.core.clock_hz / (self.divider * self.period) > limit
        for channel in self.channels:
            duty = None
            if fast and self.active[channel] and self.com[channel] > 1:
                ocr = min(self.ocr[channel], self.top)
                duty = (ocr + 1) / (self.top + 1) if self.slopes == 1 else ocr / self.top
                duty = duty if self.com[channel] == 2 else 1 - duty
            owners = self.core._timer_of_pin.get(self.pins[channel], ())
            if len(owners) < 2 or self.core.chip.pll >= 0 and not any(t.active[k] for t, k in owners if t is not self):
                self.core.average(self.pins[channel], duty)

    def select_clock(self) -> None:
        select = self.core.mem[self.clock_register] & 7
        self.divider = (_PRESCALE2 if self.number == 2 else _PRESCALE)[select]
        if self.divider:
            self.ticks = (self.core.now - self.origin) // self.divider
        self._average()
        self.schedule()

    def external_edge(self, rising: bool) -> None:
        """An edge on the clock pin counts when it is selected as the clock."""
        if self.number != 2 and self.core.mem[self.clock_register] & 7 == (7 if rising else 6):
            self._count(1, lambda tick: self.core.now)
            self.schedule()
            self.core.state[1] = 1

    # --------------------------------------------------------------- running
    def run(self, cycle: int) -> None:
        if not self.divider or self.frozen_at is not None:
            return
        ticks = (cycle - self.origin) // self.divider
        count = ticks - self.ticks
        if count > 0:
            base, origin, divider = self.ticks, self.origin, self.divider
            self.ticks = ticks
            self._count(count, lambda tick: origin + (base + tick) * divider)

    def read(self, cycle: int) -> int:
        """The counter at a cycle."""
        self.core.effects += 1                              # the next reading may differ: no loop is skipped
        if self.divider and self.frozen_at is None:
            position = self.position + (cycle - self.origin) // self.divider - self.ticks
            if position < self.next_mark and self.slopes == 1:
                return position
            self.run(cycle)
        return self.counter

    def _count(self, count: int, when) -> None:
        mem, flag_register = self.core.mem, self.flags
        position, marks, total = self.position, self.marks, count
        walked = 0
        while count:
            if walked > len(marks) and not self.pending and not self.over and count >= self.period:
                # Every flag is set by now. Only the outputs are of interest.
                if not self.switching:
                    position = (position + count) % self.period
                    break
                if self.pwm:
                    periods = count // self.period
                    self._bulk(position, total - count, periods, when)
                    count -= periods * self.period
                    if not count:
                        break
            for p, flag, actions in marks:
                if p > position:
                    break
            step = p - position
            if step > count:
                position += count
                break
            count -= step
            walked += 1
            position = p if p < self.period else 0
            if self.blocked:
                if step == 1 and flag & self.compare_bits:
                    flag, actions = flag & ~self.compare_bits, ()
                self.blocked = False
            if flag:
                mem[flag_register] |= flag
            if actions:
                self._act(actions, when(total - count))
            if self.pending and p == self.latch_at or self.over and p == self.period:
                down = self.slopes == 2 and position > self.top
                counter = position if not down and self.slopes == 1 or position <= self.top else 2 * self.top - position
                self.ocr = self._compare_registers()
                self.position = 2 * self.top - counter if down else counter
                self.configure()
                position, marks, walked = self.position, self.marks, 0
        self.position = position
        self.blocked = False
        self._find_next_mark()

    def _act(self, actions, cycle: int) -> None:
        level = self.level
        before = level[:]
        for channel, new in actions:
            level[channel] = level[channel] ^ 1 if new == "toggle" else new
        for channel in self.channels:
            if level[channel] != before[channel]:
                self.core.waveform(self.pins[channel], level[channel], cycle)

    def _bulk(self, position: int, done: int, periods: int, when) -> None:
        """Whole periods of a PWM with constant registers."""
        for channel in self.channels:
            plan, level = [], self.level[channel]
            order = [m for m in self.marks if m[0] > position] + [(p + self.period, f, a) for p, f, a in self.marks if p <= position]
            before = level
            for p, _, actions in order:
                new = level
                for ch, value in actions:
                    if ch == channel:
                        new = level ^ 1 if value == "toggle" else value
                if new != level:
                    plan.append((p - position + done, new))
                    level = new
            if not plan:
                continue
            if level != before:                             # a toggled output has twice the period
                changes = []
                for shift in range(0, periods * self.period, self.period):
                    for offset, _ in plan:
                        before ^= 1
                        changes.append((when(offset + shift), before))
                self.level[channel] = before
            else:
                changes = [(when(offset + shift), value) for shift in range(0, periods * self.period, self.period)
                           for offset, value in plan]
            self.core.waveforms(self.pins[channel], changes)

    def force(self, channel: int) -> None:
        """FOCnx: act on the output as if the counter had matched, without the flag."""
        if not self.pwm and self.active[channel]:
            up = {1: "toggle", 2: 0, 3: 1}[self.com[channel]]
            self._act(((channel, up),), self.core.now)

    # -------------------------------------------------------------- schedule
    def schedule(self) -> None:
        """Cycle of the next flag that raises an interrupt, is polled or triggers a conversion."""
        self.due = NEVER
        self.next_mark = 0
        if not self.divider or self.frozen_at is not None:
            return
        self._find_next_mark()
        m = self.core.mem
        wanted = (m[self.mask] | self.watch) & ~m[self.flags]
        if not wanted & self.all_flags and not self.pending and not self.over:
            return
        position, best = self.position, NEVER
        for p, flag, _ in self.marks:
            if flag & wanted or p == self.latch_at and self.pending and wanted or self.over and p == self.period:
                best = min(best, p - position if p > position else p + self.period - position)
        if best < NEVER:
            self.due = self.origin + (self.ticks + best) * self.divider

    def _find_next_mark(self) -> None:
        position = self.position
        self.next_mark = 0 if self.blocked else next(p for p, _, _ in self.marks if p > position)

    def freeze(self, cycle: int) -> None:
        self.run(cycle)
        self.frozen_at = cycle
        self.due = NEVER

    def thaw(self, cycle: int) -> None:
        if self.frozen_at is not None:
            self.origin += cycle - self.frozen_at
            self.frozen_at = None
            self.schedule()

    def reset_prescaler(self, cycle: int) -> None:
        self.run(cycle)
        self.origin, self.ticks = cycle, 0
        self.schedule()


class Timer1x5(Timer):
    """Timer1 of the ATtiny25/45/85: 8 bits, TOP from OCR1C, prescaler up to 16384, two PWM channels with
    complementary outputs, and optionally the clock of the PLL instead of the CPU clock. Its ticks are
    `num` per `den` CPU cycles. TCCR1 holds A and the clock, GTCCR holds B."""

    def reset(self) -> None:
        self.num = self.den = 1
        super().reset()

    def _ticks_at(self, cycle: int) -> int:
        return (cycle - self.origin) * self.num // self.den

    def _cycle_of(self, tick: int) -> int:
        return self.origin - (-tick * self.den // self.num)

    def _channel_pwm(self, channel: int) -> int:
        return self.core.mem[self.clock_register if channel & 1 else self.control] & 0x40

    def configure(self, counter: int | None = None) -> None:
        m = self.core.mem
        if counter is None and hasattr(self, "top"):
            counter = self.counter
        counter = counter or 0
        a, b = m[self.control], m[self.clock_register]
        self.pwm = bool((a | b) & 0x40)
        self.slopes, self.update = 1, "end" if self.pwm else ""
        self.icr_top = self.top_is_a = False
        wanted = self._compare_registers()
        if not self.update:
            self.ocr = wanted
        self.pending = wanted != self.ocr
        top = m[self.spec.top] if self.pwm or a & 0x80 else self.max
        self.over = counter > top
        self.top = top = self.max if self.over else top
        self.period, self.position = top + 1, counter
        com = (a >> 4 & 3, b >> 4 & 3)
        self.com = com + com
        for channel in self.channels:                       # 2 and 3 are the complementary outputs, only in PWM mode 1
            now = bool(self.com[channel]) if channel < 2 else self.com[channel] == 1 and bool(self._channel_pwm(channel))
            if now != self.active[channel]:
                self.active[channel] = now
                self.core.drive_changed(self.pins[channel], self.core.now)
        self._build_marks()
        self.schedule()

    def _build_marks(self) -> None:
        marks: dict[int, list] = {}

        def add(position: int, flag: int, action=None) -> None:
            entry = marks.setdefault((position - 1) % self.period + 1, [0, []])
            entry[0] |= flag
            if action:
                entry[1].append(action)

        for channel in self.channels:
            ocr, com = self.ocr[channel & 1], self.com[channel] if self.active[channel] else 0
            flag = self.ocf[channel] if channel < 2 else 0
            if self.over and ocr > self.max:
                continue
            pwm = self._channel_pwm(channel)
            if pwm:
                at_match = 1 if (com == 3) != (channel >= 2) else 0
                if ocr <= self.top:
                    add(ocr + 1, flag, (channel, at_match) if com else None)
                if com and ocr:                             # a compare value of 0 keeps the output where the match put it
                    add(self.period, 0, (channel, 1 - at_match))
            elif ocr <= self.top and (flag or com):
                add(ocr + 1, flag, (channel, {1: "toggle", 2: 0, 3: 1}[com]) if com else None)
        if self.pwm or self.top == self.max:
            add(self.period, self.tov)
        self.latch_at = self.period if self.pwm else 0
        add(self.period, 0)
        self._set_marks(marks)

    def _average(self) -> None:
        limit = self.core.average_above
        fast = limit is not None and self.divider and self.core.clock_hz * self.num / (self.den * self.period) > limit
        for channel in self.channels:
            duty = None
            if fast and self.active[channel] and self._channel_pwm(channel):
                ocr = min(self.ocr[channel & 1], self.top)
                duty = (ocr + 1) / (self.top + 1) if ocr else 0.0
                if (self.com[channel] == 3) != (channel >= 2):
                    duty = 1 - duty
            # PB0 and PB1 are outputs of both timers: the duty cycle counts where only this one is connected.
            pin = self.pins[channel]
            if not any(timer.active[k] for timer, k in self.core._timer_of_pin.get(pin, ()) if timer is not self):
                self.core.average(pin, duty)

    def select_clock(self) -> None:
        """Also after a change of PLLCSR, so that the prescaler starts from the present cycle."""
        m = self.core.mem
        select, pll = m[self.control] & 15, m[self.core.chip.pll]
        self.divider = 1 << select - 1 if select else 0
        self.num, self.den = 1, self.divider or 1
        if pll & 6 == 6:                                    # PCKE with the PLL on: 64 MHz, or 32 in low speed mode
            self.num, self.den = 32_000_000 if pll & 0x80 else 64_000_000, round(self.core.clock_hz) * (self.divider or 1)
        self.origin, self.ticks = self.core.now, 0
        self._average()
        self.schedule()

    def external_edge(self, rising: bool) -> None:
        pass

    def run(self, cycle: int) -> None:
        if not self.divider or self.frozen_at is not None:
            return
        ticks = self._ticks_at(cycle)
        count = ticks - self.ticks
        if count > 0:
            base = self.ticks
            self.ticks = ticks
            self._count(count, lambda tick: self._cycle_of(base + tick))

    def read(self, cycle: int) -> int:
        self.core.effects += 1
        if self.divider and self.frozen_at is None:
            position = self.position + self._ticks_at(cycle) - self.ticks
            if position < self.next_mark:
                return position
            self.run(cycle)
        return self.counter

    def force(self, channel: int) -> None:
        if not self._channel_pwm(channel) and self.active[channel]:
            self._act(((channel, {1: "toggle", 2: 0, 3: 1}[self.com[channel]]),), self.core.now)

    def schedule(self) -> None:
        super().schedule()
        if self.due < NEVER and self.divider:
            self.due = self._cycle_of((self.due - self.origin) // self.divider)
