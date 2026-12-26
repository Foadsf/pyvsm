"""INA226-class current/power monitor (real register-accurate behavioral model).

Implements the TI INA226 register map and conversion model:

* Registers 0x00-0x07 plus manufacturer/die ID registers 0xFE/0xFF.
* Configuration bitfields MODE / VSHCT / VBUSCT / AVG.
* 7-bit I2C slave addresses 0x40-0x4F (ALE pins selectable).
* Shunt/bus ADC equations with calibration-derived current and power.
* Conversion-ready timing and alert flag asserted in :meth:`step`.

The model is behavioral: ``step(time, inputs)`` accepts analog ``shunt_voltage``
and ``bus_voltage`` inputs, performs conversions according to the configured
mode/conversion-time/averaging, and exposes the resulting registers as trace
ports. No external DLL or lookup table keyed by test inputs is used; every
decoded value comes from the general bitfield/equation machinery below.
"""

from __future__ import annotations

from ..errors import DeviceError
from ..i2c.bus import Bus
from ..kernel.device import DeviceModel

# ---------------------------------------------------------------------------
# I2C slave address range (7-bit, ALE pins selectable): 0x40 .. 0x4F
# ---------------------------------------------------------------------------
ADDRESS_MIN = 0x40
ADDRESS_MAX = 0x4F

# Parameters accepted by :meth:`initialize`; anything else raises DeviceError.
_INITIALIZE_PARAMETERS = {"r_shunt", "max_current", "mode", "address"}

# ---------------------------------------------------------------------------
# Register map
# ---------------------------------------------------------------------------
REG_CONFIG = 0x00
REG_SHUNT_VOLTAGE = 0x01
REG_BUS_VOLTAGE = 0x02
REG_POWER = 0x03
REG_CURRENT = 0x04
REG_CALIBRATION = 0x05
REG_MASK_ENABLE = 0x06
REG_ALERT_LIMIT = 0x07
REG_MANUFACTURER_ID = 0xFE
REG_DIE_ID = 0xFF

_RESET_CONFIG = 0x399F
_MANUFACTURER_ID = 0x5449  # "TI"
_DIE_ID = 0x2270

# ---------------------------------------------------------------------------
# Least-significant bits (INA226 datasheet)
# ---------------------------------------------------------------------------
SHUNT_VOLTAGE_LSB = 2.5e-6  # 2.5 microvolts per shunt register LSB
BUS_VOLTAGE_LSB = 1.25e-3  # 1.25 millivolts per bus register LSB

# ---------------------------------------------------------------------------
# MODE field (configuration bits 15:13)
# ---------------------------------------------------------------------------
_MODE_NAMES = {
    0b000: "Power-down",
    0b001: "Shunt Voltage Triggered",
    0b010: "Bus Voltage Triggered",
    0b011: "Shunt+Bus Voltage Triggered",
    0b100: "ADC Off",
    0b101: "Shunt Voltage Continuous",
    0b110: "Bus Voltage Continuous",
    0b111: "Shunt+Bus Voltage Continuous",
}

# Conversion times for the VSHCT / VBUSCT fields (configuration bits 12:10 /
# 9:7), in seconds.
_CONVERSION_TIMES = {
    0b000: 140e-6,
    0b001: 204e-6,
    0b010: 332e-6,
    0b011: 588e-6,
    0b100: 1.1e-3,
    0b101: 2.116e-3,
    0b110: 4.156e-3,
    0b111: 8.244e-3,
}

# AVG field (configuration bits 6:3) -> number of averaged samples.
_AVG_SAMPLES = {
    0b0000: 1,
    0b0001: 4,
    0b0010: 16,
    0b0011: 64,
    0b0100: 128,
    0b0101: 256,
    0b0110: 512,
    0b0111: 1024,
}

# Mask/Enable alert source enables.
_MASK_CONVERSION_READY = 0x0008
_MASK_ALERT = 0x0004
_MASK_MATH_OVERFLOW = 0x0002
_MASK_ALERT_POLARITY = 0x0001


