"""Open clean-room VSM Plugin SDK replacing proprietary C++ DLL model factories.

Provides the four canonical VSM simulation model contracts:
- DigitalModelPlugin (event-driven digital / bus / MCU / sensor models)
- SpiceModelPlugin   (analog SPICE .model / .subckt emitters)
- MixedModelPlugin   (coupled analog + digital models such as ADCs / MCUs)
- ActiveModelPlugin  (interactive / animated schematic components)

Plus `PluginRegistry` with dynamic folder discovery (`load_directory`) so users and
community contributors can add unlimited third-party IC models in pure Python.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import importlib.util
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PluginMetadata:
    part_id: str
    category: str
    model_type: str        # "digital" | "spice" | "mixed" | "active"
    pins: tuple[str, ...]
    description: str = ""
    version: str = "1.0.0"
    aliases: tuple[str, ...] = ()


class VSMModelPlugin(ABC):
    metadata: PluginMetadata

    def initialize(self, params: dict[str, Any]) -> None:
        self.params = dict(params)

    def reset(self) -> None:
        pass


class DigitalModelPlugin(VSMModelPlugin):
    """Event-driven digital / bus / MCU / peripheral model."""

    @abstractmethod
    def step(self, time_s: float, pin_inputs: dict[str, int]) -> dict[str, int]:
        ...


class SpiceModelPlugin(VSMModelPlugin):
    """Analog SPICE netlist card / subcircuit emitter."""

    @abstractmethod
    def emit_spice(self, ref: str, pin_nodes: dict[str, str], params: dict[str, Any]) -> list[str]:
        ...


class MixedModelPlugin(VSMModelPlugin):
    """Mixed analog + digital model (e.g. ADC/DAC/MCU with analog pins)."""

    @abstractmethod
    def step_mixed(self, time_s: float, analog_in: dict[str, float],
                   digital_in: dict[str, int]) -> tuple[dict[str, float], dict[str, int]]:
        ...


class ActiveModelPlugin(VSMModelPlugin):
    """Interactive schematic model exposing live visual state and user clicks."""

    @abstractmethod
    def visual_state(self, volts: dict[str, float], currents: dict[str, float]) -> dict[str, Any]:
        ...

    def on_click(self, local_x: float, local_y: float) -> dict[str, Any]:
        return {}


@dataclass
class PluginRegistry:
    """Central registry for built-in and user-supplied VSM model plugins."""

    _plugins: dict[str, type[VSMModelPlugin]] = field(default_factory=dict)

    def register(self, cls: type[VSMModelPlugin]) -> None:
        meta = getattr(cls, "metadata", None)
        if not isinstance(meta, PluginMetadata):
            raise TypeError(f"{cls!r} must define a PluginMetadata `metadata` attribute")
        self._plugins[meta.part_id.upper()] = cls
        for alias in meta.aliases:
            self._plugins[alias.upper()] = cls

    def create(self, part_id: str, params: dict[str, Any] | None = None) -> VSMModelPlugin:
        key = part_id.strip().upper()
        if key not in self._plugins:
            raise KeyError(f"no VSM plugin registered for {part_id!r}")
        inst = self._plugins[key]()
        inst.initialize(params or {})
        return inst

    def list_parts(self) -> list[str]:
        return sorted(self._plugins)

    def load_directory(self, folder: str | Path) -> list[str]:
        """Dynamically load every `*.py` plugin module in `folder` exposing `register_plugins(registry)`."""
        loaded: list[str] = []
        root = Path(folder)
        if not root.is_dir():
            return loaded
        for py in sorted(root.glob("*.py")):
            if py.name.startswith("_"):
                continue
            spec = importlib.util.spec_from_file_location(f"pyvsm_user_plugin_{py.stem}", py)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            hook = getattr(mod, "register_plugins", None)
            if callable(hook):
                before = set(self._plugins)
                hook(self)
                loaded.extend(sorted(set(self._plugins) - before))
        return loaded
