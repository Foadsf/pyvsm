"""SPICE deck generation; installed external device models are resolved explicitly."""

from __future__ import annotations

from ..model import (GATE_KINDS, LOGIC_KINDS, MCU_KINDS, SEGMENTS, CircuitGraph, ComponentKind as K,
                     parse_spice_value)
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
                   K.PATTERN_GEN: "V", K.SIGNAL_GEN: "V", K.COUNTER_TIMER: "R",
                   K.I2C_DEBUGGER: "R", K.SPI_DEBUGGER: "R", K.VOLTMETER: "R", K.AMMETER: "V",
                   K.WATTMETER: "V", K.LOGIC_STATE: "V", K.LOGIC_PROBE: "R", K.DCLOCK: "V",
                   K.RELAY_SPDT: "S", K.DC_MOTOR: "R", K.BUZZER: "R", K.OPTOCOUPLER: "X",
                   K.TRANSFORMER: "L", K.REGULATOR_7805: "B", K.LED_BARGRAPH: "D", K.LCD_16X2: "R",
                   K.CD4518: "X", K.SN7448: "X", K.SEVEN_SEG: "D", K.PNP: "Q", K.NMOS: "M",
                   K.PMOS: "M", K.I_SOURCE: "I", K.NET_LABEL: "N", K.POWER_RAIL: "V", K.AND2: "X",
                   K.OR2: "X", K.NAND2: "X", K.NOR2: "X", K.XOR2: "X", K.NOT1: "X", K.DFF: "X"}
_LOGIC_PINS = {K.CD4518: ("CLK", "E", "MR", "Q0", "Q1", "Q2", "Q3"),
               K.SN7448: ("A", "B", "C", "D", "BI/RBO", "RBI", "LT", *(f"Q{s}" for s in SEGMENTS)),
               K.AND2: ("A", "B", "Y"), K.OR2: ("A", "B", "Y"), K.NAND2: ("A", "B", "Y"),
               K.NOR2: ("A", "B", "Y"), K.XOR2: ("A", "B", "Y"), K.NOT1: ("A", "Y"),
               K.DFF: ("D", "CLK", "RST", "Q", "QN")}
# Oscilloscope channel input resistance: high enough to be negligible in these circuits,
# finite so an unused channel still has a DC path to ground.
R_SCOPE_INPUT = "1G"


def element_name(kind: K, ref: str) -> str:
    if kind in MCU_KINDS:
        return "X" + ref
    if kind in _ELEMENT_PREFIX:
        return _ELEMENT_PREFIX[kind] + ref
    prefix = {K.V_SOURCE: "V", K.RESISTOR: "R", K.CAPACITOR: "C", K.INDUCTOR: "L",
              K.DIODE: "D", K.NPN: "Q", K.GND: "G"}[kind]
    return ref if ref.upper().startswith(prefix) else prefix + ref


def sense_name(ref: str) -> str:
    """Name of the 0 V current-sense source inside an LED (its branch current is the LED current)."""
    return f"Vsense_{ref}"


class NetlistCompiler:
    def extract(self, circuit: CircuitGraph) -> ExtractedNetlist:
        return extract_netlist(circuit)

    def to_spice(self, circuit: CircuitGraph, extracted: ExtractedNetlist | None = None,
                 analysis_cmd: str | None = None,
                 initial_conditions: dict[str, float] | None = None,
                 mcu_lines: dict[str, list[str]] | None = None,
                 ac_source: str | None = None) -> str:
        """Build a deck. `initial_conditions` maps C/L refs to start voltage/current (IC=...).
        `analysis_cmd` (e.g. '.tran 1u 1m uic') is optional; engines add their own when it is omitted."""
        ext = extracted or self.extract(circuit)
        ic = initial_conditions or {}
        n = ext.pin_to_node
        lines = ["* PyVSM generated netlist"]
        ac_target = ac_source
        if ac_target == "auto":
            ac_target = next((c.ref for c in circuit.components.values()
                              if c.kind in (K.V_SOURCE, K.SIGNAL_GEN)), None)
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
            p = create_component(kind, ref, comp.grid_pos, comp.rotation_deg, comp.params).params
            p = {key: value.replace("µ", "u") if isinstance(value, str) else value
                 for key, value in p.items()}

            def node(pin: str) -> str:
                return n[f"{ref}.{pin}"]

            name = element_name(kind, ref)
            if kind in MCU_KINDS:
                if mcu_lines is None or ref not in mcu_lines:
                    raise ValueError(f"{ref}: firmware MCU requires the circuit firmware runner; a static SPICE export cannot execute it")
                lines.extend(mcu_lines[ref])
                continue
            if kind in (K.GND, K.NET_LABEL):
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
                lines.append(f"{name} {node('A')} {ref}_mid DLED")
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
                    lines.append(f"{name}_D{bit} {node(f'D{bit}')} 0 PWL({' '.join(pts)})")
            elif kind in LOGIC_KINDS:
                sub = ("PYVSM_4518" if kind == K.CD4518 else
                       ("PYVSM_7448" if kind == K.SN7448 else f"PYVSM_{kind.value}"))
                lines.append(f"{name} " + " ".join(node(pin) for pin in _LOGIC_PINS[kind]) + f" {sub}")
            elif kind == K.SEVEN_SEG:
                for segment in SEGMENTS:
                    lines.append(f"{name}_{segment} {node(segment)} {node('COM')} DLED")
            elif kind in (K.OSCILLOSCOPE, K.LOGIC_ANALYSER, K.VIRTUAL_TERMINAL,
                          K.COUNTER_TIMER, K.I2C_DEBUGGER, K.SPI_DEBUGGER):
                for pin in comp.world_pins():
                    lines.append(f"R{ref}_{pin} {node(pin)} 0 {R_SCOPE_INPUT}")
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
                    tau = max(1e-9, period / 5.0)
                    tail = f" EXP({off:.9g} {off + amp:.9g} 0 {tau:.9g} {period / 2.0:.9g} {tau:.9g})"
                else:  # SFFM
                    mf = parse_spice_value(p["mod_freq"])
                    mi = parse_spice_value(p["mod_index"])
                    tail = f" SFFM({off:.9g} {amp:.9g} {freq:.9g} {mi:.9g} {mf:.9g})"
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
                lines.append(f"Vsense_mot_{ref} {ref}_s {node('-')} 0")
            elif kind == K.BUZZER:
                lines.append(f"R{ref}_bz {node('+')} {node('-')} {p['r_load']}")
            elif kind == K.OPTOCOUPLER:
                ctr = parse_spice_value(p["ctr"])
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
        if analysis_cmd:
            lines.append(analysis_cmd)
        lines.append(".end")
        return "\n".join(lines) + "\n"
