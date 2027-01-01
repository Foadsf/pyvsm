"""SPICE deck generation; installed external device models are resolved explicitly."""

from __future__ import annotations

from dataclasses import replace
import math

from ..model import (AVR_KINDS, PIC_KINDS, BUILT_IN_MCUS, DEVICE_KINDS, GATE_KINDS, LOGIC_KINDS, MCU_KINDS, SEGMENTS, CircuitGraph, ComponentKind as K,
                     parse_spice_value)
from ..model import packages, parameters
from ..model.part_numbers import parts_of
from ..model.waves import spice_waveform
from ..model.circuit import SOLVER
from .extractor import ExtractedNetlist, extract_netlist

R_CLOSED, R_OPEN, R_MIN = "1m", "1G", 1e-3

MODELS: dict[K, str] = {
    K.DIODE: ".model D1N4148 D(IS=2.52n RS=0.568 N=1.752 CJO=4p M=0.4 TT=20n BV=100 IBV=100u)",
    K.SCHOTTKY: ".model D1N5819 D(IS=20u RS=0.1 N=1.05 CJO=110p BV=40 IBV=1m)",
    K.LED: ".model DLED D(IS=1e-18 N=1.9 RS=5 CJO=20p)",
    K.NPN: ".model Q2N2222 NPN(IS=1e-14 BF=200 VAF=100 RB=10 RC=1 CJC=8p CJE=25p TF=0.4n TR=50n)",
    K.PNP: ".model Q2N2907 PNP(IS=1e-14 BF=200 VAF=100 RB=10 RC=1 CJC=8p CJE=25p TF=0.4n TR=50n)",
    K.NMOS: ".model M2N7000 NMOS(LEVEL=1 VTO=2.0 KP=0.15 LAMBDA=0.01)",
    K.PMOS: ".model MBS250 PMOS(LEVEL=1 VTO=-2.0 KP=0.10 LAMBDA=0.01)",
    K.OPAMP: (
        ".subckt OPAMP_741 inp inn out vp vn\n"
        "Rin inp inn 2Meg\n"
        "* Behavioural: open-loop gain 1e5, output clamped 1.5 V inside the rails (tanh = smooth, convergence friendly)\n"
        "Bout o 0 V = V(vn)+1.5 + max(V(vp)-V(vn)-3,0.1)*0.5*(1+tanh(1e5*(V(inp)-V(inn))/(max(V(vp)-V(vn)-3,0.1)*0.5)))\n"
        "Rout o out 75\n"
        ".ends OPAMP_741"
    ),
}

_ELEMENT_PREFIX = {K.LED: "D", K.ZENER: "D", K.SCHOTTKY: "D", K.SWITCH: "R", K.PUSHBUTTON: "R",
                   K.POTENTIOMETER: "R", K.MCU_PLACEHOLDER: "R", K.OPAMP: "X", K.NE555: "X",
                   K.LM741: "X", K.OSCILLOSCOPE: "R", K.LOGIC_ANALYSER: "R", K.VIRTUAL_TERMINAL: "R",
                   K.PATTERN_GEN: "V", K.SIGNAL_GEN: "V", K.WAVE_SOURCE: "V", K.COUNTER_TIMER: "R",
                   K.I2C_DEBUGGER: "R", K.SPI_DEBUGGER: "R", K.VOLTMETER: "R", K.AMMETER: "V",
                   K.WATTMETER: "V", K.LOGIC_STATE: "V", K.LOGIC_PROBE: "R", K.DCLOCK: "V",
                   K.RELAY_SPDT: "S", K.DC_MOTOR: "R", K.BUZZER: "R", K.OPTOCOUPLER: "X",
                   K.TRANSFORMER: "L", K.REGULATOR_7805: "B", K.LED_BARGRAPH: "D", K.LCD_16X2: "R",
                   K.TMP36: "B", K.LDR: "R", K.SERVO_MOTOR: "R", K.STEPPER_MOTOR: "R",
                   K.KEYPAD_4X4: "R", K.DIP_SWITCH_4: "R", K.H_BRIDGE_L293D: "B",
                   K.SPICE_SUBCKT: "X", **dict.fromkeys(BUILT_IN_MCUS, "V"), K.CAN_TRANSCEIVER: "R",
                   K.CD4518: "X", K.SN7448: "X", K.SEVEN_SEG: "D", K.PNP: "Q", K.NMOS: "M",
                   K.PMOS: "M", K.I_SOURCE: "I", K.NET_LABEL: "N", K.POWER_RAIL: "V", K.AND2: "X",
                   K.OR2: "X", K.NAND2: "X", K.NOR2: "X", K.XOR2: "X", K.NOT1: "X", K.DFF: "X", K.LOGIC_IC: "X"}
_LOGIC_PINS = {K.CD4518: ("CLK", "E", "MR", "Q0", "Q1", "Q2", "Q3"),
               K.SN7448: ("A", "B", "C", "D", "BI/RBO", "RBI", "LT", *(f"Q{s}" for s in SEGMENTS)),
               K.AND2: ("A", "B", "Y"), K.OR2: ("A", "B", "Y"), K.NAND2: ("A", "B", "Y"),
               K.NOR2: ("A", "B", "Y"), K.XOR2: ("A", "B", "Y"), K.NOT1: ("A", "Y"),
               K.DFF: ("D", "CLK", "RST", "Q", "QN")}
