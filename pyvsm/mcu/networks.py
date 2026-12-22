"""GPIO electrical stamps from native drive directions, never scripted firmware."""
from ..model import CircuitGraph
from ..netlist import NetlistCompiler
from .common import Drive, MCUError


def stamp_gpio(comp, ext, drives: dict[str, Drive], average: dict[str, float] | None = None) -> list[str]:
    """`average` replaces the level of driven pins by their mean level (0..1), e.g. for PWM outputs."""
    vdd_name = "VCC" if comp.kind.value == "ATMEGA328P" else "VDD"
    vss_name = "GND" if comp.kind.value == "ATMEGA328P" else "VSS"
    node = lambda pin: ext.pin_to_node[f"{comp.ref}.{pin}"]
    vdd, vss = node(vdd_name), node(vss_name)
    lines = []
    # The CPU's input pin capacitance/leakage is an explicit minimal model;
    # outputs use 100 ohm drivers and enabled input pullups use 20 kohm.
    for pin in comp.pins:
        if pin.name in (vdd_name, vss_name):
            continue
        name = f"{comp.ref}_{pin.name}"
        lines.append(f"R{name}_sense {node(pin.name)} {vss} 10Meg")
        drive = drives.get(pin.name, Drive(None))
        if drive.level is not None:
            level = drive.level if average is None else average.get(pin.name, drive.level)
            lines.extend([f"B{name}_drive {name}_drv {vss} V={level:.6g}*V({vdd},{vss})",
                          f"R{name}_output {name}_drv {node(pin.name)} 100"])
        elif drive.pullup:
            lines.append(f"R{name}_pullup {vdd} {node(pin.name)} 20k")
    return lines


def extract_circuit(circuit: CircuitGraph):
    compiler = NetlistCompiler()
    ext = compiler.extract(circuit)
    if ext.has_errors:
        raise MCUError("; ".join(d.message for d in ext.diagnostics if d.severity == "error"))
    return compiler, ext


def gpio_inputs(comp, ext, result) -> dict[str, float]:
    ground_name = "GND" if comp.kind.value == "ATMEGA328P" else "VSS"
    ground = result.v(ext.pin_to_node[f"{comp.ref}.{ground_name}"])
    return {p.name: result.v(ext.pin_to_node[f"{comp.ref}.{p.name}"]) - ground
            for p in comp.pins if p.name not in ("VCC", "GND", "VDD", "VSS")}
