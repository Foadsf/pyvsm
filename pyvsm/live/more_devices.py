"""More peripheral parts of a live session: graphic displays, LED strips, SPI memories, I/O and controls for a hand."""

from __future__ import annotations

from .. import catalog as models
from ..catalog.memory_io import SPI_EEPROM_SIZES
from ..model import ComponentKind as K
from ..model.parts import parse_time
from .cores import FLOATING, HIGH, LOW, PinState, Volts
from .devices import ANSWER_S, Device, ExpanderPart, I2CPart, SPIPart, _file

PULL_10K = PinState(high=10e3)


# ---------------------------------------------------------------------------- displays
class _Picture:
    """Gives the picture of the model, worked out again only after something has changed."""
    _drawn: tuple | None = None
    size = (128, 64)

    def changed(self) -> None:
        self._drawn = None

    def display(self):
        if self._drawn is None:
            self._drawn = "pixels", *self.size, self.model.image()
        return self._drawn


class GraphicLcdPart(_Picture, Device):
    """Two KS0108 on a parallel bus: a falling edge of E writes, a reading holds the bus while E is high."""
    data = tuple(f"D{i}" for i in range(8))
    digital, outputs = "RS RW E CS1 CS2 RST " + " ".join(data), " ".join(data)

    def make(self):
        return models.GLCD12864()

    def start(self, time):
        self._reading = False
        self.changed()

    def _chosen(self) -> list:
        active = self.comp.params["select"] == "high"
        return [half for half, pin in zip(self.model.halves, ("CS1", "CS2")) if self.level[pin] == active]

    def moved(self, pin, level, time):
        if pin == "RST":
            if not level:
                for half in self.model.halves:
                    half.reset()
                self.changed()
        elif pin == "E" or pin == "RW" and self.level["E"]:
            self._strobe(pin == "E" and level, time)

    def _strobe(self, rises: bool, time: float) -> None:
        if self.level["RW"]:
            if rises:
                self._answer(time)
            else:
                self._release(time)
            return
        self._release(time)
        if rises:
            return
        if not self.level["RST"]:
            self.notes["reset"] = "RST is low or not connected: the display stays in reset and takes no data"
            return
        self.notes.pop("reset", None)
        value = sum(self.level[name] << bit for bit, name in enumerate(self.data))
        for half in self._chosen():
            half.write(value) if self.level["RS"] else half.command(value)
        self.changed()

    def _answer(self, time: float) -> None:
        chosen = self._chosen()
        if not chosen:
            return
        value = 0xFF
        for half in chosen:                                 # both at once: a zero wins, more or less
            value &= half.read() if self.level["RS"] else (not half.on) << 5 | (not self.level["RST"]) << 4
        self._reading = True
        for bit, name in enumerate(self.data):
            self.put(name, HIGH if value >> bit & 1 else LOW, time + ANSWER_S)

    def _release(self, time: float) -> None:
        if self._reading:
            self._reading = False
            for name in self.data:
                self.put(name, FLOATING, time)


class SpiDisplayPart(_Picture, SPIPart):
    """A display with a data/command line beside SPI. Whole bytes are taken as such, for a picture has many."""
    clock, data_in, command, reset = "CLK", "DIN", "DC", "RST"

    def start(self, time):
        self.changed()
        super().start(time)

    def input_moved(self, pin, level, time):
        if pin == self.command:
            self.model.dc = level
        elif pin == self.reset:
            self.model.now = time                           # a TFT needs some time after the end of the reset
            self.model.reset()
            self.changed()

    def moved(self, pin, level, time):
        if pin == self.clock and not self._awake():
            return
        super().moved(pin, level, time)
        if pin == self.clock and level and self.selected:
            self.changed()

    def _awake(self) -> bool:
        if self.level[self.reset]:
            self.notes.pop("reset", None)
            return True
        if self.selected:
            self.notes["reset"] = f"{self.reset} is low or not connected: the display stays in reset and takes no data"
        return False

    def word_shifted(self, value, bits, time):
        if not self.selected or not self.powered:
            return None
        if not self._awake():
            return None
        model = self.model
        if bits & 7 or model._count or getattr(model, "answering", False):
            self.changed()
            return super().word_shifted(value, bits, time)
        self.now = model.now = time
        for shift in range(bits - 8, -1, -8):
            model.byte_in(value >> shift & 0xFF)
        model._out = model.next_byte()
        self._drawn = None
        self._answer(time)
        return None

    def only_listens(self):
        model = self.model
        return not model._count and (not self.data_out or self.level[self.command] and not model.answering and not model._reply)

    def bytes_shifted(self, data, when):
        if not self.level[self.command]:
            return super().bytes_shifted(data, when)
        if self._awake():
            model, self.now = self.model, when(len(data) - 1)
            model.now = self.now
            model.bytes_in(data)
            model._out = model.next_byte()
            self._drawn = None
            self._answer(self.now)


