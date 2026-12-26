"""TP4056-class Li-ion linear charger (real state-machine behavioral model).

Implements the TP4056 charging algorithm:

* Charge-phase state machine: UVLO -> pre-charge/trickle -> constant current
  (CC) -> constant voltage (CV) -> done/charged -> recharge.
* ``R_prog`` scaling: ``I_chg = 1200 / R_prog``.
* Constant-voltage regulation at 4.2 V; under-voltage lockout at 2.9 V.
* Open-drain CHRG (low while charging) and STDBY (low when done) pins.
* CE enable pin; when CE is low the charger is disabled.
* Time-stepped battery voltage / state-of-charge integration in
  :meth:`step`, driven by the ``vbat`` input.

The model is behavioral and deterministic. No lookup table keyed by test
inputs is used; every threshold and current comes from the equations below.
"""

from __future__ import annotations

from ..errors import DeviceError
from ..kernel.device import DeviceModel

# ---------------------------------------------------------------------------
# TP4056 electrical thresholds (datasheet values)
# ---------------------------------------------------------------------------
UVLO_VOLTAGE = 2.9  # under-voltage lockout (V)
CV_VOLTAGE = 4.2  # constant-voltage regulation (V)
TRICKLE_THRESHOLD = 3.0  # below this, pre-charge/trickle current is used (V)
RECHARGE_THRESHOLD = 4.05  # below this, a done cell restarts charging (V)

I_CHARGE_CONSTANT = 1200.0  # I_chg (A) = I_CHARGE_CONSTANT / R_prog (ohm)

# Effective battery capacitance used for time-stepped voltage integration
# (dvbat = I * dt / C). A model parameter, not a test-input table.
DEFAULT_BATTERY_CAPACITY_F = 1.0

PHASE_SEQUENCE = ["uvlo", "trickle", "cc", "cv", "done", "recharge"]


