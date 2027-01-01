"""The digital side of the nets that join controllers and peripheral devices.

ngspice gets every pin change with its exact time, but a device must answer a clock edge before
the controller samples its next input, thousands of times per second. So a level is also worked
out here, at once, from what the pins on the net and its resistors do. The result is the same as
in the circuit as long as only pins, resistors, capacitors and instruments are on the net; with
anything else on it, the released level is the one that ngspice found last.

Capacitances are ignored here: a bus with slow edges still works, although its waveform shows them.
With several controllers, a device may hear one of them up to one coupling interval early. While one of them is an
I2C or SPI target, `LiveSession` runs them in turns of `session.TURN`, so that the target`s program is never further
from the edges it hears than that.
"""

from __future__ import annotations

import heapq
import math

from ..model import ComponentKind as K, parse_spice_value

NEVER = math.inf
SERIES_MAX = 10e3       # a resistor up to this value between two digital pins carries the signal
_INSTRUMENTS = {K.OSCILLOSCOPE, K.LOGIC_ANALYSER, K.VIRTUAL_TERMINAL, K.COUNTER_TIMER, K.I2C_DEBUGGER, K.SPI_DEBUGGER,
                K.LOGIC_PROBE, K.VOLTMETER, K.NET_LABEL, K.CAPACITOR, K.LCD_16X2}


class Net:
    """One digital net: the nodes of the circuit that belong to it, the pins on it and its level."""
    __slots__ = ("nodes", "pins", "states", "pulls", "pull_g", "pull_i", "pure", "quiet", "unseen", "idle", "volts", "heard", "g", "i", "groups",
                 "freed")

    def __init__(self) -> None:
        self.nodes: set[str] = set()
        self.pins: list[tuple] = []                         # (unit, pin, whether the unit wants to hear changes)
        self.states: dict[tuple[str, str], object] = {}
        self.pulls: list[tuple[float, str]] = []            # (conductance, node of a supply rail)
        self.pull_g = self.pull_i = 0.0
        self.pure = True                                    # nothing but pins, resistors, capacitors, instruments
        self.quiet = True                                   # not even capacitors and instruments
        self.unseen = False                                 # quiet, and the user looks neither at it nor stops on it
        self.idle: float | None = None
        self.volts = 0.0
        self.heard: dict[tuple[str, str], bool] = {}
        self.g = self.i = 0.0
        self.groups: list[list] = []                        # [threshold, last level, [(unit, pin)]] of the listeners
        self.freed = 0.0                                    # when a pin last let the net go again

    def prepare(self) -> None:
        """Sum up what pulls at the net; `change` keeps the sums while the supplies stand still."""
        g, i = self.pull_g + 1e-10, self.pull_i
        for unit, pin, _ in self.pins:
            state = self.states[unit.ref, pin]
            up, down = 1 / state.high, 1 / state.low
            g += up + down
            i += up * unit.vdd + down * unit.vss
            g += 1e-7                                       # the 10 Mohm of every input, as in the circuit
            i += 1e-7 * unit.vss
        if not self.pure and self.idle is not None:
            g += 1e-3
            i += 1e-3 * self.idle
        self.g, self.i = g, i
        groups: dict[float, list] = {}
        for unit, pin, listens in self.pins:
            if listens:
                threshold = unit.vss + 0.5 * (unit.vdd - unit.vss) if unit.powered else math.inf
                level = self.heard.get((unit.ref, pin), False)     # as a device starts
                groups.setdefault((threshold, level), [threshold, level, []])[2].append((unit, pin))
        self.groups = list(groups.values())

    def change(self, unit, old, new) -> None:
        up, down = 1 / new.high - 1 / old.high, 1 / new.low - 1 / old.low
        self.g += up + down
        self.i += up * unit.vdd + down * unit.vss

    def released(self) -> bool:
        return all(min(state.high, state.low) > 1e3 for state in self.states.values())