class NokiaLcdPart(SpiDisplayPart):
    select, digital = "CE", "RST CE DC DIN CLK"
    size = (84, 48)

    def make(self):
        return models.PCD8544()

    def status(self):
        m = self.model
        return "power-down" if m.asleep else "no contrast set (command 0x80 | Vop)" if not m.vop else ""


class TftPart(SpiDisplayPart):
    clock = "SCK"

    def make(self):
        if self.comp.kind == K.ILI9341:
            return models.ILI9341()
        return models.ST7735(self._offset(self.comp.params))

    @staticmethod
    def _offset(params) -> tuple[int, int]:
        return tuple(map(int, params["offset"].split(",")))

    def apply(self, params):
        if "offset" in params:
            self.model.move_glass(self._offset(params))
            self.changed()

    def __init__(self, comp, base_dir):
        if comp.kind == K.ILI9341:
            self.digital, self.outputs, self.data_in, self.data_out = "CS RST DC SDI SCK SDO", "SDO", "SDI", "SDO"
        else:
            self.digital, self.data_in = "CS RST DC SDA SCK", "SDA"
        super().__init__(comp, base_dir)
        self.size = self.model.GLASS

    def display(self):
        if self.model.early:
            self.notes["early"] = f"a command came within {1000 * self.model.early:g} ms after a reset, or after sleep began or ended; a real display may miss it"
        return super().display()

    def status(self):
        return "" if self.model.lit else "asleep" if self.model.asleep else "display off"


class LedStripPart(Device):
    """WS2812B: the length of a pulse is the bit, a pause shows the colours."""
    digital, outputs = "DIN DOUT", "DOUT"
    ONE_S, PAUSE_S = 0.55e-6, 50e-6

    def make(self):
        return models.WS2812(max(1, min(256, int(self.number("count")))))

    def apply(self, params):
        count = max(1, min(256, int(self.number("count"))))
        if 3 * count != len(self.model.leds):
            self.model = models.WS2812(count)

    def start(self, time):
        self._rise, self._edge, self._waiting = None, time, False
        self.put("DOUT", LOW, time)

    def moved(self, pin, level, time):
        if pin != "DIN":
            return
        if level:
            self._rise = time
            if self.model.full:
                self.put("DOUT", HIGH, time + 2 * ANSWER_S)
            return
        if self._rise is None:
            return
        if self.states["DOUT"] == HIGH:
            self.put("DOUT", LOW, time + 2 * ANSWER_S)
        else:
            self.model.bit(time - self._rise > self.ONE_S)
        self._edge = time
        if not self._waiting:
            self._waiting = True
            self.plan(time + self.PAUSE_S, "_pause")

    def _pause(self, time: float) -> None:
        """One plan is enough for many bits: it looks when the last one came."""
        if self.level["DIN"] or time < self._edge + self.PAUSE_S - 1e-9:
            self.plan(max(time, self._edge) + self.PAUSE_S, "_pause")
            return
        self._waiting = False
        odd = self.model.bits % 24 if not self.model.full else 0
        if odd:
            self.notes["bits"] = f"{odd} bits were left over: a colour has 24"
        else:
            self.notes.pop("bits", None)
        self.model.show()

    def display(self):
        return "leds", bytes(self.model.leds), max(1, int(self.number("columns")))


# ------------------------------------------------------------------------ expanders, memories
class SpiExpanderPart(SPIPart):
    """MCP23S17; its pins behave like those of the MCP23017."""
    data_out = "SO"
    digital = "CS SCK SI SO" + ExpanderPart.digital.removeprefix("SCL SDA")
    outputs = "SO" + ExpanderPart.outputs.removeprefix("SDA")
    ports, _PULL = ExpanderPart.ports, ExpanderPart._PULL
    update, _interrupts, status = ExpanderPart.update, ExpanderPart._interrupts, ExpanderPart.status

    def make(self):
        return models.MCP23S17()

    def apply(self, params):
        self.model.address = int(params["hardware_address"])

    def input_moved(self, pin, level, time):
        ExpanderPart.input_moved(self, pin, level, time)

    def _answer(self, time):
        self._rest(time)
        if self.model.answering:
            super()._answer(time)
        else:
            self.put("SO", FLOATING, time + ANSWER_S / 4)

    def word_shifted(self, value, bits, time):
        before = self.selected and self.model.answering
        answer = super().word_shifted(value, bits, time)
        return answer if before or self.selected and self.model.answering else None

    def _rest(self, time: float) -> None:
        """The pins follow as soon as a byte is complete."""
        if self.model.changed:
            self.model.changed = False
            self.update(time)

    def moved(self, pin, level, time):
        super().moved(pin, level, time)
        self._rest(time)


