"""Peripheral parts of a live session: how the models of `pyvsm.catalog` are wired and timed.

A device hears every edge on its digital pins with its time (`moved`), answers with `put`, and
plans later actions with `plan`. The circuit gets the same changes as conductances of the pins,
voltages of analog outputs and resistances, so a wrong pull-up, a missing supply or a short
circuit has its real effect.
"""

from __future__ import annotations

from collections import deque
import copy
import math
from pathlib import Path

from .. import catalog as models
from ..model import ComponentKind as K, parse_spice_value
from ..model.parts import EEPROM_SIZES, parse_hex, parse_pads, parse_time, part_of
from ..mcu.common import MCUError
from .cores import FLOATING, HIGH, LOW, PULL_UP, Ohms, PinState, Volts, element_id

ANSWER_S = 100e-9       # from a clock edge to the answer on the data line
R_OPEN = 1e9


def _file(device, name: str) -> bytes:
    """Contents of a file parameter, looked for like the firmware of a controller."""
    raw = str(device.comp.params.get(name, "")).strip()
    if not raw:
        return b""
    path = Path(raw).expanduser()
    for candidate in (path, device.base_dir / path):
        if candidate.is_file():
            return candidate.read_bytes()
    raise MCUError(f"{device.ref}: file not found: {raw}")


class Device:
    """Base: supply, pins, plans and snapshots. Subclasses name their pins in the class attributes."""
    is_device = True
    supply = ("VCC", "GND")
    digital = ""            # pins that take part in the digital nets
    outputs = ""            # those of them that the device can drive
    analog = ""             # pins whose voltage it measures
    sources = ""            # pins it drives with a voltage
    keeps = False           # the model survives a power failure (memories, clocks with a battery)
    constant = {"comp", "params", "board", "part", "base_dir", "changes"}
    source_ohms = 1.0
    deaf = ""               # a digital pin whose edges do not matter at present

    def __init__(self, comp, base_dir: Path = Path(".")) -> None:
        self.comp, self.base_dir = comp, Path(base_dir)
        self.ref, self.part = comp.ref, part_of(comp.kind)
        self.digital_pins, self.analog_pins = tuple(self.digital.split()), tuple(self.analog.split())
        self.states: dict[str, object] = {pin: FLOATING for pin in self.digital_pins}
        self.states |= {pin: Volts(0.0) for pin in self.sources.split()}
        self.level = {pin: False for pin in self.digital_pins}
        self.volts = {pin: 0.0 for pin in self.analog_pins}
        self.vdd = self.vss = self.now = 0.0
        self.powered = False
        self.board = None
        self.changes: list[tuple[float, dict]] = []
        self.notes: dict[str, str] = {}
        self.rewire = False                     # an element changed that ngspice cannot alter: compile again
        self.model = self.make()
        self.set_params(comp)

    # To override ---------------------------------------------------------------
    def make(self):
        """A new model as after power-on."""
        return None

    def apply(self, params: dict) -> None:
        """Take over the parameters. Also called while it runs: a sensor gets a new temperature."""

    def start(self, time: float) -> None:
        """The supply came up; the model is new, every level is still low."""

    def moved(self, pin: str, level: bool, time: float) -> None:
        """An edge on a digital pin."""

    def measured(self, time: float) -> None:
        """New voltages in `volts`."""

    def update(self, time: float) -> None:
        """Bring the outputs in line with the model."""

    def display(self) -> tuple | None:
        """What a screen shows: (kind of display, contents...)."""
        return None

    def status(self) -> str:
        """A few words on the present state, shown at the part."""
        return ""

    def extra(self, node) -> list[str]:
        """Further elements for ngspice."""
        return []

    # Interface to the session ----------------------------------------------------
    def set_params(self, comp) -> None:
        self.comp, self.params = comp, dict(comp.params)        # the component itself may be edited in place
        self.apply(comp.params)
        if self.powered:
            self.update(self.now)

    def number(self, name: str) -> float:
        return parse_spice_value(self.comp.params[name])

    def pins(self) -> dict[str, object]:
        """State of everything that can change: digital pins, voltages, resistances."""
        return dict(self.states)

    def lines(self, node, states: dict | None = None, hidden: set[str] = frozenset()) -> list[str]:
        """The part for ngspice; `node` gives the node of a pin."""
        ref, states = self.ref, states or self.states
        high, low = node("VCC"), node("GND")
        out, driven = [f"R{ref}_supply {high} {low} {self.part.load:g}"], self.outputs.split()
        for pin, state in states.items():
            name = f"{ref}_{element_id(pin)}"
            if isinstance(state, Volts):
                out += [f"V{name} {name}_s {low} DC {state.value:.9g}", f"R{name}_o {name}_s {node(pin)} {self.source_ohms:g}"]
            elif isinstance(state, PinState) and pin not in hidden:
                if pin in driven:
                    out += [f"R{name}_hi {high} {node(pin)} {state.high:.9g}", f"R{name}_lo {node(pin)} {low} {state.low:.9g}"]
                out.append(f"R{name}_in {node(pin)} {low} 10Meg")
        out += [f"R{ref}_{element_id(pin)}_in {node(pin)} {low} 10Meg" for pin in self.analog_pins]
        return out + self.extra(node)

    def supplied(self, high: float, low: float, time: float) -> None:
        self.vdd, self.vss, self.now = high, low, max(self.now, time)
        span, (least, most) = high - low, self.part.volts
        powered = span > (0.8 if self.powered else 0.9) * least
        self.notes.pop("supply", None)
        if span > 1.05 * most + 0.05:
            self.notes["supply"] = f"the supply is {span:.3g} V; the part takes {most:g} V at most"
        elif not powered and span > 0.5:
            self.notes["supply"] = f"the supply is {span:.3g} V; the part needs at least {least:g} V"
        if powered == self.powered:
            return
        self.powered = powered
        self.board.cancel(self)
        self.level = dict.fromkeys(self.level, False)
        if powered:
            if not self.keeps:
                self.model = self.make()
                self.apply(self.comp.params)
            if self.model is not None:
                self.model.now = time
            self.start(time)
            self.update(time)
        else:
            for pin, state in self.states.items():
                self.put(pin, Volts(0.0) if isinstance(state, Volts) else FLOATING if isinstance(state, PinState) else state, time)

    def sense(self, volts: dict[str, float], currents: dict[str, float], time: float) -> None:
        self.volts, self.currents = volts, currents
        self.now = max(self.now, time)
        self.measured(time)

    currents: dict[str, float] = {}

    def hear(self, pin: str, level: bool, time: float) -> None:
        self.level[pin] = level
        if self.powered:
            self.now = time
            if self.model is not None:
                self.model.now = time
            self.moved(pin, level, time)

    def put(self, pin: str, state, time: float) -> None:
        if self.states[pin] != state:
            self.states[pin] = state
            self.changes.append((time, {pin: state}))
            if pin in self.level:
                self.board.drive(self, pin, state, time)

    def plan(self, time: float, method: str, *arguments) -> None:
        self.board.plan(time, self, method, *arguments)

    def take_changes(self) -> list[tuple[float, dict]]:
        changes, self.changes = self.changes, []
        return changes

    def messages(self) -> list[str]:
        return list(self.notes.values())

    def snapshot(self):
        own = {name: copy.deepcopy(value) for name, value in vars(self).items() if name not in self.constant and name != "model"}
        return own, copy.deepcopy(vars(self.model)) if self.model is not None else None

    def restore(self, state) -> None:
        own, model = state
        vars(self).update(own)
        self.changes = []
        if model is not None:
            vars(self.model).update(model)

    # An open-drain output with an optional resistor to the supply
    def sink(self, pin: str, low: bool, time: float) -> None:
        self.put(pin, LOW if low else FLOATING, time)


