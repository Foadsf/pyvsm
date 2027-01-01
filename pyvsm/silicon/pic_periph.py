"""The peripherals that the PIC cores share: ports, timers, CCP, ADC, comparators, EUSART, MSSP, EEPROM, watchdog, sleep.

Register and bit names are those of the data sheets listed in `pic_chips.py`; the layouts that differ between
chips are chosen by name or by the kind of converter or comparator of the chip. What is not simulated is said
once in `notes`. Edges of serial frames are planned ahead, as in the other cores (`serial_units.py`).
"""
from __future__ import annotations

from collections import deque
import math
from pathlib import Path

from .serial_units import I2CController, shift_spi

NEVER = math.inf
HIGH, PULL_UP, FLOATING, LOW = 2, 1, 0, -2          # what a pin does, as in the AVR core

# ADCON1.PCFG of the PIC16F87X and PIC18F452: analog inputs, and whether AN3 and AN2 are the references.
_PCFG = (0xFF, 0xFF, 0x1F, 0x1F, 0x0B, 0x0B, 0, 0, 0xFF, 0x3F, 0x3F, 0x3F, 0x1F, 0x0F, 0x01, 0x0D)
_VREF_PLUS = {1, 3, 5, 8, 10, 11, 12, 13, 15}
_VREF_MINUS = {8, 11, 12, 13, 15}
_PCFG_8BIT = (0xFF, 0xFF, 0x1F, 0x1F, 0x0B, 0x0B, 0, 0)       # PIC16F7X
# Registers that a reset other than power-on leaves as they are (or that the CPU sets itself).
_KEPT = {"INDF", "PCL", "STATUS", "FSR", "INTCON", "FSR0L", "FSR0H", "FSR1L", "FSR1H", "TMR0", "TMR1L", "TMR1H", "TMR3L", "TMR3H",
         "ADRES", "ADRESL", "ADRESH", "EEDATA", "EEDATH", "EEADR", "EEADRH", "CCPR1L", "CCPR1H", "CCPR2L", "CCPR2H", "RCON",
         "INDF0", "INDF1", "INDF2", "PRODL", "PRODH", "FSR2L", "FSR2H", "OSCCAL", "PCON",
         "T1CON", "T3CON", "T1GCON", "SSPBUF", "BORCON", "STKPTR"}                # unchanged: the reset tables of the data sheets


class PicError(RuntimeError):
    pass


class SyncNeeded(Exception):
    """An input is read after an output changed: the circuit has to catch up first."""


def read_hex(path: str | Path) -> dict[int, int]:
    """The bytes of an Intel HEX file by address."""
    from ..backends.common import BackendError
    from ..backends.gpsim_hex import _read
    try:
        return _read(Path(path).read_text(encoding="ascii", errors="replace"))
    except (OSError, BackendError) as exc:
        raise PicError(f"could not read the HEX file {path}: {exc}") from exc


class Counter:
    """A timer that counts while time passes, looked at only when somebody asks. `ps` is cycles per count."""

    def __init__(self, modulus: int) -> None:
        self.modulus, self.value, self.origin, self.ps, self.running = modulus, 0, 0.0, 1.0, False

    def get(self, now: float) -> int:
        if not self.running or now < self.origin:
            return self.value
        return (self.value + int((now - self.origin) / self.ps)) % self.modulus

    def freeze(self, now: float) -> None:
        if self.running and now >= self.origin:
            steps = int((now - self.origin) / self.ps)
            self.value = (self.value + steps) % self.modulus
            self.origin += steps * self.ps                  # the prescaler keeps its count

    def set(self, value: int, now: float) -> None:
        self.value, self.origin = value % self.modulus, now

    def until(self, value: int) -> float:
        """The moment at which the count becomes `value` the next time."""
        if not self.running:
            return NEVER
        return self.origin + ((value - self.value - 1) % self.modulus + 1) * self.ps


