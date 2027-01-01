"""PIC12F629 XSPICE firmware model placed in the extracted editable circuit."""
import hashlib
import math
import os
from pathlib import Path
import shutil

from ..engine import best_engine
from ..engine.base import build_result
from ..engine.ngspice_cli import find_ngspice_exe, parse_ascii_raw
from ..firmware.runner import find_pic_runtime, validate_hex
from .cli_transport import run_cli
from .common import MCUError, CaptureCancelled
from .circuit_runner import CircuitRunResult
from .networks import stamp_gpio
from ..model import chip_name


def run_pic12(circuit, comp, source, clock, compiler, ext, duration, step,
              workdir, progress, cancelled):
    if chip_name(comp) != "PIC12F629":
        raise MCUError(f"{comp.ref}: batch captures model the PIC12F629 only; use Run for the {chip_name(comp)}")
    if source.suffix.lower() != ".hex":
        raise MCUError("PIC12F629 requires Intel HEX firmware")
    data = source.read_bytes()
    validate_hex(data)
    dll = find_pic_runtime()
    exe = find_ngspice_exe()
    if not dll or not exe:
        raise MCUError("PIC12 capture needs ngspice CLI and PIC14_COSIM_DLL")
    model = Path(os.environ.get("PIC14_PIN_MODEL", str(dll.parent.parent / "pic12f629.lib")))
    digital = Path(os.environ.get("NGSPICE_DIGITAL_CM", str(Path(exe).parent.parent / "lib/ngspice/digital.cm")))
    if not model.is_file() or not digital.is_file():
        raise MCUError("PIC12 pin model or XSPICE digital.cm is unavailable")
    shutil.copyfile(dll, workdir / "firmware.dll")
    shutil.copyfile(model, workdir / "pin_model.lib")
    (workdir / "firmware.hex").write_bytes(data)
    config = workdir / "firmware.cfg"
    config.write_text(f"hex=firmware.hex\nfosc={clock}\npwrt=0.072\ntrace=events.log\n", encoding="ascii")
    node = lambda pin: ext.pin_to_node[f"{comp.ref}.{pin}"]
    engine = best_engine()
    if engine is None:
        raise MCUError("no ngspice engine can qualify the MCU supply")
    initial = engine.run_dc_op(compiler.to_spice(circuit, ext,
                       mcu_lines={comp.ref: stamp_gpio(comp, ext, {})}))
    supply = initial.v(node("VDD")) - initial.v(node("VSS"))
    if not math.isfinite(supply) or not 1 <= supply <= 5.5:
        raise MCUError(f"PIC12 supply must be connected and within 1..5.5 V, measured {supply:g} V")
    pins = " ".join(node(p) for p in ("VDD", "GP5", "GP4", "GP3", "GP2", "GP1", "GP0", "VSS"))
    lines = [".include pin_model.lib", '.model pic_fw d_cosim simulation="firmware.dll"',
             f"X{comp.ref} {pins} PIC12F629 vil={.15*supply:.9g} vih={.25*supply+.8:.9g} "
             f"vils={.2*supply:.9g} vihs={.8*supply:.9g}"]
    # A weak declared input leakage gives unused pins a DC reference. Connected
    # pins still belong to the user's extracted nets, including external loads.
    lines += [f"R{comp.ref}_{p}_sense {node(p)} {node('VSS')} 10Meg" for p in
              ("GP0", "GP1", "GP2", "GP3", "GP4", "GP5")]
    deck = compiler.to_spice(circuit, ext, mcu_lines={comp.ref: lines})
    control = [".control", f'codemodel "{digital.as_posix()}"', "set filetype=ascii",
               "set noaskquit", f"tran {step:g} {duration:g} 0 {step:g}",
               "write out.raw", "quit", ".endc", ".end"]
    deck = deck.rsplit(".end", 1)[0] + "\n".join(control) + "\n"
    (workdir / "deck.cir").write_text(deck, encoding="utf-8")
    environment = {**os.environ, "PIC14_COSIM_CFG": str(config)}
    progress("Executing HEX and circuit together in native ngspice")
    code, log, transport = run_cli([exe, "-b", "-n", str(workdir / "deck.cir")],
                                   cwd=workdir, env=environment, timeout=60)
    if cancelled():
        raise CaptureCancelled("PIC12 capture cancelled; partial data was discarded")
    if code or not (workdir / "out.raw").is_file() or any(t in log.lower() for t in
           ("fatal error", "timestep too small", "error on line", "run simulation(s) aborted")):
        raise MCUError("PIC12 native schematic simulation failed:\n" + log[-3000:])
    simulation = build_result(parse_ascii_raw((workdir / "out.raw").read_text(errors="replace")), log)
    if not simulation.time_s or abs(simulation.time_s[-1] - duration) > duration * 1e-6:
        raise MCUError("PIC12 native result is incomplete")
    trace = (workdir / "events.log").read_text() if (workdir / "events.log").is_file() else ""
    if "cycles=" not in trace:
        raise MCUError("PIC12 runtime did not provide a real CPU event trace")
    observed_supply = simulation.v(node("VDD")) - simulation.v(node("VSS"))
    if abs(observed_supply - supply) > .01:
        raise MCUError("time-varying MCU supply is not qualified by this capture model")
    return CircuitRunResult(simulation, ext, trace, "ngspice XSPICE d_cosim PIC12F629",
            {"firmware_sha256": hashlib.sha256(data).hexdigest(), "supply_v": supply,
             "transport": transport, "deck": deck, "clock_hz": clock})