# ------------------------------------------------------------------------------ I2C
class I2CPart(Device):
    """The target side of I2C, bit by bit: addressing, acknowledge, repeated start."""
    digital, outputs = "SCL SDA", "SDA"
    each_byte = False       # the device acts after every byte, not only at the end of a message

    def start(self, time):
        self._phase, self._count, self._shift, self._acking = "idle", 0, 0, False
        self._data = bytearray()
        self.transfers = 0

    _phase = "idle"

    @property
    def deaf(self) -> str:
        """Between two messages only a start condition counts, not the clock."""
        return "SCL" if self._phase == "idle" else ""

    # The same for a whole byte, on a bus that nobody looks at (`Board.partners`)
    def bus_pins(self) -> tuple[str, str]:
        return "SCL", "SDA"

    def byte_written(self, value: int, time: float) -> bool:
        """A byte from the controller with its acknowledge clock."""
        if self._phase not in ("address", "write") or not self.powered:
            return False
        self._shift, self._count, self._mute, self.now = value, 8, True, time
        self.model.now = time
        self._fall(time)
        accepted = self._acking
        if accepted:
            self._fall(time)
        self._mute = False
        return accepted

    def byte_read(self) -> int:
        return self._shift if self._phase == "read" and self.powered else 0xFF

    def byte_acknowledged(self, more: bool, time: float) -> None:
        if self._phase == "read" and self.powered:
            self._more, self._count, self._mute, self.now = more, 9, True, time
            self.model.now = time
            self._fall(time)
            self._mute = False

    _mute = False

    def put(self, pin, state, time):
        if not self._mute or pin != "SDA":
            super().put(pin, state, time)

    def apply(self, params):
        self.address = int(params["address"], 16) if "address" in params else self.model.DEFAULT_ADDR

    def addressed(self, address: int) -> bool:
        return address == self.address

    def moved(self, pin, level, time):
        if pin == "SCL":
            self._rise() if level else self._fall(time)
        elif pin == "SDA":
            if self.level["SCL"]:                           # data changes while the clock is high: start or stop
                self._deliver(time)
                self._phase = "idle" if level else "address"
                self._count = self._shift = 0
                self._acking = False
        else:
            self.input_moved(pin, level, time)

    def input_moved(self, pin: str, level: bool, time: float) -> None:
        """An edge on another pin than those of the bus."""

    def _deliver(self, time: float) -> None:
        if self._data:
            data = bytes(self._data)
            self._data.clear()
            if not self.each_byte:
                self.model.i2c_write(data)
                self.update(time)

    def _rise(self) -> None:
        if self._phase in ("address", "write"):
            if self._count < 8:
                self._shift = self._shift << 1 & 0xFF | self.level["SDA"]
                self._count += 1
        elif self._phase == "read":
            self._count += 1
            if self._count == 9:
                self._more = not self.level["SDA"]          # the controller acknowledges: it wants another byte

    def _fall(self, time: float) -> None:
        answer = time + ANSWER_S
        if self._phase in ("address", "write"):
            if self._count < 8:
                return
            if not self._acking:
                if self._phase == "address":
                    accept = self.addressed(self._shift >> 1) and self.model.i2c_ready(bool(self._shift & 1))
                    self.transfers += accept
                else:
                    accept = True
                    self._data.append(self._shift)
                    if self.each_byte:
                        self.model.i2c_write(bytes(self._data))
                        self.update(time)
                if accept:
                    self._acking = True
                    self.put("SDA", LOW, answer)
                else:
                    self._phase = "idle"
                return
            self._acking, self._count = False, 0
            if self._phase == "address" and self._shift & 1:
                self._phase = "read"
                self.model.i2c_start_read()
                self._load(answer)
                self.update(time)
            else:
                self._phase, self._shift = "write", 0
                self.put("SDA", FLOATING, answer)
        elif self._phase == "read":
            if self._count < 8:
                self._out(answer)
            elif self._count == 8:
                self.put("SDA", FLOATING, answer)
            elif self._more:
                self._load(answer)
                self.update(time)
            else:
                self._phase = "idle"

    def _load(self, time: float) -> None:
        self._shift, self._count = self.model.i2c_read(1)[0], 0
        self._out(time)

    def _out(self, time: float) -> None:
        self.put("SDA", FLOATING if self._shift >> 7 - self._count & 1 else LOW, time)


class AdsPart(I2CPart):
    analog = "A0 A1 A2 A3"

    def make(self):
        return models.ADS1115() if self.comp.kind == K.ADS1115 else models.ADS1015()

    def measured(self, time):
        self.model.ain = list(self.volts.values())


class Mcp4725Part(I2CPart):
    sources, each_byte = "VOUT", True

    def make(self):
        return models.MCP4725()

    def measured(self, time):
        self.update(time)

    def update(self, time):
        self.model.vdd = self.vdd - self.vss
        self.put("VOUT", Volts(round(self.model.vout, 5)), time)

    def status(self):
        return f"{self.model.vout:.3f} V"


class Mcp4728Part(I2CPart):
    sources = "VOUTA VOUTB VOUTC VOUTD"

    def make(self):
        return models.MCP4728()

    def measured(self, time):
        self.update(time)

    def update(self, time):
        self.model.vref = self.vdd - self.vss
        for ch, pin in enumerate(self.sources.split()):
            self.put(pin, Volts(round(self.model.vout(ch), 5)), time)

    def status(self):
        return " ".join(f"{self.model.vout(ch):.2f}" for ch in range(4)) + " V"


class _Potentiometer:
    """Two resistances between A, W and B that follow the wiper."""

    def wiper(self) -> dict[str, Ohms]:
        m = self.model
        if m.shutdown:                                      # A is open, the wiper is connected to B
            return {"AW": Ohms(R_OPEN), "WB": Ohms(round(m.r_wb - m.r_ab * m.wiper / 256, 3))}
        return {"AW": Ohms(round(m.r_wa, 3)), "WB": Ohms(round(m.r_wb, 3))}

    def adjust(self) -> None:
        if not self.powered:                                # later `update` does it, which tells the circuit
            self.states |= self.wiper()

    def update(self, time):
        for name, state in self.wiper().items():
            self.put(name, state, time)

    def extra(self, node):
        return [f"R{self.ref}_{name} {node(name[0])} {node(name[1])} {self.states[name].value:.9g}" for name in ("AW", "WB")]

    def status(self):
        return "off" if self.model.shutdown else f"{self.model.wiper} / 256"


