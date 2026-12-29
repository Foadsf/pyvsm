"""The timers of the megaAVR chips, computed from event to event instead of tick by tick.

A timer is a position within its period. Counting up only (normal, CTC, fast PWM) a period has
TOP + 1 positions; in the phase correct modes it has 2 TOP. `marks` are the positions where
something happens: a flag is set, an output changes or a buffered compare value takes effect.
All of them lie one timer clock after the counter value they belong to (datasheet, timing diagrams).
"""

from __future__ import annotations

NEVER = 1 << 62
_PRESCALE, _PRESCALE2 = (0, 1, 8, 64, 256, 1024, 0, 0), (0, 1, 8, 32, 64, 128, 256, 1024)      # of timer 2
TOV, ICF = 1, 0x20
OCF = (2, 4, 8)
# mode: (slopes, top, when a new compare value takes effect); a top of "A" is OCRnA, "I" is ICR1
_MODES8 = {0: (1, 0xFF, ""), 1: (2, 0xFF, "top"), 2: (1, "A", ""), 3: (1, 0xFF, "end"), 5: (2, "A", "top"), 7: (1, "A", "end")}
_MODES16 = {0: (1, 0xFFFF, ""), 1: (2, 0xFF, "top"), 2: (2, 0x1FF, "top"), 3: (2, 0x3FF, "top"), 4: (1, "A", ""),
            5: (1, 0xFF, "end"), 6: (1, 0x1FF, "end"), 7: (1, 0x3FF, "end"), 8: (2, "I", "end"), 9: (2, "A", "end"),
            10: (2, "I", "top"), 11: (2, "A", "top"), 12: (1, "I", ""), 14: (1, "I", "end"), 15: (1, "A", "end")}


class Timer:
    def __init__(self, core, number: int, control: int, compare: int, mask: int, flags: int, pins: tuple[int, ...]) -> None:
        self.core, self.number = core, number
        self.wide = compare - control == 8         # 16 bits
        self.channels = range(len(pins))
        self.max = 0xFFFF if self.wide else 0xFF
        self.control, self.compare, self.mask, self.flags, self.pins = control, compare, mask, flags, pins
        self.reset()

    def reset(self) -> None:
        self.origin = self.core.cycles          # phase of the prescaler
        self.divider = 0
        self.ticks = 0                          # prescaled clocks since `origin` that are accounted for
        self.position, self.period = 0, self.max + 1
        self.ocr, self.level = [0] * len(self.pins), [0] * len(self.pins)   # compare values in effect; states of the waveform generators
        self.active = [False] * len(self.pins)       # output pins under control of the timer
        self.core.state[3 + self.number] = 0
        self.watch = 0                          # flags the program polls or that trigger the ADC
        self.blocked = False                    # a write to the counter blocks the next compare match
        self.pending = False                    # a buffered compare value waits
        self.frozen_at: int | None = None
        self.switching = False
        self.due = NEVER
        self.configure()

    # ------------------------------------------------------------ registers
    def _compare_registers(self) -> list[int]:
        m, at = self.core.mem, self.compare
        return [m[at + 2 * k] | m[at + 2 * k + 1] << 8 for k in self.channels] if self.wide else [m[at], m[at + 1]]

    @property
    def counter(self) -> int:
        return self.position if self.slopes == 1 or self.position <= self.top else 2 * self.top - self.position

    def set_counter(self, value: int) -> None:
        self.position = value
        self.blocked = True
        self.configure(value)

    def configure(self, counter: int | None = None) -> None:
        """Derive the marks from the registers. The timer has to be at the present cycle."""
        m, a = self.core.mem, self.control
        down = False
        if counter is None and hasattr(self, "top"):
            counter = self.counter
            down = self.slopes == 2 and self.position > self.top
        counter = counter or 0
        if self.wide:
            mode = _MODES16.get(m[a] & 3 | m[a + 1] >> 1 & 12, _MODES16[0])
        else:
            mode = _MODES8.get(m[a] & 3 | m[a + 1] >> 1 & 4, _MODES8[0])
        self.slopes, top, self.update = mode
        wanted = self._compare_registers()
        if not self.update:
            self.ocr = wanted
        self.pending = wanted != self.ocr
        self.icr_top = top == "I"
        self.top_is_a = top == "A"
        if self.icr_top:
            top = m[a + 6] | m[a + 7] << 8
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
        com = tuple(m[a] >> 6 - 2 * k & 3 for k in self.channels)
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
        for channel, flag in zip(self.channels, OCF):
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
            add(1, TOV)
        elif self.pwm or top == self.max:
            add(period, TOV)
        if self.icr_top and not self.over:
            add(top + 1, ICF)
        self.latch_at = 0
        if self.pwm:
            self.latch_at = top + 1 if self.update == "top" else period
            add(self.latch_at, 0)
        add(period, 0)                                      # the search for the next mark always ends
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
            if len(self.core._timer_of_pin.get(self.pins[channel], ())) < 2:
                self.core.average(self.pins[channel], duty)

    def select_clock(self) -> None:
        select = self.core.mem[self.control + 1] & 7
        self.divider = (_PRESCALE2 if self.number == 2 else _PRESCALE)[select]
        if self.divider:
            self.ticks = (self.core.now - self.origin) // self.divider
        self._average()
        self.schedule()

    def external_edge(self, rising: bool) -> None:
        """An edge on the clock pin counts when it is selected as the clock."""
        if self.number != 2 and self.core.mem[self.control + 1] & 7 == (7 if rising else 6):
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
                if step == 1 and flag & 14:
                    flag, actions = flag & ~14, ()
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
