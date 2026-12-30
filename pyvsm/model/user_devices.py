"""Devices and symbols that the user has drawn. No Qt.

A device is a JSON object: its drawing, its pins and its model. A placed part keeps the key of its definition,
which is made from the content: a definition never changes under a part, and a project from another computer
cannot replace a device of the same name. Projects carry the definitions of their parts with them."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any

from .drawing import PIN_TYPES, clean_shape, clean_shapes, mirrored, moved, rotated
from .types import ComponentInstance, ComponentKind as K, Pin

FORMAT = "pyvsm-device"
SUFFIX = ".pyvsmdev"
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_SPICE = 400_000
MAX_PINS = 1024
_SUBCKT_NAME = re.compile(r"[A-Za-z0-9_.+$#-]{1,64}")
_PREFIX = re.compile(r"[A-Za-z][A-Za-z_]{0,7}")
# Their parameters are program code or name the part itself, or the program finds them by their kind alone.
_NOT_A_BASE = (K.PYBOARD, K.SPICE_SUBCKT, K.GND, K.NET_LABEL, K.POWER_RAIL)
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}

_known: dict[str, dict] = {}


def data_dir() -> Path:
    """The folder of this program in the user's data; PYVSM_USER_DATA replaces it."""
    if os.environ.get("PYVSM_USER_DATA"):
        return Path(os.environ["PYVSM_USER_DATA"])
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "PyVSM"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/PyVSM"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "pyvsm"


def library_dir() -> Path:
    return data_dir() / "devices"


# ------------------------------------------------------------------ definitions
def base_kinds() -> list[K]:
    from .catalog import SPECS
    return [k for k in SPECS if k not in _NOT_A_BASE]


def kind_of(definition: dict) -> K:
    model = definition["model"]
    return K(model["kind"]) if model["type"] == "kind" else K.SPICE_SUBCKT


def pin_keys(pins: list[dict]) -> list[str]:
    """What each pin is called in the circuit: its name, with the number added where the name is not enough."""
    names = [p["name"] or p["number"] for p in pins]
    keys: list[str] = []
    for index, (pin, name) in enumerate(zip(pins, names)):
        key = name if names.count(name) == 1 else f"{name}_{pin['number'] or index + 1}"
        while not key or key in keys:
            key = f"{key}_{index + 1}"
        keys.append(key)
    return keys


def _text(value: Any, limit: int = 120) -> str:
    text = str(value or "").strip()
    if len(text) > limit or any(ord(c) < 32 for c in text):
        raise ValueError("device: a text field is too long or has control characters")
    return text


def _clean_pin(pin: Any) -> dict:
    if not isinstance(pin, dict):
        raise ValueError("device: damaged pin")
    made = clean_shape({**pin, "type": "pin", "pts": [pin.get("at", pin.get("pts", [[0, 0]])[0])]})
    at = made.pop("pts")[0]
    del made["type"]
    made.pop("id", None)
    made.pop("front", None)
    made.pop("device", None)
    if not made["name"] and not made["number"]:
        raise ValueError("device: every pin needs a name or a number")
    if made["etype"] not in PIN_TYPES:
        raise ValueError("device: unknown electrical type")
    return {**made, "at": at}