class Ad5241Part(_Potentiometer, I2CPart):
    each_byte = True

    def make(self):
        return models.AD5241()

    def apply(self, params):
        super().apply(params)
        self.model.r_ab = self.number("r_ab")
        self.adjust()


class Ina219Part(I2CPart):
    analog = "IN+ IN-"

    def make(self):
        return models.INA219()

    def measured(self, time):
        self.model.shunt_v, self.model.bus_v = self.volts["IN+"] - self.volts["IN-"], self.volts["IN-"]

    def status(self):
        return f"{self.model.bus_v:.3f} V, {1e3 * self.model.shunt_v:.2f} mV"


class Pac1921Part(I2CPart):
    analog = "SENSE+ SENSE-"

    def make(self):
        return models.PAC1921()

    def measured(self, time):
        self.model.vsense, self.model.vbus = self.volts["SENSE+"] - self.volts["SENSE-"], self.volts["SENSE+"]

    def status(self):
        return f"{self.model.vbus:.3f} V, {1e3 * self.model.vsense:.2f} mV"


class Ina260Part(I2CPart):
    analog = "IN+ IN-"

    def make(self):
        return models.INA260()

    def extra(self, node):
        """The current through the 2 mOhm: a difference of two voltages would not be exact enough."""
        ref = self.ref
        return [f"R{ref}_shunt {node('IN+')} {ref}_sh 2m", f"Vsense_dev_{ref} {ref}_sh {node('IN-')} 0"]

    def measured(self, time):
        self.model.current_a = self.currents.get(f"i(vsense_dev_{self.ref.lower()})", 0.0)
        self.model.bus_v = self.volts["IN-"]

    def status(self):
        return f"{self.model.bus_v:.3f} V, {1e3 * self.model.current_a:.2f} mA"


class ClimatePart(I2CPart):
    """Sensors with the parameters temperature, humidity and pressure."""

    def make(self):
        return {K.BME280: models.BME280, K.BMP280: models.BMP280, K.BMP180: models.BMP180, K.MCP9808: models.MCP9808,
                K.SHT31: models.SHT31, K.LM75: models.LM75}[self.comp.kind]()

    def apply(self, params):
        super().apply(params)
        for name, attribute in (("temp_c", "temp_c"), ("humidity", "humidity_pct"), ("pressure_hpa", "pressure_hpa")):
            if name in params:
                setattr(self.model, attribute, self.number(name))

    def status(self):
        names = {"temp_c": "C", "humidity": "%", "pressure_hpa": "hPa"}
        return " ".join(f"{self.comp.params[name]} {unit}" for name, unit in names.items() if name in self.comp.params)


class Lm75Part(ClimatePart):
    digital, outputs = "SCL SDA OS", "SDA OS"

    def update(self, time):
        """The thermostat output is open drain and active low; the configuration can invert it."""
        self.sink("OS", self.model.compare() != bool(self.model.config & 4) and not self.model.config & 1, time)


class Cap1188Part(I2CPart):
    digital, outputs = "SCL SDA ALERT", "SDA ALERT"

    def make(self):
        return models.CAP1188()

    def apply(self, params):
        super().apply(params)
        self.model.touched_mask = parse_pads(params["touched"])

    def update(self, time):
        self.sink("ALERT", self.model.update(), time)

    def status(self):
        return f"touched: {self.comp.params['touched']}"


class ClockPart(I2CPart):
    """Real-time clocks. Their battery keeps them going while the supply is off."""
    keeps = True

    def make(self):
        model = {K.DS1307: models.DS1307, K.DS3231: models.DS3231, K.PCF8563: models.PCF8563}[self.comp.kind]()
        self._set = ""
        return model

    def apply(self, params):
        super().apply(params)
        if params["start"] != self._set:
            self._set, when = params["start"], parse_time(params["start"])
            self.model.set_datetime(when.year, when.month, when.day, when.hour, when.minute, when.second)
            self.model._second_from = self.now
        if "temp_c" in params:
            self.model.temp_c = self.number("temp_c")

    def status(self):
        self.model.now = self.now
        self.model.update()
        m = self.model
        s, mi, h, _, d, mo, y = (m.mem[at] for at in m.FIELDS)
        return f"20{y:02x}-{mo & 0x1F:02x}-{d & 0x3F:02x} {m._hour():02d}:{mi & 0x7F:02x}:{s & 0x7F:02x}" + ("" if m.running else " stopped")


class SquareClockPart(ClockPart):
    digital, outputs = "SCL SDA SQW", "SDA SQW"
    _wave = None

    def start(self, time):
        super().start(time)
        self._wave, self._round = None, 0

    def update(self, time):
        wave = self.model.square_wave_hz if self.model.running else 0.0, self.model.square_wave_level
        if wave == self._wave:
            return
        self._wave = wave
        self._round += 1
        if not wave[0]:
            self.sink("SQW", not wave[1], time)
            return
        half = 0.5 / wave[0]                                # edges in step with the seconds: low at their beginning
        done = math.floor((time - self.model._second_from) / half + 1e-9)
        self._square(self.model._second_from + done * half, self._round, done, max(time, self.now))

    def _square(self, at: float, number: int, half: int, time: float | None = None) -> None:
        if number == self._round:
            self.sink("SQW", not half & 1, at if time is None else time)
            self.plan(at + 0.5 / self._wave[0], "_square", number, half + 1)


class EepromPart(I2CPart):
    digital, keeps = "SCL SDA WP", True

    def addressed(self, address: int) -> bool:
        """With one address byte, the chips above 256 bytes take the rest of the address from the device address."""
        blocks = self.model.size // 256 if self.model.address_bytes == 1 else 1
        mask = max(blocks, 1) - 1
        if address | mask != self.address | mask:
            return False
        self.model.block = address & mask
        return True

    def make(self):
        model, image = models.EEPROM24C256(*EEPROM_SIZES[self.comp.params["chip"]]), _file(self, "image")
        model.mem[:len(image)] = image[:model.size]
        self._image = self.comp.params["image"]
        return model

    def apply(self, params):
        super().apply(params)
        if params["image"] != self._image or self.model.size != EEPROM_SIZES[params["chip"]][0]:
            self.model = self.make()
            self.model.protected = self.level["WP"]

    def start(self, time):
        super().start(time)
        self.model.protected = False                        # until WP is seen high

    def input_moved(self, pin, level, time):
        self.model.protected = level


