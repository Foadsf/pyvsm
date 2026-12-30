"""CircuitGraph: components, wires, probes and a snapshot-based undo/redo command stack."""

from __future__ import annotations

import copy
import math
from contextlib import contextmanager
from dataclasses import replace
from typing import Any, Callable

from . import groups, packages, user_devices
from .catalog import SPECS, check_together, check_unit, create_component, default_params, pins_of, validate_param
from .current_probe import CurrentProbe
from .drawing import clean_shape, clean_shapes, moved
from .types import (ComponentInstance, ComponentKind, Point, TextNote, VoltageProbe, WireSegment,
                    rotate_point)

_MAX_UNDO = 200
# They join nets or stand for a sheet, so they can be left out neither of a simulation nor of a parts list.
ALWAYS_USED = (ComponentKind.GND, ComponentKind.NET_LABEL, ComponentKind.POWER_RAIL, ComponentKind.SHEET_SYMBOL)


# Options of ngspice that a project may set: its default, the allowed range, and what it means.
SOLVER = {"reltol": (1e-3, 1e-9, 0.1, "Relative error"), "abstol": (1e-12, 1e-18, 1e-3, "Absolute current error (A)"),
          "vntol": (1e-6, 1e-12, 0.1, "Absolute voltage error (V)"), "gmin": (1e-12, 1e-18, 1e-6, "Smallest conductance (S)"),
          "chgtol": (1e-14, 1e-20, 1e-6, "Absolute charge error (C)"), "itl1": (100, 10, 10000, "Iterations for the operating point"),
          "itl4": (10, 5, 1000, "Iterations for a time step"), "temp": (27, -100, 300, "Temperature (°C)"),
          "method": ("automatic", ("gear", "trap"), None, "Integration method")}


def _simulation_settings(data):
    result = dict(data)
    for key, value in result.items():
        if key not in ("duration_s", "max_step_s", "uic", *SOLVER):
            raise ValueError(f"unknown simulation setting: {key}")
        if key == "method":
            if value not in SOLVER[key][1]:
                raise ValueError("the integration method must be gear or trap")
        elif key in SOLVER:
            _, low, high, text = SOLVER[key]
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError(f"{text} must be between {low:g} and {high:g}")
        elif key == "uic":
            if not isinstance(value, bool):
                raise ValueError("uic must be boolean")
        elif type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be finite and positive")
    return result