def _clean_model(model: Any, pins: list[dict]) -> dict:
    from .catalog import SPECS, check_together, pins_of as pins_of_part, validate_param
    if not isinstance(model, dict) or model.get("type") not in ("none", "spice", "kind", "symbol"):
        raise ValueError("device: unknown kind of model")
    kind = model["type"]
    keys = pin_keys(pins)
    if kind == "symbol":
        if pins:
            raise ValueError("a symbol has no pins; make a device instead")
        return {"type": kind}
    if not pins:
        raise ValueError("device: place at least one pin")
    if kind == "none":
        return {"type": kind}
    if kind == "spice":
        name, text = str(model.get("subckt", "")), str(model.get("text", "")).replace("\r\n", "\n").strip()
        if not _SUBCKT_NAME.fullmatch(name):
            raise ValueError("device: the name of the subcircuit has letters, digits and _ . + - $ # only")
        if not text or len(text) > MAX_SPICE:
            raise ValueError("device: the SPICE text is empty or too long")
        header = next((s for s in subcircuits(text) if s[0].lower() == name.lower()), None)
        if header is None:
            raise ValueError(f"device: the SPICE text has no .subckt {name}")
        ports = [str(p) for p in model.get("ports", [])]
        if len(ports) != len(header[1]):
            raise ValueError(f"device: {name} has {len(header[1])} connections; give a pin (or none) for each")
        unknown = [p for p in ports if p and p not in keys]
        if unknown:
            raise ValueError(f"device: no pin {unknown[0]!r}")
        return {"type": kind, "subckt": name, "text": text, "ports": ports}
    try:
        base = K(model.get("kind"))
    except ValueError:
        raise ValueError("device: unknown base part") from None
    if base not in base_kinds():
        raise ValueError(f"device: a {base.value} cannot be the model of a device")
    mapping = {str(a): str(b) for a, b in dict(model.get("map", {})).items()}
    chosen = model.get("params") if isinstance(model.get("params"), dict) else {}
    needed = [p.name for p in pins_of_part(base, {key: str(value) for key, value in chosen.items() if key in ("device", "part")})]
    missing = [name for name in needed if mapping.get(name) not in keys]
    if missing or set(mapping) - set(needed) or len(set(mapping.values())) != len(mapping):
        raise ValueError(f"device: give each connection of the {base.value} its own pin ({', '.join(missing or needed)})")
    free = [key for key in keys if key not in mapping.values() and key in needed]
    if free:
        raise ValueError(f"device: rename the unused pin {free[0]!r}; the {base.value} has a connection of that name")
    specs = {s.name: s for s in SPECS[base].params if s.kind != "file"}     # a device file names no files
    params = {}
    for name, value in dict(model.get("params", {})).items():
        if name not in specs:
            raise ValueError(f"device: {base.value} has no value {name!r} that a device may set")
        if isinstance(value, str) and any(ord(c) < 32 for c in value):
            raise ValueError(f"device: {name} has control characters")
        params[name] = validate_param(specs[name], value)
    check_together(base, {**{name: spec.default for name, spec in specs.items()}, **params})
    return {"type": kind, "kind": base.value, "map": mapping, "params": params}


def clean_definition(data: Any) -> dict:
    """A checked copy of a definition, or ValueError, whatever the file held."""
    try:
        return _cleaned(data)
    except (TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError(f"device: damaged definition ({exc})") from None


def _cleaned(data: Any) -> dict:
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("this is not a PyVSM device")
    if data.get("version", 1) != 1:
        raise ValueError("this device was made by a newer version of PyVSM")
    name = _text(data.get("name"), 64)
    if not name:
        raise ValueError("device: give it a name")
    prefix = _text(data.get("prefix") or "U", 8)
    if not _PREFIX.fullmatch(prefix):
        raise ValueError("device: the reference prefix is 1 to 8 letters")
    pins = data.get("pins", [])
    if not isinstance(pins, list) or len(pins) > MAX_PINS:
        raise ValueError(f"device: at most {MAX_PINS} pins")
    pins = [_clean_pin(p) for p in pins]
    if len({tuple(p["at"]) for p in pins}) != len(pins):
        raise ValueError("device: two pins end on the same point")
    numbers = [p["number"] for p in pins if p["number"]]
    if len(set(numbers)) != len(numbers):
        raise ValueError("device: two pins have the same number")
    shapes = clean_shapes(data.get("shapes", []))
    if any(s["type"] == "pin" for s in shapes):
        raise ValueError("device: pins belong into the list of pins")
    return {"format": FORMAT, "version": 1, "name": name, "prefix": prefix, "value": _text(data.get("value")),
            "package": _text(data.get("package")), "shapes": [{k: v for k, v in s.items() if k != "id"} for s in shapes],
            "pins": pins, "model": _clean_model(data.get("model"), pins)}


def key_of(definition: dict) -> str:
    digest = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:16]
    return f"{re.sub(r'[^A-Za-z0-9]+', '_', definition['name'])[:32]}-{digest}"


def register(data: Any) -> str:
    definition = clean_definition(data)
    key = key_of(definition)
    _known.setdefault(key, definition)
    return key


def definition(key: str) -> dict:
    try:
        return _known[key]
    except KeyError:
        raise ValueError(f"the definition of the device {key!r} is missing") from None


def is_current(key: str, data: Any) -> bool:
    """Whether `data` is the registered definition under `key`; spares checking it again at every undo."""
    known = _known.get(key)
    return known is not None and (known is data or known == data)


def pins_of(key: str) -> tuple[Pin, ...]:
    made = definition(key)
    keys = pin_keys(made["pins"])
    if made["model"]["type"] == "kind":
        base = {device: name for name, device in made["model"]["map"].items()}
        keys = [base.get(k, k) for k in keys]
    return tuple(Pin(name, (p["at"][0], p["at"][1])) for name, p in zip(keys, made["pins"]))