class ExpanderPart(I2CPart):
    """MCP23017."""
    each_byte = True
    ports = tuple(tuple(f"GP{port}{i}" for i in range(8)) for port in "AB")
    digital = "SCL SDA INTA INTB " + " ".join(ports[0] + ports[1])
    outputs = "SDA INTA INTB " + " ".join(ports[0] + ports[1])
    _PULL = PinState(high=100e3)

    def make(self):
        return models.MCP23017()

    def update(self, time):
        m = self.model
        for n, port in enumerate(self.ports):
            direction, latch, pull = m.regs[m.IODIR + n], m.regs[m.OLAT + n], m.regs[m.GPPU + n]
            for bit, pin in enumerate(port):
                if direction >> bit & 1:
                    self.put(pin, self._PULL if pull >> bit & 1 else FLOATING, time)
                else:
                    self.put(pin, HIGH if latch >> bit & 1 else LOW, time)
        self._interrupts(time)

    def input_moved(self, pin, level, time):
        if pin[:2] == "GP":
            n = "AB".index(pin[2])
            self.model.set_external(n, sum(self.level[name] << bit for bit, name in enumerate(self.ports[n])))
            self._interrupts(time)

    def _interrupts(self, time):
        m = self.model
        control, asked = m.regs[m.IOCON], (m.inta, m.intb)
        if control & 0x40:                                  # MIRROR
            asked = (any(asked),) * 2
        for pin, active in zip(("INTA", "INTB"), asked):
            if control & 4:                                 # open drain
                self.sink(pin, active, time)
            else:
                self.put(pin, HIGH if active == bool(control & 2) else LOW, time)

    def status(self):
        return f"A {self.model.port(0):02X}  B {self.model.port(1):02X}"


class QuasiPart(I2CPart):
    """PCF8574: a high output is only a weak current source, so it is an input too."""
    each_byte = True
    ports = tuple(f"P{i}" for i in range(8))
    digital, outputs = "SCL SDA INT " + " ".join(ports), "SDA INT " + " ".join(ports)
    _WEAK = PinState(high=50e3)

    def make(self):
        return models.PCF8574()

    def update(self, time):
        for bit, pin in enumerate(self.ports):
            self.put(pin, self._WEAK if self.model.latch >> bit & 1 else LOW, time)
        self.sink("INT", self.model.interrupt, time)

    def input_moved(self, pin, level, time):
        if pin != "INT":
            self.model.ext_in = sum(self.level[name] << bit for bit, name in enumerate(self.ports))
            self.sink("INT", self.model.interrupt, time)

    def status(self):
        return f"{self.model.latch & self.model.ext_in:08b}"


class PwmPart(I2CPart):
    """PCA9685."""
    each_byte = True
    ports = tuple(f"LED{i}" for i in range(16))
    digital, outputs = "SCL SDA OE " + " ".join(ports), "SDA " + " ".join(ports)

    def make(self):
        return models.PCA9685()

    def start(self, time):
        super().start(time)
        self._key, self._round, self._from = None, 0, time
        self._levels = [False] * 16

    def update(self, time):
        m = self.model
        key = bytes(m.regs[6:0x46]), m.regs[1], m.regs[0xFE], m.asleep, self.level["OE"]
        if key == self._key:
            return
        if self._key is None or self._key[2:4] != key[2:4]:
            self._from = time                               # the counter begins anew
        self._key = key
        self._round += 1
        self._period(time, self._round)

    def _period(self, time: float, number: int) -> None:
        """Plan the edges of the rest of this PWM period."""
        if number != self._round:
            return
        m, tick = self.model, 1 / (self.model.pwm_freq_hz * 4096)
        count = (time - self._from) / tick % 4096
        begin, edges = time - count * tick, {}
        if 4096 - count < 1e-3:
            begin, count = time, 0.0
        pulsing = False
        for ch in range(16):
            value = False if m.asleep else m.channel(ch)
            if isinstance(value, bool):
                self._levels[ch] = value
                continue
            on, off = value
            pulsing = True
            now = on <= count + 1e-3 < off if on < off else not off <= count + 1e-3 < on
            self._levels[ch] = now
            for at, level in ((on, True), (off, False)):
                if at > count + 1e-3:
                    edges.setdefault(at, []).append((ch, level))
        self._show(time)
        for at, changes in edges.items():
            self.plan(begin + at * tick, "_edge", number, changes)
        if pulsing:
            self.plan(begin + 4096 * tick, "_period", number)

    def _edge(self, time: float, number: int, changes: list) -> None:
        if number == self._round:
            for ch, level in changes:
                self._levels[ch] = level
            self._show(time)

    def _show(self, time: float) -> None:
        control = self.model.regs[1]
        for pin, level in zip(self.ports, self._levels):
            if self.level["OE"]:                            # disabled: OUTNE decides, INVRT has no say
                state = LOW if not control & 3 else HIGH if control & 7 == 5 else FLOATING
            else:
                state = LOW if level == bool(control & 0x10) else HIGH if control & 4 else FLOATING
            self.put(pin, state, time)

    def input_moved(self, pin, level, time):
        if pin == "OE":
            self.update(time)

    def status(self):
        return "asleep" if self.model.asleep else f"{self.model.pwm_freq_hz:.1f} Hz"


class OledPart(I2CPart):
    def make(self):
        return models.SSD1306()

    def display(self):
        return "oled", self.model.image()

    def update(self, time):
        m = self.model
        self.notes.pop("pump", None)
        if m.display_on and not m.charge_pump:
            self.notes["pump"] = "the display is on, but the charge pump is off (commands 8D 14): the glass stays dark"


# ------------------------------------------------------------------------------ SPI
class SPIPart(Device):
    """The device side of SPI. A device with mode 0 works in mode 3 too, one with mode 2 also in mode 1."""
    select, clock, data_in, data_out = "CS", "SCK", "SI", ""
    always = False          # shifts also while it is not selected (a chain)

    def start(self, time):
        self.selected = not self.level[self.select]
        if self.selected:
            self.model.spi_open()
            self._answer(time)

    selected = False

    # The same for a whole word, on a bus that nobody looks at (`Board.partners`)
    def bus_pins(self) -> tuple[str, str, str]:
        return self.clock, self.data_in, self.data_out

    def only_listens(self) -> bool:
        """Whether the next bytes get no answer and may come late, many at once, until another pin changes."""
        return False

    def bytes_shifted(self, data: bytes, when) -> None:
        """Bytes for a selected device that only listens; `when(k)` is the time of byte k."""
        for k, value in enumerate(data):
            self.word_shifted(value, 8, when(k))

    def word_shifted(self, value: int, bits: int, time: float) -> int | None:
        """Exchange a word, highest bit first. None: not selected."""
        if not self.selected or not self.powered:
            return None
        model, answer = self.model, 0
        self.now = model.now = time
        for shift in range(bits - 1, -1, -1):
            answer = answer << 1 | model.spi_bit_out()
            model.spi_bit_in(value >> shift & 1)
        self._answer(time)
        return answer if self.data_out else None

    def moved(self, pin, level, time):
        if pin == self.select:
            if level:
                if self.selected:
                    self.selected = False
                    self.model.spi_close()
                    self.update(time)
                if self.data_out and not self.always:
                    self.put(self.data_out, FLOATING, time + ANSWER_S / 4)
            else:
                self.selected = True
                self.model.spi_open()
                self._answer(time)
        elif pin == self.clock:
            if self.selected or self.always:
                if level == (self.model.clock_mode == 0):
                    self.model.spi_bit_in(int(self.level[self.data_in]) if self.data_in else 0)
                else:
                    self._answer(time)
        elif pin not in (self.data_in, self.data_out):
            self.input_moved(pin, level, time)

    def input_moved(self, pin: str, level: bool, time: float) -> None:
        """An edge on another pin than those of the bus."""

    def _answer(self, time: float) -> None:
        if self.data_out:
            self.put(self.data_out, HIGH if self.model.spi_bit_out() else LOW, time + ANSWER_S / 4)


