"""Clean-room MicroPython / Python-on-Chip MCU runtime (`PYBOARD`) for PyVSM.

Executes real user Python controller scripts on every simulation step with direct
GPIO (D0..D7), analog ADC readback (ADC0..ADC1), PWM duty output, and UART TX/RX,
coupled seamlessly to ngspice with zero external toolchain required.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


DEFAULT_PYBOARD_SCRIPT = (
    "# Runs every simulation step: read adc['ADC0'], set pins['D0'] = 1 or 0\n"
    "pins['D0'] = 1 if int(t_s * 20) % 2 == 0 else 0\n"
    "pins['D1'] = 1 if adc.get('ADC0', 0.0) > 2.5 else 0\n"
)

_SAFE_BUILTINS = {
    "abs": abs, "all": all, "any": any, "bin": bin, "bool": bool, "chr": chr,
    "dict": dict, "enumerate": enumerate, "float": float, "hex": hex, "int": int,
    "len": len, "list": list, "max": max, "min": min, "ord": ord, "pow": pow,
    "range": range, "round": round, "set": set, "sorted": sorted, "str": str,
    "sum": sum, "tuple": tuple, "zip": zip, "True": True, "False": False, "None": None,
}


@dataclass
class PyBoardCore:
    """Python script as a controller on real schematic GPIO/UART nets.

    The reduced set of builtins is a convenience, not a security boundary: a script can do anything
    the program can. The window asks before it runs scripts of a project opened from a file.
    """

    script: str = DEFAULT_PYBOARD_SCRIPT
    v_high: float = 3.3
    pins: dict[str, int] = field(default_factory=lambda: {f"D{i}": 0 for i in range(8)})
    state: dict = field(default_factory=dict)
    uart_tx: bytearray = field(default_factory=bytearray)
    uart_rx: bytearray = field(default_factory=bytearray)
    step_count: int = 0
    last_error: str = ""
    _compiled: tuple | None = None

    def reset(self) -> None:
        self.pins = {f"D{i}": 0 for i in range(8)}
        self.state.clear()
        self.uart_tx.clear()
        self.uart_rx.clear()
        self.step_count = 0
        self.last_error = ""

    def step(self, t_s: float, adc: dict[str, float] | None = None,
             digital_in: dict[str, int] | None = None) -> dict[str, float]:
        """Run user script for instant `t_s` and return pin voltages for D0..D7."""
        adc_map = dict(adc or {})
        din_map = dict(digital_in or {})
        tx_buf = self.uart_tx

        def uart_write(msg: str | bytes) -> None:
            data = msg.encode("utf-8") if isinstance(msg, str) else bytes(msg)
            tx_buf.extend(data)

        def uart_read() -> bytes:
            data = bytes(self.uart_rx)
            self.uart_rx.clear()
            return data

        env = {
            "__builtins__": _SAFE_BUILTINS,
            "math": math,
            "t_s": float(t_s),
            "step": self.step_count,
            "pins": self.pins,
            "adc": adc_map,
            "din": din_map,
            "state": self.state,
            "uart_write": uart_write,
            "uart_read": uart_read,
        }
        try:
            if self._compiled is None or self._compiled[0] != self.script:
                self._compiled = (self.script, compile(self.script, "<pyboard>", "exec"))
            exec(self._compiled[1], env, env)
            self.last_error = ""
        except Exception as exc:
            self.last_error = str(exc)
        self.step_count += 1
        return {k: (self.v_high if self.pins.get(k, 0) else 0.0) for k in self.pins}