class Peripherals:
    """The part of a PIC core that is not its instruction set."""

    # ---------------------------------------------------------------- set up
    def __init__(self) -> None:
        chip = self.chip
        self.R = chip.regs
        self.eeprom = bytearray(b"\xFF" * chip.eeprom)
        self._where = [(letter, bit) for letter, mask in chip.ports.items() for bit in range(8) if mask >> bit & 1]
        self.names = tuple(f"R{letter}{bit}" for letter, bit in self._where)
        self._pin_at = {place: k for k, place in enumerate(self._where)}
        self.vdd = 5.0
        self.volts = [0.0] * len(self.names)
        self.external = dict.fromkeys(chip.ports, 0)
        self.pin_codes = [FLOATING] * len(self.names)
        self.pin_events: list[tuple[int, int, int]] = []
        self.sent = [bytearray()]
        self.link = None
        self.linked: frozenset[int] = frozenset()
        self.prompt: frozenset[int] = frozenset()
        self.lockstep = False
        self.cycles = 0
        self.notes: dict[str, str] = {}
        self.watchdog_resets = self.interrupt_count = self.interrupt_depth = 0
        self.breakpoints: frozenset[int] = frozenset()
        self.watch, self.skip = None, -1                    # of a debugger: asked before each instruction; passed once
        self.stopped = False
        self.reset_pin_low = self.supply_low = False
        self.state = [1, 0]                                 # something to work out; outputs the circuit has not seen
        self.rmw = False
        for name in chip.notes:
            self.notes[name] = f"{chip.name}: {name}"
        # Configuration: what an erased chip does, until a HEX file says otherwise.
        self.wdt_on, self.mclr_pin, self.stvren, self.internal_osc, self.pll = True, self._mclr_name() is not None, True, False, False
        self.wdt_ratio, self.ccp2_pin, self.cpu_divider, self.pbaden = 128, chip.pins.get("CCP2"), 0, True
        self._code: list = [None] * chip.flash
        self._core_hooks()
        self._peripheral_hooks()
        self._mask_hooks()

    def _mask_hooks(self) -> None:
        """Unimplemented bits stay 0 whatever the program writes."""
        for name, mask in self.chip.masks.items():
            address = self.R.get(name)
            if address is None:
                continue
            hook = self._write[address]
            if hook is None:
                self._write[address] = lambda a, value, m=mask: self.mem.__setitem__(a, value & m)
            else:
                self._write[address] = lambda a, value, m=mask, h=hook: h(a, value & m)

    def _mclr_name(self) -> str | None:
        """The port pin that is also the reset input."""
        name = self.chip.pins.get("MCLR")
        return name if name and (name[0], int(name[1])) in self._pin_at else None

    def _pin(self, function: str) -> int:
        """Index of the pin of a function such as "RX", or -1."""
        name = self.chip.pins.get(function)
        return self._pin_at.get((name[0], int(name[1])), -1) if name else -1

    def _hook(self, name: str, write=None, read=None) -> None:
        address = self.R.get(name)
        if address is None:
            return
        if write:
            self._write[address] = write
        if read:
            self._read[address] = read

    def _get(self, name: str) -> int:
        address = self.R.get(name)
        return 0 if address is None else self.mem[address]

    def _put(self, name: str, value: int) -> None:
        address = self.R.get(name)
        if address is not None:
            self.mem[address] = value & 0xFF

    def _changed(self, address: int, value: int) -> None:
        """A register that bears on interrupts, analog selection or pins was written."""
        self.mem[address] = value
        self.state[0] = 1

    def _peripheral_hooks(self) -> None:
        chip = self.chip
        for name in ("INTCON", "INTCON2", "INTCON3", "PIR1", "PIR2", "PIR3", "PIE1", "PIE2", "PIE3", "IPR1", "IPR2", "RCON"):
            self._hook(name, self._changed)
        # The USART flags follow the registers; the program cannot write them (DS39582 10.2).
        fixed = sum(1 << chip.flags[name][1] for name in ("TX", "RC") if name in chip.flags)
        self._hook("PIR1", lambda a, value: self._changed(a, value & ~fixed | self.mem[a] & fixed))
        if chip.changes == "edges":                 # IOCIF is the OR of the IOCxF bits, read only (DS41453 13.0)
            self._hook("INTCON", lambda a, value: self._changed(a, value & 0xFE | self.mem[a] & 1))
        for letter in chip.ports:
            self._hook("PORT" + letter, self._write_port(letter), self._read_port(letter))
            self._hook("LAT" + letter, self._write_port(letter), lambda a, p=letter: self.lat[p])
            self._hook("TRIS" + letter, self._repin(letter))
            for name in ("WPU" + letter, "ANSEL" + letter, "IOC" + letter):
                self._hook(name, self._repin(letter))
        reset = self._mclr_name()
        if reset and chip.family != "pic18":        # the pin of MCLR is an input only: its TRIS bit reads 1
            self._hook("TRIS" + reset[0], self._repin(reset[0], 1 << int(reset[1])))
        for name in ("OPTION", "INTCON2"):
            self._hook(name, self._write_option)
        for name in ("ANSEL", "ANSELH", "ADCON1", "APFCON"):
            self._hook(name, self._write_analog_select)
        for name in ("IOCAF", "IOCBF"):
            self._hook(name, self._write_ioc_flags)
        self._hook("BAUDCON", lambda a, value: self.mem.__setitem__(a, value & 0xBF | self.mem[a] & 0x40))   # RCIDL
        self._hook("TMR0H", self._write_tmr0h)
        self._hook("T0CON", self._write_t0con)
        self._hook("TMR0", self._write_tmr0, lambda a: self.t0.get(self.cycles))
        self._hook("TMR0L", self._write_tmr0, self._read_tmr0l)
        for n, t1con, low, high in ((1, "T1CON", "TMR1L", "TMR1H"), (3, "T3CON", "TMR3L", "TMR3H")):
            if n in chip.timers:
                self._hook(t1con, self._write_t1con(n))
                self._hook(low, self._write_timer_low(n), self._read_timer_low(n))
                self._hook(high, self._write_timer_high(n), self._read_timer_high(n))
        for n in (2, 4, 6):
            if n in chip.timers:
                suffix = "" if n == 2 else str(n)
                self._hook(f"T{n}CON", self._write_t2con(n))
                self._hook(f"TMR{n}", self._write_tmr2(n), lambda a, k=n: self._tmr2(k))
                self._hook("PR" + (suffix or "2"), self._write_pr(n))
        for n in range(1, chip.ccp + 1):
            self._hook(f"CCP{n}CON", self._write_ccpcon(n))
            for half in "LH":
                self._hook(f"CCPR{n}{half}", self._write_ccpr(n))
        self._hook("ADCON0", self._write_adcon0)
        for name in ("CMCON", "CM1CON0", "CM1CON1", "CM2CON0", "VRCON", "FVRCON", "DACCON0", "DACCON1"):
            self._hook(name, self._write_comparator)
        self._hook("TXREG", self._write_txreg)
        self._hook("TXSTA", self._write_txsta)
        self._hook("RCSTA", self._write_rcsta)
        self._hook("RCREG", read=self._read_rcreg, write=lambda a, v: None)
        self._hook("SSPBUF", self._write_sspbuf, self._read_sspbuf)
        self._hook("SSPCON", self._write_sspcon)
        self._hook("SSPCON2", self._write_sspcon2)
        self._hook("SSPSTAT", lambda a, v: self.mem.__setitem__(a, self.mem[a] & 0x3F | v & 0xC0))
        self._hook("EECON1", self._write_eecon1)
        self._hook("EECON2", self._write_eecon2, lambda a: 0)
        self._hook("WDTCON", self._write_wdtcon)
        self._hook("OSCCON", self._write_osccon)

    # ------------------------------------------------------------------ reset
    def reset(self, cause: str = "power") -> None:
        """`cause`: "power", "mclr", "wdt", "instruction", "stack" or "sleep_mclr". The time goes on."""
        self.agenda: dict[tuple, float] = {}
        self.due = NEVER
        self._pending_reset = None
        self.sleeping = self.defer = False
        self.irq = self.interrupt_depth = 0
        chip = self.chip
        counts = None
        if cause != "power":                                # the timers and EECON1 keep what they hold
            now = self.cycles
            counts = (self.t0.get(now), {n: c.get(now) for n, c in self.t13.items()}, self._t16_high[0], self._get("TMR0H"),
                      self._get("EECON1"))
        self._reset_cpu(cause)
        if cause != "power":
            for name, address in self.R.items():            # the other registers keep their contents
                if name not in _KEPT or name in chip.cleared:
                    self.mem[address] = 0
            eecon = counts[4]                               # WRERR: a write was broken off
            self._put("EECON1", eecon & 0xC0 | (0x08 if eecon & 0x0A else 0))
            if chip.config == "f2520":
                self._put("T1CON", self._get("T1CON") & 0xBF)          # T1RUN
        for letter, mask in chip.ports.items():
            self._put("TRIS" + letter, mask)
        if cause == "power":
            self.lat = dict.fromkeys(chip.ports, 0)
            self._fifo: deque[int] = deque()
        for name, value in (("OPTION", 0xFF), ("PR2", 0xFF), ("PR4", 0xFF), ("PR6", 0xFF), ("TXSTA", 2), ("T0CON", 0xFF),
                            ("INTCON2", 0xF5), ("INTCON3", 0xC0), ("IPR1", 0xFF), ("IPR2", 0xFF)):
            self._put(name, value)
        adc = chip.adc
        self._put("ANSEL", {"f675": 0x0F, "f683": 0x0F, "f88": 0x7F}.get(adc, 0xFF))
        self._put("ANSELH", 0x3F if adc == "f887" else 0x0F)
        self._put("ANSELA", 0x17 if chip.ports.get("A") == 0x3F else 0x1F)
        self._put("ANSELB", 0xFE)
        self._put("ANSELC", 0x0F)
        for letter, mask in chip.ports.items():
            self._put("WPU" + letter, mask & 0x37 if mask == 0x3F and letter == "A" else mask)
        if "CMCON" in self.R:
            self._put("CMCON", 7 if chip.name.endswith(("A", "88")) and chip.flash >= 4096 and "D" in chip.ports or
                      chip.name in ("PIC16F876A", "PIC16F873A", "PIC16F88") else 0)
            if chip.comparator == "cm3" and chip.family == "pic18":
                self._put("CMCON", 7)
        if "OSCCON" in self.R:
            self._put("OSCCON", 0x38 if self.enhanced else 0x40 if chip.family == "pic18" else
                      0 if chip.name in ("PIC16F88", "PIC16F819") else 0x60)
        self._put("WDTCON", 0x16 if self.enhanced else 0x08 if chip.family == "mid" else 0)
        self._reset_values(cause)
        if chip.family == "pic18":
            # IPEN is cleared; RI, TO, PD, POR and BOR tell the cause of the reset.
            old = self.mem[self.R["RCON"]]
            # Table "status bits and their significance" of DS39564 and DS39631: what is not said stays.
            self._put("RCON", 0x1C if cause == "power" else old & 0x57 if cause == "wdt" else
                      old & 0x4F if cause == "instruction" else old & 0x53 | 0x08 if cause == "sleep_mclr" else old & 0x5F)
        for name, mask in chip.masks.items():
            if name in self.R:
                self.mem[self.R[name]] &= mask
        self.t0 = Counter(256)
        self.t13 = {n: Counter(65536) for n in (1, 3)}
        self.t2 = {n: Counter(256) for n in (2, 4, 6)}
        self._post = {2: 0, 4: 0, 6: 0}
        self._t16_high = {0: 0, 1: 0, 3: 0}                 # the buffers of 16-bit reads and writes of the PIC18
        self._edges_seen = {0: 0, 1: 0, 3: 0}
        self._ccp_level = {1: 0, 2: 0}
        self._ccp_edges = {1: 0, 2: 0}
        self._adc_result = 0
        self._tx_queue: int | None = None
        self._tx_busy: int | None = None
        self._tx_level = 1
        self._rx_queue: deque[int] = deque()
        self._fifo.clear()
        self._future: deque[tuple[int, int, int]] = deque()
        self._spi_out: dict[int, int] = {}
        self._i2c_out: dict[int, int] = {}
        self._i2c = None
        self._ssp_action = None
        self._ee_unlock = 0
        self._ee_write = None
        self._mismatch = {letter: 0 for letter in chip.ports}      # what interrupt-on-change compares with
        self.level = {letter: 0 for letter in chip.ports}
        self._comparator_out = [0, 0]
        self._sleep_frozen: list = []
        if counts:
            self.t0.value, values, high, shown = counts[:4]
            for n, value in values.items():
                self.t13[n].value = value
            if chip.config == "f452":                       # TMR0H survives here, not on the PIC18F4520
                self._t16_high[0] = high
                self._put("TMR0H", shown)
        self._setup_t0()
        if counts:
            for n in (1, 3):
                if n in chip.timers:
                    self._t1_setup(n)
        self._plan_watchdog()
        self._pins_all()
        for letter in chip.ports:                           # the levels found now are no edges
            self._mismatch[letter] = self.level[letter]
        # RBIF (bit 0) is not changed by a reset; IOCIF of the enhanced chips follows the flags cleared below.
        self.mem[self.R["INTCON"]] &= 0xF8 if cause == "power" or chip.changes == "edges" else 0xF9
        if "INTCON3" in self.R:
            self.mem[self.R["INTCON3"]] &= 0xFC
        for name in ("IOCAF", "IOCBF"):
            self._put(name, 0)
        self.state[0] = 1

    def _reset_values(self, cause: str) -> None:
        """Reset values that are not 0: register tables of DS41453, DS40044, DS41190, DS39564 and DS39631."""
        chip = self.chip
        for name, value in (("BAUDCON", 0x40), ("LVDCON", 0x05), ("SSPMSK", 0xFF), ("OSCCAL", 0x80)):
            self._put(name, value)
        if self.enhanced:
            for name, value in (("CM1CON0", 0x04), ("CM2CON0", 0x04), ("OSCSTAT", 0x80)):
                self._put(name, value)
            pcon = self._get("PCON")                        # RMCLR, RI, POR, BOR: 0 tells the cause
            self._put("PCON", 0x0C if cause == "power" else pcon & ~0x08 if cause in ("mclr", "sleep_mclr") else
                      pcon & ~0x04 if cause == "instruction" else pcon)
        if cause == "power":
            self._put("BORCON", 0x80)
            if chip.name in ("PIC16F627A", "PIC16F628A", "PIC16F648A"):
                self._put("PCON", 0x08)                     # OSCF: the internal oscillator at 4 MHz
        if not self.pbaden and chip.adc == "f2520":
            self._put("ADCON1", 0x07)                       # PBADEN = 0: RB0 to RB4 are digital after every reset

    def _later_reset(self, cause: str) -> None:
        self._pending_reset = cause
        self.state[0] = 1

    supply_low = False
    limit = 0                               # cycle up to which the run loop goes on undisturbed
    translate = True                        # False: waiting loops are run pass by pass

    def hold_reset(self, low: bool) -> None:
        """Level of the MCLR pin."""
        low = low and self.mclr_pin
        if low and not self.reset_pin_low:
            self.reset("sleep_mclr" if self.sleeping else "mclr")
        self.reset_pin_low = low

    # ---------------------------------------------------------------- agenda
    def at(self, key: tuple, cycle: float) -> None:
        if cycle == NEVER:
            self.agenda.pop(key, None)
            return
        self.agenda[key] = cycle
        if cycle < self.due:
            self.due = cycle
            self.state[0] = 1

    def _refresh(self) -> None:
        self.state[0] = 0
        agenda = self.agenda
        while agenda:
            key = min(agenda, key=agenda.get)
            when = agenda[key]
            if when > self.cycles:
                break
            del agenda[key]
            getattr(self, "ev_" + key[0])(when, *key[1:])
        self.due = min(agenda.values(), default=NEVER)
        if self.link is not None:
            self.due = min(self.due, self.link.poll(self.cycles))      # what the devices on the nets have planned
        if self._pending_reset:
            cause, self._pending_reset = self._pending_reset, None
            self.reset(cause)
            return
        self.irq = self._pending_interrupt()
        if self.irq and self.sleeping:
            self._wake()

    # ------------------------------------------------------------- interrupts
    def _pending_interrupt(self) -> int:
        """Whether an enabled interrupt is requested; the global enable is not looked at (that wakes from sleep too)."""
        mem, R = self.mem, self.R
        intcon = mem[R["INTCON"]]
        if intcon >> 3 & intcon & 7:
            return 1
        if intcon & 0x40:
            if "PIR1" in R:
                for pir, pie in (("PIR1", "PIE1"), ("PIR2", "PIE2"), ("PIR3", "PIE3")):
                    if pir in R and mem[R[pir]] & mem[R[pie]]:
                        return 1
            elif mem[R["EECON1"]] & 0x10:                   # PIC16F84A: EEIE and EEIF
                return 1
        return 0

    def _flag(self, name: str) -> None:
        """Set an interrupt flag of a peripheral."""
        where = self.chip.flags.get(name)
        if where:
            self.mem[self.R[f"PIR{where[0] + 1}"]] |= 1 << where[1]
            self.state[0] = 1

    def _unflag(self, name: str) -> None:
        where = self.chip.flags.get(name)
        if where:
            self.mem[self.R[f"PIR{where[0] + 1}"]] &= ~(1 << where[1])
            self.state[0] = 1

    # ------------------------------------------------------------------ sleep
    def _to_pd(self) -> tuple[int, int, int]:
        """(register, TO bit, PD bit): in STATUS of the 14-bit chips, in RCON of the PIC18."""
        return (self.R["RCON"], 0x08, 0x04) if self.chip.family == "pic18" else (self.R["STATUS"], 0x10, 0x08)
    def _sleep(self) -> None:
        self._clear_watchdog()
        if self._pending_interrupt():
            return                                          # it is a NOP then
        status, timeout, down = self._to_pd()
        self.mem[status] = (self.mem[status] | timeout) & ~down
        self.sleeping = True
        if self.wdt_on == "awake":
            self.at(("wdt",), NEVER)                        # WDTE = 10: off during sleep (DS41453 table 10-1)
        self.state[0] = 1
        idle = "OSCCON" in self.R and self.chip.family == "pic18" and self.mem[self.R["OSCCON"]] & 0x80
        if idle:
            return                                          # only the CPU stops
        frozen = self._sleep_frozen = []
        for key, counter in self._counters():
            internal = not (key == ("t1", 1) and self._get("T1CON") & 0x02) and not (key == ("t1", 3) and self._get("T3CON") & 0x02)
            if counter.running and internal:
                counter.freeze(self.cycles)
                counter.running = False
                frozen.append((key, self.agenda.pop(key, None), self.cycles))

    def _counters(self):
        yield ("t0",), self.t0
        for n, counter in self.t13.items():
            yield ("t1", n), counter
        for n, counter in self.t2.items():
            yield ("t2", n), counter

    def _wake(self) -> None:
        self.sleeping = False
        if self.wdt_on == "awake":
            self._plan_watchdog()
        self.defer = True                                   # the instruction after SLEEP runs before the interrupt
        counters = dict(self._counters())
        for key, due, since in self._sleep_frozen:
            counter = counters[key]
            asleep = self.cycles - since
            counter.origin += asleep
            counter.running = True
            if due is not None:
                self.at(key, due + asleep)
        self._sleep_frozen = []

    # --------------------------------------------------------------- watchdog
    def _watchdog_period(self) -> float:
        """Cycles until the watchdog acts, 0 if it is off."""
        chip = self.chip
        if chip.family == "pic18":
            if not (self.wdt_on or self._get("WDTCON") & 1):
                return 0
            seconds = (0.004 if chip.config != "f452" else 0.018) * self.wdt_ratio
        elif self.enhanced:
            if not (self.wdt_on is True or self.wdt_on == "awake" and not self.sleeping or self.wdt_on == "soft" and self._get("WDTCON") & 1):
                return 0
            seconds = (32 << min(self._get("WDTCON") >> 1 & 31, 18)) / 31000
        else:
            if not (self.wdt_on or "WDTCON" in self.R and self._get("WDTCON") & 1):
                return 0
            option = self.mem[self.R["OPTION"]]
            # Chips with WDTCON have a second prescaler there, WDTPS (DS30487 register 15-3).
            base = (32 << min(self._get("WDTCON") >> 1 & 15, 11)) / 31000 if "WDTCON" in self.R else 0.018
            seconds = base * (1 << (option & 7) if option & 8 else 1)
        return seconds * self.clock_hz / 4

    def _plan_watchdog(self) -> None:
        period = self._watchdog_period()
        self.at(("wdt",), self.cycles + period if period else NEVER)

    def _clear_watchdog(self) -> None:
        self._plan_watchdog()

    def ev_wdt(self, when) -> None:
        status, timeout, _ = self._to_pd()
        if self.sleeping:
            self.mem[status] &= ~timeout & 0xFF
            self._wake()
            self._plan_watchdog()
        else:
            self.watchdog_resets += 1
            self._pending_reset = "wdt"

    def _write_wdtcon(self, a, value) -> None:
        self.mem[a] = value
        self._plan_watchdog()

    # ------------------------------------------------------------------- pins
    def _analog_mask(self, letter: str) -> int:
        """The bits of a port that are analog inputs, which read as 0."""
        chip, mask = self.chip, 0
        adc = chip.adc
        if adc == "f1840":
            return self._get("ANSEL" + letter)
        channels = 0
        if adc in ("f675", "f676", "f683", "f88"):
            channels = self._get("ANSEL")
        elif adc in ("f887", "f690"):
            channels = self._get("ANSEL") | self._get("ANSELH") << 8
        elif adc == "f877":
            channels = _PCFG[self._get("ADCON1") & 15]
        elif adc == "f77":
            channels = _PCFG_8BIT[self._get("ADCON1") & 7]
        elif adc == "f2520":
            channels = (1 << min(13, 15 - (self._get("ADCON1") & 15))) - 1
        for n, name in enumerate(chip.analog):
            if name and name[0] == letter and channels >> n & 1:
                mask |= 1 << int(name[1])
        for name in self._comparator_inputs():
            if name[0] == letter:
                mask |= 1 << int(name[1])
        return mask

    def _comparator_inputs(self) -> tuple[str, ...]:
        kind = self.chip.comparator
        if kind == "cm1":
            mode = self._get("CMCON") & 7
            names = ("C1P", "C1N") if mode < 7 else ()
            return tuple(self.chip.pins[n] for n in names if n in self.chip.pins)
        if kind == "cm3" and self._get("CMCON") & 7 != 7:
            return ("A0", "A1", "A2", "A3")
        return ()

    def _drive(self, pin: int) -> int:
        """What the chip does to a pin at present."""
        letter, bit = self._where[pin]
        mask = 1 << bit
        name = f"{letter}{bit}"
        if name == self.chip.pins.get("MCLR"):              # never an output
            return PULL_UP if self.mclr_pin else self._input_code(letter, bit)
        released = self._get("TRIS" + letter) & mask
        if pin in self._i2c_out:
            return self._input_code(letter, bit) if self._i2c_out[pin] else LOW
        if pin == self._pin("TX") and self._get("RCSTA") & 0x80 and self._get("TXSTA") & 0x20 and "TXREG" in self.R:
            return HIGH if self._tx_level else LOW
        if released:
            return self._input_code(letter, bit)
        if pin in self._spi_out:
            return HIGH if self._spi_out[pin] else LOW
        for n in (1, 2):
            if n <= self.chip.ccp and name == self._ccp_name(n):
                mode = self._get(f"CCP{n}CON") & 15
                if mode >= 12 or mode in (2, 8, 9):
                    return HIGH if self._ccp_level[n] else LOW
        out = self._comparator_pin(name)
        if out is not None:
            return LOW if not out else FLOATING if name == self.chip.open_drain else HIGH
        level = self.lat[letter] & mask
        if level and name == self.chip.open_drain:
            return FLOATING
        return HIGH if level else LOW

    def _input_code(self, letter: str, bit: int) -> int:
        """An input: floating, or with its weak pull-up."""
        kind, mask = self.chip.pull_ups, 1 << bit
        if "OPTION" in self.R:
            enabled = not self.mem[self.R["OPTION"]] & 0x80
        else:
            enabled = not self._get("INTCON2") & 0x80
        if not enabled:
            return FLOATING
        if kind == "B":
            on = letter == "B" and (self._get("WPUB") & mask if "WPUB" in self.R else True)
        elif kind == "WPUA":
            on = letter == "A" and self._get("WPUA") & mask and bit != 3
        else:
            on = self._get("WPU" + letter) & mask
        if on and self.chip.family == "pic18" and letter == "B":
            on = not self._analog_mask(letter) & mask
        return PULL_UP if on else FLOATING

    def _set_code(self, pin: int, code: int, cycle: int) -> None:
        if code == self.pin_codes[pin]:
            return
        self.pin_codes[pin] = code
        self.pin_events.append((cycle, pin, code))
        if pin in self.linked:
            self.link.drive(self.names[pin], code, cycle)
        if pin not in self.prompt:
            self.state[1] = 1

    def _pins(self, letter: str) -> None:
        """Bring the outputs of a port up to date, then the levels that the program can read."""
        for bit in range(8):
            pin = self._pin_at.get((letter, bit))
            if pin is not None:
                self._set_code(pin, self._drive(pin), self.cycles)
        self._levels(letter)

    def _pins_all(self) -> None:
        for letter in self.chip.ports:
            self._pins(letter)

    def _update(self, pin: int) -> None:
        if pin >= 0:
            self._set_code(pin, self._drive(pin), self.cycles)
            self._levels(self._where[pin][0])

    def _levels(self, letter: str) -> None:
        """The pin levels of a port: driven ones, else what the circuit says. Edges have their effects here."""
        external = self.external[letter]
        value = 0
        for bit in range(8):
            pin = self._pin_at.get((letter, bit))
            if pin is None:
                continue
            code = self.pin_codes[pin]
            if code == HIGH or code == LOW:
                value |= (code == HIGH) << bit
            else:
                value |= external & 1 << bit
        changed = value ^ self.level[letter]
        if not changed:
            return
        self.level[letter] = value
        self._edges(letter, changed, value)

    def _edges(self, letter: str, changed: int, value: int) -> None:
        chip, mem, R = self.chip, self.mem, self.R
        digital = changed & ~self._analog_mask(letter)
        for bit in range(8):
            if not digital >> bit & 1:
                continue
            name, rising = f"{letter}{bit}", bool(value >> bit & 1)
            if name == chip.pins.get("INT"):
                if rising == bool((mem[R["OPTION"]] if "OPTION" in R else self._get("INTCON2")) & 0x40):
                    mem[R["INTCON"]] |= 2
                    self.state[0] = 1
            for n, register, flag, edge_bit in ((1, "INTCON3", 1, 5), (2, "INTCON3", 2, 4)):
                if name == chip.pins.get(f"INT{n}") and rising == bool(self._get("INTCON2") & 1 << edge_bit):
                    mem[R[register]] |= flag
                    self.state[0] = 1
            if name == chip.pins.get("T0CKI"):
                self._t0_edge(rising)
            if name == chip.pins.get("T1CKI"):
                for n in (1, 3):
                    if n in chip.timers and rising:
                        self._t1_edge(n)
            for n in range(1, chip.ccp + 1):
                if name == self._ccp_name(n):
                    self._capture(n, rising)
        self._changes(letter, digital, value)

    def _changes(self, letter: str, changed: int, value: int) -> None:
        """Interrupt on change."""
        chip, mem, R = self.chip, self.mem, self.R
        if chip.changes == "edges":
            if "IOC" + letter + "P" in R:
                found = changed & (value & mem[R[f"IOC{letter}P"]] | ~value & mem[R[f"IOC{letter}N"]])
                if found:
                    mem[R[f"IOC{letter}F"]] |= found
                    self._ioc_flag()
            return
        mask = self._change_mask(letter)
        if (value ^ self._mismatch[letter]) & mask:
            mem[R["INTCON"]] |= 1
            self.state[0] = 1

    def _change_mask(self, letter: str) -> int:
        if self.chip.changes == "IOC":
            return self._get("IOC" + letter) & self._get("TRIS" + letter)
        return 0xF0 & self._get("TRIS" + letter) if letter == "B" else 0

    def _write_ioc_flags(self, a, value) -> None:
        self.mem[a] = value
        self._ioc_flag()

    def _ioc_flag(self) -> None:
        pending = self._get("IOCAF") | self._get("IOCBF")
        intcon = self.R["INTCON"]
        self.mem[intcon] = self.mem[intcon] & 0xFE | bool(pending)
        self.state[0] = 1

    def _read_port(self, letter: str):
        def read(address):
            if self.state[1] and self.lockstep and not self.rmw and self._get("TRIS" + letter):
                raise SyncNeeded
            value = self.level[letter] & ~self._analog_mask(letter)
            if not self.rmw or self.chip.changes != "edges":
                self._mismatch[letter] = self.level[letter]             # reading the port ends the mismatch
            return value & 0xFF
        return read

    def _write_port(self, letter: str):
        def write(address, value):
            self.lat[letter] = value & self.chip.ports[letter]
            self._pins(letter)
            self._mismatch[letter] = self.level[letter]
        return write

    def _repin(self, letter: str, ones: int = 0):
        def write(address, value):
            self.mem[address] = value | ones
            self._pins(letter)
            self.state[0] = 1
        return write

    def _write_option(self, a, value) -> None:
        now = self.cycles
        if "OPTION" in self.R and a == self.R["OPTION"]:
            self.t0.freeze(now)
            self.mem[a] = value
            self._setup_t0()
            self._plan_watchdog()
        else:
            self.mem[a] = value
        self._pins_all()
        self.state[0] = 1

    def _write_analog_select(self, a, value) -> None:
        self.mem[a] = value
        if a == self.R.get("APFCON") and value:
            self.notes["APFCON"] = "APFCON moves a peripheral to its other pin; that is not simulated"
        self._pins_all()

    def set_input(self, letter: str, value: int) -> None:
        """Levels the circuit puts on a port."""
        value &= self.chip.ports[letter]
        if self.external[letter] != value:
            self.external[letter] = value
            self._levels(letter)

    def set_analog(self, volts: list[float], vdd: float) -> None:
        """Voltage of every pin, in the order of `names`, and of the supply."""
        self.volts, self.vdd = volts, vdd
        self._compare()

    def _name(self, function: str) -> str:
        """The name that the part gives to the pin of a function such as "SCL"."""
        return self.names[self._pin(function)]

    def sample(self, name: str) -> bool:
        """Level of an input pin, with the answer of a device to the edge just sent."""
        level = self.link.level(name) if self.link is not None else None
        if level is None:
            letter, bit = self._where[self.names.index(name)]
            return bool(self.external[letter] >> bit & 1)
        return level

    # --------------------------------------------------------- Timer0
    def _setup_t0(self) -> None:
        """Start or stop Timer0 from OPTION or T0CON; the counter has been frozen."""
        t0, now = self.t0, self.cycles
        if "T0CON" in self.R:
            control = self.mem[self.R["T0CON"]]
            t0.modulus = 256 if control & 0x40 else 65536
            prescale = 1 if control & 8 else 2 << (control & 7)
            on, external = bool(control & 0x80), bool(control & 0x20)
        else:
            control = self.mem[self.R["OPTION"]]
            prescale = 1 if control & 8 else 2 << (control & 7)
            on, external = True, bool(control & 0x20)
        if prescale != t0.ps or not t0.running:
            t0.origin = max(t0.origin, now)
        t0.ps, t0.running = prescale, on and not external
        self.at(("t0",), t0.until(0))

    def _write_t0con(self, a, value) -> None:
        self.t0.freeze(self.cycles)
        self.mem[a] = value
        self._setup_t0()

    def _t0_edge(self, rising: bool) -> None:
        control = self._get("T0CON") if "T0CON" in self.R else self._get("OPTION")
        if not control & 0x20 or "T0CON" in self.R and not control & 0x80 or rising == bool(control & 0x10):
            return
        prescale = 1 if control & 8 else 2 << (control & 7)
        self._edges_seen[0] += 1
        if self._edges_seen[0] >= prescale:
            self._edges_seen[0] = 0
            self.t0.value = (self.t0.value + 1) % self.t0.modulus
            if not self.t0.value:
                self._overflow_t0()

    def _overflow_t0(self) -> None:
        self.mem[self.R["INTCON"]] |= 4
        self.state[0] = 1

    def ev_t0(self, when) -> None:
        self.t0.set(0, when)
        self._overflow_t0()
        self.at(("t0",), self.t0.until(0))

    def _write_tmr0h(self, a, value) -> None:
        """16-bit mode: a buffer that a write of TMR0L loads into the timer (DS39631 11.2)."""
        self.mem[a] = self._t16_high[0] = value

    def _write_tmr0(self, a, value) -> None:
        if self.t0.modulus > 256:
            value |= self._t16_high[0] << 8
        self.t0.set(value, self.cycles + 3)                 # the increment is inhibited for two cycles after the write
        self._edges_seen[0] = 0
        self.at(("t0",), self.t0.until(0))

    def _read_tmr0l(self, a) -> int:
        value = self.t0.get(self.cycles)
        if self.t0.modulus > 256:
            self.mem[self.R["TMR0H"]] = self._t16_high[0] = value >> 8
        return value & 0xFF

    # ---------------------------------------------------- Timer1 and 3
    def _t1_setup(self, n: int) -> None:
        counter, control = self.t13[n], self.mem[self.R[f"T{n}CON"]]
        prescale = 1 << (control >> 4 & 3)
        if self.enhanced:
            source = control >> 6
            on, ps = bool(control & 1), {0: 1.0, 1: 0.25, 2: None, 3: None}[source]
            crystal = source == 2 and control & 8
        else:
            on, ps = bool(control & 1), 1.0
            crystal = False
            if control & 2:
                ps = None
                crystal = self._get("T1CON") & 8
        if crystal:
            ps = self.clock_hz / 4 / 32768                  # a watch crystal on the T1OSO pins
        if "T1GCON" in self.R and self._get("T1GCON") & 0x80 or self.chip.family == "mid" and control & 0x40 and not self.enhanced:
            self.notes["gate"] = "the gate of Timer1 is not simulated"
        counter.ps = (ps or 1.0) * prescale
        counter.running = on and ps is not None
        counter.origin = max(counter.origin, self.cycles)
        self.at(("t1", n), counter.until(0))
        self._plan_compare()

    def _write_t1con(self, n: int):
        def write(a, value):
            self.t13[n].freeze(self.cycles)
            self.mem[a] = value
            self._t1_setup(n)
        return write

    def _t1_edge(self, n: int) -> None:
        control = self._get(f"T{n}CON")
        external = control >> 6 == 2 if self.enhanced else control & 2
        if not control & 1 or not external or (control & 8 if self.enhanced else self._get("T1CON") & 8):
            return
        self._edges_seen[n] += 1
        if self._edges_seen[n] >= 1 << (control >> 4 & 3):
            self._edges_seen[n] = 0
            counter = self.t13[n]
            counter.value = (counter.value + 1) % 65536
            if not counter.value:
                self._flag(f"TMR{n}")
            for ccp in range(1, self.chip.ccp + 1):
                if self._ccp_timer(ccp) == n and self._compare_mode(ccp) and counter.value == self._ccpr(ccp):
                    self._compare_match(ccp, self.cycles)

    def ev_t1(self, when, n) -> None:
        self.t13[n].set(0, when)
        self._flag(f"TMR{n}")
        self.at(("t1", n), self.t13[n].until(0))

    def _t1_write(self, n: int, value: int) -> None:
        counter = self.t13[n]
        counter.set(value, self.cycles + 1)
        self.at(("t1", n), counter.until(0))
        self._plan_compare()

    def _buffered(self, n: int) -> bool:
        return self.chip.family == "pic18" and bool(self._get(f"T{n}CON") & 0x80)

    def _read_timer_low(self, n: int):
        def read(a):
            value = self.t13[n].get(self.cycles)
            if self._buffered(n):
                self._t16_high[n] = value >> 8
            return value & 0xFF
        return read

    def _read_timer_high(self, n: int):
        return lambda a: self._t16_high[n] if self._buffered(n) else self.t13[n].get(self.cycles) >> 8

    def _write_timer_low(self, n: int):
        def write(a, value):
            high = self._t16_high[n] if self._buffered(n) else self.t13[n].get(self.cycles) >> 8
            self._t1_write(n, high << 8 | value)
        return write

    def _write_timer_high(self, n: int):
        def write(a, value):
            if self._buffered(n):
                self._t16_high[n] = value
            else:
                self._t1_write(n, value << 8 | self.t13[n].get(self.cycles) & 0xFF)
        return write

    # ------------------------------------------------- Timer2, 4 and 6
    def _t2_prescale(self, n: int) -> int:
        select = self._get(f"T{n}CON") & 3
        return (1, 4, 16, 64)[select] if self.enhanced else (1, 4, 16, 16)[select]

    def _tmr2(self, n: int) -> int:
        counter = self.t2[n]
        if not counter.running:
            return counter.value
        return max(0, int((self.cycles - counter.origin) / counter.ps)) & 0xFF

    def _pr(self, n: int) -> int:
        return self._get("PR" + str(n))

    def _plan_t2(self, n: int) -> None:
        """The counter counts from `origin`; the next match with PR ends the period."""
        counter = self.t2[n]
        if not counter.running:
            self.at(("t2", n), NEVER)
            return
        now = self._tmr2(n)
        counts = self._pr(n) + 1 if now <= self._pr(n) else 256 + self._pr(n) + 1
        self.at(("t2", n), counter.origin + counts * counter.ps)

    def _write_t2con(self, n: int):
        def write(a, value):
            counter = self.t2[n]
            now = self._tmr2(n)
            self.mem[a] = value
            counter.value, counter.running = now, bool(value & 4)
            counter.ps = self._t2_prescale(n)
            counter.origin = self.cycles - now * counter.ps
            self._post[n] = 0
            self._plan_t2(n)
        return write

    def _write_tmr2(self, n: int):
        def write(a, value):
            counter = self.t2[n]
            counter.value, counter.origin = value, self.cycles - value * counter.ps
            self._post[n] = 0
            self._plan_t2(n)
        return write

    def _write_pr(self, n: int):
        def write(a, value):
            self.mem[a] = value
            self._plan_t2(n)
        return write

    def ev_t2(self, when, n) -> None:
        counter = self.t2[n]
        counter.origin, counter.value = when, 0
        self._post[n] += 1
        if self._post[n] > (self._get(f"T{n}CON") >> 3 & 15):
            self._post[n] = 0
            self._flag(f"TMR{n}")
            if n == 2 and self._get("SSPCON") & 0x2F == 0x23:
                pass                                        # the SPI clock is worked out with the frame
        for ccp in range(1, self.chip.ccp + 1):
            if n == self._pwm_timer(ccp) and self._get(f"CCP{ccp}CON") & 15 >= 12:
                self._pwm_period(ccp, when)
        self.at(("t2", n), when + (self._pr(n) + 1) * counter.ps)

    # -------------------------------------------------------------------- CCP
    def _ccp_name(self, n: int) -> str | None:
        return self.ccp2_pin if n == 2 else self.chip.pins.get("CCP1")

    def _ccp_pin(self, n: int) -> int:
        name = self._ccp_name(n)
        return self._pin_at.get((name[0], int(name[1])), -1) if name else -1

    def _pwm_timer(self, n: int) -> int:
        if "CCPTMRS" not in self.R:
            return 2
        return (2, 4, 6, 2)[self._get("CCPTMRS") >> 2 * (n - 1) & 3]        # DS41453 register 24-2

    def _ccp_timer(self, n: int) -> int:
        if 3 not in self.chip.timers:
            return 1
        t3con = self._get("T3CON")
        return 3 if t3con & 0x40 or n == 2 and t3con & 0x08 else 1

    def _ccpr(self, n: int) -> int:
        return self._get(f"CCPR{n}L") | self._get(f"CCPR{n}H") << 8

    def _compare_mode(self, n: int) -> bool:
        mode = self._get(f"CCP{n}CON") & 15
        return mode in (2, 8, 9, 10, 11)

    def _write_ccpcon(self, n: int):
        def write(a, value):
            old = self.mem[a] & 15
            self.mem[a] = value
            mode = value & 15
            if mode != old:
                self._ccp_edges[n] = 0
                self._ccp_level[n] = 1 if mode == 9 else 0
                if mode < 12:
                    self.at(("pwm", n), NEVER)
                if self.chip.family != "pic18" and value & 0xC0 or mode in (13, 14, 15) and value & 0xC0:
                    self.notes["eccp"] = "only the single output PWM of the enhanced CCP is simulated"
            self._update(self._ccp_pin(n))
            self._plan_compare()
        return write

    def _write_ccpr(self, n: int):
        def write(a, value):
            if self._get(f"CCP{n}CON") & 15 >= 12 and a == self.R[f"CCPR{n}H"]:
                return                                      # the duty latch is read only in PWM mode
            self.mem[a] = value
            self._plan_compare()
        return write

    def _duty_cycles(self, n: int) -> float:
        """High time of a PWM period: the ten bits count with a quarter of an instruction cycle times the prescaler."""
        value = self._get(f"CCPR{n}L") << 2 | self._get(f"CCP{n}CON") >> 4 & 3
        return value * self._t2_prescale(self._pwm_timer(n)) / 4

    def _pwm_period(self, n: int, when: float) -> None:
        if "CCPR%dH" % n in self.R:
            self.mem[self.R[f"CCPR{n}H"]] = self._get(f"CCPR{n}L")
        duty, period = self._duty_cycles(n), (self._pr(self._pwm_timer(n)) + 1) * self._t2_prescale(self._pwm_timer(n))
        self._ccp_level[n] = int(duty > 0)
        pin = self._ccp_pin(n)
        if pin >= 0:
            self._set_code(pin, self._drive(pin), when)
            self._levels(self._where[pin][0])
        self.at(("pwm", n), when + duty if 0 < duty < period else NEVER)

    def ev_pwm(self, when, n) -> None:
        self._ccp_level[n] = 0
        pin = self._ccp_pin(n)
        if pin >= 0:
            self._set_code(pin, self._drive(pin), when)
            self._levels(self._where[pin][0])

    def _plan_compare(self) -> None:
        for n in range(1, self.chip.ccp + 1):
            counter = self.t13[self._ccp_timer(n)]
            if self._compare_mode(n) and counter.running:
                counter.freeze(self.cycles)
                self.at(("cmp", n), counter.until(self._ccpr(n)))
            else:
                self.at(("cmp", n), NEVER)

    def ev_cmp(self, when, n) -> None:
        self._compare_match(n, when)
        counter = self.t13[self._ccp_timer(n)]
        if counter.running:
            self.at(("cmp", n), max(when + counter.ps, counter.until(self._ccpr(n))))

    def _compare_match(self, n: int, when: float) -> None:
        mode = self._get(f"CCP{n}CON") & 15
        self._flag(f"CCP{n}")
        if mode in (8, 9):
            self._ccp_level[n] = int(mode == 8)
        elif mode == 2:
            self._ccp_level[n] ^= 1
        elif mode == 11:                                    # special event trigger
            timer = self._ccp_timer(n)
            counter = self.t13[timer]
            counter.set(0, when + counter.ps)
            self.at(("t1", timer), counter.until(0))
            if n == self.chip.ccp and self.chip.adc and self._get("ADCON0") & 1:
                self._start_conversion()
        self._update(self._ccp_pin(n))

    def _capture(self, n: int, rising: bool) -> None:
        mode = self._get(f"CCP{n}CON") & 15
        if not 4 <= mode <= 7 or rising != (mode != 4):
            return
        self._ccp_edges[n] += 1
        if self._ccp_edges[n] < {4: 1, 5: 1, 6: 4, 7: 16}[mode]:
            return
        self._ccp_edges[n] = 0
        value = self.t13[self._ccp_timer(n)].get(self.cycles)
        self._put(f"CCPR{n}L", value)
        self._put(f"CCPR{n}H", value >> 8)
        self._flag(f"CCP{n}")

    # -------------------------------------------------------------------- ADC
    def _adc_layout(self) -> tuple[int, int, int]:
        """(channel, bit of GO/DONE, clock divider in instruction cycles) from the control registers."""
        adc, con0 = self.chip.adc, self._get("ADCON0")
        if adc in ("f877", "f77", "f88"):
            channel, go = con0 >> 3 & 7, 4
            select = con0 >> 6 | (self._get("ADCON1") >> 4 & 4 if adc != "f77" else 0)
        elif adc in ("f675", "f683"):
            channel, go = con0 >> 2 & 3, 2
            select = self._get("ANSEL") >> 4
        elif adc == "f676":
            channel, go = con0 >> 2 & 7, 2
            select = self._get("ADCON1") >> 4
        elif adc in ("f690", "f1840"):
            channel, go = con0 >> 2 & (15 if adc == "f690" else 31), 2
            select = self._get("ADCON1") >> 4 & 7
        elif adc == "f887":
            channel, go = con0 >> 2 & 15, 2
            select = con0 >> 6
        else:                                               # f2520
            channel, go = con0 >> 2 & 15, 2
            select = self._get("ADCON2") & 7
        # Tad = 2, 8, 32 oscillator periods or the own RC oscillator (4 us), and 4, 16, 64.
        tad = (0.5, 2, 8, 4e-6 * self.clock_hz / 4, 1, 4, 16, 4e-6 * self.clock_hz / 4)[select & 7 if adc != "f77" else select & 3]
        return channel, go, tad

    def _write_adcon0(self, a, value) -> None:
        old, self.mem[a] = self.mem[a], value
        if not self.chip.adc:
            return
        _, go, _ = self._adc_layout()
        if not value & 1:
            self.mem[a] = value & ~go & 0xFF
            self.at(("adc",), NEVER)
        elif value & go:
            if not (old & go and ("adc",) in self.agenda):
                self._start_conversion()
        else:
            self.at(("adc",), NEVER)

    def _start_conversion(self) -> None:
        channel, go, tad = self._adc_layout()
        self.mem[self.R["ADCON0"]] |= go
        self._adc_result = self._convert(channel)
        bits = 8 if self.chip.adc == "f77" else 10
        acquisition = (0, 2, 4, 6, 8, 12, 16, 20)[self._get("ADCON2") >> 3 & 7] if self.chip.adc == "f2520" else 0
        conversion = bits + (1 if self.chip.adc == "f2520" else 2)  # 11 TAD on the PIC18F4520 (DS39631 19.0)
        self.at(("adc",), self.cycles + max(2, (conversion + acquisition) * tad))

    def _pin_volts(self, name: str) -> float:
        index = self._pin_at.get((name[0], int(name[1]))) if name else None
        return 0.0 if index is None else self.volts[index]

    def _fvr(self) -> float:
        control = self._get("FVRCON")
        return 1.024 * (1 << (control & 3) - 1) if control & 0x80 and control & 3 else 0.0

    def _convert(self, channel: int) -> int:
        chip, adc, vdd = self.chip, self.chip.adc, self.vdd or 5.0
        top, bottom = vdd, 0.0
        if adc in ("f877", "f88", "f77"):
            if adc == "f88":
                vcfg = self._get("ADCON1") >> 4 & 3
                plus, minus = vcfg & 2, vcfg & 1
            elif adc == "f877":
                pcfg = self._get("ADCON1") & 15
                plus, minus = pcfg in _VREF_PLUS, pcfg in _VREF_MINUS
            else:
                plus, minus = self._get("ADCON1") & 7 in (1, 3, 5), False
            if plus:
                top = self._pin_volts(chip.analog[3])
            if minus:
                bottom = self._pin_volts(chip.analog[2])
        elif adc in ("f675", "f676", "f683", "f690"):
            if self._get("ADCON0") & 0x40:
                top = self._pin_volts("A1")
        elif adc == "f887":
            vcfg = self._get("ADCON1") >> 4 & 3
            if vcfg & 1:
                top = self._pin_volts("A3")
            if vcfg & 2:
                bottom = self._pin_volts("A2")
        elif adc == "f2520":
            vcfg = self._get("ADCON1") >> 4 & 3
            if vcfg & 1:
                top = self._pin_volts("A3")
            if vcfg & 2:
                bottom = self._pin_volts("A2")
        else:                                               # f1840
            reference = self._get("ADCON1") & 3
            if reference == 2:
                top = self._pin_volts(chip.analog[3])
            elif reference == 3:
                top = self._fvr()
        if channel < len(chip.analog) and chip.analog[channel]:
            volts = self._pin_volts(chip.analog[channel])
        elif adc == "f1840" and channel == 31:
            volts = self._fvr()
        elif adc == "f1840" and channel == 30:
            volts = self._vref()
        elif adc == "f1840" and channel == 29:
            volts = 0.7 - 0.0013 * 25                       # the temperature diode at 25 degrees
        else:
            volts = 0.6 if channel >= 12 and adc == "f887" else 0.0
        full = 255 if adc == "f77" else 1023
        if top <= bottom:
            return full
        return max(0, min(full, int((volts - bottom) / (top - bottom) * (full + 1))))

    def ev_adc(self, when) -> None:
        a = self.R["ADCON0"]
        _, go, _ = self._adc_layout()
        self.mem[a] &= ~go & 0xFF
        value = self._adc_result
        if self.chip.adc == "f77":
            self._put("ADRES", value)
        else:
            if self.chip.adc == "f2520":
                right = self._get("ADCON2") & 0x80
            elif self.chip.adc in ("f675", "f676", "f683", "f690"):
                right = self._get("ADCON0") & 0x80
            else:
                right = self._get("ADCON1") & 0x80
            if not right:
                value <<= 6
            self._put("ADRESH", value >> 8)
            self._put("ADRESL", value)
        self._flag("AD")

    # ------------------------------------------------------------ comparators
    def _vref(self) -> float:
        """The voltage of the comparator reference, or of the DAC of the enhanced chips."""
        vdd = self.vdd or 5.0
        if "DACCON0" in self.R:
            return (self._get("DACCON1") & 31) * vdd / 32 if self._get("DACCON0") & 0x80 else 0.0
        control = self._get("VRCON")
        if not control & 0x80:
            return 0.0
        return (control & 15) * vdd / 24 if control & 0x20 else vdd / 4 + (control & 15) * vdd / 32

    def _comparators(self) -> list[tuple[float, float, int] | None]:
        """(plus, minus, inverted) of each comparator, None where it is off."""
        chip, kind, volts = self.chip, self.chip.comparator, self._pin_volts
        if kind == "cm1":
            control = self._get("CMCON")
            mode, switch = control & 7, control & 8
            if mode in (0, 7):
                return [None]
            if mode in (1, 2):
                plus, minus = volts("A0"), volts("A1")
            else:
                plus = self._vref()
                minus = volts("A0" if mode >= 5 and switch else "A1")
            return [(plus, minus, control & 0x10)]
        if kind == "cm3":
            control = self._get("CMCON")
            mode, cis = control & 7, control & 8
            a0, a1, a2, a3, vref = volts("A0"), volts("A1"), volts("A2"), volts("A3"), self._vref()
            one, two = None, None
            if "D" in chip.ports or chip.name in ("PIC16F873A", "PIC16F876A") or chip.family == "pic18":
                if mode == 1:
                    one = a3, a0
                elif mode in (2, 3):
                    one, two = (a3, a0), (a2, a1)
                elif mode in (4, 5):
                    one, two = (a3, a0), (a3, a1)
                elif mode == 6:
                    one, two = (vref, a3 if cis else a0), (vref, a2 if cis else a1)
            else:                                           # PIC16F62XA and 16F88
                if mode == 1:
                    one, two = (a2, a3 if cis else a0), (a2, a1)
                elif mode == 2:
                    one, two = (vref, a3 if cis else a0), (vref, a2 if cis else a1)
                elif mode in (3, 6):
                    one, two = (a2, a0), (a2, a1)
                elif mode == 4:
                    one, two = (a3, a0), (a2, a1)
                elif mode == 5:
                    two = a2, a1
            return [pair and (*pair, control & bit) for pair, bit in ((one, 0x10), (two, 0x20))]
        out = []
        if kind == "cm0":
            inputs = ("A0", "A1", "B3", "B1") if "D" in chip.ports or chip.name in ("PIC16F883", "PIC16F886") else ("A1", "C1", "C2", "C3")
            positive = ("A3", "A2") if inputs[0] == "A0" else ("A0", "C0")
            for n in (0, 1):
                control = self._get(f"CM{n + 1}CON0")
                plus = self._vref() if control & 4 else volts(positive[n])
                out.append((plus, volts(inputs[control & 3]), control & 0x10) if control & 0x80 else None)
        elif kind == "cme":
            control, select = self._get("CM1CON0"), self._get("CM1CON1")
            plus = (volts("A0"), self._vref(), self._fvr(), 0.0)[select >> 4 & 3]
            names = ("A1", "C1", "C2", "C3") if "C" in chip.ports else ("A1", "A2", "A3", "A4")
            out.append((plus, volts(names[select & 3]), control & 0x10) if control & 0x80 else None)
        return out

    def _comparator_pin(self, name: str) -> int | None:
        """The level of a pin that is a comparator output, None if it is none."""
        kind = self.chip.comparator
        for n, function in enumerate(("COUT", "C2OUT")):
            if self.chip.pins.get(function) != name:
                continue
            if kind == "cm1":
                enabled = self._get("CMCON") & 7 in (1, 3, 5)
            elif kind == "cm3":
                mode = self._get("CMCON") & 7
                large = "D" in self.chip.ports or self.chip.name in ("PIC16F873A", "PIC16F876A") or self.chip.family == "pic18"
                enabled = mode in ((1, 3, 5) if large and n == 0 else (3, 5) if large else (6,))
            else:
                enabled = self._get(f"CM{n + 1}CON0") & 0xA0 == 0xA0
            if enabled:
                return self._comparator_out[n]
        return None

    def _compare(self) -> None:
        if not self.chip.comparator:
            return
        changed = False
        for n, inputs in enumerate(self._comparators()):
            out = 0 if inputs is None else int(inputs[0] > inputs[1]) ^ bool(inputs[2])
            if self.chip.comparator in ("cm1", "cm3"):
                a, bit = self.R["CMCON"], 0x40 << n
            else:
                a, bit = self.R.get(f"CM{n + 1}CON0"), 0x40
            if a is not None:
                self.mem[a] = self.mem[a] & ~bit & 0xFF | bit * out
            if out != self._comparator_out[n]:
                self._comparator_out[n] = out
                self._flag("CM" if self.chip.comparator in ("cm1", "cm3") else f"C{n + 1}")
                changed = True
        if changed:
            for function in ("COUT", "C2OUT"):
                self._update(self._pin(function))

    def _write_comparator(self, a, value) -> None:
        self.mem[a] = value
        self._compare()
        self._pins_all()

    # ----------------------------------------------------------------- EUSART
    def _bit_cycles(self) -> int:
        """Instruction cycles of one bit."""
        high, wide = self._get("TXSTA") & 4, self._get("BAUDCON") & 8
        count = self._get("SPBRG") | (self._get("SPBRGH") << 8 if wide else 0)
        return (count + 1) * (1 if high and wide else 4 if high or wide else 16)

    def uart_baud(self) -> float:
        """Baud rate of the receiver, 0 while it is off."""
        if "RCSTA" not in self.R or self._get("RCSTA") & 0x90 != 0x90 or self._get("TXSTA") & 0x10:
            return 0.0
        return self.clock_hz / 4 / self._bit_cycles()

    def _tx_on(self) -> bool:
        return bool(self._get("TXSTA") & 0x20 and self._get("RCSTA") & 0x80)

    def _write_txsta(self, a, value) -> None:
        self.mem[a] = value & 0xFD | self.mem[a] & 2
        if value & 0x10:
            self.notes["synchronous"] = "the synchronous mode of the USART is not simulated"
        self._tx_setup()

    def _write_rcsta(self, a, value) -> None:
        old = self.mem[a]
        self.mem[a] = value & 0xF8 | old & (0x07 if value & 0x10 else 0x05)
        if old & 0x80 and not value & 0x80 or not value & 0x10:
            self._fifo.clear()
            self._unflag("RC")
            self.at(("rx",), NEVER)
            self._receiver_idle(True)
        self._tx_setup()
        self._schedule_rx()

    def _tx_setup(self) -> None:
        pin = self._pin("TX")
        if self._tx_on():
            if self._tx_busy is None and self._tx_queue is None:
                self._flag("TX")                            # the register is empty
            self._tx_next()
        else:
            self.at(("tx",), NEVER)
            self._tx_busy, self._tx_level = None, 1
            self.mem[self.R["TXSTA"]] |= 2
            if not self._get("TXSTA") & 0x20:
                self._unflag("TX")
        self._update(pin)

    def _write_txreg(self, a, value) -> None:
        self._tx_queue = value
        self._unflag("TX")
        if self._tx_on():
            self._tx_next()

    def _tx_next(self) -> None:
        """Move a byte to the shift register and plan its edges."""
        if self._tx_busy is not None or self._tx_queue is None or not self._tx_on():
            return
        value, self._tx_queue = self._tx_queue, None
        nine = self._get("TXSTA") & 0x40
        bits = [0, *(value >> k & 1 for k in range(8)), *([self._get("TXSTA") & 1] if nine else []), 1]
        self._tx_busy = value
        self.mem[self.R["TXSTA"]] &= 0xFD
        self._flag("TX")
        bit, start = self._bit_cycles(), self.cycles + 1
        pin, level = self._pin("TX"), self._tx_level
        for k, now in enumerate(bits):
            if now != level and pin >= 0:
                self._emit(pin, HIGH if now else LOW, start + k * bit)
                level = now
        self._tx_level = 1
        self.at(("tx",), start + len(bits) * bit)

    def ev_tx(self, when) -> None:
        self.sent[0].append(self._tx_busy)
        self._tx_busy = None
        self.mem[self.R["TXSTA"]] |= 2
        self._tx_next()

    @property
    def uart_tx(self) -> bytearray:
        return self.sent[0]

    def send_uart(self, data) -> int:
        """Bytes from outside for the receiver. They wait while it is off; on, they come at the baud rate."""
        self._rx_queue.extend(data)
        self._schedule_rx()
        return len(data)

    def _schedule_rx(self) -> None:
        if self._rx_queue and ("rx",) not in self.agenda and self.uart_baud():
            self._receiver_idle(False)
            bits = 11 if self._get("RCSTA") & 0x40 else 10
            self.at(("rx",), self.cycles + bits * self._bit_cycles())

    def _receiver_idle(self, idle: bool) -> None:
        """RCIDL of BAUDCON."""
        address = self.R.get("BAUDCON")
        if address is not None:
            self.mem[address] = self.mem[address] & 0xBF | idle << 6
            self.state[0] = 1

    def ev_rx(self, when) -> None:
        self._receiver_idle(True)
        if not self._rx_queue or not self.uart_baud():
            return
        value = self._rx_queue.popleft()
        a = self.R["RCSTA"]
        control = self.mem[a]
        # DS39582 10.2: nothing is taken after an overrun until CREN is cleared; with ADDEN only addresses.
        if not control & 0x02 and not (control & 0x48 == 0x48 and not value & 0x100):
            if len(self._fifo) < 2:
                self._fifo.append(value)
                self._rx_status()
                self._flag("RC")
            else:
                self.mem[a] |= 0x02                         # OERR
        self._schedule_rx()

    def _rx_status(self) -> None:
        if self._fifo:
            a = self.R["RCSTA"]
            self.mem[a] = self.mem[a] & 0xFE | self._fifo[0] >> 8 & 1

    def _read_rcreg(self, a) -> int:
        if not self._fifo:
            return self.mem[a]
        value = self._fifo.popleft()
        self.mem[a] = value & 0xFF
        if self._fifo:
            self._rx_status()
        else:
            self._unflag("RC")
        self._schedule_rx()
        return value & 0xFF

    # ------------------------------------------------------------------- MSSP
    def _emit(self, pin: int, code: int, cycle: float) -> None:
        """A change that a serial unit plans ahead."""
        self._future.append((cycle, pin, code))
        if pin in self.linked:
            self.link.drive(self.names[pin], code, cycle)
        if pin not in self.prompt:
            self.state[1] = 1

    def _emit_spi(self, name: str, level: int, cycle: float) -> None:
        pin = self.names.index(name)
        letter, bit = self._where[pin]
        if self._spi_out.get(pin) != level and not self._get("TRIS" + letter) >> bit & 1:
            self._spi_out[pin] = level
            self._emit(pin, HIGH if level else LOW, cycle)

    def _emit_i2c(self, name: str, level: int, cycle: float) -> None:
        pin = self.names.index(name)
        if self._i2c_out.get(pin) != level:
            self._i2c_out[pin] = level
            self._emit(pin, self._input_code(*self._where[pin]) if level else LOW, cycle)

    def _i2c_direct(self):
        return self.link.i2c(self._name("SCL"), self._name("SDA")) if self.link is not None else None

    def _spi_direct(self, value, bits, polarity, phase, cycle):
        if self.link is None:
            return None
        pins = tuple(self._name(name) for name in ("SCK", "SDO", "SDI"))
        return self.link.spi(pins, value, bits, polarity, phase, cycle)

    def _ssp_mode(self) -> str:
        """"spi", "i2c" or "" for the controller modes that are simulated."""
        control = self._get("SSPCON")
        if not control & 0x20 or not self.chip.mssp:
            return ""
        mode = control & 15
        if mode < 4 or mode == 10 and self.enhanced:
            return "spi"
        if mode == 8 and self.chip.i2c_master:
            return "i2c"
        self.notes["ssp"] = "the slave modes of the serial port are not simulated" if self.chip.i2c_master else \
            "this chip has no I2C controller in hardware"
        return ""

    def _write_sspcon(self, a, value) -> None:
        self.mem[a] = value
        mode = self._ssp_mode()
        touched = [*self._spi_out, *self._i2c_out]
        self._spi_out, self._i2c_out = {}, {}
        if mode == "spi":
            for function, level in (("SCK", value >> 4 & 1), ("SDO", 0)):
                pin = self._pin(function)
                if pin >= 0:
                    self._spi_out[pin] = level
                    touched.append(pin)
        elif mode == "i2c":
            self._i2c_out = {self._pin("SCL"): 1, self._pin("SDA"): 1}
            if self._i2c is None:
                self._i2c = I2CController(self._emit_i2c, self.sample, self._name("SCL"), self._name("SDA"), self._i2c_direct)
            touched += self._i2c_out
        else:
            self.at(("ssp",), NEVER)
            if self._i2c is not None:
                self._i2c.active = False
        for pin in dict.fromkeys(touched):
            self._update(pin)

    def _spi_half(self) -> float:
        mode = self._get("SSPCON") & 15
        if mode == 3:
            return (self._pr(2) + 1) * self._t2_prescale(2)
        if mode == 10:
            return (self._get("SSPADD") + 1) / 2
        return (0.5, 2, 8)[mode]

    def _i2c_half(self) -> float:
        """Half of SCL = Fosc / (4 (SSPADD + 1))."""
        return max(2, (self._get("SSPADD") & 0x7F if not self.enhanced else self._get("SSPADD")) + 1) / 2

    def _write_sspbuf(self, a, value) -> None:
        mode = self._ssp_mode()
        if ("ssp",) in self.agenda:
            self._put("SSPCON", self._get("SSPCON") | 0x80)             # WCOL: a transfer is going on
            return
        self.mem[a] = value
        stat = self.R["SSPSTAT"]
        if mode == "spi":
            pins = tuple(self._name(name) for name in ("SCK", "SDO", "SDI"))
            control = self._get("SSPCON")
            received, end = shift_spi(self._emit_spi, self.sample, pins, value, self.cycles + 1, self._spi_half(),
                                      polarity=control >> 4 & 1, phase=1 - (self.mem[stat] >> 6 & 1), direct=self._spi_direct)
            self._ssp_action = "spi", received
            self.at(("ssp",), end)
        elif mode == "i2c":
            if not self._i2c.active:
                self._put("SSPCON", self._get("SSPCON") | 0x80)
                return
            self.mem[stat] |= 0x05                          # BF, and R/W: a transmission is going on
            result, end = self._i2c.write(value, self.cycles + 1, self._i2c_half())
            self._ssp_action = "sent", result
            self.at(("ssp",), end)

    def _read_sspbuf(self, a) -> int:
        stat = self.R["SSPSTAT"]
        self.mem[stat] &= 0xFE
        return self.mem[a]

    def _write_sspcon2(self, a, value) -> None:
        old = self.mem[a]
        self.mem[a] = value & 0xBF | old & 0x40             # ACKSTAT is read only
        start = value & ~old & 0x1F
        if not start or self._ssp_mode() != "i2c" or ("ssp",) in self.agenda:
            return
        i2c, half, at = self._i2c, self._i2c_half(), self.cycles + 1
        if start & 0x03:                                    # SEN and RSEN
            end = i2c.start(at, half)
            if end is None:
                self.mem[a] &= ~0x03 & 0xFF
                self._flag("BCL")
                return
            self._ssp_action = "start", None
        elif start & 0x04:
            end = i2c.stop(at, half)
            self._ssp_action = "stop", None
        elif start & 0x08:
            data, end = i2c.read(at, half)
            self._ssp_action = "received", data
        else:
            end = i2c.acknowledge(not value & 0x20, at, half)
            self._ssp_action = "ack", None
        self.at(("ssp",), end)

    def ev_ssp(self, when) -> None:
        action, data = self._ssp_action
        stat, buffer = self.R["SSPSTAT"], self.R["SSPBUF"]
        control = self.R.get("SSPCON2")
        if action == "spi":
            self.mem[buffer] = data
            self.mem[stat] |= 1
        elif action == "sent":
            self.mem[stat] &= ~0x05 & 0xFF
            if data == "lost":
                self._flag("BCL")
                self._i2c.active = False
                return
            self.mem[control] = self.mem[control] & ~0x40 & 0xFF | (0x40 if data == "nack" else 0)
        elif action == "start":
            self.mem[control] &= ~0x03 & 0xFF
            self.mem[stat] = self.mem[stat] & ~0x10 & 0xFF | 0x08
        elif action == "stop":
            self.mem[control] &= ~0x04 & 0xFF
            self.mem[stat] = self.mem[stat] & ~0x08 & 0xFF | 0x10
        elif action == "received":
            self.mem[control] &= ~0x08 & 0xFF
            self.mem[buffer] = data
            self.mem[stat] |= 1
        else:
            self.mem[control] &= ~0x10 & 0xFF
        self._flag("SSP")

    # ------------------------------------------------------------ data EEPROM
    def _ee_address(self) -> int:
        return self._get("EEADR") | self._get("EEADRH") << 8

    def _write_eecon2(self, a, value) -> None:
        self._ee_unlock = 1 if value == 0x55 else 2 if value == 0xAA and self._ee_unlock == 1 else 0

    def _write_eecon1(self, a, value) -> None:
        old = self.mem[a]
        writing = old & 2
        self.mem[a] = value & 0xFC | writing
        program = self.chip.family != "mid" and value & 0xC0 or self.chip.family == "mid" and value & 0x80 and "EEDATH" in self.R
        if value & 1 and not writing:                       # RD
            if program:
                if self.chip.family == "pic18":
                    self.notes["eeprom"] = "program memory is read with TBLRD, not through EECON1"
                else:
                    at = self._ee_address()
                    word = self.flash[at % len(self.flash)] if not self.mem[a] & 0x40 else 0x3FFF
                    self._put("EEDATA", word)
                    self._put("EEDATH", word >> 8)
            elif self.eeprom:
                self._put("EEDATA", self.eeprom[self._ee_address() % len(self.eeprom)])
        if value & 2 and not writing:                       # WR
            if value & 4 and self._ee_unlock == 2 and self.eeprom:
                if program:
                    self.notes["flash"] = "the program writes program memory; that is not simulated"
                else:
                    self.mem[a] |= 2
                    self._ee_write = self._ee_address() % len(self.eeprom), self._get("EEDATA")
                    self.at(("ee",), self.cycles + 4e-3 * self.clock_hz / 4)
            self._ee_unlock = 0
        self.state[0] = 1

    def ev_ee(self, when) -> None:
        address, value = self._ee_write
        self.eeprom[address] = value
        a = self.R["EECON1"]
        self.mem[a] &= ~2 & 0xFF
        if "EE" in self.chip.flags:
            self._flag("EE")
        else:
            self.mem[a] |= 0x10                             # PIC16F84A: EEIF is in EECON1
            self.state[0] = 1

    # ------------------------------------------------------------ oscillator
    def _write_osccon(self, a, value) -> None:
        keep = 0x0C if self.chip.family == "pic18" else 0x00
        self.mem[a] = value & ~keep & 0xFF | keep
        if self.chip.family == "pic18" or self.chip.name in ("PIC16F88", "PIC16F819"):
            self.mem[a] |= 0x04                             # the frequency is stable
        if "OSCSTAT" in self.R:
            self._put("OSCSTAT", 0x7F)

    def firmware_hz(self) -> float:
        """The oscillator frequency that the configuration and OSCCON select, 0 if a crystal or RC outside does."""
        if not self.internal_osc:
            return 0.0
        chip = self.chip
        if "OSCCON" not in self.R:
            if chip.name in ("PIC16F627A", "PIC16F628A", "PIC16F648A") and not self._get("PCON") & 8 and self.cycles:
                return 48e3
            return 4e6
        osccon = self._get("OSCCON")
        if self.enhanced:
            code = osccon >> 3 & 15
            hz = (31e3, 31e3, 31.25e3, 31.25e3, 62.5e3, 125e3, 250e3, 500e3, 125e3, 250e3, 500e3, 1e6, 2e6, 4e6, 8e6, 16e6)[code]
            return 32e6 if code == 14 and (self.pll or osccon & 0x80) else hz * (4 if self.pll and code == 14 else 1)
        table = (31e3, 125e3, 250e3, 500e3, 1e6, 2e6, 4e6, 8e6)
        hz = table[osccon >> 4 & 7]
        if chip.family == "pic18" and self._get("OSCTUNE") & 0x40 and hz >= 4e6:
            hz *= 4
        return hz

    # ---------------------------------------------------------- configuration
    def configure(self, words: dict[int, int]) -> None:
        """The configuration of a HEX file: word 0 and 1 for the 14-bit chips, bytes 0x300000 + k for the PIC18."""
        chip, layout = self.chip, self.chip.config
        if not words:
            self.notes["config"] = "the HEX file has no configuration words: the erased values apply, with the watchdog on"
        has_mclr = self._mclr_name() is not None
        if chip.family == "pic18":

            def byte(k, erased):
                return words.get(k, erased)

            if layout == "f452":
                osc, wdt, ccpmx, low = byte(1, 0x27) & 7, byte(3, 0x0F), byte(5, 0x01), byte(6, 0x85)
                self.wdt_on, self.wdt_ratio = bool(wdt & 1), 1 << (wdt >> 1 & 7)
                self.pll = osc == 6
                self.mclr_pin = False
            else:
                osc = byte(1, 0x07) & 15
                wdt, ccpmx, low = byte(3, 0x1F), byte(5, 0x83), byte(6, 0x85)
                self.wdt_on, self.wdt_ratio = bool(wdt & 1), 1 << min(15, wdt >> 1 & 15)
                self.mclr_pin, self.pbaden = has_mclr and bool(ccpmx & 0x80), bool(ccpmx & 2)
                self.internal_osc = osc in (8, 9) if layout == "f2520" else osc >> 1 == 4
                if layout == "f2520":
                    self.pll = osc == 6
                else:
                    self.pll = osc in (2, 3) or osc >= 12 and osc & 2 != 0
                    self.cpu_divider = (2, 3, 4, 6)[byte(0, 0) >> 3 & 3] if self.pll else 0
                if low & 0x40:
                    self.notes["xinst"] = "the extended instruction set is selected and not simulated: clear XINST"
            self.stvren = bool(low & 1)
            self.ccp2_pin = chip.pins.get("CCP2") if ccpmx & 1 else "B3"
        else:
            word = words.get(0, 0x3FFF)
            if self.enhanced:
                second = words.get(1, 0x3FFF)
                self.internal_osc = word & 7 == 4
                self.wdt_on = {3: True, 2: "awake", 1: "soft", 0: False}[word >> 3 & 3]
                self.mclr_pin = has_mclr and bool(word & 0x40)
                self.pll, self.stvren = bool(second & 0x100), bool(second & 0x200)
                if second & 0x2000:
                    self.notes["lvp"] = "low voltage programming is on: on the real chip the MCLR pin stays a reset input"
                    self.mclr_pin = has_mclr
            else:
                if layout == "f84":
                    self.wdt_on, self.mclr_pin = bool(word & 4), False
                elif layout == "f628":
                    self.internal_osc = (word & 3 | word >> 2 & 4) in (4, 5)
                    self.wdt_on, self.mclr_pin = bool(word & 4), has_mclr and bool(word & 0x20)
                    if word & 0x80:
                        self.notes["lvp"] = "low voltage programming (LVP) is on: on the real chip its pin is then no port pin"
                elif layout in ("f629", "f683"):
                    self.internal_osc = word & 7 in (4, 5)
                    self.wdt_on, self.mclr_pin = bool(word & 8), has_mclr and bool(word & 0x20)
                else:                                       # f877, f77: MCLR is a pin of its own
                    self.wdt_on, self.mclr_pin = bool(word & 4), False
        self.reset("power")

    # ------------------------------------------------------------------- run
    def run_until(self, target: int) -> int:
        """Run to cycle `target` (the instruction that reaches it is completed). It returns earlier, with the
        program counter on the instruction, when a pin is read after an output changed (`lockstep`), and at a
        breakpoint or where `watch` says so (`stopped`)."""
        self.stopped = False
        state, code, mask = self.state, self._code, len(self.flash) - 1
        while True:
            if self.reset_pin_low or self.supply_low:
                self.cycles = max(self.cycles, int(target))
                break
            if state[0] or self.cycles >= self.due:
                self._refresh()
                code = self._code
            if not self.sleeping and not self.defer and self._interrupt_taken():
                if self.cycles >= target:
                    break
                self._enter_interrupt()
                continue
            if self.cycles >= target:
                break
            if self.sleeping:
                self.cycles = max(self.cycles + 1, math.ceil(min(target, self.due)))
                continue
            pc = self.pc
            debugging = bool(self.breakpoints) or self.watch is not None
            if debugging and pc != self.skip and (pc in self.breakpoints or self.watch is not None and self.watch(pc)):
                self.skip, self.stopped = pc, True           # before `defer` is used up: nothing has changed
                break
            limit = min(target, self.due)
            if self.defer:
                self.defer, limit = False, self.cycles + 1
            self.limit = 0 if debugging or not self.translate else limit
            try:
                if debugging:                               # one instruction, also of a waiting loop
                    self._one(pc, code, mask)
                    if pc == self.skip:
                        self.skip = -1
                else:
                    while self.cycles < limit and not state[0]:
                        pc = self.pc
                        method, a, b = code[pc] or self._decoded(pc)
                        self.pc = pc + 1 & mask
                        method(a, b)
                        self.cycles += 1
            except SyncNeeded:
                self.pc, self.rmw = pc, False
                break
        return self.cycles

    def _decoded(self, pc: int) -> tuple:
        entry = self._code[pc] = self._with_loops(pc, self.decode(pc))
        return entry

    def _one(self, pc: int, code: list, mask: int) -> None:
        method, a, b = code[pc] or self._decoded(pc)
        self.pc = pc + 1 & mask
        method(a, b)
        self.cycles += 1

    def step(self) -> int:
        """One instruction or one interrupt entry; returns the cycles it took."""
        before = self.cycles
        if self.state[0] or self.cycles >= self.due:
            self._refresh()
        if not self.sleeping and not self.defer and self._interrupt_taken():
            self._enter_interrupt()
        elif self.sleeping:
            self.cycles = max(self.cycles + 1, math.ceil(min(self.due, self.cycles + 1000)))
        else:
            self.defer = False
            lockstep, self.lockstep = self.lockstep, False
            self.limit = 0                                  # one instruction, also of a waiting loop
            self._one(self.pc, self._code, len(self.flash) - 1)
            self.lockstep = lockstep
        if self.state[0] or self.cycles >= self.due:
            self._refresh()
        return self.cycles - before

    def synchronised(self) -> None:
        """The circuit knows every pin change; inputs may be read again."""
        self.state[1] = 0

    def take_events(self) -> list[tuple[int, int, int]]:
        """Pin changes up to the present cycle in order of time: (cycle, pin index, code)."""
        if self._future:
            self._future = deque(sorted(self._future, key=lambda event: event[0]))
        while self._future and self._future[0][0] <= self.cycles:
            event = self._future.popleft()
            if self.pin_codes[event[1]] != event[2]:
                self.pin_codes[event[1]] = event[2]
                self.pin_events.append(event)
                self._levels(self._where[event[1]][0])
        events = sorted(self.pin_events, key=lambda event: event[0])
        self.pin_events.clear()
        return events

    def load_file(self, path) -> None:
        if str(path).lower().endswith((".elf", ".cod", ".cof")):
            raise PicError("the built-in PIC core loads Intel HEX files")
        self.load_image(read_hex(path))

    def registers(self) -> dict[str, int]:
        R = self.R
        out = {"PC": self.pc, "W": self.w, "STATUS": self.mem[R["STATUS"]], "STACK": len(self.stack)}
        for name in ("BSR", "FSR", "FSR0L", "FSR0H", "FSR1L", "FSR1H", "PCLATH", "INTCON"):
            if name in R:
                out[name] = self.mem[R[name]]
        out["CYCLES"] = self.cycles
        return out