class Mcp3x08Part(SPIPart):
    clock, data_in, data_out = "CLK", "DIN", "DOUT"
    digital, outputs, analog = "CLK DOUT DIN CS", "DOUT", "VREF " + " ".join(f"CH{i}" for i in range(8))

    def make(self):
        return models.MCP3008() if self.comp.kind == K.MCP3008 else models.MCP3208()

    def measured(self, time):
        self.model.vref, *self.model.ch = self.volts.values()
        self.notes.pop("vref", None)
        if self.model.vref < 0.25:
            self.notes["vref"] = "VREF has no voltage: every conversion gives 0"


class Mcp4922Part(SPIPart):
    data_in, analog, sources = "SDI", "VREF", "VOUTA VOUTB"
    digital = "CS SCK SDI LDAC"

    def make(self):
        return models.MCP4922()

    def start(self, time):
        self._held = [0.0, 0.0]
        super().start(time)

    def measured(self, time):
        self.model.vref, self.model.vdd = self.volts["VREF"], self.vdd - self.vss
        self.update(time)

    def input_moved(self, pin, level, time):
        self.update(time)

    def update(self, time):
        if not self.level["LDAC"]:
            self._held = [round(self.model.vout(ch), 5) for ch in (0, 1)]
            for ch, pin in enumerate(self.sources.split()):
                self.put(pin, Volts(self._held[ch]), time)

    def status(self):
        return f"{self._held[0]:.3f} V  {self._held[1]:.3f} V" if self.powered else ""


class DdsPart(SPIPart):
    """AD9833. The generator is a source of ngspice; a new frequency replaces it, with its phase continued."""
    select, clock, data_in = "FSYNC", "SCLK", "SDATA"
    digital = "FSYNC SCLK SDATA"
    wave = ("DC", 0.0, 0.0, 0.0)        # shape, frequency, reference time, phase there in turns

    def make(self):
        return models.AD9833()

    def apply(self, params):
        self.model.mclk_hz = self.number("mclk_hz")

    def update(self, time):
        m, (shape, hz, since, turns) = self.model, self.wave
        turns = (turns + hz * (time - since)) % 1.0 if m.running else 0.0
        new = m.waveform if m.running and m.output_frequency_hz else "DC", m.output_frequency_hz
        if new != (shape, hz) or m.output_phase_deg != self._phase:
            turns = (turns + (m.output_phase_deg - self._phase) / 360) % 1.0
            self.wave, self._phase, self.rewire = (*new, time, turns), m.output_phase_deg, True

    _phase = 0.0

    def supplied(self, high, low, time):
        super().supplied(high, low, time)
        if not self.powered and self.wave[0] != "DC":
            self.wave, self.rewire = DdsPart.wave, True

    @property
    def period(self) -> float | None:
        return 1 / self.wave[1] if self.wave[0] != "DC" and self.wave[1] else None

    def extra(self, node):
        shape, hz, since, turns = self.wave
        ref, low, high = self.ref, node("GND"), 0.65
        if shape == "DC":
            tail = "DC 0.344"
        elif shape == "SINE":
            tail = f"DC 0.344 SIN(0.344 0.306 {hz:.9g} {since:.12g} 0 {360 * turns:.6g})"
        else:
            period = 1 / hz
            edge = period / 2 if shape == "TRIANGLE" else min(1e-8, period / 100)
            bottom, high = (0.038, 0.65) if shape == "TRIANGLE" else (0.0, max(0.0, self.vdd - self.vss))
            width = 1e-12 if shape == "TRIANGLE" else period / 2 - edge
            begin = since - turns * period
            tail = f"DC {bottom} PULSE({bottom} {high:.6g} {begin:.12g} {edge:.9g} {edge:.9g} {width:.9g} {period:.12g})"
        return [f"V{ref}_VOUT {ref}_VOUT_s {low} {tail}", f"R{ref}_VOUT_o {ref}_VOUT_s {node('VOUT')} 200"]

    def status(self):
        return "stopped" if self.wave[0] == "DC" else f"{self.wave[0].lower()} {self.wave[1]:.6g} Hz"


class Mcp41010Part(_Potentiometer, SPIPart):
    digital = "CS SCK SI"

    def make(self):
        return models.MCP41010()

    def apply(self, params):
        self.model.r_ab = self.number("r_ab")
        self.adjust()


class ThermocouplePart(SPIPart):
    data_in, data_out = "", "SO"
    digital, outputs = "SCK SO CS", "SO"

    def make(self):
        return models.MAX31855()

    def apply(self, params):
        self.model.thermocouple_c, self.model.internal_c = self.number("thermocouple_c"), self.number("internal_c")
        self.model.fault = {"none": 0, "open": 1, "short to GND": 2, "short to VCC": 4}[params["fault"]]

    def status(self):
        return f"{self.comp.params['thermocouple_c']} C"


class FlashPart(SPIPart):
    clock, data_in, data_out, keeps = "CLK", "DI", "DO", True
    digital, outputs = "CS CLK DI DO", "DO"
    _image = ""

    def make(self):
        self._image, image = self.comp.params["image"], _file(self, "image")
        if self.comp.kind == K.W25Q32:
            model = models.SPIFlashW25Q()
            model.mem[:len(image)] = image[:model.size]
            return model
        if not image:
            return models.SDCardMMC()
        path = Path(str(self._image).strip()).expanduser()
        return models.SDCardMMC(image=path if path.is_file() else self.base_dir / path)

    def apply(self, params):
        if params["image"] != self._image:
            self.model = self.make()

    def start(self, time):
        if self.comp.kind == K.SD_CARD:
            self.model.initialized = False
        super().start(time)

    def status(self):
        return "" if self.comp.kind == K.W25Q32 else "ready" if self.model.initialized else "not initialised"


class LedDriverPart(SPIPart):
    """MAX7219 with its LEDs."""
    clock, data_in, data_out, always = "CLK", "DIN", "DOUT", True
    digital, outputs = "DIN CS CLK DOUT", "DOUT"

    def make(self):
        return models.MAX7219()

    def display(self):
        rows, level = self.model.segments(), (self.model.intensity + 1) / 16 if not self.model.test else 1.0
        if self.comp.params["display"] == "matrix":
            return "matrix", rows, level
        # From left to right, with segment A in bit 0 and the point in bit 7.
        return "digits", bytes(sum((value >> 6 - k & 1) << k for k in range(7)) | value & 0x80 for value in reversed(rows)), level