def default_params(key: str) -> dict[str, Any]:
    """Values that a new part of this device starts with, on top of those of its kind."""
    model = definition(key)["model"]
    if model["type"] == "spice":
        return {"subckt_name": model["subckt"], "definition": model["text"], "lib_file": ""}
    if model["type"] == "none":
        return {"subckt_name": "NONE", "definition": "* no simulation model", "lib_file": ""}
    return dict(model["params"])


def unsafe_lines(made: dict) -> list[str]:
    """Lines of the SPICE model that could do more than describe a circuit."""
    from ..engine.foreign_code import unsafe_deck_lines
    return unsafe_deck_lines(made["model"].get("text", ""))


def netlist_lines(comp: ComponentInstance, params: dict, node, emitted: dict[str, str]) -> list[str]:
    """Lines of a part with a drawn symbol and a subcircuit. `emitted` holds the subcircuits already in the deck."""
    model = definition(comp.device)["model"]
    if model["type"] != "spice":
        return []
    name = str(params["subckt_name"]).strip()
    text = str(params["definition"]).replace("\\n", "\n")
    lines = []
    if emitted.get(name.lower()) is None:
        emitted[name.lower()] = text
        lines.append(text)
    elif emitted[name.lower()] != text:
        raise ValueError(f"{comp.ref}: two different subcircuits are both called {name}; rename one of them")
    keys = [p.name for p in comp.pins]
    nodes = [node(port) if port in keys else f"{comp.ref}_nc{index}" for index, port in enumerate(model["ports"], 1)]
    lines.append(f"X{comp.ref} {' '.join(nodes)} {name}")
    return lines


# ------------------------------------------------------------------ making and taking apart
def make_definition(name: str, shapes: list[dict], model: dict, prefix: str = "U", value: str = "",
                    package: str = "") -> dict:
    """A definition from shapes on a sheet, pins included; its origin is the middle of the pins."""
    pins = [s for s in shapes if s["type"] == "pin"]
    drawn = [s for s in shapes if s["type"] != "pin"]
    from .drawing import centre
    ox, oy = (round(v) for v in centre(pins or drawn))
    return clean_definition({
        "format": FORMAT, "version": 1, "name": name, "prefix": prefix, "value": value, "package": package,
        "shapes": [{k: v for k, v in moved(s, -ox, -oy).items() if k != "id"} for s in drawn],
        "pins": [{**p, "at": [p["pts"][0][0] - ox, p["pts"][0][1] - oy]} for p in pins], "model": model})


def shapes_of(made: dict, key: str = "") -> list[dict]:
    """Drawing and pins of a definition as shapes of a sheet, around the point 0, 0."""
    pins = []
    for pin in made["pins"]:
        shape = {k: v for k, v in pin.items() if k != "at"}
        pins.append(clean_shape({**shape, "type": "pin", "pts": [pin["at"]], **({"device": key} if key else {})}))
    return [*(dict(s) for s in made["shapes"]), *pins]