class SmallExpanderPart(ExpanderPart):
    """MCP23008."""
    ports = (tuple(f"GP{i}" for i in range(8)),)
    digital, outputs = "SCL SDA INT " + " ".join(ports[0]), "SDA INT " + " ".join(ports[0])

    def make(self):
        return models.MCP23008()

    def input_moved(self, pin, level, time):
        if pin != "INT":
            self.model.set_external(0, sum(self.level[name] << bit for bit, name in enumerate(self.ports[0])))
            self._interrupts(time)

    def _interrupts(self, time):
        control, active = self.model.regs[self.model.IOCON], self.model.inta
        if control & 4:                                     # open drain
            self.sink("INT", active, time)
        else:
            self.put("INT", HIGH if active == bool(control & 2) else LOW, time)

    def status(self):
        return f"{self.model.port(0):02X}"


class WideQuasiPart(I2CPart):
    """PCF8575: like the PCF8574, a high output is only a weak current source."""
    each_byte = True
    ports = tuple(f"P{i}{j}" for i in range(2) for j in range(8))
    digital, outputs = "SCL SDA INT " + " ".join(ports), "SDA INT " + " ".join(ports)
    _WEAK = PinState(high=50e3)

    def make(self):
        return models.PCF8575()

    def update(self, time):
        for bit, pin in enumerate(self.ports):
            self.put(pin, self._WEAK if self.model.latch >> bit & 1 else LOW, time)
        self.sink("INT", self.model.interrupt, time)

    def input_moved(self, pin, level, time):
        if pin != "INT":
            self.model.ext_in = sum(self.level[name] << bit for bit, name in enumerate(self.ports))
            self.sink("INT", self.model.interrupt, time)

    def status(self):
        seen = self.model.latch & self.model.ext_in
        return f"P0 {seen & 0xFF:02X}  P1 {seen >> 8:02X}"


class SpiMemoryPart(SPIPart):
    """25LCxx keeps its contents without a supply, the 23LC1024 does not."""
    data_out, digital, outputs = "SO", "CS SCK SI SO", "SO"

    def __init__(self, comp, base_dir):
        self.keeps = comp.kind == K.EEPROM_25LC
        super().__init__(comp, base_dir)

    def make(self):
        if self.comp.kind == K.SRAM_23LC1024:
            return models.SPIRAM()
        model, image = models.SPIEEPROM(*SPI_EEPROM_SIZES[self.comp.params["chip"]]), _file(self, "image")
        model.mem[:len(image)] = image[:model.size]
        self._image = self.comp.params["image"]
        return model

    def start(self, time):
        if self.keeps:
            self.model.power_up()
        super().start(time)

    def apply(self, params):
        if "image" in params and (params["image"] != self._image or self.model.size != SPI_EEPROM_SIZES[params["chip"]][0]):
            self.model = self.make()
            if self.selected:
                self.model.spi_open()