class CanPart(SPIPart):
    """MCP2515 with its transceiver. Frames go to the other parts on the same CANH net; there is no waveform."""
    data_out, digital, outputs = "SO", "CS SCK SI SO INT", "SO INT"

    def make(self):
        model = models.MCP2515(models.CANBus(), self.ref)
        model.on_transmit = self._requested
        return model

    def start(self, time):
        super().start(time)
        self.sent = self.received = 0

    sent = received = 0

    def snapshot(self):
        hook, self.model.on_transmit = self.model.on_transmit, None
        try:
            return super().snapshot()
        finally:
            self.model.on_transmit = hook

    def restore(self, state):
        super().restore(state)
        self.model.on_transmit = self._requested

    def update(self, time):
        self.put("INT", LOW if self.model.interrupt else HIGH, time)

    def _requested(self, n: int) -> None:
        self.plan(self.now, "_send", n)

    def extra(self, node):
        return [f"R{self.ref}_{pin}_in {node(pin)} {node('GND')} 10Meg" for pin in ("CANH", "CANL")]

    def bus(self) -> str:
        return self.board.nodes[f"{self.ref}.CANH"]

    def _send(self, time: float, n: int) -> None:
        """Begin when the bus is free. The frame needs its real time, without stuff bits."""
        m, free = self.model, self.board.can_free.get(self.bus(), 0.0)
        if not m.regs[m._TX[n]] & 8 or m.mode not in (0, 2):
            return
        if free > time + 1e-9 and m.mode == 0:
            self.plan(free, "_send", n)
            return
        frame = m.frame(n)
        end = time + ((67 if frame.extended else 47) + 8 * (0 if frame.rtr else len(frame.data))) / m.bit_rate(self.number("osc_hz"))
        if m.mode == 0:
            self.board.can_free[self.bus()] = end
        self.plan(end, "_sent", n)

    def _sent(self, time: float, n: int) -> None:
        m = self.model
        if m.mode == 2:
            m.transmit(n)
        else:
            rate = m.bit_rate(self.number("osc_hz"))
            peers = [other for other in self.board.units.values() if isinstance(other, CanPart) and other is not self
                     and other.powered and other.bus() == self.bus() and other.model.mode in (0, 3)]
            good = [other for other in peers if abs(other.model.bit_rate(other.number("osc_hz")) / rate - 1) < 0.01]
            if not any(other.model.mode == 0 for other in good):
                m.regs[m._TX[n]] |= 0x10                    # nobody acknowledges: the controller repeats the frame
                self.notes["ack"] = ("no other node acknowledges the frames" +
                                     ("; the bit rates differ" if peers and not good else ""))
                self.plan(time + 1e-3, "_send", n)
                return
            self.notes.pop("ack", None)
            frame = m.transmit(n)
            m.bus.history.clear()
            for other in good:
                other.received += other.model.accept(frame)
                other.update(time)
        self.sent += 1
        self.update(time)

    def status(self):
        mode = {0: "normal", 2: "loopback", 3: "listen", 4: "configuration"}.get(self.model.mode, "asleep")
        return f"{mode}, sent {self.sent}, received {self.received}"


# ------------------------------------------------------------------- buses of their own
class LoadCellPart(Device):
    """HX711: DT falls when a conversion is ready, 25 to 27 clocks read it and select the next input."""
    digital, outputs, analog = "DT SCK", "DT", "A+ A- B+ B-"
    _round = 0

    def make(self):
        return models.HX711()

    def start(self, time):
        self._pulses, self._code, self._asleep = 0, 0, False
        self._round += 1                                    # conversions planned before a power-down are void
        self.put("DT", HIGH, time)
        self.plan(time + self._first(), "_ready", self._round)

    def _first(self) -> float:
        return 0.4 if self.comp.params["rate"] == "10" else 0.05    # settling time

    def measured(self, time):
        self.model.avdd = self.vdd - self.vss
        self.model.diff_a_v, self.model.diff_b_v = self.volts["A+"] - self.volts["A-"], self.volts["B+"] - self.volts["B-"]

    def _ready(self, time: float, number: int) -> None:
        if number != self._round:
            return
        if not 0 < self._pulses < 25:                       # never in the middle of a reading
            self._code = self.model.read_raw({32: 26, 64: 27}.get(self.model.gain, 25))
            self._pulses = 0
            self.put("DT", LOW, time)
        self.plan(time + 1 / float(self.comp.params["rate"]), "_ready", number)

    def moved(self, pin, level, time):
        if pin != "SCK":
            return
        if level:
            self._pulses += 1
            self._high = time
            if self._pulses <= 24:
                self.put("DT", HIGH if self._code >> 24 - self._pulses & 1 else LOW, time + ANSWER_S)
            else:
                self.put("DT", HIGH, time + ANSWER_S)
                self.model.gain = {25: 128, 26: 32, 27: 64}.get(self._pulses, 128)
            self.plan(time + 60e-6, "_sleep", time)
        elif self._asleep:
            self._asleep = False
            self.model.gain = 128
            self.start(time)

    def _sleep(self, time: float, since: float) -> None:
        if self.level["SCK"] and self._high == since:       # high for 60 us: power down
            self._asleep = True
            self._round += 1
            self.put("DT", HIGH, time)

    def status(self):
        return "asleep" if self.powered and self._asleep else f"{1e3 * self.model.diff_a_v:.4g} mV"