# Oscilloscope channel input resistance: high enough to be negligible in these circuits,
# finite so an unused channel still has a DC path to ground.
R_SCOPE_INPUT = "1G"


def element_name(kind: K, ref: str) -> str:
    ref = ref.replace(":", "_")             # a unit of a package
    if kind in MCU_KINDS:
        return "X" + ref
    if kind == K.SHEET_SYMBOL:
        return ref
    if kind in DEVICE_KINDS:
        return "R" + ref
    if kind in _ELEMENT_PREFIX:
        return _ELEMENT_PREFIX[kind] + ref
    prefix = {K.V_SOURCE: "V", K.RESISTOR: "R", K.CAPACITOR: "C", K.INDUCTOR: "L",
              K.DIODE: "D", K.NPN: "Q", K.GND: "G"}.get(kind, "X")       # the parts of analog_library name their own
    return ref if ref.upper().startswith(prefix) else prefix + ref


def _logic_package(base: str, p: dict, units: list, nodes: dict[str, str], lines: list[str]) -> list[str]:
    """The one element of a logic chip that is drawn as units. Pins of units that are not placed stay open."""
    from ..model.logic_parts import layout
    from .logic_families import subcircuit
    sub, text = subcircuit(p["device"], parse_spice_value(p["vcc"]))
    wired = {pin.name: nodes[f"{unit.ref}.{pin.name}"] for unit in units for pin in unit.pins if f"{unit.ref}.{pin.name}" in nodes}
    left, right = layout(p["device"])
    pins = [wired.get(pin, f"nc_{base}_{index}") for index, pin in enumerate((*left, *right))]
    return ([text] if text not in lines else []) + [f"X{base} {' '.join(pins)} {sub}"]


def sense_name(ref: str) -> str:
    """Name of the 0 V current-sense source inside an LED (its branch current is the LED current)."""
    return f"Vsense_{ref}"