class ThreeWireClockPart(Device):
    """DS1302: CE high, a command and a byte or a burst, the lowest bit first."""
    digital, outputs, keeps = "CE SCLK IO", "IO", True

    def make(self):
        self._set = ""
        return models.DS1302()

    def apply(self, params):
        if params["start"] != self._set:
            self._set, when = params["start"], parse_time(params["start"])
            self.model.set_datetime(when.year, when.month, when.day, when.hour, when.minute, when.second)
            self.model._second_from = self.now

    def start(self, time):
        self.model.begin()
        self._count, self._shift, self._phase = 0, 0, "command"

    def moved(self, pin, level, time):
        if pin == "CE":
            self.model.begin()
            self._count = self._shift = 0
            self._phase = "command"
            self.put("IO", FLOATING, time + ANSWER_S)
        elif pin == "SCLK" and self.level["CE"]:
            if level and self._phase != "read":
                self._shift |= self.level["IO"] << self._count
                self._count += 1
                if self._count == 8:
                    self._byte()
            elif not level and self._phase == "read":       # the first data bit follows the edge that ends the command
                if not self._count:
                    self._shift = self.model.read()
                self.put("IO", HIGH if self._shift >> self._count & 1 else LOW, time + ANSWER_S)
                self._count = self._count + 1 & 7

    def _byte(self) -> None:
        value, self._shift, self._count = self._shift, 0, 0
        if self._phase == "command":
            self.model.command(value)
            self._phase = "read" if value & 1 else "write"
        else:
            self.model.write(value)

    def status(self):
        self.model.now = self.now
        self.model.update()
        m = self.model
        s, mi, h, _, d, mo, y = (m.mem[at] for at in m.FIELDS)
        return f"20{y:02x}-{mo & 0x1F:02x}-{d & 0x3F:02x} {m._hour():02d}:{mi & 0x7F:02x}:{s & 0x7F:02x}" + ("" if m.running else " stopped")


class AdcDacPart(I2CPart):
    """PCF8591. Its output has no voltage while it is switched off; the real one floats."""
    each_byte = True
    analog, sources = "AIN0 AIN1 AIN2 AIN3 VREF AGND", "AOUT"

    def make(self):
        return models.PCF8591()

    def measured(self, time):
        m = self.model
        *m.ain, m.vref, m.agnd = (self.volts[pin] for pin in self.analog.split())
        self.notes.pop("vref", None)
        if m.vref - m.agnd < 0.25:
            self.notes["vref"] = "VREF has no voltage: every conversion gives 0"
        self.update(time)

    def update(self, time):
        self.put("AOUT", Volts(round(self.model.vout() or 0.0, 5)), time)

    def status(self):
        volts = self.model.vout()
        return "" if volts is None else f"{volts:.3f} V"


# --------------------------------------------------------------------------------- sensors
class Tmp102Part(I2CPart):
    digital, outputs = "SCL SDA ALERT", "SDA ALERT"

    def make(self):
        return models.TMP102()

    def apply(self, params):
        super().apply(params)
        self.model.temp_c = self.number("temp_c")

    def update(self, time):
        """Open drain, active low unless POL is set."""
        self.sink("ALERT", self.model.compare() != bool(self.model.config & 0x400), time)

    def status(self):
        return f"{self.comp.params['temp_c']} C"


class LightPart(I2CPart):
    each_byte = True

    def make(self):
        return models.BH1750()

    def apply(self, params):
        super().apply(params)
        if self.powered:
            self.model.update()                             # a finished measurement saw the light before
        self.model.lux = self.number("lux")

    def status(self):
        return f"{self.comp.params['lux']} lx"


class MotionPart(I2CPart):
    """MPU-6050. It converts at its sample rate only while somebody can notice it: interrupt or FIFO; else when it is read."""
    digital, outputs = "SCL SDA INT", "SDA INT"
    PULSE_S = 50e-6

    def make(self):
        return models.MPU6050()

    def apply(self, params):
        super().apply(params)
        m = self.model
        m.accel, m.gyro = [self.number(f"a{axis}") for axis in "xyz"], [self.number(f"g{axis}") for axis in "xyz"]
        m.temp_c = self.number("temp_c")

    def start(self, time):
        super().start(time)
        self._key, self._round = None, 0
        self._show(False, time)

    def _counts(self) -> bool:
        r = self.model.regs
        return not self.model.asleep and bool(r[0x38] & 0x11 or r[0x6A] & 0x40)

    def update(self, time):
        m = self.model
        if m.unmodelled:
            self.notes["unmodelled"] = "the motion processor (DMP) and the auxiliary I2C bus are not modelled"
        key = self._counts(), m.sample_hz
        if key != self._key:
            self._key = key
            self._round += 1
            if key[0]:
                self.plan(time + 1 / m.sample_hz, "_sample", self._round)
        if not m.regs[0x37] & 0x20:
            return                                          # a pulse ends by itself
        self._show(m.interrupt, time)

    def addressed(self, address):
        mine = super().addressed(address)
        if mine and not self._counts():
            flag = self.model.regs[0x3A]
            self.model.sample()
            self.model.regs[0x3A] |= flag
        return mine

    def _sample(self, time: float, number: int) -> None:
        if number != self._round:
            return
        self.model.sample()
        if self.model.interrupt:
            self._show(True, time)
            if not self.model.regs[0x37] & 0x20:
                self.plan(time + self.PULSE_S, "_end")
        self.plan(time + 1 / self.model.sample_hz, "_sample", number)

    def _end(self, time: float) -> None:
        if not self.model.regs[0x37] & 0x20:
            self._show(False, time)

    def _show(self, active: bool, time: float) -> None:
        config = self.model.regs[0x37]
        high = active != bool(config & 0x80)
        self.put("INT", LOW if not high else FLOATING if config & 0x40 else HIGH, time)

    def status(self):
        return "asleep" if self.model.asleep else ""