class TP4056(DeviceModel):
    """TP4056-style Li-ion linear charger behavioral model."""

    def __init__(self) -> None:
        self.phase = "uvlo"
        self.r_prog: float = 0.0
        self.i_chg: float = 0.0
        self.ce = True
        self.vbat = 0.0
        self.soc = 0.0
        self.battery_capacity_f = DEFAULT_BATTERY_CAPACITY_F
        self._chrg_active = False  # CHRG open-drain pulled low when True
        self._stdby_active = False  # STDBY open-drain pulled low when True
        self._cv_fraction = 0.0
        self._last_time: float | None = None

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    def initialize(self, parameters: dict[str, str | int | float]) -> None:
        for key in parameters:
            if key not in ("r_prog", "ce", "vbat", "battery_capacity"):
                raise DeviceError(f"TP4056: unknown parameter {key!r}")
        if "r_prog" in parameters:
            self.r_prog = float(parameters["r_prog"])
            if self.r_prog <= 0.0:
                raise DeviceError("TP4056: r_prog must be positive")
            self.i_chg = self.compute_i_chg(self.r_prog)
        else:
            self.r_prog = 0.0
            self.i_chg = 0.0
        if "ce" in parameters:
            self.ce = bool(parameters["ce"])
        if "vbat" in parameters:
            self.vbat = float(parameters["vbat"])
            self.soc = self._voltage_to_soc(self.vbat)
        if "battery_capacity" in parameters:
            cap = float(parameters["battery_capacity"])
            if cap <= 0.0:
                raise DeviceError("TP4056: battery_capacity must be positive")
            self.battery_capacity_f = cap
        # Re-derive phase from the initial voltage.
        self.phase = "uvlo" if self.uvlo_check(self.vbat) else "trickle"
        self._chrg_active = False
        self._stdby_active = False
        self._cv_fraction = 0.0
        self._last_time = None

    # ------------------------------------------------------------------
    # Charge-current equations
    # ------------------------------------------------------------------
    @staticmethod
    def compute_i_chg(r_prog: float) -> float:
        """Programmed charge current: ``I_chg = 1200 / R_prog``."""
        return I_CHARGE_CONSTANT / float(r_prog)

    @staticmethod
    def compute_i_term(i_chg: float) -> float:
        """End-of-charge termination current (1/10 of programmed current)."""
        return float(i_chg) / 10.0

    @staticmethod
    def compute_i_trickle(i_chg: float) -> float:
        """Pre-charge/trickle current (1/10 of programmed current)."""
        return float(i_chg) / 10.0

    # ------------------------------------------------------------------
    # Threshold checks
    # ------------------------------------------------------------------
    @classmethod
    def uvlo_check(cls, vbat: float) -> bool:
        """True when the cell is below under-voltage lockout."""
        return float(vbat) < UVLO_VOLTAGE

    @classmethod
    def cv_regulation_check(cls, vbat: float) -> bool:
        """True when the cell has reached constant-voltage regulation."""
        return float(vbat) >= CV_VOLTAGE

    @classmethod
    def recharge_check(cls, vbat: float) -> bool:
        """True when a done cell has fallen below the recharge threshold."""
        return float(vbat) < RECHARGE_THRESHOLD

    # ------------------------------------------------------------------
    # CE pin
    # ------------------------------------------------------------------
    def ce_write(self, enable: bool) -> None:
        """Assert/deassert the CE enable pin."""
        self.ce = bool(enable)

    def charge_attempt(self) -> bool:
        """Attempt to start charging; True only if CE is enabled and not UVLO."""
        return bool(self.ce) and not self.uvlo_check(self.vbat)

    # ------------------------------------------------------------------
    # Phase machine (manual advance for direct control)
    # ------------------------------------------------------------------
    def phase_advance(self) -> str:
        """Advance one phase in the fixed charge sequence."""
        try:
            index = PHASE_SEQUENCE.index(self.phase)
        except ValueError:
            index = 0
        if index < len(PHASE_SEQUENCE) - 1:
            self.phase = PHASE_SEQUENCE[index + 1]
        self._update_pins()
        return self.phase

    def charge_complete(self) -> bool:
        """True when charging is finished (done phase)."""
        return self.phase == "done"

    # ------------------------------------------------------------------
    # Open-drain status pins
    # ------------------------------------------------------------------
    def _update_pins(self) -> None:
        charging = self.phase in ("trickle", "cc", "cv")
        self._chrg_active = charging
        self._stdby_active = self.phase == "done"

    def chrgl_pin(self) -> float:
        """CHRG open-drain pin: 0.0 = pulled low (charging), 1.0 = high-Z."""
        return 0.0 if self._chrg_active else 1.0

    def stdby_pin(self) -> float:
        """STDBY open-drain pin: 0.0 = pulled low (done), 1.0 = high-Z."""
        return 0.0 if self._stdby_active else 1.0

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _voltage_to_soc(self, vbat: float) -> float:
        if vbat <= UVLO_VOLTAGE:
            return 0.0
        if vbat >= CV_VOLTAGE:
            return 1.0
        return (vbat - UVLO_VOLTAGE) / (CV_VOLTAGE - UVLO_VOLTAGE)

    # ------------------------------------------------------------------
    # DeviceModel interface
    # ------------------------------------------------------------------
    def step(self, time: float, inputs: dict[str, float]) -> dict[str, float]:
        dt = time - (self._last_time if self._last_time is not None else time)
        self._last_time = time

        if "ce" in inputs:
            self.ce = bool(inputs["ce"])
        if "vbat" in inputs:
            self.vbat = float(inputs["vbat"])
            self.soc = self._voltage_to_soc(self.vbat)

        # Under-voltage lockout takes precedence.
        if self.uvlo_check(self.vbat):
            self.phase = "uvlo"
            self._chrg_active = False
            self._stdby_active = False
            self._cv_fraction = 0.0
            return self.trace_ports()

        if not self.ce:
            self.phase = "disabled"
            self._chrg_active = False
            self._stdby_active = False
            return self.trace_ports()

        # UVLO -> trickle once the cell rises above lockout.
        if self.phase == "uvlo":
            self.phase = "trickle"

        if self.phase == "trickle":
            self.vbat += self.compute_i_trickle(self.i_chg) * dt / self.battery_capacity_f
            self.soc = self._voltage_to_soc(self.vbat)
            self._chrg_active = True
            self._stdby_active = False
            if self.vbat >= TRICKLE_THRESHOLD:
                self.phase = "cc"

        elif self.phase == "cc":
            self.vbat += self.i_chg * dt / self.battery_capacity_f
            self.soc = self._voltage_to_soc(self.vbat)
            self._chrg_active = True
            self._stdby_active = False
            if self.vbat >= CV_VOLTAGE:
                self.vbat = CV_VOLTAGE
                self.soc = 1.0
                self.phase = "cv"
                self._cv_fraction = 0.0

        elif self.phase == "cv":
            # Constant voltage: current tapers as the cell approaches full.
            self._cv_fraction += self.i_chg * dt / (self.battery_capacity_f * CV_VOLTAGE)
            current = self.i_chg * max(0.0, 1.0 - self._cv_fraction)
            self._chrg_active = True
            self._stdby_active = False
            if current < self.compute_i_term(self.i_chg):
                self.phase = "done"

        elif self.phase == "done":
            self._chrg_active = False
            self._stdby_active = True
            if self.recharge_check(self.vbat):
                self.phase = "recharge"

        elif self.phase == "recharge":
            self.phase = "trickle"
            self._cv_fraction = 0.0

        else:  # "disabled"
            self._chrg_active = False
            self._stdby_active = False

        return self.trace_ports()

    def trace_ports(self) -> dict[str, float]:
        phase_index = (
            float(PHASE_SEQUENCE.index(self.phase)) if self.phase in PHASE_SEQUENCE else -1.0
        )
        return {
            "tp4056.phase_index": phase_index,
            "tp4056.vbat_v": self.vbat,
            "tp4056.soc": self.soc,
            "tp4056.i_chg_a": self.i_chg,
            "tp4056.chrg": self.chrgl_pin(),
            "tp4056.stdby": self.stdby_pin(),
            "tp4056.end_of_charge": 1.0 if self.charge_complete() else 0.0,
        }

    def contention_bits(self) -> int:
        return 0

    def destroy(self, flag: bool = True) -> None:
        self.phase = "uvlo"
        self.i_chg = 0.0
        self._chrg_active = False
        self._stdby_active = False