class Board:
    """All digital nets of a session and the agenda of its devices."""

    def __init__(self) -> None:
        self.nets: list[Net] = []
        self.net_of: dict[tuple[str, str], Net] = {}
        self.plans: list[tuple] = []                        # (time, order, unit ref, method name, arguments)
        self.units: dict[str, object] = {}
        self.order = 0
        self._queue: list[Net] = []
        self._busy = False
        self.nodes: dict[str, str] = {}
        self.driven_by_wave = False                         # a device listens to something that is no unit and has a waveform
        self.impure: list[Net] = []                         # those with a level that `observe` must look up every time
        self.rails: list[str] = []                          # nodes of the supplies, and their voltages at the last look
        self._seen: list[float] = []
        self._same = 0
        self.can_free: dict[str, float] = {}                # CAN bus (its node): end of the present frame

    # ------------------------------------------------------------------- wiring
    def connect(self, circuit, nodes: dict[str, str], units: dict[str, object]) -> None:
        """Build the nets anew after an edit. Levels and plans of the units go on."""
        old = {ref for ref, unit in units.items() if self.units.get(ref) is unit}
        idle = {node: net.idle for net in self.nets for node in net.nodes}
        volts = {node: net.volts for net in self.nets for node in net.nodes}
        for net in self.nets:
            for _, level, members in net.groups:
                net.heard.update(((unit.ref, pin), level) for unit, pin in members)
        heard = {key: level for net in self.nets for key, level in net.heard.items()}
        self._partners = {}
        states = {key: state for net in self.nets for key, state in net.states.items() if key[0] in old}
        self.units, self.nodes = units, nodes
        self.plans = [plan for plan in self.plans if plan[2] in old]
        heapq.heapify(self.plans)
        self.driven_by_wave = False
        rails = {"0"} | {nodes[f"{unit.ref}.{name}"] for unit in units.values() for name in unit.supply}
        waves = set()
        for comp in circuit.components.values():
            if comp.kind == K.POWER_RAIL:
                rails.add(nodes[f"{comp.ref}.P"])
            elif comp.kind == K.V_SOURCE:
                ends = {nodes[f"{comp.ref}.+"], nodes[f"{comp.ref}.-"]}
                if comp.params["waveform"] == "DC":
                    rails |= ends
                else:
                    waves |= ends
            elif comp.kind == K.REGULATOR_7805:
                rails.add(nodes[f"{comp.ref}.OUT"])
        rails |= waves
        waves.discard("0")
        at: dict[str, Net] = {}
        fixed: dict[str, Net] = {}
        for unit in units.values():
            for pin in unit.digital_pins:
                node = nodes[f"{unit.ref}.{pin}"]
                if node in rails and not unit.is_device:
                    continue
                net = (fixed if node in rails else at).setdefault(node, Net())
                net.nodes.add(node)
                net.pins.append((unit, pin, unit.is_device))
        for node, net in fixed.items():                     # an input that is tied to a supply
            net.pulls, net.quiet = [(1e3, node)], False
            self.driven_by_wave |= node in waves
        resistors = [(nodes[f"{c.ref}.A"], nodes[f"{c.ref}.B"], parse_spice_value(c.params["value"]))
                     for c in circuit.components.values() if c.kind == K.RESISTOR]
        series = set()
        for k, (a, b, value) in enumerate(resistors):       # a level passes a resistor between two digital pins
            one, two = at.get(a), at.get(b)
            if one and two and value <= SERIES_MAX and any(p[2] for net in (one, two) for p in net.pins):
                series.add(k)
                if one is not two:
                    one.nodes |= two.nodes
                    one.pins += two.pins
                    for node in two.nodes:
                        at[node] = one
        for k, (a, b, value) in enumerate(resistors):
            for node, other in ((a, b), (b, a)):
                net = at.get(node)
                if net and k not in series:
                    if other in rails:
                        net.pulls.append((1 / value, other))
                    elif other not in net.nodes:
                        net.pure = False
        for comp in circuit.components.values():
            if comp.kind in (K.RESISTOR, K.NET_LABEL, K.GND):
                continue
            unit = units.get(comp.ref)
            known = set(unit.digital_pins) if unit else ()
            for pin in comp.pins:
                net = at.get(nodes[f"{comp.ref}.{pin.name}"])
                if net and pin.name not in known:
                    net.quiet = False
                    if comp.kind not in _INSTRUMENTS:
                        net.pure = False
        nets = list({id(net): net for net in at.values()}.values())
        # A net with a device, or one that joins two controllers: a target answers its controller at once.
        self.nets = [net for net in nets if any(listens for _, _, listens in net.pins)
                     or len({unit.ref for unit, _, _ in net.pins}) > 1] + list(fixed.values())
        self.net_of = {(unit.ref, pin): net for net in self.nets for unit, pin, _ in net.pins}
        for net in self.nets:
            net.idle = next((idle[node] for node in net.nodes if idle.get(node) is not None), None)
            net.volts = next((volts[node] for node in net.nodes if node in volts), 0.0)
            net.states = {(unit.ref, pin): states.get((unit.ref, pin)) or unit.pins()[pin] for unit, pin, _ in net.pins}
            net.groups = []
            net.heard = {(unit.ref, pin): heard[unit.ref, pin] for unit, pin, listens in net.pins
                         if listens and unit.ref in old and (unit.ref, pin) in heard}
        ends: dict[str, int] = {}
        for node in nodes.values():
            ends[node] = ends.get(node, 0) + 1
        self._alone = {name for name, node in nodes.items() if ends[node] == 1}
        self.impure = [net for net in self.nets if not net.pure]
        self.listening = bool(self.impure)
        self.rails = list(dict.fromkeys([node for net in self.nets for _, node in net.pulls]
                                        + [nodes[f"{unit.ref}.{name}"] for unit in units.values() for name in unit.supply]))
        self._seen = []
        for unit in units.values():
            unit.board = self
            if not unit.is_device:
                mine = [(pin, net) for (ref, pin), net in self.net_of.items() if ref == unit.ref]
                unit.port.linked = frozenset(pin for pin, _ in mine)
                unit.port.prompt = frozenset(pin for pin, net in mine if net.pure)
                unit.link_up()

        for net in self.nets:
            net.prepare()

    listening = False       # a device hears parts that only ngspice knows

    # ------------------------------------------------------------------- levels
    def observe(self, volts: dict[str, float], currents: dict[str, float], time: float) -> None:
        """Take over the supplies, the analog inputs and the levels that others put on the nets."""
        # While the supplies stand still, a net of pins and resistors already has the level that its pins give it.
        # Now and then it is worked out anew all the same, because `change` adds up rounding errors.
        rails = [volts.get(node, 0.0) for node in self.rails]
        self._same += 1
        moved = self._same >= 100 or len(rails) != len(self._seen) or any(abs(a - b) > 1e-7 for a, b in zip(rails, self._seen))
        if moved:
            self._seen, self._same = rails, 0
        nets = self.nets if moved else self.impure
        for net in nets:
            net.pull_g = sum(g for g, _ in net.pulls)
            net.pull_i = sum(g * volts.get(node, 0.0) for g, node in net.pulls)
            if not net.pure and (net.idle is None or net.released()):
                net.idle = volts.get(next(iter(net.nodes)), 0.0)
        self._busy = True                                   # first everybody, then the consequences
        for unit in self.units.values():
            high, low = (volts.get(self.nodes[f"{unit.ref}.{name}"], 0.0) for name in unit.supply)
            if unit.is_device:
                before = unit.powered
                unit.supplied(high, low, time)
                if unit.powered != before:
                    nets = self.nets
                if unit.powered:
                    unit.sense({pin: volts.get(self.nodes[f"{unit.ref}.{pin}"], 0.0) - low for pin in unit.analog_pins}, currents, time)
            else:
                unit.vdd, unit.vss, unit.powered = high, low, True
        for net in nets:
            for _, level, members in net.groups:
                net.heard.update(((unit.ref, pin), level) for unit, pin in members)
            net.prepare()
        self._queue[:] = nets if nets is self.nets else list(dict.fromkeys((*nets, *self._queue)))
        self._settle(time)

    def drive(self, unit, pin: str, state, time: float) -> None:
        net = self.net_of.get((unit.ref, pin))
        if net is None:
            return
        old = net.states[unit.ref, pin]
        if old == state:
            return
        net.states[unit.ref, pin] = state
        net.change(unit, old, state)
        if old.__class__ is state.__class__ and getattr(old, "low", 1e9) < 1e3 < getattr(state, "low", 0):
            net.freed = time
        self._queue.append(net)
        if not self._busy:
            self._settle(time)

    now = 0.0               # the time of the change that is being handed on

    def held(self, unit, pin: str) -> tuple[bool, float]:
        """Whether another pin on the net holds it low, and when it was last let go."""
        net = self.net_of.get((unit.ref, pin))
        if net is None:
            return False, 0.0
        low = any(getattr(state, "low", 1e9) < 1e3 for (ref, _), state in net.states.items() if ref != unit.ref)
        return low, net.freed

    def _settle(self, time: float) -> None:
        self._busy, self.now = True, time
        queue = self._queue
        try:
            while queue:
                net = queue.pop(0)
                net.volts = volts = net.i / net.g
                for unit, pin, listens in net.pins:
                    if not listens:
                        unit.input_moved(pin, volts)
                for group in net.groups:
                    level = volts > group[0]
                    if level is not group[1]:
                        group[1] = level
                        for unit, pin in group[2]:
                            if unit.deaf == pin:
                                unit.level[pin] = level
                            else:
                                unit.hear(pin, level, time)
        finally:
            self._busy = False

    # -------------------------------------------------------------- whole bytes
    def see(self, nodes: set[str]) -> set[str]:
        """Mark the nets that nobody looks at, given the nodes with a probe or a breakpoint; returns their nodes."""
        self._partners = {}
        out: set[str] = set()
        for net in self.nets:
            net.unseen = net.pure and net.quiet and not net.nodes & nodes and not self._joins_controllers(net)
            if net.unseen:
                out |= net.nodes
        return out

    def _joins_controllers(self, net) -> bool:
        """The receiver of one controller may listen to another one, which takes the waveform."""
        refs = {unit.ref for unit, _, _ in net.pins if not unit.is_device}
        return len(refs) > 1 and any(pin in unit.receivers for unit, pin, _ in net.pins if not unit.is_device)

    def fed(self, ref: str, pin: str) -> bool:
        """Whether a peripheral part sends to this receiver: it hands over whole bytes (`serial`)."""
        net = self.net_of.get((ref, pin))
        return net is not None and any(getattr(unit, "talks", "") == other for unit, other, _ in net.pins)

    def partners(self, unit, kind: type, *pins: str) -> list | None:
        """The devices of one kind behind these pins of a controller, if whole bytes can replace the edges.

        That is so while nobody looks at the nets, nothing else is on them, and the devices use the same pins."""
        key = unit.ref, kind, pins
        if key not in self._partners:
            nets = [self.net_of.get((unit.ref, pin)) for pin in pins]
            found = None
            # A display only listens, and then the data input of the controller is often left open.
            open_input = len(pins) == 3 and nets[2] is None and f"{unit.ref}.{pins[2]}" in self._alone
            if all(net is not None and net.unseen for net in (nets[:2] if open_input else nets)):
                found = list(dict.fromkeys(other for net in nets if net for other, _, _ in net.pins if other is not unit))
                for other in found:
                    if not isinstance(other, kind) or [self.net_of.get((other.ref, pin)) if pin else None for pin in other.bus_pins()] != \
                            [net if pin else None for net, pin in zip(nets, other.bus_pins())]:
                        found = None
                        break
            self._partners[key] = found
        return self._partners[key]

    _partners: dict = {}
    _alone: set[str] = frozenset()                          # "ref.pin" of pins that nothing is connected to

    # ------------------------------------------------------------------- agenda
    def plan(self, time: float, unit, method: str, *arguments) -> None:
        self.order += 1
        heapq.heappush(self.plans, (time, self.order, unit.ref, method, arguments))
        if self.plans[0][1] == self.order:                  # earlier than anything the controllers know of
            for other in self.units.values():
                if not other.is_device:
                    other.wake()

    def cancel(self, unit) -> None:
        self.plans = [plan for plan in self.plans if plan[2] != unit.ref]
        heapq.heapify(self.plans)

    def serial(self, unit, pin: str, value: int, baud: float) -> None:
        """A frame begins on a serial line: hardware receivers get its byte, everybody else decodes the edges."""
        net = self.net_of.get((unit.ref, pin))
        for other, name, listens in net.pins if net else ():
            if not listens:
                other.receive(name, value, baud)

    def run(self, until: float) -> float:
        """Carry out the plans up to `until`; returns the time of the next one."""
        while self.plans and self.plans[0][0] <= until + 1e-12:
            time, _, ref, method, arguments = heapq.heappop(self.plans)
            if ref in self.units:
                getattr(self.units[ref], method)(time, *arguments)
        return self.plans[0][0] if self.plans else NEVER

    # ---------------------------------------------------------------- going back
    def snapshot(self):
        return (list(self.plans), self.order, dict(self.can_free),
                [(net, dict(net.states), {**net.heard, **{(unit.ref, pin): level for _, level, members in net.groups for unit, pin in members}},
                  net.idle, net.volts) for net in self.nets])

    def restore(self, state) -> None:
        plans, self.order, self.can_free, nets = state
        self._seen = []
        self.plans = list(plans)
        for net, states, heard, net.idle, net.volts in nets:
            net.states, net.heard, net.groups = dict(states), dict(heard), []
            net.prepare()