class NetlistCompiler:
    """`mechanics` couples motors to an inertia (speed as a node voltage); chains of short analyses,
    which cannot carry that state, switch it off. `live` is accepted for the continuous session."""

    def __init__(self, mechanics: bool = True, live: bool = False) -> None:
        self.mechanics, self.live = mechanics, live

    @staticmethod
    def live_nodes(circuit: CircuitGraph) -> list[str]:
        """Internal nodes the animation needs: motor speeds in rad/s, filament temperatures, blown fuses, relay coils."""
        suffix = {K.DC_MOTOR: "w", K.LAMP: "x", K.FUSE: "lat", K.RELAY: "d"}
        return [f"{c.ref.lower()}_{suffix[c.kind]}" for c in circuit.components.values() if c.kind in suffix]

    @staticmethod
    def live_currents(circuit: CircuitGraph) -> list[str]:
        """Branch currents the animation, the meters and the current probes need."""
        prefix = {K.LED: "vsense_", K.AMMETER: "vsense_am_", K.WATTMETER: "vsense_wm_", K.OPTOCOUPLER: "vsense_ok_",
                  K.DC_MOTOR: "vsense_mot_", K.INA260: "vsense_dev_"}
        names = [prefix[c.kind] + c.ref.lower() for c in circuit.components.values() if c.kind in prefix]
        names += [element_name(c.kind, c.ref).lower() for c in circuit.components.values()
                  if c.kind in (K.V_SOURCE, K.INDUCTOR)]
        return list(dict.fromkeys(names))

    def extract(self, circuit: CircuitGraph) -> ExtractedNetlist:
        return extract_netlist(circuit)

    def to_spice(self, circuit: CircuitGraph, extracted: ExtractedNetlist | None = None,
                 analysis_cmd: str | None = None,
                 initial_conditions: dict[str, float] | None = None,
                 mcu_lines: dict[str, list[str]] | None = None,
                 ac_source: str | None = None) -> str:
        """Build a deck. `initial_conditions` maps C/L refs to start voltage/current (IC=...).
        `analysis_cmd` (e.g. '.tran 1u 1m uic') is optional; engines add their own when it is omitted."""
        circuit = circuit.for_simulation()
        ext = extracted or self.extract(circuit)
        ic = initial_conditions or {}
        n = ext.pin_to_node
        lines = ["* PyVSM generated netlist"]
        ac_target = ac_source
        if ac_target == "auto":
            ac_target = next((c.ref for c in circuit.components.values()
                              if c.kind in (K.V_SOURCE, K.SIGNAL_GEN, K.WAVE_SOURCE)), None)
        used = {c.kind for c in circuit.components.values()}
        lines += [MODELS[k] for k in MODELS if k in used]
        if (used & {K.SEVEN_SEG, K.LED_BARGRAPH, K.OPTOCOUPLER}) and K.LED not in used:
            lines.append(MODELS[K.LED])  # segment / bargraph / optocoupler input LED
        if used & LOGIC_KINDS:
            from .logic_models import CD4518_SECTION, COMMON_MODELS, GATE_SUBCKTS, SN7448
            lines.append(COMMON_MODELS)
            lines += [model for kind, model in ((K.CD4518, CD4518_SECTION), (K.SN7448, SN7448)) if kind in used]
            for gk in GATE_KINDS:
                if gk in used:
                    lines.append(GATE_SUBCKTS[gk.value])
        driven_rails: set[str] = set()
        subcircuits: dict[str, str] = {}        # by name, those that stand in the deck
        units = packages.packages(circuit.components)
        emitted: set[str] = set()               # logic packages: one element for all their units
        unit_supplies = {f"{c.ref}.{pin}" for group in units.values() for c in group
                         for pin in packages.supply_pin_names(c.kind, c.params)}
        supplied = {node for pin, node in n.items() if pin not in unit_supplies
                    and circuit.components[pin.partition(".")[0]].kind != K.NET_LABEL} | {"0"}
        from .native_models import ne555_model, lm741_model, tlc555_model
        def timer_resolver(comp):
            resolver = tlc555_model if comp.params.get("model_variant", "TLC555ng") == "TLC555ng" else ne555_model
            return resolver(str(comp.params.get("model_file", "")))
        for device, resolver in ((K.NE555, timer_resolver),
                                 (K.LM741, lambda comp: lm741_model(str(comp.params.get("model_file", ""))))):
            if device in used:
                models = {resolver(c)
                          for c in circuit.components.values() if c.kind == device}
                if len(models) != 1:
                    raise ValueError(f"{device.value} instances must use the same model definition")
                lines.extend(models)
        for comp in circuit.components.values():
            ref, kind = comp.ref, comp.kind
            # Validate here as well: callers can modify the plain-data params dictionary directly.
            from ..model.catalog import create_component
            p = create_component(kind, ref, comp.grid_pos, comp.rotation_deg, comp.params, device=comp.device).params
            p = {key: value.replace("µ", "u") if isinstance(value, str) else value
                 for key, value in p.items()}
            if any(map(parameters.uses, p.values())):
                raise ValueError(f"{ref}: a value names a parameter that no subcircuit sheet declares")

            def node(pin: str) -> str:
                return n[f"{ref}.{pin}"]

            name = element_name(kind, ref)
            if ":" in ref:
                base = packages.base_of(ref)
                if kind == K.LOGIC_IC:
                    if base not in emitted:
                        emitted.add(base)
                        lines += _logic_package(base, p, units[base], n, lines)
                    continue
                safe = ref.replace(":", "_")
                for index, pin in enumerate(("V+", "V-")):      # a supply that nothing is on still needs a way to ground
                    if node(pin) not in supplied:
                        lines.append(f"R{safe}_s{index} {node(pin)} 0 10Meg")
                        supplied.add(node(pin))
                from .analog_library import lines as library_lines
                made = library_lines(replace(comp, ref=safe), p, node)    # the models name their elements after the part
                lines += [line for line in made if not (line.startswith((".model", ".subckt")) and line in lines)]
                continue
            if mcu_lines is not None and ref in mcu_lines:
                lines.extend(mcu_lines[ref])
                continue
            if kind in MCU_KINDS:
                if mcu_lines is None or ref not in mcu_lines:
                    raise ValueError(f"{ref}: firmware MCU requires the circuit firmware runner; a static SPICE export cannot execute it")
            if kind in (K.GND, K.NET_LABEL, K.SHEET_SYMBOL):
                continue
            if "part" in p and kind != K.LED and kind != K.OPTOCOUPLER:
                from .analog_library import lines as library_lines
                made = library_lines(comp, p, node)
                if made is not None:
                    if kind == K.SEVEN_SEG_CA and MODELS[K.LED] not in lines:
                        lines.append(MODELS[K.LED])
                    lines += [line for line in made if not (line.startswith((".model", ".subckt")) and line in lines)]
                    continue
            if kind in (K.TLINE, K.SEVEN_SEG_CA, K.LM35):
                from .analog_library import lines as library_lines
                if kind == K.SEVEN_SEG_CA and MODELS[K.LED] not in lines:
                    lines.append(MODELS[K.LED])
                lines += library_lines(comp, p, node)
                continue
            if kind == K.POWER_RAIL:
                rail_node = node("P")
                if p.get("drive_dc") and rail_node != "0" and rail_node not in driven_rails:
                    driven_rails.add(rail_node)
                    lines.append(f"Vpwr_{ref} {rail_node} 0 DC {p['voltage']}")
                continue
            if kind in (K.V_SOURCE, K.I_SOURCE):
                waveform = p["waveform"]
                tail = ""
                if waveform == "SIN":
                    tail = f" SIN({p['offset']} {p['amplitude']} {p['frequency']} {p['delay']} 0 {p['phase']})"
                elif waveform == "PULSE":
                    tail = " PULSE(" + " ".join(str(p[key]) for key in
                                               ("low", "high", "delay", "rise", "fall", "width", "period")) + ")"
                ac_tail = " AC 1" if kind == K.V_SOURCE and ac_target == ref else ""
                lines.append(f"{name} {node('+')} {node('-')} DC {p['dc']}{ac_tail}{tail}")
            elif kind == K.RESISTOR:
                lines.append(f"{name} {node('A')} {node('B')} {p['value']}")
            elif kind == K.CAPACITOR:
                tail = f" IC={ic[ref]:.12g}" if ref in ic else ""
                lines.append(f"{name} {node('A')} {node('B')} {p['value']}{tail}")
            elif kind == K.INDUCTOR:
                tail = f" IC={ic[ref]:.12g}" if ref in ic else ""
                lines.append(f"{name} {node('A')} {node('B')} {p['value']}{tail}")
            elif kind == K.DIODE:
                lines.append(f"{name} {node('A')} {node('K')} D1N4148")
            elif kind == K.SCHOTTKY:
                lines.append(f"{name} {node('A')} {node('K')} D1N5819")
            elif kind == K.ZENER:
                mname = f"DZ_{ref}"
                lines.append(f".model {mname} D(IS=1e-14 RS=1 N=1.0 BV={p['bv']} IBV=5m)")
                lines.append(f"{name} {node('A')} {node('K')} {mname}")
            elif kind == K.LED:
                led = "DLED"
                if p["part"] != "red":
                    from .analog_library import led_model
                    led, card = f"LED_{p['part']}", led_model(p["part"])
                    if card not in lines:
                        lines.append(card)
                lines.append(f"{name} {node('A')} {ref}_mid {led}")
                lines.append(f"{sense_name(ref)} {ref}_mid {node('K')} 0")
            elif kind == K.SWITCH:
                lines.append(f"{name} {node('A')} {node('B')} {R_CLOSED if p['closed'] else R_OPEN}")
            elif kind == K.PUSHBUTTON:
                lines.append(f"{name} {node('A')} {node('B')} {R_CLOSED if p['pressed'] else R_OPEN}")
            elif kind == K.POTENTIOMETER:
                total = parse_spice_value(p["value"])
                alpha = min(1.0, max(0.0, float(p["alpha"])))
                lines.append(f"R{ref}_top {node('A')} {node('W')} {max(total * (1 - alpha), R_MIN):.9g}")
                lines.append(f"R{ref}_bot {node('W')} {node('B')} {max(total * alpha, R_MIN):.9g}")
            elif kind == K.NPN:
                lines.append(f"{name} {node('C')} {node('B')} {node('E')} Q2N2222")
            elif kind == K.PNP:
                lines.append(f"{name} {node('C')} {node('B')} {node('E')} Q2N2907")
            elif kind == K.NMOS:
                lines.append(f"{name} {node('D')} {node('G')} {node('S')} {node('S')} M2N7000")
            elif kind == K.PMOS:
                lines.append(f"{name} {node('D')} {node('G')} {node('S')} {node('S')} MBS250")
            elif kind == K.OPAMP:
                lines.append(f"{name} {node('IN+')} {node('IN-')} {node('OUT')} {node('V+')} {node('V-')} OPAMP_741")
            elif kind == K.LM741:
                lines.append(f"{name} {node('IN+')} {node('IN-')} {node('OUT')} {node('V+')} {node('V-')} PYVSM_LM741")
            elif kind == K.NE555:
                cmos = p["model_variant"] == "TLC555ng"
                pins = ("THR", "CTRL", "TRIG", "RESET", "OUT", "DIS", "VCC", "GND") if cmos else ("GND", "TRIG", "OUT", "RESET", "CTRL", "THR", "DIS", "VCC")
                lines.append(f"{name} " + " ".join(node(pin) for pin in pins) + (" TLC555" if cmos else " NE555"))
            elif kind == K.DCLOCK:
                # Low for the first half period, so the first rising edge is at T/2.
                period = 1.0 / parse_spice_value(p["frequency"])
                edge = min(1e-6, period / 1000)
                lines.append(f"{name} {node('OUT')} 0 PULSE(0 {p['high']} {period / 2:.9g} {edge:.9g} {edge:.9g} "
                             f"{period / 2 - edge:.9g} {period:.9g})")
            elif kind == K.PATTERN_GEN:
                period = 1.0 / parse_spice_value(p["frequency"])
                edge = min(1e-6, period / 50.0)
                v_hi = parse_spice_value(p["high"])
                raw_steps = [tok.strip() for tok in str(p["pattern"]).split(",") if tok.strip()]
                steps = [int(tok, 16) for tok in raw_steps] if raw_steps else [0]
                for bit in range(4):
                    pts: list[str] = []
                    for idx, val in enumerate(steps):
                        lvl = v_hi if ((val >> bit) & 1) else 0.0
                        t0 = idx * period
                        t1 = (idx + 1) * period - edge
                        if idx == 0:
                            pts.append(f"0 {lvl:g}")
                        else:
                            pts.append(f"{t0:.9g} {lvl:g}")
                        if t1 > t0:
                            pts.append(f"{t1:.9g} {lvl:g}")
                    # Back to the first step at the end, then repeat from the beginning.
                    pts.append(f"{len(steps) * period:.9g} {v_hi if (steps[0] >> bit) & 1 else 0.0:g}")
                    lines.append(f"{name}_D{bit} {node(f'D{bit}')} 0 PWL({' '.join(pts)}) r=0")
            elif kind in LOGIC_KINDS:
                sub = ("PYVSM_4518" if kind == K.CD4518 else
                       ("PYVSM_7448" if kind == K.SN7448 else f"PYVSM_{kind.value}"))
                lines.append(f"{name} " + " ".join(node(pin) for pin in _LOGIC_PINS[kind]) + f" {sub}")
            elif kind == K.LOGIC_IC:
                from .logic_families import subcircuit
                sub, text = subcircuit(p["device"], parse_spice_value(p["vcc"]))
                if text not in lines:
                    lines.append(text)
                lines.append(f"{name} " + " ".join(node(pin.name) for pin in comp.pins) + f" {sub}")
            elif kind == K.SEVEN_SEG:
                for segment in SEGMENTS:
                    lines.append(f"{name}_{segment} {node(segment)} {node('COM')} DLED")
            elif kind in (K.OSCILLOSCOPE, K.LOGIC_ANALYSER, K.VIRTUAL_TERMINAL,
                          K.COUNTER_TIMER, K.I2C_DEBUGGER, K.SPI_DEBUGGER):
                for pin in comp.world_pins():
                    lines.append(f"R{ref}_{pin} {node(pin)} 0 {R_SCOPE_INPUT}")
            elif kind == K.WAVE_SOURCE:
                try:
                    waveform = spice_waveform(p, circuit.base_dir)
                except (OSError, ValueError) as exc:
                    raise ValueError(f"{ref}: {exc}") from exc
                ac_tail = " AC 1" if ac_target == ref else ""
                lines.append(f"{name} {node('+')} {node('-')} DC {p['offset']}{ac_tail} {waveform}")
            elif kind == K.SIGNAL_GEN:
                wf = str(p["waveform"]).upper()
                amp = parse_spice_value(p["amplitude"])
                off = parse_spice_value(p["offset"])
                freq = parse_spice_value(p["frequency"])
                period = 1.0 / freq
                duty = min(99.0, max(1.0, parse_spice_value(p["duty"]))) / 100.0
                damp = parse_spice_value(p["damping"])
                ac_tail = " AC 1" if ac_target == ref else ""
                if wf == "SINE":
                    tail = f" SIN({off:.9g} {amp:.9g} {freq:.9g} 0 {damp:.9g} 0)"
                elif wf == "SQUARE":
                    edge = min(1e-7, period / 200.0)
                    pw = max(edge, period * duty - edge)
                    tail = f" PULSE({off - amp:.9g} {off + amp:.9g} 0 {edge:.9g} {edge:.9g} {pw:.9g} {period:.9g})"
                elif wf == "TRIANGLE":
                    half = period / 2.0
                    tail = f" PULSE({off - amp:.9g} {off + amp:.9g} 0 {half:.9g} {half:.9g} 1n {period:.9g})"
                elif wf == "SAWTOOTH":
                    edge = min(1e-7, period / 200.0)
                    rise = max(edge, period - edge)
                    tail = f" PULSE({off - amp:.9g} {off + amp:.9g} 0 {rise:.9g} {edge:.9g} 1n {period:.9g})"
                elif wf == "EXP":
                    # Exponential charge and discharge with tau = T / 10, repeated every period.
                    half = 32
                    rise = [(1 - math.exp(-5 * k / half)) / (1 - math.exp(-5)) for k in range(half + 1)]
                    shape = rise + [1 - y for y in rise[1:]]
                    points = " ".join(f"{k * period / (2 * half):.9g} {off + amp * y:.9g}" for k, y in enumerate(shape))
                    tail = f" PWL({points}) r=0"
                else:  # SFFM
                    mf = parse_spice_value(p["mod_freq"])
                    mi = parse_spice_value(p["mod_index"])
                    tail = f" SFFM({off:.9g} {amp:.9g} {freq:.9g} {mi:.9g} {mf:.9g} 0)"
                lines.append(f"{name} {node('+')} {node('-')} DC {off:.9g}{ac_tail}{tail}")
            elif kind == K.RELAY_SPDT:
                vt = parse_spice_value(p["v_pull"])
                vh = max(0.05, vt * 0.1)
                lines.append(f"R{ref}_coil {node('COIL+')} {node('COIL-')} {p['r_coil']}")
                lines.append(f".model SWNO_{ref} SW(VT={vt:.9g} VH={vh:.9g} RON=10m ROFF=1G)")
                lines.append(f".model SWNC_{ref} SW(VT={vt:.9g} VH={vh:.9g} RON=1G ROFF=10m)")
                lines.append(f"S{ref}_no {node('COM')} {node('NO')} {node('COIL+')} {node('COIL-')} SWNO_{ref}")
                lines.append(f"S{ref}_nc {node('COM')} {node('NC')} {node('COIL+')} {node('COIL-')} SWNC_{ref}")
            elif kind == K.DC_MOTOR:
                lines.append(f"R{ref}_arm {node('+')} {ref}_mid {p['r_arm']}")
                lines.append(f"L{ref}_arm {ref}_mid {ref}_s {p['l_arm']}")
                if not self.mechanics:
                    lines.append(f"Vsense_mot_{ref} {ref}_s {node('-')} 0")
                    continue
                # Torque constant = back-EMF constant; the inertia follows from the mechanical time
                # constant J = tau k^2 / R. Friction makes the no-load current 2 % of the stall current.
                k = 60 / (2 * math.pi * parse_spice_value(p["kv"]))
                g = k * k / parse_spice_value(p["r_arm"])
                lines += [f"Vsense_mot_{ref} {ref}_s {ref}_e 0", f"E{ref}_emf {ref}_e {node('-')} {ref}_w 0 {k:.9g}",
                          f"F{ref}_torque 0 {ref}_w Vsense_mot_{ref} {k:.9g}",
                          f"C{ref}_inertia {ref}_w 0 {g * parse_spice_value(p['tau_mech']):.9g}",
                          f"R{ref}_friction {ref}_w 0 {1 / (0.02 * g):.9g}"]
            elif kind == K.BUZZER:
                lines.append(f"R{ref}_bz {node('+')} {node('-')} {p['r_load']}")
            elif kind == K.OPTOCOUPLER:
                if p["part"] == "generic":
                    ctr = parse_spice_value(p["ctr"])
                else:
                    ctr = parts_of("OPTOCOUPLER")[p["part"]]["ctr"]
                lines.append(f"D{ref}_led {node('A')} {ref}_k DLED")
                lines.append(f"Vsense_ok_{ref} {ref}_k {node('K')} 0")
                lines.append(f"B{ref}_pt {node('C')} {node('E')} I = {ctr:.9g} * max(I(Vsense_ok_{ref}), 0) * tanh(max(V({node('C')},{node('E')}), 0) / 0.2)")
                lines.append(f"R{ref}_ce {node('C')} {node('E')} 10Meg")
            elif kind == K.TRANSFORMER:
                lp = parse_spice_value(p["l_pri"])
                ratio = parse_spice_value(p["ratio"])
                ls = lp * ratio * ratio
                k_val = min(0.9999, max(0.01, float(p["coupling"])))
                lines.append(f"L{ref}_p {node('P1')} {node('P2')} {lp:.9g}")
                lines.append(f"L{ref}_s {node('S1')} {node('S2')} {ls:.9g}")
                lines.append(f"K{ref} L{ref}_p L{ref}_s {k_val:.6g}")
                lines.append(f"R{ref}_gnd {node('S2')} 0 1G")
            elif kind == K.REGULATOR_7805:
                vout = parse_spice_value(p["v_out"])
                vdrop = parse_spice_value(p["v_drop"])
                lines.append(f"R{ref}_q {node('IN')} {node('GND')} 2k")
                lines.append(
                    f"B{ref}_reg {ref}_reg_int {node('GND')} V = min({vout:.9g}, max(V({node('IN')},{node('GND')}) - {vdrop:.9g}, 0))"
                )
                lines.append(f"R{ref}_out {ref}_reg_int {node('OUT')} 0.05")
            elif kind == K.LED_BARGRAPH:
                for i in range(4):
                    lines.append(f"{name}_{i} {node(f'IN{i}')} {node('COM')} DLED")
            elif kind == K.LCD_16X2:
                lines.append(f"R{ref}_rx {node('RX')} 0 {R_SCOPE_INPUT}")
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 500")
            elif kind == K.TMP36:
                temp_c = parse_spice_value(p["temp_c"])
                v_out = max(0.0, 0.5 + 0.01 * temp_c)
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 100k")
                lines.append(f"V{ref}_temp {ref}_temp 0 DC {v_out:.9g}")
                lines.append(f"B{ref}_out {ref}_int {node('GND')} V = min(max(V({node('VCC')},{node('GND')}), 0), V({ref}_temp))")
                lines.append(f"R{ref}_o {ref}_int {node('OUT')} 100")
            elif kind == K.LDR:
                lux = max(0.1, parse_spice_value(p["lux"]))
                r_ldr = max(100.0, 100e3 / ((lux / 10.0) ** 0.7))
                lines.append(f"{name} {node('A')} {node('B')} {r_ldr:.9g}")
            elif kind == K.SERVO_MOTOR:
                lines.append(f"R{ref}_pwm {node('PWM')} 0 100k")
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 50")
            elif kind == K.STEPPER_MOTOR:
                for coil in ("A+", "A-", "B+", "B-"):
                    tag = coil.replace("+", "p").replace("-", "m")
                    lines.append(f"R{ref}_{tag} {node(coil)} {ref}_{tag}_m {p['r_coil']}")
                    lines.append(f"L{ref}_{tag} {ref}_{tag}_m {node('COM')} {p['l_coil']}")
            elif kind == K.KEYPAD_4X4:
                key_map = {
                    "1": (0, 0), "2": (0, 1), "3": (0, 2), "A": (0, 3),
                    "4": (1, 0), "5": (1, 1), "6": (1, 2), "B": (1, 3),
                    "7": (2, 0), "8": (2, 1), "9": (2, 2), "C": (2, 3),
                    "*": (3, 0), "0": (3, 1), "#": (3, 2), "D": (3, 3),
                }
                active_rc = key_map.get(str(p.get("pressed_key", "NONE")))
                for r in range(4):
                    lines.append(f"R{ref}_r{r} {node(f'R{r}')} 0 1G")
                    lines.append(f"R{ref}_c{r} {node(f'C{r}')} 0 1G")
                for rr in range(4):         # all keys exist, so that a key press changes a value and not the topology
                    for cc in range(4):
                        lines.append(f"R{ref}_key{rr}{cc} {node(f'R{rr}')} {node(f'C{cc}')} {'10' if (rr, cc) == active_rc else R_OPEN}")
            elif kind == K.DIP_SWITCH_4:
                for i in range(4):
                    res = R_CLOSED if p.get(f"s{i}") else R_OPEN
                    lines.append(f"R{ref}_{i} {node(f'A{i}')} {node(f'B{i}')} {res}")
            elif kind == K.H_BRIDGE_L293D:
                vt = parse_spice_value(p["v_thresh"])
                gnd_n, vs_n, en_n = node("GND"), node("VS"), node("EN")
                lines.append(f"R{ref}_en {en_n} {gnd_n} 100k")
                lines.append(f"R{ref}_in1 {node('IN1')} {gnd_n} 100k")
                lines.append(f"R{ref}_in2 {node('IN2')} {gnd_n} 100k")
                for idx, (inp, outp) in enumerate((("IN1", "OUT1"), ("IN2", "OUT2")), 1):
                    lines.append(
                        f"B{ref}_o{idx} {ref}_i{idx} {gnd_n} V = 0.5*(1+tanh(20*(V({en_n},{gnd_n})-{vt:.6g})))"
                        f"*0.5*(1+tanh(20*(V({node(inp)},{gnd_n})-{vt:.6g})))*max(V({vs_n},{gnd_n})-1.2, 0)"
                    )
                    lines.append(f"R{ref}_ro{idx} {ref}_i{idx} {node(outp)} 2")
            elif kind == K.SPICE_SUBCKT and comp.device:
                from ..model.user_devices import netlist_lines
                lines += netlist_lines(comp, p, node, subcircuits)
            elif kind == K.SPICE_SUBCKT:
                from pathlib import Path
                sub_name = str(p["subckt_name"]).strip()
                lib_file = str(p.get("lib_file", "")).strip()
                if lib_file and Path(lib_file).is_file():
                    text = Path(lib_file).read_text(encoding="utf-8")
                else:
                    text = str(p["definition"]).replace("\\n", "\n")
                if text not in lines:           # a second part of the same subcircuit
                    lines.append(text)
                    subcircuits[sub_name.lower()] = text
                lines.append(f"X{ref} {node('P1')} {node('P2')} {node('P3')} {node('P4')} {sub_name}")
            elif kind == K.AT89C51:
                from ..mcu.mcs51_core import MCS51Core
                core = MCS51Core(clock_hz=parse_spice_value(p["clock_hz"]))
                fw = str(p.get("firmware", "")).strip()
                if fw:
                    from pathlib import Path
                    if Path(fw).is_file():
                        core.load_hex_file(fw)
                        core.run_cycles(200)
                else:
                    core.write_direct(0x90, int(parse_spice_value(p.get("p1_latch", "255"))) & 0xFF)
                ports = core.port_outputs()
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 500")
                for pin in comp.world_pins():
                    if pin in ("VCC", "GND"):
                        continue
                    lvl = "5" if ports.get(pin, 1) else "0"
                    lines.append(f"V{ref}_{pin} {ref}_{pin}_d 0 DC {lvl}")
                    lines.append(f"R{ref}_{pin} {node(pin)} {ref}_{pin}_d 100")
            elif kind == K.PYBOARD:
                v_hi = parse_spice_value(p.get("v_high", "3.3"))
                pmask = str(p.get("pins_mask", "auto")).strip().lower()
                if pmask and pmask != "auto":
                    mask_val = int(parse_spice_value(pmask)) & 0x3F
                    pin_v = {f"D{i}": (v_hi if (mask_val >> i) & 1 else 0.0) for i in range(6)}
                else:
                    from ..mcu.pyboard_core import PyBoardCore
                    pb = PyBoardCore(script=str(p.get("script", "")), v_high=v_hi)
                    pin_v = pb.step(0.0)
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 500")
                for pin in ("ADC0", "ADC1", "RX", "TX"):
                    lines.append(f"R{ref}_{pin} {node(pin)} 0 10Meg")
                for i in range(6):
                    pname = f"D{i}"
                    lines.append(f"V{ref}_{pname} {ref}_{pname}_d 0 DC {pin_v.get(pname, 0.0):.6g}")
                    lines.append(f"R{ref}_{pname} {node(pname)} {ref}_{pname}_d 100")
            elif kind == K.STM32F407:
                odr = int(parse_spice_value(p.get("pa_odr", "0"))) & 0xFFFF
                lines.append(f"R{ref}_pwr {node('VDD')} {node('VSS')} 200")
                for i in range(8):
                    lvl = "3.3" if ((odr >> i) & 1) else "0"
                    lines.append(f"V{ref}_PA{i} {ref}_PA{i}_d 0 DC {lvl}")
                    lines.append(f"R{ref}_PA{i} {node(f'PA{i}')} {ref}_PA{i}_d 100")
                for pin in (*(f"PB{i}" for i in range(8)), "TX", "RX"):
                    lines.append(f"R{ref}_{pin} {node(pin)} 0 10Meg")
            elif kind == K.MSP430G2553:
                p1 = int(parse_spice_value(p.get("p1_out", "0"))) & 0xFF
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 500")
                for i in range(8):
                    lvl = "3.3" if ((p1 >> i) & 1) else "0"
                    lines.append(f"V{ref}_P1_{i} {ref}_P1_{i}_d 0 DC {lvl}")
                    lines.append(f"R{ref}_P1_{i} {node(f'P1_{i}')} {ref}_P1_{i}_d 100")
                for pin in (*(f"P2_{i}" for i in range(6)), "TXD", "RXD"):
                    lines.append(f"R{ref}_{pin} {node(pin)} 0 10Meg")
            elif kind == K.AT89S52:                         # after a reset ports 1 to 3 are weakly high, port 0 is open
                lines.append(f"R{ref}_pwr {node('VCC')} {node('GND')} 500")
                lines += [f"R{ref}_{pin.name} {node(pin.name)} " + (f"{node('GND')} 10Meg" if pin.name[:2] == "P0" else f"{node('GND')} 100k" if
                          pin.name == "RST" else f"{node('VCC')} 30k") for pin in comp.pins if pin.name not in ("VCC", "GND")]
            elif kind in (K.STM32F103, K.STM32F4, K.MSP430G2, K.AT89C2051):     # after a reset
                supply, ground = ("VDD", "VSS") if kind in (K.STM32F103, K.STM32F4) else ("VCC", "GND")
                lines.append(f"R{ref}_pwr {node(supply)} {node(ground)} 500")
                for pin in comp.pins:
                    if pin.name not in (supply, ground):    # the 8051 has weak pull-ups except on the comparator inputs
                        weak = kind == K.AT89C2051 and pin.name not in ("RST", "P1_0", "P1_1")
                        lines.append(f"R{ref}_{pin.name} {node(pin.name)} " + (f"{node(supply)} 30k" if weak else f"{node(ground)} 10Meg"))
            elif kind in (AVR_KINDS | PIC_KINDS) - MCU_KINDS:   # after a reset every pin is an input
                supply = ("VDD", "VSS") if kind in PIC_KINDS else ("VCC", "GND")
                lines.append(f"R{ref}_pwr {node(supply[0])} {node(supply[1])} 500")
                lines += [f"R{ref}_{pin.name} {node(pin.name)} 0 10Meg" for pin in comp.pins if pin.name not in supply]
            elif kind in DEVICE_KINDS:                      # as after power-on; only a live simulation runs the model
                from ..live.devices import make_device
                bare = replace(comp, params={**p, "image": ""}) if "image" in p else comp   # the contents do not matter here
                lines += make_device(bare).lines(node)
            elif kind == K.CAN_TRANSCEIVER:
                lines.append(f"R{ref}_tx {node('TXD')} 0 100k")
                lines.append(f"R{ref}_rx {node('RXD')} 0 100k")
                lines.append(f"R{ref}_term {node('CANH')} {node('CANL')} 120")
                lines.append(f"R{ref}_cm {node('CANL')} 0 100k")
            elif kind == K.VOLTMETER:
                lines.append(f"R{ref} {node('+')} {node('-')} {R_SCOPE_INPUT}")
            elif kind == K.AMMETER:
                lines.append(f"Vsense_am_{ref} {node('+')} {node('-')} 0")
            elif kind == K.WATTMETER:
                lines.append(f"R{ref}_v {node('V+')} {node('V-')} {R_SCOPE_INPUT}")
                lines.append(f"Vsense_wm_{ref} {node('I+')} {node('I-')} 0")
            elif kind == K.LOGIC_STATE:
                level = p["v_high"] if p["high"] else "0"
                lines.append(f"V{ref}_drv {ref}_drv 0 DC {level}")
                lines.append(f"R{ref}_out {node('OUT')} {ref}_drv 100")
            elif kind == K.LOGIC_PROBE:
                lines.append(f"R{ref} {node('IN')} 0 10Meg")
            elif kind == K.MCU_PLACEHOLDER:
                for pin in comp.world_pins():
                    lines.append(f"R{ref}_{pin} {node(pin)} 0 10Meg")  # high-Z sense load
                    level = p.get(pin, "Z")
                    if level in ("0", "5"):  # static digital output through 100 ohm
                        lines.append(f"V{ref}_{pin} {ref}_{pin}_drv 0 DC {level}")
                        lines.append(f"R{ref}_{pin}_o {node(pin)} {ref}_{pin}_drv 100")
        for probe in circuit.probes.values():
            loaded = ext.point_to_node.get(probe.grid_pos)
            if probe.load and loaded and loaded != "0":
                lines.append(f"Rload_{probe.probe_id} {loaded} 0 {probe.load:.9g}")
        if solver := [f"{key}={value}" for key, value in circuit.simulation.items() if key in SOLVER]:
            lines.append(".options " + " ".join(solver))
        if analysis_cmd:
            lines.append(analysis_cmd)
        lines.append(".end")
        return "\n".join(lines) + "\n"
