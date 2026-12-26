"""Canonical netlist graph data classes.

``Component``, ``Pin``, ``Net``, and ``Netlist`` with deterministic equality
and ``__repr__``. Built by test authors from synthetic fixtures (real
ROOT.DSN/ROOT.CDB/GRAPHS.DAT grammar is UNKNOWN, U-002).
"""

from __future__ import annotations


class Pin:
    """A pin on a component, optionally bound to a net."""

    def __init__(self, num: int, name: str, net: str | None, type: str) -> None:
        self.num = num
        self.name = name
        self.net = net
        self.type = type

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Pin):
            return NotImplemented
        return (
            self.num == other.num
            and self.name == other.name
            and self.net == other.net
            and self.type == other.type
        )

    def __repr__(self) -> str:
        return f"Pin(num={self.num!r}, name={self.name!r}, net={self.net!r}, type={self.type!r})"


class Component:
    """A schematic component with reference, library, package, value, pins."""

    def __init__(
        self,
        ref: str,
        lib: str,
        package: str,
        value: str | None,
        pins: list[Pin],
    ) -> None:
        self.ref = ref
        self.lib = lib
        self.package = package
        self.value = value
        self.pins = list(pins)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Component):
            return NotImplemented
        return (
            self.ref == other.ref
            and self.lib == other.lib
            and self.package == other.package
            and self.value == other.value
            and self.pins == other.pins
        )

    def __repr__(self) -> str:
        return (
            f"Component(ref={self.ref!r}, lib={self.lib!r}, "
            f"package={self.package!r}, value={self.value!r}, pins={self.pins!r})"
        )


class Net:
    """A net with a name and the pins bound to it."""

    def __init__(self, name: str, pins: list[Pin]) -> None:
        self.name = name
        self.pins = list(pins)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Net):
            return NotImplemented
        return self.name == other.name and self.pins == other.pins

    def __repr__(self) -> str:
        return f"Net(name={self.name!r}, pins={self.pins!r})"


class Netlist:
    """Canonical netlist graph: components, nets, and a source tag."""

    def __init__(
        self,
        components: list[Component],
        nets: list[Net],
        source: str = "opaque",
    ) -> None:
        self.components = list(components)
        self.nets = list(nets)
        self.source = source

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Netlist):
            return NotImplemented
        return (
            self.components == other.components
            and self.nets == other.nets
            and self.source == other.source
        )

    def __repr__(self) -> str:
        return (
            f"Netlist(components={self.components!r}, nets={self.nets!r}, source={self.source!r})"
        )