class PirPart(Device):
    """HC-SR501 in its repeating mode: on while something moves, and for a while after it. The minute of warming up is left out."""
    digital, sources = "", "OUT"

    def apply(self, params):
        if self.powered:
            self._look(self.now)

    _round = 0
    _on = False

    def start(self, time):
        self._round, self._on = 0, False
        self._look(time)

    def _look(self, time: float) -> None:
        if self.comp.params["motion"]:
            self._round += 1                                # an end that was planned does not count any more
            self._on = True
            self.put("OUT", Volts(3.3), time)
        elif self._on:
            self._on = False
            self._round += 1
            self.plan(time + self.number("hold_s"), "_off", self._round)

    def _off(self, time: float, number: int) -> None:
        if number == self._round:
            self.put("OUT", Volts(0.0), time)

    def status(self):
        return "motion" if self.comp.params["motion"] else "on" if self.states["OUT"] != Volts(0.0) else "no motion"


# -------------------------------------------------------------------------------- controls
class EncoderPart(Device):
    """One detent is a whole cycle of the two contacts; clockwise, CLK closes first. CLK and DT have 10 kohm to the supply."""
    digital = outputs = "CLK DT SW"
    _at = _goal = 0         # position in quarters of a detent, and where the hand has turned it to
    _turning = False
    _STEPS = ((False, False), (True, False), (True, True), (False, True))       # closed contacts within a detent

    def start(self, time):
        self._at = self._goal = 4 * round(self.number("position"))
        self._turning = False
        self._contacts(time)
        self.sink("SW", bool(self.comp.params["pressed"]), time)

    def apply(self, params):
        if self.powered:
            self._goal = 4 * round(self.number("position"))
            self.sink("SW", bool(params["pressed"]), self.now)
            if self._goal != self._at and not self._turning:
                self._turning = True
                self.plan(self.now + 1e-6, "_step")

    def _contacts(self, time: float) -> None:
        for pin, closed in zip(("CLK", "DT"), self._STEPS[self._at & 3]):
            self.put(pin, LOW if closed else PULL_10K, time)

    def _step(self, time: float) -> None:
        if self._at == self._goal:
            self._turning = False
            return
        self._at += 1 if self._goal > self._at else -1
        self._contacts(time)
        self.plan(time + 0.25 / min(1000.0, self.number("speed")), "_step")

    def status(self):
        return f"position {self.comp.params['position']}" + ("  pressed" if self.comp.params["pressed"] else "")


class JoystickPart(Device):
    digital, outputs, sources, source_ohms = "SW", "SW", "VRX VRY", 2500.0

    def start(self, time):
        self.update(time)

    def update(self, time):
        for pin, name in (("VRX", "x"), ("VRY", "y")):
            share = 0.5 + max(-100.0, min(100.0, self.number(name))) / 200
            self.put(pin, Volts(round(share * (self.vdd - self.vss), 5)), time)
        self.sink("SW", bool(self.comp.params["pressed"]), time)

    def measured(self, time):
        self.update(time)

    def status(self):
        return f"x {self.comp.params['x']}  y {self.comp.params['y']}" + ("  pressed" if self.comp.params["pressed"] else "")


MORE_PARTS = {
    K.KS0108: GraphicLcdPart, K.PCD8544: NokiaLcdPart, K.ST7735: TftPart, K.ILI9341: TftPart, K.WS2812: LedStripPart,
    K.MCP23S17: SpiExpanderPart, K.MCP23008: SmallExpanderPart, K.PCF8575: WideQuasiPart, K.EEPROM_25LC: SpiMemoryPart,
    K.SRAM_23LC1024: SpiMemoryPart, K.DS1302: ThreeWireClockPart, K.PCF8591: AdcDacPart, K.TMP102: Tmp102Part, K.BH1750: LightPart,
    K.MPU6050: MotionPart, K.PIR_SENSOR: PirPart, K.ROTARY_ENCODER: EncoderPart, K.JOYSTICK: JoystickPart,
}