class CircuitGraph:
    def __init__(self) -> None:
        self.components: dict[str, ComponentInstance] = {}
        self.wires: dict[str, WireSegment] = {}
        self.buses: dict[str, WireSegment] = {}     # thick lines; `buses.py`
        self.child = False                          # a child sheet of the project (`hierarchy.py`)
        self.tags: list[tuple[int, int, str]] = []  # flat circuits only: names at a point, and findings
        self.problems: list = []
        self.places: dict = {}                      # flat circuits only: where the sheets are (not saved)
        self.probes: dict[str, VoltageProbe] = {}
        self.current_probes: dict[str, CurrentProbe] = {}
        self.notes: dict[str, TextNote] = {}
        self.drawings: dict[str, dict] = {}     # 2D graphics and pins (`drawing.py`), drawn in this order
        self.groups: list[dict] = []            # `groups.py`
        self.parameters: dict[str, str] = {}    # of a child sheet, with their defaults (`parameters.py`)
        self.resolved: dict[str, dict] = {}     # flat circuits only: values of parts that name parameters
        self.sheet_info: dict[str, str] = {
            "title": "Untitled Schematic",
            "author": "",
            "revision": "Rev 1.0",
            "date": "",
            "size": "A4",
        }
        self.simulation: dict[str, Any] = {}
        self.base_dir: Any = "."            # where relative file names of parts start; not part of the project
        self.reserved_refs: set[str] = set()        # parts on the other sheets of the project
        self.reserved_units: dict[str, tuple] = {}  # units on other sheets that packages here may share: (kind, params)
        self.package_listener: Callable[[str, dict], None] | None = None     # the other sheets' units follow
        self._undo: list[tuple[str, dict[str, Any]]] = []
        self._redo: list[tuple[str, dict[str, Any]]] = []
        self._listeners: list[Callable[[], None]] = []
        self._wire_counter = 0
        self._batch = False              # inside `edit`
        self.last_change = "structure"   # "live" = interactive param tweak: views update in place, no rebuild

    # ------------------------------------------------------------ listeners
    def add_listener(self, fn: Callable[[], None]) -> None:
        self._listeners.append(fn)

    def _notify(self, live: bool = False) -> None:
        if self._batch:
            return
        if self.groups and not live:
            self.groups = self._live_groups()
        self.last_change = "live" if live else "structure"
        for fn in list(self._listeners):
            fn()

    # ------------------------------------------------------------- snapshot
    def to_dict(self) -> dict[str, Any]:
        """All of it is new: later changes of the circuit do not reach it. Parameter values are plain scalars."""
        out: dict[str, Any] = {
            "components": [c.to_dict() for c in self.components.values()],
            "wires": [w.to_dict() for w in self.wires.values()],
            "probes": [p.to_dict() for p in self.probes.values()],
            "current_probes": [p.to_dict() for p in self.current_probes.values()],
            "simulation": dict(self.simulation),
            "wire_counter": self._wire_counter,
        }
        if self.buses:
            out["buses"] = [b.to_dict() for b in self.buses.values()]
        if self.child:
            out["child"] = True
        if self.parameters:
            out["parameters"] = dict(self.parameters)
        if self.groups and (live := self._live_groups()):
            out["groups"] = [{"id": g["id"], "members": list(g["members"])} for g in live]
        if self.tags:
            out["tags"] = [list(t) for t in self.tags]
        if self.problems:
            out["problems"] = [list(p) for p in self.problems]
        if self.notes:
            out["notes"] = [n.to_dict() for n in self.notes.values()]
        if self.drawings:
            out["drawings"] = list(self.drawings.values())      # never changed in place, so they can be shared
        used = {c.device for c in self.components.values() if c.device}
        if used:
            out["devices"] = {key: user_devices.definition(key) for key in sorted(used)}
        if any(v for k, v in self.sheet_info.items() if k not in ("title", "revision", "size")) or self.sheet_info.get("title") != "Untitled Schematic":
            out["sheet_info"] = dict(self.sheet_info)
        return out

    def load_dict(self, d: dict[str, Any]) -> None:
        entries = d.get("components", [])
        embedded = d.get("devices") or {}
        if not isinstance(embedded, dict):
            raise ValueError("the device definitions of the project are damaged")
        renamed = {}
        for key in {str(c["device"]) for c in entries if c.get("device")} & set(embedded):
            if not user_devices.is_current(key, embedded[key]):
                renamed[key] = user_devices.register(embedded[key])     # the key follows from the content
        components = [ComponentInstance.from_dict({**c, "device": renamed.get(c["device"], c["device"])}
                                                  if c.get("device") else c) for c in entries]
        drawings = clean_shapes(d.get("drawings", []))
        if len({s.get("id") for s in drawings} - {None}) != len(drawings):
            raise ValueError("duplicate drawing id in project")
        wires = [WireSegment.from_dict(w) for w in d.get("wires", [])]
        buses = [WireSegment.from_dict(w) for w in d.get("buses", [])]
        tags = [(int(x), int(y), str(name)) for x, y, name in d.get("tags", [])]
        probes = [VoltageProbe.from_dict(p) for p in d.get("probes", [])]
        currents = [CurrentProbe.from_dict(p) for p in d.get("current_probes", [])]
        simulation = _simulation_settings(d.get("simulation", {}))
        known_refs = {c.ref for c in components}
        if any(p.component_ref not in known_refs for p in currents):
            raise ValueError("current probe references a missing component")
        kinds = {c.ref: c.kind for c in components}
        if any(kinds[p.component_ref] not in (ComponentKind.RESISTOR, ComponentKind.V_SOURCE,
                                             ComponentKind.LED, ComponentKind.INDUCTOR) for p in currents):
            raise ValueError("unsupported current probe component")
        declared = {str(k): str(v) for k, v in dict(d.get("parameters", {})).items()}
        grouped = groups.clean(d.get("groups", []))
        labels = [p.label for p in [*probes, *currents]]
        if len(set(labels)) != len(labels):
            raise ValueError("duplicate probe label")
        for records, key in ((components, "ref"), (wires, "wire_id"), (buses, "wire_id"), (probes, "probe_id"), (currents, "probe_id")):
            ids = [getattr(item, key) for item in records]
            if len(set(ids)) != len(ids):
                raise ValueError(f"duplicate {key} in project")
        wire_counter = max(int(d.get("wire_counter", 0)),
                           max((int(w.wire_id[1:]) for w in wires if w.wire_id[1:].isdigit()), default=0))
        self.components = {c.ref: c for c in components}
        self.wires = {w.wire_id: w for w in wires}
        self.buses = {b.wire_id: b for b in buses}
        self.child, self.tags, self.places = bool(d.get("child")), tags, {}
        self.problems = [list(p) for p in d.get("problems", [])]
        self.probes = {p.probe_id: p for p in probes}
        self.current_probes = {p.probe_id: p for p in currents}
        self.notes = {n.note_id: n for n in (TextNote.from_dict(x) for x in d.get("notes", []))}
        self.drawings = {s["id"]: s for s in drawings}
        self.parameters, self.groups, self.resolved = declared, grouped, {}
        self.sheet_info = {
            "title": "Untitled Schematic",
            "author": "",
            "revision": "Rev 1.0",
            "date": "",
            "size": "A4",
            **dict(d.get("sheet_info", {})),
        }
        self.simulation = simulation
        self._wire_counter = wire_counter

    def set_simulation(self, **settings):
        updated = _simulation_settings({key: value for key, value in {**self.simulation, **settings}.items() if value is not None})
        if updated != self.simulation:
            self._push("capture settings")
            self.simulation = updated
            self._notify()

    @contextmanager
    def edit(self, label: str):
        """Several changes as one: one undo step and one notification, none of either if nothing changed."""
        if self._batch:
            yield
            return
        before, redo = self.to_dict(), list(self._redo)
        self._push(label)
        self._batch = True
        try:
            yield
        finally:
            self._batch = False
            if self.to_dict() == before:
                self._undo.pop()
                self._redo = redo
            else:
                self._notify()

    def _push(self, label: str) -> None:
        if self._batch:
            return
        self._undo.append((label, self.to_dict()))
        del self._undo[:-_MAX_UNDO]
        self._redo.clear()

    # ------------------------------------------------------------ undo/redo
    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> bool:
        if not self._undo:
            return False
        label, snap = self._undo.pop()
        self._redo.append((label, self.to_dict()))
        self.load_dict(snap)
        self._notify()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        label, snap = self._redo.pop()
        self._undo.append((label, self.to_dict()))
        self.load_dict(snap)
        self._notify()
        return True

    def rename_circuit(self, old: str, new: str, histories=()) -> None:
        """Sheet symbols follow the new name of their circuit, now and in every undo step, since a sheet's name has none."""
        def follow(comps: list[dict]) -> list[dict]:
            return [{**c, "params": {**c["params"], "circuit": new}} if c["kind"] == ComponentKind.SHEET_SYMBOL.value
                    and str(c["params"].get("circuit", "")).strip() == old else c for c in comps]
        for steps in (self._undo, self._redo, *histories):
            for _label, snap in steps:
                snap["components"] = follow(snap["components"])
        for comp in self.components.values():
            if comp.kind == ComponentKind.SHEET_SYMBOL and str(comp.params.get("circuit", "")).strip() == old:
                comp.params["circuit"] = new
        self._notify()

    def clear_history(self) -> None:
        self._undo.clear()
        self._redo.clear()

    def clear(self) -> None:
        self.load_dict({})
        self.clear_history()
        self._notify()

    # ------------------------------------------------------------ components
    def next_ref(self, kind: ComponentKind, device: str = "") -> str:
        prefix = user_devices.definition(device)["prefix"] if device else SPECS[kind].prefix
        n = 1
        while self._taken(f"{prefix}{n}"):
            n += 1
        return f"{prefix}{n}"

    def _taken(self, base: str) -> bool:
        """Whether a part or a package has this reference."""
        return any(name in self.components or name in self.reserved_refs
                   for name in (base, *(f"{base}:{letter}" for letter in packages.LETTERS)))

    def siblings(self, base: str) -> list[tuple]:
        """(reference, kind, params) of the units of a package, those on other sheets last."""
        out = []
        for letter in packages.LETTERS:
            if comp := self.components.get(f"{base}:{letter}"):
                out.append((comp.ref, comp.kind, comp.params))
        out += [(f"{base}:{letter}", *self.reserved_units[f"{base}:{letter}"]) for letter in packages.LETTERS
                if f"{base}:{letter}" in self.reserved_units]
        return out

    def next_part_ref(self, kind: ComponentKind, params: dict[str, Any] | None = None) -> str:
        """The reference of the next part placed: the next free unit of a package of the same device, if a part with
        units has one left, else a new one."""
        params = params or {}
        if not params.get("@device") and kind in packages.KINDS:
            made = {**default_params(kind), **params}
            count = packages.unit_count(kind, made)
            if count:
                name = packages.part_name(kind, made)
                for base in self._packages_of(kind, name):
                    free = next((f"{base}:{letter}" for letter in packages.LETTERS[:count]
                                 if f"{base}:{letter}" not in self.components and f"{base}:{letter}" not in self.reserved_refs), None)
                    if free:
                        return free
                return f"{self.next_ref(kind)}:A"
        return self.next_ref(kind, params.get("@device", ""))

    def _packages_of(self, kind: ComponentKind, name: str) -> list[str]:
        """Packages that are this device, in the order of their numbers."""
        units = [(ref, comp.kind, comp.params) for ref, comp in self.components.items() if ":" in ref]
        units += [(ref, *unit) for ref, unit in self.reserved_units.items()]
        found = {packages.base_of(ref) for ref, k, p in units if k == kind and packages.part_name(k, p) == name}
        return sorted(found, key=lambda base: (len(base), base))

    def _unit_params(self, ref: str, kind: ComponentKind, params: dict[str, Any] | None) -> dict[str, Any]:
        """The parameters of a new unit: those of its package, or the defaults with the nets of the supply."""
        base = packages.base_of(ref)
        given = dict(params or {})
        others = [s for s in self.siblings(base) if s[0] != ref]
        if base in self.components or base in self.reserved_refs:
            raise ValueError(f"duplicate reference {base}")
        if not others:
            merged = {**default_params(kind), **given}
            return {**dict(zip(("vcc_net", "gnd_net"), packages.supply_defaults(kind, merged))), **given}
        _ref, other_kind, shared = others[0]
        specs = {p.name: p for p in SPECS[kind].params}
        if other_kind != kind or any(name in shared and name in specs and validate_param(specs[name], value) != shared[name]
                                     for name, value in given.items()):
            raise ValueError(f"{ref}: {base} is a {packages.part_name(other_kind, shared)} with other values; "
                             "the units of a package share them")
        return dict(shared)

    def add_component(self, kind: ComponentKind, grid_pos: Point, rotation_deg: int = 0,
                      params: dict[str, Any] | None = None, ref: str | None = None,
                      auto_split_wire: bool = False) -> str:
        ref = ref or self.next_ref(kind, (params or {}).get("@device", ""))
        if ref in self.components or ref in self.reserved_refs or ":" not in ref and self._taken(ref):
            raise ValueError(f"duplicate reference {ref}")
        if ":" in ref:
            params = self._unit_params(ref, kind, params)
        comp = create_component(kind, ref, grid_pos, rotation_deg, params)
        self._push(f"place {ref}")
        self.components[ref] = comp
        if auto_split_wire and len(comp.pins) == 2:
            self._auto_split_wire_for(comp)
        self._notify()
        return ref

    def _auto_split_wire_for(self, comp: ComponentInstance) -> None:
        """If both pins of a 2-pin part sit on one axis-aligned wire, split that wire around the part."""
        p1, p2 = list(comp.world_pins().values())
        for wid, w in list(self.wires.items()):
            a, b = w.start, w.end
            if a[1] == b[1] == p1[1] == p2[1]:
                lo, hi = min(a[0], b[0]), max(a[0], b[0])
                pl, pr = min(p1[0], p2[0]), max(p1[0], p2[0])
                if lo <= pl and pr <= hi and (lo < pl or pr < hi):
                    del self.wires[wid]
                    if lo < pl:
                        nw = self._new_wire_id()
                        self.wires[nw] = WireSegment(nw, (lo, a[1]), (pl, a[1]))
                    if pr < hi:
                        nw = self._new_wire_id()
                        self.wires[nw] = WireSegment(nw, (pr, a[1]), (hi, a[1]))
                    return
            elif a[0] == b[0] == p1[0] == p2[0]:
                lo, hi = min(a[1], b[1]), max(a[1], b[1])
                pt, pb = min(p1[1], p2[1]), max(p1[1], p2[1])
                if lo <= pt and pb <= hi and (lo < pt or pb < hi):
                    del self.wires[wid]
                    if lo < pt:
                        nw = self._new_wire_id()
                        self.wires[nw] = WireSegment(nw, (a[0], lo), (a[0], pt))
                    if pb < hi:
                        nw = self._new_wire_id()
                        self.wires[nw] = WireSegment(nw, (a[0], pb), (a[0], hi))
                    return

    # ------------------------------------------------------------ text notes
    def add_note(self, text: str, grid_pos: Point, font_size: int = 10, color: str = "#243b9b") -> str:
        n = 1
        while f"N{n}" in self.notes:
            n += 1
        nid = f"N{n}"
        self._push(f"note {nid}")
        self.notes[nid] = TextNote(nid, str(text), grid_pos, int(font_size), str(color))
        self._notify()
        return nid

    def update_note(self, note_id: str, text: str) -> None:
        if note_id in self.notes:
            self._push(f"edit {note_id}")
            self.notes[note_id].text = str(text)
            self._notify()

    def remove_note(self, note_id: str) -> None:
        if note_id in self.notes:
            self._push(f"delete {note_id}")
            del self.notes[note_id]
            self._notify()

    def set_sheet_info(self, **info: str) -> None:
        self._push("sheet info")
        self.sheet_info.update({k: str(v) for k, v in info.items()})
        self._notify()

    def move_components(self, moves: dict[str, Point], drag_wires: bool = True) -> None:
        """Move parts to new origins. Wire endpoints sitting on a moved pin follow it."""
        moves = {r: p for r, p in moves.items() if r in self.components and p != self.components[r].grid_pos}
        if not moves:
            return
        self._push("move")
        remap: dict[Point, Point] = {}
        for ref, new_pos in moves.items():
            comp = self.components[ref]
            old_pins = comp.world_pins()
            comp.grid_pos = new_pos
            for name, new_pt in comp.world_pins().items():
                remap[old_pins[name]] = new_pt
        if drag_wires:
            for w in (*self.wires.values(), *self.buses.values()):
                w.start = remap.get(w.start, w.start)
                w.end = remap.get(w.end, w.end)
        self._notify()

    def move_component(self, ref: str, grid_pos: Point) -> None:
        self.move_components({ref: grid_pos})

    def rotate_component(self, ref: str, delta_deg: int = 90) -> None:
        comp = self.components[ref]
        if comp.kind == ComponentKind.SHEET_SYMBOL:      # its ports carry their side themselves
            return
        self._push(f"rotate {ref}")
        old_pins = comp.world_pins()
        comp.rotation_deg = (comp.rotation_deg + delta_deg) % 360
        new_pins = comp.world_pins()
        for w in self.wires.values():  # keep attached wires connected
            for name, old in old_pins.items():
                if w.start == old:
                    w.start = new_pins[name]
                if w.end == old:
                    w.end = new_pins[name]
        self._notify()

    def mirror_component(self, ref: str, axis: str = "x") -> None:
        comp = self.components[ref]
        if axis not in ("x", "y"):
            raise ValueError("mirror axis must be 'x' or 'y'")
        if comp.kind == ComponentKind.SHEET_SYMBOL:
            return
        self._push(f"mirror {ref} {axis}")
        old_pins = comp.world_pins()
        if axis == "x":
            comp.mirror_x = not comp.mirror_x
        else:
            comp.mirror_y = not comp.mirror_y
        new_pins = comp.world_pins()
        for w in self.wires.values():
            for name, old in old_pins.items():
                if w.start == old:
                    w.start = new_pins[name]
                if w.end == old:
                    w.end = new_pins[name]
        self._notify()

    # ---------------------------------------------------------------- drawings
    def add_drawings(self, shapes: list[dict]) -> list[str]:
        """New shapes on top of the others, in one undo step; returns their ids."""
        shapes = clean_shapes(shapes)
        if not shapes:
            return []
        self._push("draw")
        ids, number = [], 0
        for shape in shapes:
            number += 1
            while f"#{number}" in self.drawings:
                number += 1
            ids.append(f"#{number}")
            self.drawings[ids[-1]] = {**shape, "id": ids[-1]}
        self._notify()
        return ids

    def update_drawings(self, shapes: dict[str, dict]) -> None:
        changed = {key: {**clean_shape(s), "id": key} for key, s in shapes.items() if key in self.drawings}
        changed = {key: s for key, s in changed.items() if s != self.drawings[key]}
        if changed:
            self._push("change drawing")
            self.drawings.update(changed)
            self._notify()

    def remove_drawings(self, ids) -> None:
        ids = [key for key in ids if key in self.drawings]
        if ids:
            self._push("delete drawing")
            for key in ids:
                del self.drawings[key]
            self._notify()

    def reorder_drawings(self, ids, front: bool) -> None:
        """In front of everything, parts included, or behind everything."""
        chosen = [{**self.drawings[key], "front": True} if front else
                  {k: v for k, v in self.drawings[key].items() if k != "front"} for key in self.drawings if key in set(ids)]
        others = [s for key, s in self.drawings.items() if key not in set(ids)]
        ordered = {s["id"]: s for s in (others + chosen if front else chosen + others)}
        if list(ordered.items()) != list(self.drawings.items()):
            self._push("order of drawings")
            self.drawings = ordered
            self._notify()

    def copy_selection(self, comp_refs: list[str], wire_ids: list[str], drawing_ids=()) -> dict[str, Any]:
        out = {
            "drawings": [shape for key, shape in self.drawings.items() if key in set(drawing_ids)],   # keeps their order
            "components": [self.components[r].to_dict() for r in comp_refs if r in self.components],
            "wires": [self.wires[w].to_dict() for w in wire_ids if w in self.wires],
        }
        if buses := [self.buses[w].to_dict() for w in wire_ids if w in self.buses]:
            out["buses"] = buses
        chosen = {*comp_refs, *wire_ids, *drawing_ids}
        probes = {*self.probes, *self.current_probes}           # probes are not copied, and do not hold a group back
        whole = [g for g in self.groups if all(leaf in chosen or leaf in probes for leaf in groups.leaves(self.groups, g["id"]))]
        if whole:
            out["groups"] = [{"id": g["id"], "members": [m for m in g["members"] if m not in probes]} for g in whole]
        return out

    def paste_clipboard(self, payload: dict[str, Any], offset: Point = (4, 4)) -> tuple[list[str], list[str]]:
        comps = payload.get("components", [])
        wires = payload.get("wires", [])
        drawings, buses = payload.get("drawings", []), payload.get("buses", [])
        self.pasted_drawings: list[str] = []
        if not comps and not wires and not drawings and not buses:
            return ([], [])
        dx, dy = offset
        self._push("paste")
        new_refs: list[str] = []
        renamed: dict[str, str] = {}                            # for the groups
        together: dict[str, list] = {}                          # units that came from one package stay one
        for item in comps:
            if ":" in item["ref"]:
                together.setdefault(packages.base_of(item["ref"]), []).append(item["ref"])
        bases: dict[str, str] = {}
        for item in comps:
            kind = ComponentKind(item["kind"])
            base, letter = packages.split(item["ref"])
            if not letter:
                ref = self.next_ref(kind, item.get("device", ""))
            elif len(together[base]) == 1:                      # a single unit: the next free one
                ref = self.next_part_ref(kind, item.get("params", {}))
            else:
                if base not in bases:
                    bases[base] = self.next_ref(kind)
                ref = f"{bases[base]}:{letter}"
            renamed[item["ref"]] = ref
            pos = (int(item["grid_pos"][0]) + dx, int(item["grid_pos"][1]) + dy)
            comp = create_component(
                kind, ref, pos, int(item.get("rotation_deg", 0)),
                self._pasted_params(ref, kind, item.get("params", {})),
                mirror_x=bool(item.get("mirror_x", False)),
                mirror_y=bool(item.get("mirror_y", False)),
                device=item.get("device", ""),
            )
            comp.simulated, comp.listed = item.get("simulated", True) is not False, item.get("listed", True) is not False
            self.components[ref] = comp
            new_refs.append(ref)
        new_wids: list[str] = []
        for item in wires:
            a = (int(item["start"][0]) + dx, int(item["start"][1]) + dy)
            b = (int(item["end"][0]) + dx, int(item["end"][1]) + dy)
            if a != b:
                wid = self._new_wire_id()
                self.wires[wid] = WireSegment(wid, a, b)
                new_wids.append(wid)
                renamed[item["wire_id"]] = wid
        if drawings:
            batch, self._batch = self._batch, True      # part of this paste, not a step of its own
            try:
                self.pasted_drawings = self.add_drawings([moved(s, dx, dy) for s in drawings])
            finally:
                self._batch = batch
            renamed.update((shape["id"], new) for shape, new in zip(drawings, self.pasted_drawings) if "id" in shape)
        for item in buses:
            a = (int(item["start"][0]) + dx, int(item["start"][1]) + dy)
            b = (int(item["end"][0]) + dx, int(item["end"][1]) + dy)
            wid = self._new_bus_id()
            self.buses[wid] = WireSegment(wid, a, b)
            new_wids.append(wid)
            renamed[item["wire_id"]] = wid
        self._paste_groups(payload.get("groups", []), renamed)
        self._notify()
        return (new_refs, new_wids)

    def _pasted_params(self, ref: str, kind: ComponentKind, params: dict) -> dict:
        """A unit that joins a package takes over what the package shares."""
        if ":" in ref:
            others = [s for s in self.siblings(packages.base_of(ref)) if s[0] != ref]
            if others:
                return dict(others[0][2])
        return dict(params)

    def _paste_groups(self, copied: list[dict], renamed: dict[str, str]) -> None:
        taken: list[str] = []
        for g in copied:
            renamed[g["id"]] = groups.new_id(self.groups, taken)
            taken.append(renamed[g["id"]])
        self.groups += [{"id": renamed[g["id"]], "members": [renamed[m] for m in g["members"] if m in renamed]}
                        for g in copied]

    def duplicate_selection(self, comp_refs: list[str], wire_ids: list[str],
                            offset: Point = (4, 4)) -> tuple[list[str], list[str]]:
        return self.paste_clipboard(self.copy_selection(comp_refs, wire_ids), offset=offset)

    def remove_component(self, ref: str) -> None:
        if ref not in self.components:
            return
        self._push(f"delete {ref}")
        del self.components[ref]
        self.current_probes = {k: p for k, p in self.current_probes.items() if p.component_ref != ref}
        self._notify()

    def set_use(self, refs, simulated: bool | None = None, listed: bool | None = None) -> list[str]:
        """Leave parts out of the simulation or the parts list, or take them in again; returns those that changed.

        The units of a package go together. Terminals and sheet symbols join nets and always take part."""
        chosen: dict[str, ComponentInstance] = {}
        for ref in refs:
            base, letter = packages.split(ref)
            for name in [r for r, _kind, _p in self.siblings(base)] if letter else [ref]:
                comp = self.components.get(name)
                if comp and comp.kind not in ALWAYS_USED and (simulated not in (None, comp.simulated) or listed not in (None, comp.listed)):
                    chosen[name] = comp
        if chosen:
            self._push(f"use of {next(iter(chosen))}")
            for comp in chosen.values():
                comp.simulated = comp.simulated if simulated is None else bool(simulated)
                comp.listed = comp.listed if listed is None else bool(listed)
            self._notify()
        return list(chosen)

    def for_simulation(self) -> "CircuitGraph":
        """The circuit without the parts that are left out; itself if there are none. The parts are shared, not copied."""
        out = {ref for ref, comp in self.components.items() if not comp.simulated and comp.kind not in ALWAYS_USED}
        if not out:
            return self
        view = copy.copy(self)
        view.components = {ref: comp for ref, comp in self.components.items() if ref not in out}
        view.current_probes = {key: probe for key, probe in self.current_probes.items() if probe.component_ref not in out}
        return view

    def set_param(self, ref: str, name: str, value: Any, record: bool = True) -> None:
        self.set_params(ref, {name: value}, record)

    def set_params(self, ref: str, values: dict[str, Any], record: bool = True) -> None:
        """Change values of a part in one step, all or none: ValueError if they do not fit together or to the wiring.
        The units of a package change together."""
        comp = self.components[ref]
        specs = {p.name: p for p in SPECS[comp.kind].params}
        clean = {name: validate_param(specs[name], value) for name, value in values.items()}
        clean = {name: value for name, value in clean.items() if comp.params.get(name, specs[name].default) != value}
        if not clean:
            return
        base, letter = packages.split(ref)
        units = [self.components[r] for r, _kind, _p in self.siblings(base) if r in self.components] if letter else [comp]
        merged = {unit.ref: {**unit.params, **clean} for unit in units}
        if record:                                  # an analysis may go through values that cannot be saved
            for unit in units:
                check_together(unit.kind, merged[unit.ref])
                check_unit(unit.ref, unit.kind, merged[unit.ref], unit.device)
        if clean.keys() <= set(packages.SUPPLY_PARAMS):
            self._check_supply_pins(units, merged)
            moves = {}
        else:
            moves = self._moved_pins(units, merged) if letter or SPECS[comp.kind].shape else {}
        if record:
            self._push(f"set {ref}.{next(iter(clean))}")
        for unit in units:
            unit.params.update(clean)
        self._stretch(moves)
        self._notify(live=not record)
        if letter and record and self.package_listener:
            self.package_listener(base, clean)

    def _stretch(self, moves: dict[Point, Point]) -> None:
        for line in (*self.wires.values(), *self.buses.values()) if moves else ():
            line.start, line.end = moves.get(line.start, line.start), moves.get(line.end, line.end)

    def _check_supply_pins(self, units: list, merged: dict[str, dict]) -> None:
        """Showing or hiding supply pins must not leave a wire hanging, or join one by surprise."""
        ends = {p for w in self.wires.values() for p in (w.start, w.end)}
        for unit in units:
            before, after = unit.world_pins(), replace(unit, params=merged[unit.ref]).world_pins()
            if any(before[name] in ends for name in before.keys() - after.keys()):
                raise ValueError(f"{unit.ref}: a wire is on a supply pin. Remove it before you hide the pins.")
            others = {p for c in self.components.values() if c is not unit for p in c.world_pins().values()}
            for name in after.keys() - before.keys():
                if after[name] in ends or after[name] in others:
                    raise ValueError(f"{unit.ref}: the supply pin {name} would land on a wire or a pin. Move the part first.")

    def _moved_pins(self, units: list, merged: dict[str, dict]) -> dict[Point, Point]:
        """Where the pins go when a part becomes another one. Its wires follow them by their names.

        Refused if that would cut a connection or make a new one: the pin may not exist any more."""
        comp = units[0]
        after = {unit.ref: replace(unit, params=merged[unit.ref]) for unit in units}
        if comp.device:
            if [p.name for p in pins_of(comp.kind, comp.params)] != [p.name for p in pins_of(comp.kind, merged[comp.ref])]:
                raise ValueError(f"{comp.ref} is a drawn device; it only fits parts with the same connections")
            return {}
        old = {f"{unit.ref}.{name}": at for unit in units for name, at in unit.world_pins().items()}
        new = {f"{ref}.{name}": at for ref, unit in after.items() for name, at in unit.world_pins().items()}
        if old == new:
            return {}
        from ..netlist import extract_netlist      # lazy: it imports this package

        def joined() -> set[frozenset[str]]:
            nets: dict[str, set[str]] = {}
            for pin, node in extract_netlist(self, everything=True).pin_to_node.items():
                nets.setdefault(node, set()).add(pin)
            return {frozenset(group) for group in nets.values() if len(group) > 1}
        before = joined()
        gone = [key for key in old if key not in new and any(key in group for group in before)]
        params = merged[comp.ref]
        part = str(next((params[key] for key in ("device", "part") if key in params), comp.kind.value))
        if gone:
            raise ValueError(f"{comp.ref}: {part} has no pin {', '.join(k.split('.', 1)[1] for k in gone)}, which is connected. "
                             "Remove those wires first, or place a new part.")
        moves = {old[key]: new[key] for key in old if key in new and old[key] != new[key]}
        kept = {unit.ref: unit.params for unit in units}
        lines = [(line, line.start, line.end) for line in (*self.wires.values(), *self.buses.values())]
        try:
            for unit in units:
                unit.params = merged[unit.ref]
            self._stretch(moves)
            changed = joined() != before
        finally:
            for unit in units:
                unit.params = kept[unit.ref]
            for line, start, end in lines:
                line.start, line.end = start, end
        if changed:
            raise ValueError(f"{comp.ref}: with the pins of {part} the wires would join other nets. "
                             "Remove its wires first, or place a new part.")
        return moves

    # ------------------------------------------------------------ references
    def rename_parts(self, names: dict[str, str]) -> None:
        """Give parts other references, all at once. What refers to them follows."""
        self.components = {names.get(ref, ref): comp for ref, comp in self.components.items()}
        for ref, comp in self.components.items():
            comp.ref = ref
        for probe in self.current_probes.values():
            probe.component_ref = names.get(probe.component_ref, probe.component_ref)
        self.groups = [{"id": g["id"], "members": [names.get(m, m) for m in g["members"]]} for g in self.groups]

    def set_unit(self, ref: str, new: str) -> str:
        """Make the unit `ref` another one, `new`; the unit that had that name gets this one (they swap)."""
        comp = self.components[ref]
        if new == ref:
            return ref
        base, letter = packages.split(new)
        if not letter or not base:
            raise ValueError("give a unit such as U1:B")
        check_unit(new, comp.kind, comp.params)
        other = self.components.get(new)
        if base != packages.base_of(ref):
            if other is not None or new in self.reserved_refs:
                raise ValueError(f"{new} is in use")
            shared = self._unit_params(new, comp.kind, None) if self.siblings(base) else comp.params
            if packages.part_name(comp.kind, shared) != packages.part_name(comp.kind, comp.params):
                raise ValueError(f"{base} is a {packages.part_name(comp.kind, shared)}")
        elif other is None and new in self.reserved_refs:
            raise ValueError(f"{new} is on another sheet")
        self._push(f"unit {ref} -> {new}")
        if base != packages.base_of(ref) and self.siblings(base):
            comp.params = dict(shared)
        self.rename_parts({ref: new, **({new: ref} if other is not None else {})})
        self._notify()
        return new

    # ------------------------------------------------------------ groups
    def _live_groups(self) -> list[dict]:
        return groups.live(self.groups, {*self.components, *self.wires, *self.buses, *self.probes, *self.current_probes,
                                         *self.drawings})

    def group(self, ids) -> None:
        made = groups.joined(self._live_groups(), ids)
        self._push("group")
        self.groups = made
        self._notify()

    def ungroup(self, ids) -> None:
        left = groups.parted(self._live_groups(), ids)
        self._push("ungroup")
        self.groups = left
        self._notify()

    def set_parameters(self, values: dict[str, str]) -> None:
        """The parameters of a child sheet with their defaults."""
        if values != self.parameters:
            self._push("sheet parameters")
            self.parameters = dict(values)
            self._notify()

    # ----------------------------------------------------------------- wires
    def _new_wire_id(self) -> str:
        self._wire_counter += 1
        return f"W{self._wire_counter}"

    def add_wire(self, start: Point, end: Point) -> str | None:
        return (self.add_wire_path([start, end]) or [None])[0]

    def add_wire_path(self, points: list[Point]) -> list[str]:
        """Add a poly-line as consecutive segments in one undo step; zero-length and duplicates are skipped."""
        segs = [(a, b) for a, b in zip(points, points[1:]) if a != b]
        existing = {(w.start, w.end) for w in self.wires.values()} | {(w.end, w.start) for w in self.wires.values()}
        segs = [s for s in segs if s not in existing]
        if not segs:
            return []
        self._push("wire")
        ids = []
        for a, b in segs:
            wid = self._new_wire_id()
            self.wires[wid] = WireSegment(wid, a, b)
            ids.append(wid)
        self._notify()
        return ids

    # ----------------------------------------------------------------- buses
    def _new_bus_id(self) -> str:
        n = 1
        while f"B{n}" in self.buses:
            n += 1
        return f"B{n}"

    def add_bus_path(self, points: list[Point]) -> list[str]:
        """A thick line through these points as one undo step."""
        existing = {(b.start, b.end) for b in self.buses.values()} | {(b.end, b.start) for b in self.buses.values()}
        segs = [(a, b) for a, b in zip(points, points[1:]) if a != b and (a, b) not in existing]
        if not segs:
            return []
        self._push("bus")
        ids = []
        for a, b in segs:
            bid = self._new_bus_id()
            self.buses[bid] = WireSegment(bid, a, b)
            ids.append(bid)
        self._notify()
        return ids

    def remove_wire(self, wire_id: str) -> None:
        """A wire or a bus segment."""
        if wire_id in self.buses:
            self._push(f"delete {wire_id}")
            del self.buses[wire_id]
            self._notify()
        elif wire_id in self.wires:
            self._push(f"delete {wire_id}")
            del self.wires[wire_id]
            self._notify()

    # ---------------------------------------------------------------- probes
    def add_probe(self, grid_pos: Point, label: str | None = None, reference: Point | None = None) -> str:
        n = 1
        while f"P{n}" in self.probes:
            n += 1
        pid = f"P{n}"
        if (label or pid) in {p.label for p in [*self.probes.values(), *self.current_probes.values()]}:
            raise ValueError("duplicate probe label")
        self._push(f"probe {pid}")
        self.probes[pid] = VoltageProbe(pid, label or pid, grid_pos, reference)
        self._notify()
        return pid

    def edit_probe(self, probe_id: str, **changes) -> None:
        """Change the name, the condition that pauses a run, or the load of a voltage probe."""
        old = self.probes[probe_id]
        new = replace(old, **changes)
        new.label = str(new.label).strip()
        new.check()
        if not new.label or new.label in {p.label for p in [*self.probes.values(), *self.current_probes.values()] if p is not old}:
            raise ValueError("a probe needs a name of its own")
        if new != old:
            self._push(f"edit {probe_id}")
            self.probes[probe_id] = new
            self._notify()

    def add_current_probe(self, component_ref: str, label: str | None = None, direction: int = 1) -> str:
        component = self.components[component_ref]
        if component.kind not in (ComponentKind.RESISTOR, ComponentKind.V_SOURCE, ComponentKind.LED, ComponentKind.INDUCTOR):
            raise ValueError("current probes support resistors, voltage sources, LEDs and inductors")
        n = 1
        while f"IP{n}" in self.current_probes:
            n += 1
        pid = f"IP{n}"
        name = label or f"I({component_ref})"
        if name in {p.label for p in [*self.probes.values(), *self.current_probes.values()]}:
            raise ValueError("duplicate probe label")
        probe = CurrentProbe(pid, name, component_ref, direction)
        self._push(f"current probe {pid}")
        self.current_probes[pid] = probe
        self._notify()
        return pid

    def remove_probe(self, probe_id: str) -> None:
        if probe_id in self.probes:
            self._push(f"delete {probe_id}")
            del self.probes[probe_id]
            self._notify()

    def remove_current_probe(self, probe_id: str) -> None:
        if probe_id in self.current_probes:
            self._push(f"delete {probe_id}")
            del self.current_probes[probe_id]
            self._notify()

    def rotate_point(self, p: Point, deg: int) -> Point:  # convenience for UI previews
        return rotate_point(p, deg)