class OneWirePart(Device):
    """DS18B20: the time slots of the 1-Wire bus."""
    digital, outputs = "DQ", "DQ"

    def make(self):
        serial = parse_hex(self.comp.params["serial"]).ljust(6, b"\0")
        return models.DS18B20(serial=serial[:6])

    def apply(self, params):
        self.model.temp_c = self.number("temp_c")

    def start(self, time):
        self._fell, self._quiet, self._done, self._reading, self._presence = time, False, 0.0, False, 0.0
        self._idle()

    def _idle(self) -> None:
        self._state, self._bits, self._out, self._command = "idle", [], None, 0

    def _pull(self, time: float, low: bool) -> None:
        self._quiet = True                                  # do not take the own edges for those of the controller
        self.sink("DQ", low, time)
        self._quiet = False

    def moved(self, pin, level, time):
        if self._quiet or self.states["DQ"] == LOW or time < self._presence:
            return
        if not level:
            self._fell, self._reading = time, self._out is not None
            if self._reading:                               # a read slot: hold the line for a zero
                bit = self._next_bit(time)
                if bit == 0:
                    self._pull(time, True)
                    self.plan(time + 30e-6, "_pull", False)
            return
        low = time - self._fell
        if low >= 450e-6:
            self._idle()
            self._state = "rom"
            self._presence = time + 240e-6                  # other devices announce themselves too
            self.plan(time + 30e-6, "_pull", True)
            self.plan(time + 150e-6, "_pull", False)
        elif not self._reading and self._state != "idle":
            self._bits.append(int(low < 30e-6))
            self._received(time)

    def _next_bit(self, time: float) -> int:
        """The bit for a read slot; `_out` is a list, or "busy" during a conversion."""
        if self._out == "busy":
            return int(time >= self._done)
        bit = self._out.pop(0) if self._out else 1
        if not self._out and self._state == "search":
            self._out = None                                # now the controller chooses a direction
        return bit

    def _search_slots(self) -> None:
        if len(self._matched) == 64:
            self._state, self._bits = "function", []
            return
        bit = self._rom_bit(len(self._matched))
        self._out = [bit, 1 - bit]

    def _rom_bit(self, n: int) -> int:
        return self.model.rom_id[n >> 3] >> (n & 7) & 1

    def _received(self, time: float) -> None:
        bits, model = self._bits, self.model
        if self._state == "search":
            self._bits = []
            if bits[0] != self._rom_bit(len(self._matched)):
                self._idle()
                return
            self._matched.append(bits[0])
            self._search_slots()
            return
        need = 64 if self._state == "match" else 24 if self._state == "write" else 8
        if len(bits) < need:
            return
        data = bytes(sum(bits[8 * n + k] << k for k in range(8)) for n in range(need // 8))
        self._bits = []
        if self._state == "rom":
            command = data[0]
            if command == 0xCC:
                self._state = "function"
            elif command == 0x55:
                self._state = "match"
            elif command == 0x33:
                self._send(model.rom_id)
            elif command == 0xF0 or command == 0xEC and model.alarm:
                self._state, self._matched = "search", []
                self._search_slots()
            else:
                self._idle()
        elif self._state == "match":
            self._state = "function"
            if data != model.rom_id:
                self._idle()
        elif self._state == "write":
            model.ow_command(0x4E, data)
            self._idle()
        else:
            command = data[0]
            if command == 0x4E:
                self._state = "write"
            elif command == 0x44:
                self._done = time + model.conversion_s
                self.plan(self._done, "_convert")
                self._out = "busy"
            elif command in (0xBE, 0xB4):
                self._send(model.ow_command(command))
            else:
                model.ow_command(command)
                self._done, self._out = time, "busy"        # reads as finished

    def _send(self, data: bytes) -> None:
        self._state, self._out = "send", [byte >> k & 1 for byte in data for k in range(8)]

    def _convert(self, time: float) -> None:
        self.model.ow_command(0x44)

    def status(self):
        return f"{self.comp.params['temp_c']} C"


class DhtPart(Device):
    digital, outputs = "DATA", "DATA"

    def make(self):
        return models.DHT22()

    def apply(self, params):
        self.model.temp_c, self.model.humidity_pct = self.number("temp_c"), self.number("humidity")
        self.model.dht11 = params["model"] == "DHT11"

    def start(self, time):
        self._fell, self._busy_until = time, 0.0

    def moved(self, pin, level, time):
        if time < self._busy_until:
            return
        if not level:
            self._fell = time
        elif time - self._fell > (15e-3 if self.model.dht11 else 0.8e-3):
            at = time + 30e-6
            for low, high in [(80e-6, 80e-6)] + [(50e-6, 70e-6 if byte >> k & 1 else 26e-6)
                                                 for byte in self.model.read_frame() for k in range(7, -1, -1)]:
                self.plan(at, "_pull", True)
                self.plan(at + low, "_pull", False)
                at += low + high
            self.plan(at, "_pull", True)
            self.plan(at + 50e-6, "_pull", False)
            self._busy_until = at + 51e-6

    def _pull(self, time: float, low: bool) -> None:
        self.sink("DATA", low, time)

    def status(self):
        return f"{self.comp.params['temp_c']} C {self.comp.params['humidity']} %"


class RangePart(Device):
    digital, outputs = "TRIG ECHO", "ECHO"

    def make(self):
        return models.SRF04()

    def apply(self, params):
        self.model.distance_cm = self.number("distance_cm")

    def start(self, time):
        self._rose, self._busy = time, False
        self.put("ECHO", LOW, time)

    def moved(self, pin, level, time):
        if pin != "TRIG" or self._busy:
            return
        if level:
            self._rose = time
        elif time - self._rose >= 9e-6:
            self._busy = True
            pulse = self.model.trigger_echo_pulse_s() if self.model.distance_cm <= 400 else 38e-3
            self.plan(time + 450e-6, "_echo", True)         # after eight periods of 40 kHz
            self.plan(time + 450e-6 + pulse, "_echo", False)

    def _echo(self, time: float, high: bool) -> None:
        self._busy = high
        self.put("ECHO", HIGH if high else LOW, time)

    def status(self):
        return f"{self.comp.params['distance_cm']} cm"


class SegmentPart(Device):
    """TM1637: start and stop as in I2C, but the lowest bit first and no address. The module has pull-ups."""
    digital, outputs = "CLK DIO", "DIO"

    def make(self):
        return models.TM1637()

    def start(self, time):
        self._data, self._count, self._shift, self._active = bytearray(), 0, 0, False
        self.put("DIO", PULL_UP, time)

    def moved(self, pin, level, time):
        if pin == "DIO":
            if self.level["CLK"] and self.states["DIO"] != LOW:
                if level and self._active:
                    self.model.message(bytes(self._data))
                self._active = not level
                self._data, self._count, self._shift = bytearray(), 0, 0
        elif self._active and level and self._count < 8:
            self._shift |= self.level["DIO"] << self._count
            self._count += 1
        elif self._active and not level and self._count == 8:
            if self.states["DIO"] != LOW:                   # acknowledge until the end of the ninth clock
                self._data.append(self._shift)
                self.put("DIO", LOW, time + ANSWER_S)
            else:
                self._count = self._shift = 0
                self.put("DIO", PULL_UP, time + ANSWER_S)

    def display(self):
        m, count = self.model, int(self.comp.params["digits"])
        return "digits", bytes(m.segments[:count]) if m.display_on else bytes(count), (m.brightness + 1) / 8


class LcdPart(Device):
    """HD44780 with its parallel interface of 4 or 8 data lines."""
    data = tuple(f"D{i}" for i in range(8))
    digital, outputs = "RS RW E " + " ".join(data), " ".join(data)

    def make(self):
        columns, rows = map(int, self.comp.params["size"].split("x"))
        return models.HD44780(columns, rows)

    def apply(self, params):
        columns, rows = map(int, params["size"].split("x"))
        if (columns, rows) != (self.model.cols, self.model.rows):
            self.model.cols, self.model.rows = columns, rows

    def start(self, time):
        self.model.display_on = False
        self._wide, self._half, self._ready = True, None, time + 10e-3
        self._second = False                                # the low half of a reading follows

    def moved(self, pin, level, time):
        if pin != "E":
            if pin == "RW" and not level:
                self._release(time)
            return
        if self.level["RW"]:
            if level:
                self._read(time)
            else:
                self._release(time)
            return
        if level:
            return
        value = sum(self.level[name] << bit for bit, name in enumerate(self.data))
        if not self._wide:
            if self._half is None:
                self._half = value & 0xF0
                return
            value, self._half = self._half | value >> 4, None
        if time < self._ready - 1e-9:
            self.notes["busy"] = "the firmware wrote while the display was busy; that byte is lost"
            return
        data = self.level["RS"]
        if data:
            self.model.write_data(value)
        else:
            if value & 0xE0 == 0x20:
                self._wide, self._half = bool(value & 0x10), None
            self.model.write_command(value)
        self._ready = time + (1.52e-3 if not data and value in (1, 2, 3) else 37e-6)

    def _read(self, time: float) -> None:
        if not self._second:
            self._value = self.model.read_data() if self.level["RS"] else (time < self._ready) << 7 | self.model.addr & 0x7F
        value = self._value << 4 & 0xF0 if self._second else self._value
        for bit, name in enumerate(self.data):
            if self._wide or bit >= 4:
                self.put(name, HIGH if value >> bit & 1 else LOW, time + ANSWER_S)
        self._second = not self._wide and not self._second

    def _release(self, time: float) -> None:
        for name in self.data:
            self.put(name, FLOATING, time)

    def display(self):
        m = self.model
        cursor = m.addr if m.display_on and (m.cursor_on or m.blink) and not m.in_cgram else -1
        return "text", m.cells() if self.powered else [b" " * m.cols] * m.rows, bytes(m.cgram), cursor


# ------------------------------------------------------------------------- serial lines
class SerialPart(Device):
    """Sends bytes from its pin TXD, with 8 data bits and no parity."""
    digital, outputs, talks = "TXD", "TXD", "TXD"

    def start(self, time):
        self._queue: deque[int] = deque()
        self._sending = False
        self.put("TXD", HIGH, time)

    def send(self, data: bytes, time: float) -> None:
        self._queue.extend(data)
        if not self._sending:
            self._sending = True
            self._byte(time)

    def _byte(self, time: float) -> None:
        if not self._queue:
            self._sending = False
            return
        value, bit, last = self._queue.popleft(), 1 / self.number("baud"), 1
        self.board.serial(self, "TXD", value, 1 / bit)
        for k, level in enumerate((0, *(value >> n & 1 for n in range(8)), 1)):
            if level != last:
                last = level
                self.plan(time + k * bit, "_line", level)
        self.plan(time + 10 * bit, "_byte")

    def _line(self, time: float, level: int) -> None:
        self.put("TXD", HIGH if level else LOW, time)


class GpsPart(SerialPart):
    def make(self):
        return models.VirtualGPS()

    def apply(self, params):
        m = self.model
        m.lat_deg, m.lon_deg, m.altitude_m = self.number("latitude"), self.number("longitude"), self.number("altitude")
        m.speed_knots, m.course_deg, m.satellites = self.number("speed"), self.number("course"), int(self.number("satellites"))
        if getattr(self, "_from_text", None) != params["start"]:
            self._from_text, self._from = params["start"], parse_time(params["start"])

    def start(self, time):
        super().start(time)
        self.plan(math.floor(time) + 1.0 if time > 0 else 0.05, "_fix")

    def _fix(self, time: float) -> None:
        from datetime import timedelta
        now = self._from + timedelta(seconds=int(time + 1e-6))
        clock = now.strftime("%H%M%S.00")
        if not self._sending:                               # at a low baud rate a report can take longer than a second
            self.send((self.model.gpgga(clock) + self.model.gprmc(clock, now.strftime("%d%m%y"))).encode("ascii"), time)
        self.plan(math.floor(time + 1e-6) + 1.0, "_fix")

    def status(self):
        return f"{self.model.lat_deg:.4f}, {self.model.lon_deg:.4f}"


class RfidPart(SerialPart):
    """Reports a tag when it comes into range, then twice a second as long as it stays."""

    def make(self):
        return models.RFIDReader()

    def apply(self, params):
        before, tag = self.model.present_uid, parse_hex(params["tag"]) or None
        self.model.present_uid = tag
        if self.powered and tag != before:
            self._round += 1
            self._report(self.now, self._round)

    def start(self, time):
        super().start(time)
        self._round = 0
        self.plan(time + 0.05, "_report", 0)

    def _report(self, time: float, number: int) -> None:
        if number == self._round and self.model.present_uid:
            if not self._sending:
                self.send(self.model.read_frame(), time)
            self.plan(time + 0.5, "_report", number)

    def status(self):
        return f"tag: {self.comp.params['tag']}"


class DmxPart(Device):
    """Decodes 250 kbaud with two stop bits from the times of the edges."""
    digital = "RXD"
    BIT = 4e-6

    def make(self):
        return models.DMX512Universe()

    def start(self, time):
        self._last, self._bits = time, None

    def moved(self, pin, level, time):
        span = time - self._last
        if level and span > 80e-6:                          # break
            self.model.begin_packet()
            self._bits = None
        elif self._bits is not None:
            self._fill(not level, span)
        if not level and self._bits is None:
            self._bits = []
            self.plan(time + 9.5 * self.BIT, "_end", time)
            self._began = time
        self._last = time

    def _fill(self, level: bool, span: float) -> None:
        self._bits += [int(level)] * min(10, round(span / self.BIT))
        if len(self._bits) >= 10 or len(self._bits) == 9 and level:
            if self._bits[0] == 0 and (len(self._bits) < 10 or self._bits[9]):
                self.model.receive(sum(bit << k for k, bit in enumerate(self._bits[1:9])))
            self._bits = None

    def _end(self, time: float, began: float) -> None:
        """After the last edge of a byte the line stays high."""
        if self._bits is not None and self._began == began and self.level["RXD"]:
            self._fill(True, 10 * self.BIT)

    def display(self):
        first = max(1, min(505, int(self.number("first"))))
        return "bars", bytes(self.model.slots[first:first + 8]), first


PART_CLASSES = {
    K.ADS1115: AdsPart, K.ADS1015: AdsPart, K.MCP3008: Mcp3x08Part, K.MCP3208: Mcp3x08Part, K.HX711: LoadCellPart,
    K.MCP4725: Mcp4725Part, K.MCP4728: Mcp4728Part, K.MCP4922: Mcp4922Part, K.AD9833: DdsPart, K.AD5241: Ad5241Part,
    K.MCP41010: Mcp41010Part, K.INA219: Ina219Part, K.INA260: Ina260Part, K.PAC1921: Pac1921Part,
    K.BME280: ClimatePart, K.BMP280: ClimatePart, K.BMP180: ClimatePart, K.LM75: Lm75Part, K.MCP9808: ClimatePart,
    K.DS18B20: OneWirePart, K.DHT22: DhtPart, K.SHT31: ClimatePart, K.MAX31855: ThermocouplePart, K.HC_SR04: RangePart,
    K.CAP1188: Cap1188Part, K.DS1307: SquareClockPart, K.DS3231: SquareClockPart, K.PCF8563: ClockPart,
    K.EEPROM_24C256: EepromPart, K.W25Q32: FlashPart, K.SD_CARD: FlashPart, K.MCP23017: ExpanderPart, K.PCF8574: QuasiPart,
    K.PCA9685: PwmPart, K.MAX7219: LedDriverPart, K.TM1637: SegmentPart, K.HD44780: LcdPart, K.OLED_128X64: OledPart,
    K.GPS: GpsPart, K.RFID: RfidPart, K.DMX512: DmxPart, K.MCP2515: CanPart,
}


from .more_devices import MORE_PARTS  # noqa: E402  they are built on the classes above
PART_CLASSES |= MORE_PARTS


def make_device(comp, base_dir: Path = Path(".")) -> Device:
    return PART_CLASSES[comp.kind](comp, base_dir)
