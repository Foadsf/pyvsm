"""Explicit sampled GPIO feedback coupling: native CPU plus real SPICE network."""
import math
import hashlib

from ..model import ComponentKind as K
from ..netlist import element_name
from ..engine.base import SimulationResult
from .common import MCUError, CaptureCancelled
from .circuit_runner import CircuitRunResult
from .networks import stamp_gpio, gpio_inputs


def run_digital(circuit, comp, source, clock, compiler, ext, duration, quantum,
                workdir, engine, progress, cancelled):
    avr = comp.kind == K.ATMEGA328P
    if avr:
        from .avr_session import AvrSession
        session_type, cycle_hz = AvrSession, clock
    else:
        from .pic18_session import Pic16F84Session, Pic18Session
        session_type = Pic16F84Session if comp.kind == K.PIC16F84A else Pic18Session
        cycle_hz = clock / 4
    def native_inputs(result):
        values = gpio_inputs(comp, ext, result)
        return values if avr else {"P" + key[1:]: v for key, v in values.items()}
    def adc_inputs(result):
        if not avr:
            return {}
        raw = gpio_inputs(comp, ext, result)
        return {ch: raw[f"PC{ch}"] for ch in range(6) if f"PC{ch}" in raw}
    def pin_drives(snapshot):
        return snapshot.pins if avr else {"R" + k[1:]: v for k, v in snapshot.pins.items()}
    def deck(drives, state=None):
        return compiler.to_spice(circuit, ext, initial_conditions=state,
                                  mcu_lines={comp.ref: stamp_gpio(comp, ext, drives)})
    initial = engine.run_dc_op(deck({}))
    vdd_pin, vss_pin = ("VCC", "GND") if avr else ("VDD", "VSS")
    supply = initial.v(ext.pin_to_node[f"{comp.ref}.{vdd_pin}"]) - initial.v(ext.pin_to_node[f"{comp.ref}.{vss_pin}"])
    if not math.isfinite(supply) or supply < 1 or supply > 5.5:
        raise MCUError(f"{comp.ref}: schematic supply must be connected and within 1..5.5 V, measured {supply:g} V")
    reactive = [c for c in circuit.components.values() if c.kind in (K.CAPACITOR, K.INDUCTOR)]
    state = {c.ref: 0.0 for c in reactive}
    if reactive:
        # Establish the initial electrical state with native SPICE UIC rather
        # than incorrectly using the capacitor's DC steady-state voltage.
        initial = engine.run_transient(deck({}, state), 1e-12, 1e-12, uic=True)
    history = SimulationResult(node_voltages={n: [] for n in initial.node_voltages},
                               branch_currents={n: [] for n in initial.branch_currents})
    trace = []
    last_time, last_cycles = 0.0, 0
    with_session = session_type(source, clock, workdir, supply_v=supply)
    try:
        snapshot = with_session.advance(0, native_inputs(initial))
        expected_pins = {p.name for p in comp.pins} - {vdd_pin, vss_pin}
        if expected_pins - set(pin_drives(snapshot)):
            raise MCUError(f"CPU did not expose schematic pins: {sorted(expected_pins - set(pin_drives(snapshot)))}")
        electrical = initial
        while last_time < duration:
            if cancelled():
                raise CaptureCancelled("MCU capture cancelled; partial data was discarded")
            remaining = duration - last_time
            cycles = max(1, math.ceil(min(quantum, remaining) * cycle_hz))
            if avr:
                adc_map = adc_inputs(electrical)
                if adc_map:
                    with_session.set_adc_voltages(adc_map)
            snapshot = with_session.advance(cycles, native_inputs(electrical))
            now = snapshot.cycles / cycle_hz
            if snapshot.cycles <= last_cycles or now <= last_time:
                raise MCUError("native CPU clock failed to advance")
            delta = now - last_time
            if reactive:
                electrical = engine.run_transient(deck(pin_drives(snapshot), state), delta / 20, delta, uic=True)
                for c in reactive:
                    if c.kind == K.CAPACITOR:
                        state[c.ref] = electrical.v(ext.pin_to_node[f"{c.ref}.A"]) - electrical.v(ext.pin_to_node[f"{c.ref}.B"])
                    else:
                        state[c.ref] = electrical.i(element_name(c.kind, c.ref))
            else:
                electrical = engine.run_dc_op(deck(pin_drives(snapshot)))
            from ..engine.coordinator import SimulationCoordinator
            SimulationCoordinator._validate_result(electrical, ext)
            history.time_s.append(now)
            for name in history.node_voltages:
                history.node_voltages[name].append(electrical.v(name))
            for name in history.branch_currents:
                history.branch_currents[name].append(electrical.branch_currents.get(name, [math.nan])[-1])
            trace.append(f"t={now:.12g} cycles={snapshot.cycles} pc={snapshot.pc} pins={snapshot.pins}")
            last_time, last_cycles = now, snapshot.cycles
            progress(f"{comp.kind.value}: captured {now * 1000:.3f} / {duration * 1000:.3f} ms")
        raw = getattr(with_session, "raw_log", "")
    finally:
        with_session.close()
    history.raw_log = electrical.raw_log
    return CircuitRunResult(history, ext, "\n".join(trace) + "\n" + raw,
             f"{'libsimavr' if avr else 'gpsim ' + session_type.PROCESSOR} + {engine.name}, sampled GPIO feedback",
             {"firmware_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
              "coupling_step_s": quantum, "clock_hz": clock, "supply_v": supply,
              "scope": "GPIO input/output feedback at capture intervals; not cycle-exact SPICE lockstep"})
