"""Buses: thick lines that carry named members.

A bus is a graphical line, not a wire. It gets its members from labels on it such as `D[0..7]` or `D[0..3],CS,CLK`,
and a wire that enters it takes its member by an ordinary net label. So members connect by name, as all net labels do.
Where one bus carries two lists of different names and equal width, the members are joined one by one in that order:
this is how a sheet port `D[0..3]` connects to a parent bus `A[0..3]`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .types import ComponentKind as K, Point

MAX_WIDTH = 256
_RANGE = re.compile(r"\[\s*(\d+)\s*\.\.\s*(\d+)\s*\]")


def is_bus_label(text: str) -> bool:
    """A range or a list: `D[0..7]`, `CS,CLK`."""
    return "," in text or _RANGE.search(text) is not None


def members(text: str) -> list[str]:
    """The members of a label, in the order written: `D[1..0],CS` gives D1, D0, CS."""
    out: list[str] = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        found = _RANGE.search(item)
        if found is None:
            out.append(item)
        else:
            first, last = int(found[1]), int(found[2])
            if abs(last - first) >= MAX_WIDTH:
                raise ValueError(f"{text}: a bus has at most {MAX_WIDTH} members")
            step = 1 if last >= first else -1
            out += [f"{item[:found.start()]}{n}{item[found.end():]}" for n in range(first, last + step, step)]
        if len(out) > MAX_WIDTH:
            raise ValueError(f"{text}: a bus has at most {MAX_WIDTH} members")
    if len(set(out)) != len(out):
        raise ValueError(f"{text}: a member appears twice")
    return out


class Lines:
    """Which bus segments pass through a point."""

    def __init__(self, segments) -> None:
        self._rows: dict[int, list] = {}
        self._columns: dict[int, list] = {}
        self._ends: dict[Point, list] = {}
        for seg in segments:
            a, b = seg.start, seg.end
            self._ends.setdefault(a, []).append(seg.wire_id)
            self._ends.setdefault(b, []).append(seg.wire_id)
            if a[1] == b[1]:
                self._rows.setdefault(a[1], []).append((min(a[0], b[0]), max(a[0], b[0]), seg.wire_id))
            elif a[0] == b[0]:
                self._columns.setdefault(a[0], []).append((min(a[1], b[1]), max(a[1], b[1]), seg.wire_id))

    def at(self, p: Point) -> list[str]:
        return (self._ends.get(p, []) + [i for low, high, i in self._rows.get(p[1], ()) if low < p[0] < high]
                + [i for low, high, i in self._columns.get(p[0], ()) if low < p[1] < high])


class _Sets:
    def __init__(self) -> None:
        self.parent: dict = {}

    def find(self, x):
        root = self.parent.setdefault(x, x)
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[x] != root:
            self.parent[x], x = root, self.parent[x]
        return root

    def union(self, a, b) -> None:
        self.parent[self.find(a)] = self.find(b)


@dataclass
class Bus:
    segments: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)          # as written
    refs: list[str] = field(default_factory=list)            # label parts on it
    primary: list[str] = field(default_factory=list)
    known: set[str] = field(default_factory=set)             # every member name the bus carries

    @property
    def title(self) -> str:
        return self.labels[0] if self.labels else "without a label"


@dataclass
class BusInfo:
    lines: Lines
    buses: list[Bus] = field(default_factory=list)
    of_segment: dict[str, Bus] = field(default_factory=dict)
    label_parts: set[str] = field(default_factory=set)       # net labels that name a bus, not a net
    tag_points: set[int] = field(default_factory=set)        # indexes of `circuit.tags` that lie on a bus
    aliases: list[tuple[str, str]] = field(default_factory=list)
    problems: list[tuple[str, str, str, list]] = field(default_factory=list)

    def at(self, p: Point) -> Bus | None:
        found = self.lines.at(p)
        return self.of_segment[found[0]] if found else None


def analyse(circuit) -> BusInfo:
    """Which segments form one bus, what its labels say, and which member names are the same net."""
    segments = circuit.buses
    info = BusInfo(Lines(segments.values()))
    joined = _Sets()
    for wid, seg in segments.items():
        joined.find(wid)
        for end in (seg.start, seg.end):
            for other in info.lines.at(end):
                joined.union(wid, other)
    found: list[tuple[Point, str, str | None]] = []      # point, text, part
    for comp in circuit.components.values():
        if comp.kind == K.NET_LABEL:
            pt = comp.pin_world("P")
            if info.lines.at(pt):
                info.label_parts.add(comp.ref)
                found.append((pt, str(comp.params.get("label", "")).strip(), comp.ref))
    for index, (x, y, text) in enumerate(circuit.tags):
        if info.lines.at((x, y)):
            info.tag_points.add(index)
            found.append(((x, y), text, None))
    lists = []
    for pt, text, ref in found:
        try:
            names = tuple(members(text))
        except ValueError as exc:
            info.problems.append(("error", "ERC_BUS_LABEL", str(exc), [ref] if ref else []))
            continue
        lists.append((info.lines.at(pt)[0], names, text, ref))
    same: dict[tuple, str] = {}             # two lines with the same label are the same bus
    for wid, names, _text, _ref in lists:
        joined.union(wid, same.setdefault(names, wid))
    groups: dict[str, Bus] = {}
    for wid in segments:
        bus = groups.setdefault(joined.find(wid), Bus())
        bus.segments.append(wid)
        info.of_segment[wid] = bus
    info.buses = list(groups.values())
    carried: dict[int, list] = {}
    for wid, names, text, ref in lists:
        bus = info.of_segment[wid]
        if text not in bus.labels:
            bus.labels.append(text)
        if ref:
            bus.refs.append(ref)
        if names not in carried.setdefault(id(bus), []):
            carried[id(bus)].append(names)
    for bus in info.buses:
        every = sorted(carried.get(id(bus), []), key=len, reverse=True)      # the widest list leads
        if not every:
            info.problems.append(("warning", "ERC_BUS_NO_LABEL",
                                  "A bus has no label such as D[0..7], so it carries nothing.", []))
            continue
        bus.primary, bus.known = list(every[0]), set(every[0])
        for names in every[1:]:
            if set(names) <= bus.known:
                continue
            if len(names) == len(bus.primary) and not bus.known & set(names):
                info.aliases += list(zip(bus.primary, names))
                bus.known |= set(names)
            else:
                info.problems.append(("error", "ERC_BUS_WIDTH",
                                      f"Bus {bus.title}: the labels {' and '.join(bus.labels)} do not fit together; "
                                      "lists with other names need the same number of members.", list(bus.refs)))
    return info


def check(circuit, info: BusInfo, point_to_node: dict, node_labels: dict[str, list[str]],
          label_names: list[str]) -> list[tuple[str, str, str, list]]:
    """Members that enter a bus without a name, with a name it does not carry, or that lead nowhere."""
    out = list(info.problems)
    same = _Sets()
    for a, b in info.aliases:
        same.union(a, b)
    uses: dict = {}
    for name in label_names:
        uses[same.find(name)] = uses.get(same.find(name), 0) + 1
    reported: set[str] = set()
    used_once: set[str] = set()

    def say(code, message, refs):
        if message not in reported:
            reported.add(message)
            out.append(("warning", code, message, refs))

    for wire in circuit.wires.values():
        for end in (wire.start, wire.end):
            bus = info.at(end)
            if bus is None or not bus.known:
                continue
            names = node_labels.get(point_to_node.get(end), [])
            carried = sorted({n for n in names if n in bus.known})
            where = f"({end[0]}, {end[1] })"
            if not names:
                say("ERC_BUS_NO_MEMBER", f"A wire enters bus {bus.title} at {where} without a member label.", list(bus.refs))
            elif not carried:
                say("ERC_BUS_NOT_MEMBER", f"{names[0]} is not a member of bus {bus.title}.", list(bus.refs))
            elif len({same.find(n) for n in carried}) > 1:
                say("ERC_BUS_SHORT", f"{' and '.join(carried[:3])} are one net where a wire enters bus {bus.title} at {where}.",
                    list(bus.refs))
    for bus in info.buses:
        for name in sorted(bus.known):
            root = same.find(name)
            if uses.get(root) == 1 and root not in used_once:
                used_once.add(root)
                say("ERC_BUS_SINGLE", f"Member {name} of bus {bus.title} is used only once.", list(bus.refs))
    return out


__all__ = ["Bus", "BusInfo", "Lines", "MAX_WIDTH", "analyse", "check", "is_bus_label", "members"]