def decomposed(comp: ComponentInstance) -> list[dict]:
    """A placed part as shapes, turned, mirrored and at the place of the part."""
    shapes = shapes_of(definition(comp.device), comp.device)
    if comp.mirror_x:
        shapes = [mirrored(s, "x", (0, 0)) for s in shapes]
    if comp.mirror_y:
        shapes = [mirrored(s, "y", (0, 0)) for s in shapes]
    for _turn in range(comp.rotation_deg // 90 % 4):
        shapes = [rotated(s, (0, 0)) for s in shapes]
    return [moved(s, *comp.grid_pos) for s in shapes]


def subcircuits(text: str) -> list[tuple[str, list[str]]]:
    """Name and connections of every .subckt of a SPICE text."""
    joined: list[str] = []
    for line in text.splitlines():
        line = re.split(r";|\s\$\s|//", line.strip())[0].strip()
        if line.startswith("+") and joined:
            joined[-1] += " " + line[1:]
        elif line and not line.startswith("*"):
            joined.append(line)
    found = []
    for line in joined:
        words = line.split()
        if words[0].lower() != ".subckt" or len(words) < 2:
            continue
        ports = []
        for word in words[2:]:
            if "=" in word or word.lower().rstrip(":") in ("params", "optional"):
                break
            ports.append(word)
        found.append((words[1], ports))
    return found


def box_symbol(names: list[str], title: str = "") -> list[dict]:
    """A box with the pins on its left and right side, the usual first symbol of a subcircuit."""
    left = (len(names) + 1) // 2
    rows = max(left, len(names) - left, 1)
    width = max(3, math.ceil(max((len(n) for n in names), default=1) * 0.45) + 1, math.ceil(len(title) * 0.22) + 1)
    top = -rows
    style = {"width": 2, "color": "", "dash": "solid"}
    shapes = [{"type": "box", "pts": [[-width, top - 1], [width, top + 2 * rows - 1]], "fill": "sheet", **style}]
    for index, name in enumerate(names):
        side, row = (0, index) if index < left else (1, len(names) - 1 - index)     # numbered round the box
        shapes.append({"type": "pin", "pts": [[(-width - 2) if side == 0 else width + 2, top + 2 * row]], "name": name,
                       "number": str(index + 1), "dir": 180 if side == 0 else 0, "length": 2})
    if title:
        shapes.append({"type": "text", "pts": [[0, top - 2]], "text": title, "align": "center", "bold": True,
                       "size": 9, "fill": "", **style})
    return clean_shapes(shapes)


def from_subcircuit(text: str, name: str = "", title: str = "") -> dict:
    """The proposal for a .subckt: a box with one pin per connection."""
    found = subcircuits(text)
    header = next((s for s in found if s[0].lower() == name.lower()), found[0] if found and not name else None)
    if header is None:
        raise ValueError("no .subckt line in this file" if not name else f"no .subckt {name} in this file")
    name, ports = header
    if not ports:
        raise ValueError(f"{name} has no connections")
    title = (title or name)[:64]
    shapes = box_symbol(ports, title)
    keys = pin_keys([s for s in shapes if s["type"] == "pin"])
    return make_definition(title, shapes, {"type": "spice", "subckt": name, "text": text, "ports": keys})


# ------------------------------------------------------------------ the library on disk
def file_name(name: str) -> str:
    """A file name inside the library folder, whatever the device is called."""
    safe = re.sub(r"[^A-Za-z0-9 _+()-]", "_", name).strip(" ")[:64] or "device"
    if safe.lower() in _RESERVED:
        safe += "_"
    if safe != name:
        safe += "-" + hashlib.sha256(name.lower().encode()).hexdigest()[:6]
    return safe + SUFFIX


def read_file(path: str | Path) -> dict:
    path = Path(path)
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name}: a device file has {MAX_FILE_BYTES // 1024 // 1024} MB at most")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f"{path.name} is not a device file") from None
    return clean_definition(data)


def write_file(made: dict, path: str | Path) -> Path:
    path = Path(path)
    path.write_text(json.dumps(clean_definition(made), indent=1), encoding="utf-8")
    return path


def library() -> dict[str, dict]:
    """Devices and symbols of the user by name. A damaged file is left alone and left out."""
    found: dict[str, dict] = {}
    folder = library_dir()
    for path in sorted(folder.glob("*" + SUFFIX)) if folder.is_dir() else ():
        try:
            made = read_file(path)
        except (OSError, ValueError):
            continue
        found[made["name"]] = made
    return dict(sorted(found.items(), key=lambda item: item[0].lower()))


def in_library(name: str) -> dict | None:
    """The device that `save_to_library` would replace: case makes no difference, as in file names on Windows."""
    return next((made for other, made in library().items() if other.lower() == name.lower()), None)


def save_to_library(made: dict) -> str:
    """Store it under its name, replacing an earlier one of that name, and return its key."""
    made = clean_definition(made)
    remove_from_library(made["name"])
    library_dir().mkdir(parents=True, exist_ok=True)
    write_file(made, library_dir() / file_name(made["name"]))
    return register(made)


def remove_from_library(name: str) -> None:
    folder = library_dir()
    for path in folder.glob("*" + SUFFIX) if folder.is_dir() else ():
        try:
            if read_file(path)["name"].lower() == name.lower():
                path.unlink()
        except (OSError, ValueError):
            continue


__all__ = ["FORMAT", "SUFFIX", "base_kinds", "box_symbol", "clean_definition", "data_dir", "decomposed",
           "default_params", "definition", "from_subcircuit", "in_library", "kind_of", "library", "library_dir",
           "make_definition", "netlist_lines", "pin_keys", "pins_of", "read_file", "register", "remove_from_library",
           "save_to_library", "shapes_of", "subcircuits", "unsafe_lines", "write_file"]
