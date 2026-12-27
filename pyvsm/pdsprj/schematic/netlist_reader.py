"""Compiles a parsed :class:`~pyvsm.schematic.DsnDocument` plus
:class:`CdbRecord` list into a Slice 1 :class:`~pyvsm.netlist.graph.Netlist`.

The resolver unions wire vertices, junction dots, net labels and placed
component pins by absolute point, synthesizes net names from labels
(``N<n>`` when unlabeled), assigns every pin to exactly one net, and promotes
topology violations (dangling pin, orphan net, duplicate id) to
:class:`NetlistError` so the CLI turns them into exit code 1.
"""

from __future__ import annotations

import math

from ..netlist.graph import Component, Net, Netlist, Pin
from ..netlist.validate import validate
from .cdb import CdbRecord
from .dsn import DsnDocument, Junction, NetLabel, PlacedComponent, Wire
from .errors import NetlistError
from .models import PinDef, Placement

__all__ = ["SchematicNetlistReader", "pin_absolute_position"]

_Point = tuple[float, float]


class SchematicNetlistReader:
    """Builds a netlist from a DSN document and CDB records."""

    @classmethod
    def build(cls, dsn: DsnDocument, cdb: list[CdbRecord]) -> Netlist:
        """Compile ``dsn`` and ``cdb`` into a validated netlist.

        Raises :class:`NetlistError` on dangling pins, orphan nets, duplicate
        component/net ids, or any other topology violation.
        """
        records = {record.refdes: record for record in cdb}

        parent: dict[_Point, _Point] = {}
        point_order: list[_Point] = []
        point_labels: dict[_Point, list[str]] = {}
        point_pins: dict[_Point, list[tuple[int, int]]] = {}

        def find(point: _Point) -> _Point:
            root = point
            while parent[root] != root:
                root = parent[root]
            while parent[point] != root:
                parent[point], point = root, parent[point]
            return root

        def union(a: _Point, b: _Point) -> None:
            root_a, root_b = find(a), find(b)
            if root_a != root_b:
                parent[root_b] = root_a

        def register(point: _Point) -> None:
            if point not in parent:
                parent[point] = point
                point_order.append(point)

        components: list[Component] = []
        for obj in dsn.objects:
            if isinstance(obj, PlacedComponent):
                record = records.get(obj.refdes)
                component_pins: list[Pin] = []
                for pin_def in obj.pins:
                    point = pin_absolute_position(obj.placement, pin_def)
                    register(point)
                    point_pins.setdefault(point, []).append((len(components), len(component_pins)))
                    component_pins.append(
                        Pin(num=pin_def.num, name=pin_def.name, net=None, type="I")
                    )
                components.append(
                    Component(
                        ref=obj.refdes,
                        lib=record.type if record is not None else "",
                        package=record.value if record is not None else "",
                        value=obj.value,
                        pins=component_pins,
                    )
                )

        for obj in dsn.objects:
            if isinstance(obj, Wire):
                vertices = [(vertex.x, vertex.y) for vertex in obj.vertices]
                for vertex in vertices:
                    register(vertex)
                for vertex in vertices[1:]:
                    union(vertices[0], vertex)
            elif isinstance(obj, Junction):
                register((obj.placement.x, obj.placement.y))
            elif isinstance(obj, NetLabel):
                point = (obj.placement.x, obj.placement.y)
                register(point)
                point_labels.setdefault(point, []).append(obj.name)

        # Resolve groups: one net name per connected component of points.
        group_members: dict[_Point, list[_Point]] = {}
        for point in point_order:
            group_members.setdefault(find(point), []).append(point)

        net_of_point: dict[_Point, str] = {}
        unnamed = 0
        for members in group_members.values():
            labels = sorted({label for point in members for label in point_labels.get(point, [])})
            name = labels[0] if labels else f"N{unnamed}"
            if not labels:
                unnamed += 1
            for point in members:
                net_of_point[point] = name

        for point, pin_refs in point_pins.items():
            net_name = net_of_point[point]
            for component_index, pin_index in pin_refs:
                components[component_index].pins[pin_index].net = net_name

        # Nets in order of first appearance over components/pins.
        nets_by_name: dict[str, list[Pin]] = {}
        net_names: list[str] = []
        for component in components:
            for pin in component.pins:
                pin_net = pin.net
                if pin_net is None:
                    # build() binds every pin to a net; nothing to index.
                    continue
                if pin_net not in nets_by_name:
                    nets_by_name[pin_net] = []
                    net_names.append(pin_net)
                nets_by_name[pin_net].append(pin)

        nets = [Net(name=name, pins=list(nets_by_name[name])) for name in net_names]

        netlist = Netlist(components=components, nets=nets, source="schematic")
        result = validate(netlist)
        if not result.valid:
            raise NetlistError("; ".join(result.errors))
        return netlist


def pin_absolute_position(placement: Placement, pin_def: PinDef) -> _Point:
    """Absolute canvas point of a pin given its placement and offset."""
    x = -pin_def.x if placement.mirror else pin_def.x
    cos = math.cos(placement.rotation)
    sin = math.sin(placement.rotation)
    gx = placement.x + x * cos - pin_def.y * sin
    gy = placement.y + x * sin + pin_def.y * cos
    return (gx, gy)
