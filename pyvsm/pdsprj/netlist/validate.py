"""Netlist graph validation.

Rejects dangling pins (pin.net references an unknown net), duplicate net
names, and duplicate component references.
"""

from __future__ import annotations

from .graph import Netlist


class ValidationResult:
    """Outcome of :func:`validate`."""

    def __init__(self, valid: bool, errors: list[str]) -> None:
        self.valid = valid
        self.errors = list(errors)

    def __bool__(self) -> bool:
        return self.valid


def validate(netlist: Netlist) -> ValidationResult:
    """Validate a netlist graph.

    Returns a :class:`ValidationResult`. Raises nothing; callers convert to
    :class:`~pyvsm.errors.ValidationError` when invalid.
    """
    errors: list[str] = []

    net_names = {net.name for net in netlist.nets}
    if len(net_names) != len(netlist.nets):
        errors.append("duplicate net name in netlist")

    refs = {component.ref for component in netlist.components}
    if len(refs) != len(netlist.components):
        errors.append("duplicate component ref in netlist")

    known_nets = net_names

    # Orphan nodes: a component or a net with no connected pins.
    for component in netlist.components:
        if len(component.pins) == 0:
            errors.append(f"orphan component: {component.ref!r} has no connected pins")
    for net in netlist.nets:
        if len(net.pins) == 0:
            errors.append(f"orphan net: {net.name!r} has no connected pins")

    # Dangling pins: pin.net references an unknown net.
    for component in netlist.components:
        for pin in component.pins:
            if pin.net is not None and pin.net not in known_nets:
                errors.append(
                    f"dangling pin: component {component.ref!r} pin {pin.num} "
                    f"references unknown net {pin.net!r}"
                )

    # Circular connection references: cycle in the component-net incidence graph.
    _report_cycles(netlist, known_nets, errors)

    return ValidationResult(valid=len(errors) == 0, errors=errors)


def _report_cycles(netlist: Netlist, known_nets: set[str], errors: list[str]) -> None:
    """Detect cycles in the undirected component/net incidence graph.

    Nodes are components and nets; an edge joins a component to each net its
    pins reference. A back-edge during DFS signals a circular connection
    reference (e.g. two components linked by two different nets, or a ring of
    three or more components).
    """
    adjacency: dict[str, list[str]] = {}
    for net in netlist.nets:
        adjacency.setdefault(f"N:{net.name}", [])
    for component in netlist.components:
        adjacency.setdefault(f"C:{component.ref}", [])
        for pin in component.pins:
            if pin.net is None or pin.net not in known_nets:
                continue
            c_node = f"C:{component.ref}"
            n_node = f"N:{pin.net}"
            adjacency[c_node].append(n_node)
            adjacency[n_node].append(c_node)

    visited: set[str] = set()

    def dfs(node: str, parent: str | None) -> bool:
        visited.add(node)
        for neighbour in adjacency.get(node, []):
            if neighbour not in visited:
                if dfs(neighbour, node):
                    return True
            elif neighbour != parent:
                return True
        return False

    for node in adjacency:
        if node not in visited:
            if dfs(node, None):
                errors.append("circular connection references detected in netlist")
                return
