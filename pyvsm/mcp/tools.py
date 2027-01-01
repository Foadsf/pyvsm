"""The tools of the MCP server: a project in memory, its editing, analyses and one live run."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import traceback

import numpy as np

from ..engine import analysis as runs
from ..model import SPECS, CircuitGraph, ComponentKind as K, load_project, parse_spice_value, pins_of, user_devices
from ..model import hierarchy, packages, reference as refs
from ..model.buses import members
from ..model.library_index import part_entries
from ..model.measure import decimate, measure
from ..model.sheets import flatten, load_sheets, relative_firmware, shared_values, unique_refs, units_elsewhere
from ..netlist import extract_netlist
from . import editing
from .safety import Refused, Workspace, check_code

_TOOLS: dict = {}
DEVICE, MINE = "device:", "My Devices"          # kinds and category of the parts that the user drew
STRING, NUMBER, INTEGER, BOOLEAN, OBJECT = ({"type": t} for t in ("string", "number", "integer", "boolean", "object"))
STRINGS = {"type": "array", "items": STRING}
NUMBERS = {"type": "array", "items": NUMBER}
# Values may be written as SPICE text.
VALUE = {"type": ["number", "string"], "description": "number or SPICE text such as 2m, 4.7k, 1Meg"}
_TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool, "object": dict, "array": list}


class UnknownTool(KeyError):
    pass


def tool(description: str, required: tuple = (), **properties):
    def add(function):
        schema = {"type": "object", "properties": properties, "additionalProperties": False}
        if required:
            schema["required"] = list(required)
        _TOOLS[function.__name__] = ({"name": function.__name__, "description": description, "inputSchema": schema}, function)
        return function
    return add


def _check_arguments(schema: dict, arguments: dict) -> None:
    missing = [n for n in schema.get("required", []) if n not in arguments]
    if missing:
        raise ValueError(f"missing argument: {', '.join(missing)}")
    properties = schema["properties"]
    unknown = set(arguments) - set(properties)
    if unknown:
        raise ValueError(f"unknown argument: {', '.join(sorted(unknown))}; this tool takes: {', '.join(properties) or 'none'}")
    for name, value in arguments.items():
        wanted = properties[name].get("type")
        if wanted is None:
            continue
        kinds = [wanted] if isinstance(wanted, str) else wanted
        if not any(isinstance(value, _TYPES[k]) and not (isinstance(value, bool) and k != "boolean") for k in kinds):
            raise ValueError(f"argument {name} must be {' or '.join(kinds)}")


def _clean(value):
    """Plain JSON data: no NumPy types, no infinities, six significant digits for measured numbers."""
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return float(f"{value:.7g}") if math.isfinite(value) else None
    return value


def _screen(display):
    """What a display shows; of a text display only the rows."""
    if display and display[0] == "text":
        return {"text": runs.plain(display[1])}
    return runs.plain(display)


class Tools:
    def __init__(self, workspace: Workspace, allow_scripts: bool = False) -> None:
        self.workspace, self.allow_scripts = workspace, allow_scripts
        self.sheets: list[tuple[str, CircuitGraph]] | None = None
        self.path: Path | None = None
        self.notes = ""
        self.reference: dict | None = None
        self.live: runs.LiveRun | None = None
        self.dirty = False

    # ------------------------------------------------------------ protocol side
    def list(self) -> list[dict]:
        return [spec for spec, _ in _TOOLS.values()]

    def call(self, name: str, arguments: dict) -> dict:
        if name not in _TOOLS:
            raise UnknownTool(name)
        spec, function = _TOOLS[name]
        try:
            _check_arguments(spec["inputSchema"], arguments)
            data = _clean(function(self, **arguments))
            return {"content": [{"type": "text", "text": json.dumps(data, separators=(",", ":"), allow_nan=False)}],
                    "structuredContent": data, "isError": False}
        except Exception as exc:
            traceback.print_exc()
            text = str(exc) or type(exc).__name__
            if not isinstance(exc, (ValueError, RuntimeError, OSError)):
                text = f"{type(exc).__name__}: {text}"
            return {"content": [{"type": "text", "text": text}], "isError": True}

    def close(self) -> None:
        if self.live:
            self.live.close()
            self.live = None

    # ------------------------------------------------------------ project state
    def _sheets(self) -> list[tuple[str, CircuitGraph]]:
        if self.sheets is None:
            raise ValueError("no project is open; use project_new or project_open")
        return self.sheets

    def _sheet(self, name: str | None = None, ref: str | None = None) -> CircuitGraph:
        sheets = self._sheets()
        if name is not None:
            found = next((c for n, c in sheets if n == name), None)
            if found is None:
                raise ValueError(f"no sheet {name!r}; sheets: {', '.join(n for n, _ in sheets)}")
        elif ref is not None:
            found = next((c for _, c in sheets if ref in c.components), None)
            if found is None:
                have = [r for _, c in sheets for r in c.components]
                raise ValueError(f"no part {ref!r}; parts: {', '.join(have) or 'none'}")
        else:
            found = sheets[0][1]
        found.reserved_refs = {r for _, c in sheets if c is not found for r in c.components}
        index = next(i for i, (_n, c) in enumerate(sheets) if c is found)
        data = [(n, c.to_dict()) for n, c in sheets]
        found.reserved_units = units_elsewhere(data, index)

        def share(base: str, values: dict) -> None:
            for i, changed in shared_values([(n, c.to_dict()) for n, c in sheets], index, base, values).items():
                sheets[i][1].load_dict(changed)
        found.package_listener = share
        return found

    def _flat(self) -> CircuitGraph:
        """All sheets as one circuit, checked against the workspace and for program code."""
        circuit = flatten(unique_refs([(n, c.to_dict()) for n, c in self._sheets()])[0])
        self.workspace.confine_files(circuit, self._folder())
        check_code(circuit, self.allow_scripts)
        return circuit

    def _folder(self) -> Path:
        return self.path.parent if self.path else self.workspace.root

    def _json_path(self, path: str) -> Path:
        real = self.workspace.resolve(path)
        if real.suffix.lower() != ".json":
            raise Refused("a project file ends in .json")
        return real

    def _write(self, path: Path) -> None:
        sheets = self._sheets()
        directory = path.parent
        data = {"schema": 1, "generator": "pyvsm", **relative_firmware(sheets[0][1].to_dict(), directory)}
        if len(sheets) > 1:
            data["sheets"] = [{"name": n, "circuit": relative_firmware(c.to_dict(), directory)} for n, c in sheets]
        if self.notes:
            data["project_notes"] = self.notes
        if self.reference:
            data[refs.KEY] = self.reference
        directory.mkdir(parents=True, exist_ok=True)
        temporary = self.workspace.resolve(path.name + ".tmp", directory)
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temporary, path)
        self.path, self.dirty = path, False

    def _edited(self, result: dict) -> dict:
        """After a change: pass it on to a live run."""
        self.dirty = True
        if self.live:
            try:
                refused = self.live.update(self._flat())
            except (Refused, ValueError) as exc:
                refused = str(exc)
            except RuntimeError as exc:
                self.close()
                result["live"] = f"the live run ended: {exc}"
                return result
            result["live"] = f"not applied to the live run, which goes on as before: {refused}" if refused else \
                f"applied to the live run at t = {self.live.time:.6g} s"
        return result

    def _nets(self, circuit: CircuitGraph) -> dict[str, list[str]]:
        ext = extract_netlist(circuit, everything=True)
        names = {ext.pin_to_node[pin]: label for label, pin in runs.net_labels(circuit).items()}
        out: dict[str, list[str]] = {}
        for pin, node in ext.pin_to_node.items():
            out.setdefault("GND" if node == "0" else names.get(node, node), []).append(pin)
        return out

    def _shown(self, comp) -> dict:
        """Parameters for an answer: file names relative to the workspace, long texts left out."""
        files = {s.name for s in SPECS[comp.kind].params if s.kind == "file"}
        return {name: self.workspace.relative(Path(value)) if name in files and value else value
                for name, value in comp.params.items() if len(str(value)) <= 400}

    @staticmethod
    def _kind_name(comp) -> str:
        return DEVICE + user_devices.definition(comp.device)["name"] if comp.device else comp.kind.value

    def _devices(self) -> dict[str, str]:
        """Name and key of the devices that the user drew: those of the library, and before them those of the project."""
        found = {name: made for name, made in user_devices.library().items() if made["model"]["type"] != "symbol"}
        found = {name: user_devices.register(made) for name, made in found.items()}
        used = {c.device for _name, circuit in self.sheets or () for c in circuit.components.values() if c.device}
        return {**found, **{user_devices.definition(key)["name"]: key for key in used}}

    def _device(self, kind: str) -> tuple[K, str]:
        """The part kind, and the key of the drawn device if `kind` names one."""
        name = kind.strip()
        if not name.lower().startswith(DEVICE):
            return self._kind(name), ""
        devices = self._devices()
        key = next((k for n, k in devices.items() if n.lower() == name[len(DEVICE):].strip().lower()), None)
        if key is None:
            raise ValueError(f"no device {name[len(DEVICE):]!r}; there are: {', '.join(devices) or 'none'}")
        return user_devices.kind_of(user_devices.definition(key)), key

    def _part(self, circuit: CircuitGraph, ref: str) -> dict:
        comp = circuit.components[ref]
        ext = extract_netlist(circuit, everything=True)
        ids = {ext.pin_to_node[pins[0]]: name for name, pins in self._nets(circuit).items()}
        unit = {}
        if ":" in ref:
            unit = {"package": packages.base_of(ref),
                    "supply": dict(zip(packages.supply_pin_names(comp.kind, comp.params), packages.supply_nets(comp)))}
        use = {name: False for name in ("simulated", "listed") if not getattr(comp, name)}
        return {"ref": ref, "kind": self._kind_name(comp), "params": self._shown(comp), **use,
                "pins": {p.name: ids.get(ext.pin_to_node.get(f"{ref}.{p.name}")) for p in comp.pins}, **unit}

    def _info(self) -> dict:
        sheets = []
        for name, circuit in self._sheets():
            sheets.append({"name": name, **({"child": True} if circuit.child else {}),
                           **({"parameters": circuit.parameters} if circuit.parameters else {}),
                           **({"buses": [[list(b.start), list(b.end)] for b in circuit.buses.values()]} if circuit.buses else {}),
                           "components": [{"ref": c.ref, "kind": self._kind_name(c), "params": self._shown(c),
                                           **{name: False for name in ("simulated", "listed") if not getattr(c, name)}}
                                          for c in circuit.components.values()],
                           "nets": {n: pins for n, pins in self._nets(circuit).items() if len(pins) > 1},
                           "probes": [p.label for p in [*circuit.probes.values(), *circuit.current_probes.values()]]})
        return {"path": self.workspace.relative(self.path) if self.path else None, "unsaved_changes": self.dirty,
                "has_reference": bool(self.reference), "sheets": sheets}

    # ------------------------------------------------------------ project tools
    @tool("Start an empty project. The file is written at once.", ("path",), path=STRING,
          overwrite={**BOOLEAN, "description": "replace an existing file"})
    def project_new(self, path, overwrite=False):
        real = self._json_path(path)
        if real.exists() and not overwrite:
            raise ValueError(f"{path} exists; open it or pass overwrite=true")
        self.close()
        self.sheets, self.notes, self.reference = [("ROOT SHEET 1", CircuitGraph())], "", None
        self._write(real)
        return {"path": self.workspace.relative(real)}

    @tool("Open a project file and describe it.", ("path",), path=STRING)
    def project_open(self, path):
        real = self._json_path(path)
        load_project(real)                              # checks the schema
        sheets = []
        for name, data in unique_refs(load_sheets(real))[0]:
            circuit = CircuitGraph()
            circuit.load_dict(data)
            sheets.append((name, circuit))
        data = json.loads(real.read_text(encoding="utf-8"))
        self.close()
        self.sheets, self.path, self.dirty = sheets, real, False
        self.notes, self.reference = str(data.get("project_notes", "")), data.get(refs.KEY)
        return self._info()

    @tool("Save the project, optionally under a new name.", path=STRING, overwrite=BOOLEAN)
    def project_save(self, path=None, overwrite=False):
        self._sheets()
        real = self._json_path(path) if path else self.path
        if real != self.path and real.exists() and not overwrite:
            raise ValueError(f"{path} exists; pass overwrite=true to replace it")
        self._write(real)
        return {"path": self.workspace.relative(real)}

    @tool("Parts, nets and probes of the open project.")
    def project_info(self):
        return self._info()

    # ------------------------------------------------------------ parts
    @tool("Search the part catalog by words of name, title or category. Without words: the categories. "
          "Parts that the user drew have kinds that begin with device:. Part numbers (74HC138, 1N4007) come with the params to use",
          query=STRING, category=STRING, limit=INTEGER)
    def parts_search(self, query="", category="", limit=30):
        words = query.lower().split()
        found = [s for s in SPECS.values()
                 if all(w in f"{s.kind.value} {s.title} {s.category}".lower() for w in words)
                 and category.lower() in s.category.lower()]
        mine = [name for name in self._devices() if all(w in f"{name} {MINE}".lower() for w in words) and category.lower() in MINE.lower()]
        if not words and not category:
            categories: dict[str, list[str]] = {}
            for spec in SPECS.values():
                categories.setdefault(spec.category, []).append(spec.kind.value)
            return {"categories": {**categories, **({MINE: [DEVICE + name for name in mine]} if mine else {})}}
        parts = [{"kind": DEVICE + name, "title": name, "category": MINE} for name in mine]
        parts += [{"kind": s.kind.value, "title": s.title, "category": s.category} for s in found]
        if words:                                   # part numbers, with the parameters that choose them
            parts += [{"kind": e.kind.value, "params": e.params, "title": e.label, "category": e.category}
                      for e in part_entries() if e.matches(words) and category.lower() in e.category.lower()]
        return {"matches": len(parts), "parts": parts[:max(limit, 1)]}

    @tool("Pins and parameters (name, default, choices) of one part kind.", ("kind",), kind=STRING)
    def part_info(self, kind):
        found, device = self._device(kind)
        spec = SPECS[found]
        made = user_devices.definition(device) if device else None
        return {"kind": DEVICE + made["name"] if made else spec.kind.value, "title": made["name"] if made else spec.title,
                "category": MINE if made else spec.category,
                "pins": [p.name for p in pins_of(found, {"@device": device})],
                **({"pins_note": "they follow the parameters; component_add tells them"} if spec.shape and not made else {}),
                "params": [{"name": p.name, "default": p.default, "type": p.kind, "label": p.label,
                            **({"choices": list(p.choices)} if p.choices else {})} for p in spec.params]}

    def _kind(self, text: str) -> K:
        try:
            return K(text.strip().upper())
        except ValueError:
            near = [k.value for k in K if text.strip().upper() in k.value]
            raise ValueError(f"unknown part kind {text!r}" + (f"; similar: {', '.join(near[:8])}" if near else
                             "; see parts_search")) from None

    # ------------------------------------------------------------ editing
    def _params(self, kind: K, params: dict) -> dict:
        """Check parameter names and keep file parameters inside the workspace."""
        specs = {s.name: s for s in SPECS[kind].params}
        unknown = set(params) - set(specs)
        if unknown:
            raise ValueError(f"{kind.value} has no parameter {', '.join(sorted(unknown))}; "
                             f"it has: {', '.join(specs) or 'none'}")
        out = dict(params)
        for name, value in params.items():
            if specs[name].kind == "file" and str(value).strip():
                real = self.workspace.resolve(value, self._folder())
                if not real.is_file():
                    raise ValueError(f"no file {value} (paths are relative to {self._folder()})")
                out[name] = str(real)
        return out

    @tool("Add a part and join its pins: connect={\"A\": \"V1.+\", \"B\": \"GND\"}. It is placed next to those pins, so add "
          "a circuit from its source onwards; without `connect` it goes to a free place.", ("kind",), kind=STRING,
          ref={**STRING, "description": "reference such as R1; chosen if left out. A device with several units (74HC00, "
                                       "LM358) is placed unit by unit, U1:A, U1:B; a logic chip given as U1 is one box"},
          params={**OBJECT, "description": "parameters by name, see part_info"},
          connect={**OBJECT, "description": "own pin name -> REF.PIN, GND, net name (via `net_name`)"},
          position={**NUMBERS, "description": "optional grid position [x, y]"},
          rotation={**INTEGER, "description": "0, 90, 180 or 270; chosen if left out"}, sheet=STRING)
    def component_add(self, kind, ref=None, params=None, connect=None, position=None, rotation=None, sheet=None):
        circuit = self._sheet(sheet)
        kind, device = self._device(kind)
        if kind == K.SHEET_SYMBOL:
            raise ValueError("use sheet_symbol_add for a subcircuit sheet")
        if position is not None and len(position) != 2:
            raise ValueError("position is [x, y]")
        saved = circuit.to_dict()
        try:
            joins = {pin: self._pin(circuit, str(target)) for pin, target in (connect or {}).items()}
            values = {**self._params(kind, params or {}), **({"@device": device} if device else {})}
            if ref is None:
                ref = circuit.next_part_ref(kind, values)
            letter = ref.partition(":")[2]
            if letter and letter not in packages.LETTERS:
                raise ValueError(f"{ref}: a unit has a letter from A to H")
            if letter and not packages.unit_count(kind, {**{s.name: s.default for s in SPECS[kind].params}, **values}):
                raise ValueError(f"{ref}: this part has no separate units")
            names = [pin.name for pin in pins_of(kind, {**values, "@unit": letter})]
            unknown = set(joins) - set(names)
            if unknown:
                raise ValueError(f"{kind.value} has no pin {', '.join(sorted(unknown))}; "
                                 f"its pins: {', '.join(names)}")
            ref = editing.add_part(circuit, kind, values, ref, position, rotation, joins)
            for pin, target in joins.items():
                editing.connect(circuit, [f"{ref}.{pin}", target])
        except Exception:
            circuit.load_dict(saved)
            raise
        return self._edited(self._part(circuit, ref))

    @tool("Change parameters of a part (also during a live run: this injects faults and sets sensor readings; "
          "an open resistor is value 1G, a short is 1m), or move it. With simulated=false or listed=false it stays on the "
          "sheet, but the simulation or the parts list leaves it out.", ("ref",), ref=STRING, params=OBJECT,
          position=NUMBERS, simulated=BOOLEAN, listed=BOOLEAN, rotation={**INTEGER, "description": "turn by 90, 180 or 270 degrees"})
    def component_set(self, ref, params=None, position=None, rotation=None, simulated=None, listed=None):
        circuit = self._sheet(ref=ref)
        saved = circuit.to_dict()
        try:
            circuit.set_params(ref, self._params(circuit.components[ref].kind, params or {}))
            if rotation:
                circuit.rotate_component(ref, rotation)
            if position is not None:
                circuit.move_component(ref, (int(position[0]), int(position[1])))
            circuit.set_use([ref], simulated, listed)
        except Exception:
            circuit.load_dict(saved)
            raise
        return self._edited(self._part(circuit, ref))

    @tool("Make a unit of a package another one (U1:A to U1:C, or to U2:A). The unit that had that name gets the old one.",
          ("ref", "new_ref"), ref=STRING, new_ref=STRING)
    def unit_set(self, ref, new_ref):
        circuit = self._sheet(ref=ref)
        if ":" not in ref:
            raise ValueError(f"{ref} is not a unit of a package")
        circuit.set_unit(ref, new_ref)
        return self._edited(self._part(circuit, new_ref))

    @tool("Declare the parameters of a child sheet with their defaults, {\"R\": \"10k\"}; values of its parts name them "
          "as {R}. An instance sets its own with component_set on the sheet symbol: values=\"R=2k2;C=10n\".",
          ("sheet", "parameters"), sheet=STRING, parameters=OBJECT)
    def sheet_parameters(self, sheet, parameters):
        circuit = self._sheet(sheet)
        if not circuit.child:
            raise ValueError(f"{sheet} is not a child sheet")
        from ..model.parameters import from_lines, to_lines
        circuit.set_parameters(from_lines(to_lines(parameters)))
        return self._edited({"sheet": sheet, "parameters": circuit.parameters})

    @tool("Remove a part. Wires stay, so the other pins of its nets remain joined.", ("ref",), ref=STRING)
    def component_remove(self, ref):
        self._sheet(ref=ref).remove_component(ref)
        return self._edited({"removed": ref})

    def _pin(self, circuit: CircuitGraph, target: str) -> str:
        """REF.PIN of a target; "GND" stays, and the name of a net label stands for a pin of that net."""
        if target.upper() in ("GND", "0"):
            return "GND"
        if "." not in target or target.partition(".")[0] not in circuit.components:
            if target in runs.net_labels(circuit):
                return runs.net_labels(circuit)[target]
        editing.point_of(circuit, target)               # raises with what exists
        return target

    @tool("Join pins into one net. Entries are REF.PIN, \"GND\" or a net name. Parts must be on one sheet.",
          ("pins",), pins=STRINGS)
    def connect(self, pins):
        if len(pins) < 2:
            raise ValueError("give two or more pins")
        first = next((p.partition(".")[0] for p in pins if "." in p), None)
        circuit = self._sheet(ref=first)
        saved = circuit.to_dict()
        try:
            editing.connect(circuit, [self._pin(circuit, pin) for pin in pins])
        except Exception:
            circuit.load_dict(saved)
            raise
        net = next(name for name, members in self._nets(circuit).items()
                   if any(p in members for p in pins) or name in pins)
        return self._edited({"net": net, "pins": self._nets(circuit)[net]})

    @tool("Take one pin off its net (an open wire); the other pins stay joined.", ("pin",), pin=STRING)
    def disconnect(self, pin):
        editing.disconnect(self._sheet(ref=pin.partition(".")[0]), pin)
        return self._edited({"disconnected": pin})

    @tool("Give the net of a pin a name (adds a net label). Equal names join nets, also across sheets.",
          ("pin", "name"), pin=STRING, name=STRING)
    def net_name(self, pin, name):
        circuit = self._sheet(ref=pin.partition(".")[0])
        editing.point_of(circuit, pin)
        saved = circuit.to_dict()
        try:
            label = editing.add_part(circuit, K.NET_LABEL, {"label": name}, None, None, 0, {"P": pin})
            editing.connect(circuit, [pin, f"{label}.P"])
        except Exception:
            circuit.load_dict(saved)
            raise
        return self._edited({"net": name, "pins": self._nets(circuit).get(name.strip(), [pin])})

    @tool("Add a named voltage probe at a pin (against ground or a reference pin), or a current probe of a part.",
          pin=STRING, reference_pin=STRING, current_of=STRING, name=STRING)
    def probe_add(self, pin=None, reference_pin=None, current_of=None, name=None):
        if (pin is None) == (current_of is None):
            raise ValueError("give either pin or current_of")
        if current_of:
            circuit = self._sheet(ref=current_of)
            probe = circuit.add_current_probe(current_of, name)
            label = circuit.current_probes[probe].label
        else:
            circuit = self._sheet(ref=pin.partition(".")[0])
            reference = editing.point_of(circuit, reference_pin) if reference_pin else None
            probe = circuit.add_probe(editing.point_of(circuit, pin), name or pin, reference)
            label = circuit.probes[probe].label
        return self._edited({"probe": label})

    @tool("Remove a probe by its name.", ("name",), name=STRING)
    def probe_remove(self, name):
        for _, circuit in self._sheets():
            for probes, remove in ((circuit.probes, circuit.remove_probe),
                                   (circuit.current_probes, circuit.remove_current_probe)):
                found = next((k for k, p in probes.items() if p.label == name), None)
                if found:
                    remove(found)
                    return self._edited({"removed": name})
        raise ValueError(f"no probe {name!r}")

    @tool("Set the firmware file of a controller (HEX or ELF inside the workspace).", ("ref", "file"), ref=STRING,
          file=STRING)
    def firmware_set(self, ref, file):
        return self.component_set(ref, {"firmware": file})

    # ------------------------------------------------------------ buses and subcircuit sheets
    @tool("Draw a bus line through grid points, horizontal or vertical, and label it (D[0..7] or CS,CLK). Members join by "
          "name: give the pins net names (net_name) such as D0.", ("points",),
          points={"type": "array", "items": NUMBERS, "description": "[[x, y], ...]"}, label=STRING, sheet=STRING)
    def bus_add(self, points, label=None, sheet=None):
        circuit = self._sheet(sheet)
        if len(points) < 2 or any(not isinstance(p, list) or len(p) != 2 for p in points):
            raise ValueError("points is a list of two or more [x, y]")
        path = [(int(x), int(y)) for x, y in points]
        if any(a[0] != b[0] and a[1] != b[1] for a, b in zip(path, path[1:])):
            raise ValueError("a bus runs horizontally or vertically")
        with circuit.edit("bus"):
            ids = circuit.add_bus_path(path)
            if label:
                members(label)
                circuit.add_component(K.NET_LABEL, path[0], params={"label": label})
        return self._edited({"segments": len(ids), "label": label})

    @tool("Add a subcircuit sheet symbol. Symbols with one circuit name share one child sheet, which is made if needed; add "
          "parts to it with sheet=<circuit> and name the nets of the ports with net_name. Parts of an instance appear in "
          "results as R1_NAME, its nets as NAME/NET.", ("name",), name={**STRING, "description": "sheet name, e.g. AMP1"},
          circuit={**STRING, "description": "circuit name; default: the sheet name"},
          ports={**STRINGS, "description": "\"NAME in|out|bidir [left|right|top|bottom] [position]\"; D[0..7] is a bus port"},
          position={**NUMBERS, "description": "upper left corner [x, y]"}, width=INTEGER, height=INTEGER, sheet=STRING)
    def sheet_symbol_add(self, name, circuit=None, ports=None, position=None, width=12, height=10, sheet=None):
        parent = self._sheet(sheet)
        circuit = (circuit or name).strip()
        height = max(height, 2 * len(ports or ()) + 2)
        text = hierarchy.format_ports(hierarchy.ports_from_text("\n".join(map(str, ports or ())), width, height))
        here = next(n for n, c in self._sheets() if c is parent)
        data = [(n, c.to_dict()) for n, c in self._sheets()]
        child = next((c for n, c in self._sheets() if n == circuit), None)
        if child is not None and not child.child:
            raise ValueError(f"{circuit} is the name of a sheet that is no child sheet")
        if parent.child and hierarchy.reaches(data, circuit, here):
            raise ValueError(f"{circuit} contains sheet {here}; a circuit cannot contain itself")
        position = position or editing.free_position(parent, K.GND)
        ref = parent.add_component(K.SHEET_SYMBOL, (int(position[0]), int(position[1])), ref=name, params={
            "circuit": circuit, "ports": text, "width": str(width), "height": str(height)})
        if child is None:
            made = CircuitGraph()
            made.child = True
            self._sheets().append((circuit, made))
        return self._edited({"ref": ref, "child_sheet": circuit, "pins": [p.name for p in parent.components[ref].pins]})

    # ------------------------------------------------------------ checks
    @tool("Electrical rule check of the whole project.")
    def circuit_check(self):
        circuit = flatten(unique_refs([(n, c.to_dict()) for n, c in self._sheets()])[0])
        if not circuit.components:
            return {"ok": False, "diagnostics": [{"severity": "error", "message": "the circuit is empty"}]}
        ext = extract_netlist(circuit)
        return {"ok": not ext.has_errors,
                "diagnostics": [{"severity": d.severity, "code": d.code, "message": d.message} for d in ext.diagnostics]}

    @tool("The SPICE netlist and the net of every pin.")
    def netlist_get(self):
        circuit = self._flat()
        return {"spice": runs.check_compiles(circuit), "nets": self._nets(circuit)}

    # ------------------------------------------------------------ analyses
    def _waveforms(self, capture: runs.Capture, signals, at, start, stop, points) -> dict:
        out = {}
        for name in signals or runs.default_signals(capture.circuit, capture.extracted):
            unit, y = capture.signal(name)
            y = np.real(y)
            x = capture.x
            if len(x) > 1 and x[0] > x[-1]:
                x, y = x[::-1], y[::-1]
            entry = {"unit": unit, **measure(x, y, at or (), start, stop)}
            if points:
                entry["waveform"] = dict(zip(("x", "y"), decimate(x, y, min(points, 2000))))
            out[name] = entry
        return out

    _SIGNALS = {**STRINGS, "description": "probe labels, net names, R1.A, V(R1.A,R1.B), I(R1); default: the probes"}
    _POINTS = {**INTEGER, "description": "also return a waveform of about this many points (at most 2000)"}

    @tool("Transient analysis from power-on, firmware included. Per signal: min, max, mean, rms, frequency, duty, "
          "rise and fall time (10-90 %), values at given times.", duration_s=VALUE, max_step_s=VALUE,
          use_initial_conditions=BOOLEAN, signals=_SIGNALS, at={**NUMBERS, "description": "times in s"},
          start={**NUMBER, "description": "begin of the measuring window in s"}, stop=NUMBER, waveform_points=_POINTS)
    def sim_transient(self, duration_s=None, max_step_s=None, use_initial_conditions=None, signals=None, at=None,
                      start=None, stop=None, waveform_points=0):
        circuit = self._flat()
        capture = runs.run(circuit, {"type": "tran", "duration_s": duration_s, "max_step_s": max_step_s,
                                     "uic": use_initial_conditions}, self._folder())
        out = {"backend": capture.backend, "duration_s": capture.analysis["duration_s"], "samples": len(capture.x),
               "signals": self._waveforms(capture, signals, at, start, stop, waveform_points)}
        if capture.notes:
            out["messages"] = capture.notes
        return out

    @tool("DC operating point: the value of each signal.", signals=_SIGNALS)
    def sim_operating_point(self, signals=None):
        capture = runs.run(self._flat(), {"type": "op"}, self._folder())
        out = {}
        for name in signals or runs.default_signals(capture.circuit, capture.extracted):
            unit, y = capture.signal(name)
            out[name] = {"unit": unit, "value": y[-1]}
        return {"signals": out}

    @tool("DC sweep of a voltage or current source.", ("source", "start", "stop", "step"),
          source={**STRING, "description": "reference of the source, e.g. V1"}, start=VALUE, stop=VALUE, step=VALUE,
          signals=_SIGNALS, at={**NUMBERS, "description": "source values to report"}, waveform_points=_POINTS)
    def sim_dc_sweep(self, source, start, stop, step, signals=None, at=None, waveform_points=0):
        capture = runs.run(self._flat(), {"type": "dc", "source": source, "start": start, "stop": stop, "step": step},
                           self._folder())
        out = {}
        x = capture.x
        order = np.argsort(x)
        for name in signals or runs.default_signals(capture.circuit, capture.extracted):
            unit, y = capture.signal(name)
            entry = {"unit": unit, "min": np.min(y), "max": np.max(y), "at_start": y[0], "at_stop": y[-1]}
            if at:
                entry["at"] = [{"source": v, "value": np.interp(v, x[order], y[order])
                                if x.min() <= v <= x.max() else None} for v in at]
            if waveform_points:
                entry["waveform"] = dict(zip(("x", "y"), decimate(x[order], y[order], min(waveform_points, 2000))))
            out[name] = entry
        return {"points": len(x), "signals": out}

    @tool("AC analysis (small signal, source amplitude 1 V): gain in dB and phase.",
          source={**STRING, "description": "reference of the source; default: the first"}, f_start=VALUE, f_stop=VALUE,
          points_per_decade=INTEGER, signals=_SIGNALS, at_hz=NUMBERS, waveform_points=_POINTS)
    def sim_ac(self, source=None, f_start=1, f_stop=1e6, points_per_decade=20, signals=None, at_hz=None, waveform_points=0):
        capture = runs.run(self._flat(), {"type": "ac", "source": source, "f_start": f_start, "f_stop": f_stop,
                                          "points_per_decade": points_per_decade}, self._folder())
        f = capture.x
        out = {}
        for name in signals or runs.default_signals(capture.circuit, capture.extracted):
            _unit, y = capture.signal(name)
            db = 20 * np.log10(np.maximum(np.abs(y), 1e-12))
            deg = np.degrees(np.unwrap(np.angle(y)))
            below = db - (db.max() - 3.0103)
            corners = [10 ** np.interp(0, sorted((below[k], below[k + 1])),
                                       np.log10((f[k], f[k + 1]) if below[k] < below[k + 1] else (f[k + 1], f[k])))
                       for k in range(len(f) - 1) if (below[k] > 0) != (below[k + 1] > 0)]
            entry = {"max_db": db.max(), "at_f_max_hz": f[int(db.argmax())], "minus_3db_hz": corners,
                     "db_at_start": db[0], "db_at_stop": db[-1]}
            if at_hz:
                entry["at"] = [{"hz": v, "db": np.interp(math.log10(v), np.log10(f), db),
                                "deg": np.interp(math.log10(v), np.log10(f), deg)} if f[0] <= v <= f[-1] else
                               {"hz": v, "db": None, "deg": None} for v in at_hz]
            if waveform_points:
                x, values = decimate(f, db, min(waveform_points, 2000))
                entry["waveform"] = {"hz": x, "db": values, "deg": np.interp(np.log10(x), np.log10(f), deg).tolist()}
            out[name] = entry
        return {"points": len(f), "signals": out}

    # ------------------------------------------------------------ live run
    def _running(self) -> runs.LiveRun:
        if self.live is None:
            raise ValueError("no live run; use live_start")
        return self.live

    def _state(self, signals, start: float, points: int, registers: bool) -> dict:
        live = self._running()
        circuit = live.circuit
        out: dict = {"time_s": live.time}
        if live.segments:
            names = signals or runs.default_signals(circuit, live.extracted)
            measured = {}
            for name in names:
                unit, t, y = live.series(name, start)
                entry = {"unit": unit, **measure(t, y)}
                if points:
                    entry["waveform"] = dict(zip(("x", "y"), decimate(t, y, min(points, 2000))))
                measured[name] = entry
            out["signals"] = measured
        if live.cores and registers:
            out["controllers"] = {ref: {"registers": core["registers"]} for ref, core in live.cores.items()}
        if live.devices:
            out["devices"] = {ref: {"status": d["status"], "display": _screen(d["display"])}
                              for ref, d in live.devices.items()}
        uart = {ref: bytes(data).decode("latin-1")[-4000:] for ref, data in live.uart.items() if data}
        if uart:
            out["uart"] = uart
        if live.messages:
            out["messages"] = sorted(live.messages)
        if live.halt:
            out["halt"] = live.halt
        return out

    @tool("Start a live simulation of the open project, paused at t = 0. Edits made while it runs apply to it.",
          max_step_s=VALUE)
    def live_start(self, max_step_s=None):
        circuit = self._flat()
        step = None if max_step_s is None else parse_spice_value(max_step_s)
        if step is not None and step <= 0:
            raise ValueError("max_step_s must be positive")
        self.close()
        self.live = runs.LiveRun(circuit, self._folder(), step)
        return {"time_s": self.live.time}

    @tool("Advance the live run and measure the signals over this step. Also returns UART text and displays.",
          ("duration_s",), duration_s={**VALUE, "description": "simulated time, at most 10 s per call"},
          signals=_SIGNALS, waveform_points=_POINTS,
          registers={**BOOLEAN, "description": "also return the controller registers"})
    def live_step(self, duration_s, signals=None, waveform_points=0, registers=False):
        live = self._running()
        duration = parse_spice_value(duration_s)
        if not 0 < duration <= 10:
            raise ValueError("duration_s must be between 0 and 10 s")
        start = live.time
        try:
            live.step(duration)
        except RuntimeError:
            self.close()
            raise
        return self._state(signals, start, waveform_points, registers)

    @tool("Read the present state of the live run without advancing it: signals, UART, displays, registers.",
          signals=_SIGNALS,
          last_s={**VALUE, "description": "measure over this much of the latest time; default: the whole run"},
          waveform_points=_POINTS,
          memory={**OBJECT, "description": "{\"ref\": \"U1\", \"offset\": 0, \"length\": 64}: controller data memory; with \"space\": \"eeprom\" the EEPROM of a PIC"})
    def live_read(self, signals=None, last_s=None, waveform_points=0, memory=None):
        live = self._running()
        start = 0.0 if last_s is None else max(0.0, live.time - parse_spice_value(last_s))
        out = self._state(signals, start, waveform_points, True)
        if memory:
            core = live.cores.get(memory.get("ref"))
            if core is None:
                raise ValueError(f"no controller {memory.get('ref')!r}")
            offset, length = int(memory.get("offset", 0)), min(int(memory.get("length", 64)), 1024)
            space = memory.get("space", "memory")
            if space not in ("memory", "eeprom"):
                raise ValueError(f"unknown memory space: {space!r}")
            if space == "eeprom" and not core.get("eeprom"):
                raise ValueError(f"{memory.get('ref')}: its EEPROM is not shown")
            out["memory"] = {"offset": offset, "hex": bytes(core[space][offset:offset + length]).hex()}
        return out

    @tool("Send text to the UART input of a controller in the live run.", ("text",), text=STRING,
          terminal={**STRING, "description": "reference of the virtual terminal; not needed with one controller"})
    def live_send(self, text, terminal=None):
        refused = self._running().send_uart(terminal, text.encode("latin-1", "replace"))
        if refused:
            raise ValueError(refused)
        return {"sent": len(text), "note": "the controller receives it during the next live_step"}

    @tool("End the live run.")
    def live_stop(self):
        live = self._running()
        time_s = live.time
        self.close()
        return {"stopped_at_s": time_s}

    # ------------------------------------------------------------ reference results
    @tool("Run an analysis and store its results in the project as the reference for later checks. The project is saved.",
          analysis={**OBJECT, "description": "{\"type\": \"tran\"|\"live\"|\"op\"|\"ac\"|\"dc\", ...settings}; "
                                             "default: the stored one, or chosen by the circuit"},
          signals=_SIGNALS, tolerance={**OBJECT, "description": "rel, abs_v, abs_a, time_s, abs_db, abs_deg"},
          registers=STRINGS)
    def reference_save(self, analysis=None, signals=None, tolerance=None, registers=None):
        self._sheets()
        old = self.reference or {}
        if registers is None:
            registers = [f"{r}.{n}" for r, names in old.get("digital", {}).get("registers", {}).items() for n in names]
        self.reference = refs.make(self._flat(), self._folder(), analysis or old.get("analysis"),
                                   signals or [s["name"] for s in old.get("signals", [])] or None,
                                   {**old.get("tolerance", {}), **(tolerance or {})}, registers=registers)
        self._write(self.path)
        return {"analysis": self.reference["analysis"], "tolerance": self.reference["tolerance"],
                "signals": [s["name"] for s in self.reference["signals"]], "digital": self.reference.get("digital")}

    @tool("Run the circuit as it is now (also unsaved edits) and compare with the stored reference results.")
    def reference_check(self):
        self._sheets()
        if not self.reference:
            raise ValueError("this project has no reference results; use reference_save")
        return refs.check(self._flat(), self.reference, self._folder())


__all__ = ["Tools", "UnknownTool"]