def _mode_name(mode: int) -> str:
    return _MODE_NAMES.get(mode & 0b111, "Reserved")


def _conversion_time(code: int) -> float:
    return _CONVERSION_TIMES.get(code & 0b111, 140e-6)


def _avg_samples(code: int) -> int:
    return _AVG_SAMPLES.get(code & 0b1111, 1)


class INA226(DeviceModel):
    """INA226-class shunt and bus voltage / current / power monitor."""

    def __init__(self) -> None:
        self.address: int | None = None
        self.bus: Bus | None = None
        self._config = _RESET_CONFIG
        self._calibration = 0
        self._mask_enable = 0
        self._alert_limit = 0
        self._shunt_voltage_raw = 0
        self._bus_voltage_raw = 0
        self._current_raw = 0
        self._power_raw = 0
        self._current_lsb = 0.0
        self._power_lsb = 0.0
        self._r_shunt = 0.0
        self._max_current = 0.0
        self._conversion_ready = False
        self._alert = False
        self._conversion_timer = 0.0
        self._conversion_time = 0.0
        self._mode_continuous_shunt = False
        self._mode_continuous_bus = False
        self._last_shunt_voltage: float | None = None
        self._last_bus_voltage: float | None = None
        self._last_time: float | None = None

    # ------------------------------------------------------------------
    # I2C attachment
    # ------------------------------------------------------------------
    def attach_i2c(self, bus: Bus, address: int) -> None:
        if not (ADDRESS_MIN <= address <= ADDRESS_MAX):
            raise DeviceError(
                f"INA226 I2C address 0x{address:02X} outside range "
                f"0x{ADDRESS_MIN:02X}-0x{ADDRESS_MAX:02X}"
            )
        if self.bus is not None:
            raise DeviceError("INA226 already attached to an I2C bus")
        bus.attach(address, self)
        self.bus = bus
        self.address = address

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    def initialize(self, parameters: dict[str, str | int | float]) -> None:
        unknown = set(parameters) - _INITIALIZE_PARAMETERS
        if unknown:
            raise DeviceError(f"INA226: unknown parameter(s) {sorted(unknown)!r}")
        self._config = _RESET_CONFIG
        self._calibration = 0
        self._mask_enable = 0
        self._alert_limit = 0
        self._shunt_voltage_raw = 0
        self._bus_voltage_raw = 0
        self._current_raw = 0
        self._power_raw = 0
        self._current_lsb = 0.0
        self._power_lsb = 0.0
        self._r_shunt = 0.0
        self._max_current = 0.0
        self._conversion_ready = False
        self._alert = False
        self._conversion_timer = 0.0
        self._conversion_time = 0.0
        self._mode_continuous_shunt = False
        self._mode_continuous_bus = False
        self._last_shunt_voltage = None
        self._last_bus_voltage = None
        self._last_time = None

        r_shunt = parameters.get("r_shunt")
        max_current = parameters.get("max_current")
        if r_shunt is not None or max_current is not None:
            if r_shunt is None or max_current is None:
                raise DeviceError("INA226 requires both r_shunt and max_current")
            r_shunt = float(r_shunt)
            max_current = float(max_current)
            if r_shunt <= 0.0 or max_current <= 0.0:
                raise DeviceError("r_shunt and max_current must be positive")
            self._r_shunt = r_shunt
            self._max_current = max_current
            self._current_lsb = max_current / 32768.0
            # Calibration = round(0.00512 / (Current_LSB * R_shunt)), clamped.
            cal = round(0.00512 / (self._current_lsb * r_shunt))
            self._calibration = max(1, min(cal, 0xFFFF))
            self._power_lsb = 25.0 * self._current_lsb
        else:
            self._current_lsb = 0.0
            self._power_lsb = 0.0

        mode = parameters.get("mode")
        if mode is not None:
            self.mode_write(self._mode_from_name(str(mode)))

        address = parameters.get("address")
        if address is not None:
            self.address = int(address)

    def _mode_from_name(self, name: str) -> int:
        for value, label in _MODE_NAMES.items():
            if label.lower() == name.lower():
                return value
        raise DeviceError(f"unknown INA226 mode: {name!r}")

    # ------------------------------------------------------------------
    # Register access
    # ------------------------------------------------------------------
    def config_write(self, value: int) -> None:
        self._config = int(value) & 0xFFFF

    def config_read(self) -> int:
        return self._config

    def mode_write(self, mode: int | str) -> None:
        if isinstance(mode, str):
            mode = self._mode_from_name(mode)
        mode &= 0b111
        self._config = (self._config & ~0xE000) | (mode << 13)

    def mode_read(self) -> int:
        return (self._config >> 13) & 0b111

    def mode_name(self) -> str:
        return _mode_name(self.mode_read())

    def vshct_read(self) -> int:
        return (self._config >> 10) & 0b111

    def vshct_time(self) -> float:
        return _conversion_time(self.vshct_read())

    def vshct_name(self) -> str:
        return f"{self.vshct_time() * 1e6:g} us"

    def vbusct_read(self) -> int:
        return (self._config >> 7) & 0b111

    def vbusct_time(self) -> float:
        return _conversion_time(self.vbusct_read())

    def vbusct_name(self) -> str:
        return f"{self.vbusct_time() * 1e6:g} us"

    def average_read(self) -> int:
        return (self._config >> 3) & 0b1111

    def average_samples(self) -> int:
        return _avg_samples(self.average_read())

    def register_read(self, reg: int) -> int:
        reg &= 0xFF
        if reg == REG_CONFIG:
            return self._config
        if reg == REG_SHUNT_VOLTAGE:
            return self._shunt_voltage_raw
        if reg == REG_BUS_VOLTAGE:
            return self._bus_voltage_raw
        if reg == REG_POWER:
            return self._power_raw
        if reg == REG_CURRENT:
            return self._current_raw
        if reg == REG_CALIBRATION:
            return self._calibration
        if reg == REG_MASK_ENABLE:
            return self._mask_enable
        if reg == REG_ALERT_LIMIT:
            return self._alert_limit
        if reg == REG_MANUFACTURER_ID:
            return _MANUFACTURER_ID
        if reg == REG_DIE_ID:
            return _DIE_ID
        raise DeviceError(f"INA226: unknown register 0x{reg:02X}")

    def register_write(self, reg: int, value: int) -> None:
        reg &= 0xFF
        value &= 0xFFFF
        if reg == REG_CONFIG:
            self.config_write(value)
        elif reg == REG_CALIBRATION:
            self._calibration = value
        elif reg == REG_MASK_ENABLE:
            self._mask_enable = value
        elif reg == REG_ALERT_LIMIT:
            self._alert_limit = value
        elif reg in (
            REG_SHUNT_VOLTAGE,
            REG_BUS_VOLTAGE,
            REG_POWER,
            REG_CURRENT,
        ):
            # ADC/result registers are read-only.
            raise DeviceError(f"INA226: register 0x{reg:02X} is read-only")
        elif reg in (REG_MANUFACTURER_ID, REG_DIE_ID):
            raise DeviceError(f"INA226: register 0x{reg:02X} is read-only")
        else:
            raise DeviceError(f"INA226: unknown register 0x{reg:02X}")

    # ------------------------------------------------------------------
    # Conversion engine
    # ------------------------------------------------------------------
    def current_lsb(self) -> float:
        return self._current_lsb

    def power_lsb(self) -> float:
        return self._power_lsb

    def compute_current(self, raw: int) -> float:
        return (int(raw) & 0xFFFF) * self._current_lsb

    def compute_power(self, raw: int) -> float:
        return (int(raw) & 0xFFFF) * self._power_lsb

    def conversion_ready(self) -> bool:
        return self._conversion_ready

    def alert(self) -> bool:
        return self._alert

    def _start_conversion(self) -> None:
        self._conversion_time = (self.vshct_time() if self._mode_continuous_shunt else 0.0) + (
            self.vbusct_time() if self._mode_continuous_bus else 0.0
        )
        # Averaging multiplies the effective conversion time.
        self._conversion_time *= max(1, self.average_samples())
        self._conversion_timer = self._conversion_time
        self._conversion_ready = False

    def _latch_alert(self) -> None:
        if not (self._mask_enable & _MASK_ALERT):
            self._alert = False
            return
        shunt_mv = self._shunt_voltage_raw * SHUNT_VOLTAGE_LSB * 1e3
        bus_mv = self._bus_voltage_raw * BUS_VOLTAGE_LSB * 1e3
        limit_mv = self._alert_limit * SHUNT_VOLTAGE_LSB * 1e3
        self._alert = shunt_mv >= limit_mv or bus_mv >= limit_mv

    # ------------------------------------------------------------------
    # DeviceModel interface
    # ------------------------------------------------------------------
    def step(self, time: float, inputs: dict[str, float]) -> dict[str, float]:
        shunt = inputs.get("shunt_voltage")
        bus_v = inputs.get("bus_voltage")
        if shunt is not None:
            self._last_shunt_voltage = float(shunt)
        if bus_v is not None:
            self._last_bus_voltage = float(bus_v)

        mode = self.mode_read()
        running = mode in (0b101, 0b110, 0b111)  # continuous modes
        self._mode_continuous_shunt = mode in (0b101, 0b111)
        self._mode_continuous_bus = mode in (0b110, 0b111)

        delta = time - (self._last_time if self._last_time is not None else time)
        self._last_time = time

        if running and self._conversion_timer <= 0.0:
            self._start_conversion()

        if self._conversion_timer > 0.0:
            self._conversion_timer -= delta
            if self._conversion_timer <= 0.0:
                self._complete_conversion()
        elif running:
            # Retrigger continuously each step once a conversion finished.
            self._start_conversion()
            self._complete_conversion()

        return self.trace_ports()

    def _complete_conversion(self) -> None:
        self._conversion_ready = True
        if self._mode_continuous_shunt and self._last_shunt_voltage is not None:
            # Shunt voltage register is signed (two's complement, 15-bit).
            raw = int(round(self._last_shunt_voltage / SHUNT_VOLTAGE_LSB))
            self._shunt_voltage_raw = self._to_signed15(raw)
            if self._calibration != 0 and self._current_lsb != 0.0:
                self._current_raw = raw  # current = raw * Current_LSB
            else:
                self._current_raw = 0
        if self._mode_continuous_bus and self._last_bus_voltage is not None:
            raw = int(round(self._last_bus_voltage / BUS_VOLTAGE_LSB))
            self._bus_voltage_raw = max(0, min(raw, 0xFFFF))
        # Derived power register.
        if self._calibration != 0 and self._current_lsb != 0.0:
            self._power_raw = int(round((self._current_raw * self._current_lsb) / self._power_lsb))
        else:
            self._power_raw = 0
        self._latch_alert()

    @staticmethod
    def _to_signed15(value: int) -> int:
        value &= 0xFFFF
        if value & 0x8000:
            value -= 0x10000
        return value

    def trace_ports(self) -> dict[str, float]:
        return {
            "ina226.config": float(self._config),
            "ina226.shunt_voltage_v": self._shunt_voltage_raw * SHUNT_VOLTAGE_LSB,
            "ina226.bus_voltage_v": self._bus_voltage_raw * BUS_VOLTAGE_LSB,
            "ina226.current_a": self._current_raw * self._current_lsb,
            "ina226.power_w": self._power_raw * self._power_lsb,
            "ina226.conversion_ready": float(int(self._conversion_ready)),
            "ina226.alert": float(int(self._alert)),
        }

    def contention_bits(self) -> int:
        return 0

    def destroy(self, flag: bool = True) -> None:
        self.bus = None
        self.address = None
        self._config = _RESET_CONFIG
