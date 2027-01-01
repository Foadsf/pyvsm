"""Compare the built-in PIC cores with gpsim, instruction by instruction.

    python scripts/compare_gpsim.py                      random programs of all three instruction sets
    python scripts/compare_gpsim.py --seeds 20           more of them
    python scripts/compare_gpsim.py --prove              show that deliberate errors in the core are found
    python scripts/compare_gpsim.py --record tests/fixtures/pic/gpsim_reference.json
    python scripts/compare_gpsim.py --registers          the register addresses of `pic_chips.py` against gpsim

Both run the same program without peripherals. Compared before every next instruction: program counter, W,
STATUS, cycle count and the file select registers; at the end the whole general purpose memory. It needs
gpsim as the gpsim backend does (WSL on Windows, PYVSM_BACKEND_ROOT). `--record` stores what gpsim does, so
that the test suite can compare the core without gpsim.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from pic_asm import assemble                                            # noqa: E402
from pic_random import mid_program, pic18_program                       # noqa: E402
from pyvsm.backends.common import WslRuntime, execute, to_wsl           # noqa: E402
from pyvsm.backends.gpsim_hex import gpsim_image                        # noqa: E402
from pyvsm.silicon.pic_chips import CHIPS                               # noqa: E402
from pyvsm.silicon.pic_core import PicCore, make_core                   # noqa: E402

FAMILIES = {
    "mid": ("PIC16F877A", "p16f877a", 0x3FF2, lambda seed: mid_program(seed), (("fsr", 0x04),)),
    "enhanced": ("PIC16F1847", "p16f1847", (0x3FE4, 0x1FFF), lambda seed: mid_program(seed, True),
                 (("fsr0l", 0x04), ("fsr0h", 0x05), ("fsr1l", 0x06), ("fsr1h", 0x07), ("bsr", 0x08))),
    "pic18": ("PIC18F452", "p18f452", {1: 0x22, 3: 0x00, 6: 0x81}, pic18_program,
              (("fsr0l", 0xFE9), ("fsr1l", 0xFE1), ("fsr2l", 0xFD9), ("bsr", 0xFE0), ("prodl", 0xFF3), ("prodh", 0xFF4),
               ("fsr0h", 0xFEA))),
}
STEPS = 1500


def run_gpsim(chip: str, processor: str, hex_text: str, extra, steps: int) -> tuple[list[tuple], dict[int, int]]:
    """(the state after each instruction, the data memory at the end)."""
    runtime = WslRuntime()
    with tempfile.TemporaryDirectory(prefix="pyvsm_cmp_") as folder:
        firmware = Path(folder) / "random.hex"
        firmware.write_text(hex_text, encoding="ascii")
        commands = []
        for _ in range(steps):
            commands += ["step 1", "cycles", f"{processor}.pc", f"{processor}.W", f"{processor}.status",
                         *(f"reg(0x{address:x})" for _, address in extra)]
        script = Path(folder) / "run.stc"
        script.write_bytes("\n".join([*commands, "dump r", "quit", ""]).encode("ascii"))
        with gpsim_image(firmware) as image:
            result = execute(runtime.command(runtime.simulator("PIC"), ["-i", "-p", processor, to_wsl(image), "-c", to_wsl(script)]), 600)
    text = result.stdout
    states, current = [], None
    for line in text.splitlines():
        if found := re.match(r"(\d+) = 0x[0-9a-fA-F]+$", line):
            current = [int(found[1])]
        elif current is not None and (found := re.match(r"(?:pc|W|status) = 0x([0-9a-fA-F]+)$", line)):
            current.append(int(found[1], 16))
        elif current is not None and (found := re.match(r"\S+\[0x[0-9a-f]+\] = 0x([0-9a-fA-F]+)", line)):
            current.append(int(found[1], 16))
        if current is not None and len(current) == 4 + len(extra):
            states.append(tuple(current))
            current = None
    memory = {}
    for line in text.splitlines():
        if found := re.match(r"([0-9a-f]{3,4}):  ((?:(?:[0-9a-f]{2}|--) ){16})", line):
            base = int(found[1], 16)
            memory.update((base + k, int(byte, 16)) for k, byte in enumerate(found[2].split()) if byte != "--")
    if len(states) != steps or not memory:
        raise SystemExit(f"gpsim gave {len(states)} of {steps} states:\n{text[-3000:]}{result.stderr[-2000:]}")
    return states, memory


def core_for(chip: str, hex_text: str) -> PicCore:
    core = make_core(chip, 4e6)
    with tempfile.TemporaryDirectory() as folder:
        firmware = Path(folder) / "random.hex"
        firmware.write_text(hex_text, encoding="ascii")
        core.load_file(firmware)
    return core


def state_of(core: PicCore, extra) -> tuple:
    pic18 = core.chip.family == "pic18"
    registers = [core.mem[address] for _, address in extra]
    return (core.cycles, core.pc * 2 if pic18 else core.pc, core.w, core.mem[core.R["STATUS"]], *registers)


def ram(chip: str) -> list[int]:
    return [a for first, last in CHIPS[chip].ram for a in range(first, last + 1)]


def masked(chip: str, state: tuple) -> tuple:
    """Without OV on the PIC18: gpsim sets it wrongly for some additions (0x7F + 0xFF), so `differences`
    checks the core's OV against signed arithmetic instead."""
    return (*state[:3], state[3] & ~8, *state[4:]) if CHIPS[chip].family == "pic18" else state


def _check_overflow(core: PicCore, out: list[str]) -> None:
    original = core._add

    def signed(v):
        return v - 256 if v & 0x80 else v

    def add(a, d, x, y, carry=0):
        original(a, d, x, y, carry)
        expected = not -128 <= signed(x) + signed(y) + carry <= 127
        if bool(core.mem[0xFD8] & 8) != expected:
            out.append(f"OV after {x:02x} + {y:02x} + {carry} is {not expected}")
    core._add = add


def differences(core: PicCore, extra, states, memory, limit: int = 3) -> list[str]:
    out, history = [], []
    chip = core.chip.name
    if core.chip.family == "pic18":
        _check_overflow(core, out)
        core._code = [None] * len(core._code)                 # instructions hold the method they found
    names = ("cycles", "pc", "W", "status", *(name for name, _ in extra))
    for number, theirs in enumerate(states):
        pc = core.pc
        core.step()
        history.append(f"{pc:04x}:{core.flash[pc]:04x}")
        mine, theirs = masked(chip, state_of(core, extra)), masked(chip, theirs)
        if mine != theirs:
            wrong = " ".join(f"{name}={a:x}/{b:x}" for name, a, b in zip(names, mine, theirs) if a != b)
            out.append(f"step {number} after {' '.join(history[-4:])}: {wrong} (core/gpsim)")
            if len(out) >= limit or mine[:2] != theirs[:2]:
                return out
            break
    wrong = [f"{a:03x}={core.mem[a]:02x}/{memory[a]:02x}" for a in ram(core.chip.name) if a in memory and core.mem[a] != memory[a]]
    if wrong:
        out.append("memory (core/gpsim): " + " ".join(wrong[:12]))
    return out


def program(family: str, seed: int) -> tuple[str, str]:
    chip, _, config, source, _ = FAMILIES[family]
    return chip, assemble(source(seed), chip, config)


def checksum(chip: str, states, memory) -> dict:
    return {"states": zlib.crc32(repr([masked(chip, state) for state in states]).encode()), "memory": zlib.crc32(bytes(memory.get(a, 0) for a in ram(chip)))}


def reference(family: str, seed: int, steps: int = STEPS):
    chip, hex_text = program(family, seed)
    _, processor, _, _, extra = FAMILIES[family]
    return chip, hex_text, extra, *run_gpsim(chip, processor, hex_text, extra, steps)


# ------------------------------------------------------------ deliberate errors
def _mutants() -> dict:
    """Name: (family, attribute, replacement made from the original method). Each is one plausible slip."""
    from pyvsm.silicon.pic18_core import Pic18Core

    def carry(method):
        def wrong(self, a, d, x, y, c=0):
            method(self, a, d, x, y, c)
            self.mem[self.R["STATUS"]] ^= 2 if (x & 15) + (y & 15) + c == 15 else 0
        return wrong

    def flag(bit):
        def make(method):
            def wrong(self, *args):
                method(self, *args)
                self.mem[self.R["STATUS"]] |= bit
            return wrong
        return make

    def slow(method):
        def wrong(self, *args):
            method(self, *args)
            self.cycles += 1
        return wrong

    def no_cycle(method):
        def wrong(self, *args):
            method(self, *args)
            self.cycles -= 1
        return wrong

    def other(name, cls=PicCore):
        return lambda method: getattr(cls, name)

    out = {}
    for family, cls in (("mid", PicCore), ("enhanced", PicCore), ("pic18", Pic18Core)):
        out.update({
            f"{family}: digit carry": (family, cls, "_add", carry),
            f"{family}: skip costs nothing": (family, cls, "_skip", no_cycle),
            f"{family}: incf as decf": (family, cls, "i_incf", other("i_decf", cls)),
            f"{family}: swapf as comf": (family, cls, "i_swapf", other("i_comf", cls)),
            f"{family}: retlw too slow": (family, cls, "i_retlw", slow),
            f"{family}: iorlw as xorlw": (family, cls, "i_iorlw", other("i_xorlw", cls)),
            f"{family}: bsf as bcf": (family, cls, "i_bsf", other("i_bcf", cls)),
        })
    out.update({
        "mid: movf sets no zero flag": ("mid", PicCore, "_logic", lambda method: lambda self, a, d, value: self._store(a, d, value)),
        "mid: rrf keeps carry": ("mid", PicCore, "i_rrf", lambda method: lambda self, f, d: self._store(self.data(f), d, self.read(self.data(f)) >> 1)),
        "enhanced: asrf as lsrf": ("enhanced", PicCore, "i_asrf", other("i_lsrf")),
        "enhanced: subwfb as subwf": ("enhanced", PicCore, "i_subwfb", other("i_subwf")),
        "enhanced: moviw sets no flag": ("enhanced", PicCore, "_moviw_from", lambda method: lambda self, a: setattr(self, "w", self.read(a))),
        "enhanced: brw off by one": ("enhanced", PicCore, "i_brw", lambda method: lambda self, a, b: (method(self, a, b), setattr(self, "pc", self.pc + 1))),
        "pic18: overflow lost": ("pic18", Pic18Core, "_add", lambda method: lambda self, *a: (method(self, *a), self._status(8, 0))),
        "pic18: negative lost": ("pic18", Pic18Core, "_nz", lambda method: lambda self, value: method(self, value) & ~16),
        "pic18: daw without carry": ("pic18", Pic18Core, "i_daw", flag(0)),
        "pic18: mulwf keeps PRODH": ("pic18", Pic18Core, "i_mulwf", lambda method: lambda self, f, a: self.mem.__setitem__(0xFF3, self.read(self.data(f, a)) * self.w & 0xFF)),
        "pic18: fast return forgets": ("pic18", Pic18Core, "_restore", lambda method: lambda self: None),
        "pic18: tblrd keeps pointer": ("pic18", Pic18Core, "_table", lambda method: lambda self, mode: method(self, 0)),
        "pic18: movff one cycle": ("pic18", Pic18Core, "i_movff", no_cycle),
        "pic18: rlncf as rrncf": ("pic18", Pic18Core, "i_rlncf", other("i_rrncf", Pic18Core)),
    })
    del out["pic18: daw without carry"]
    out["pic18: daw does nothing"] = ("pic18", Pic18Core, "i_daw", lambda method: lambda self, a, b: None)
    return out


def prove(seeds: int) -> int:
    """Every deliberate error has to change the result of some random program."""
    references = {family: [reference(family, seed) for seed in range(seeds)] for family in FAMILIES}
    missed = []
    mutants = _mutants()
    for name, (family, cls, attribute, make) in mutants.items():
        own = attribute in vars(cls)
        original = getattr(cls, attribute)
        setattr(cls, attribute, make(original))
        try:
            found = False
            for chip, hex_text, extra, states, memory in references[family]:
                try:
                    found = bool(differences(core_for(chip, hex_text), extra, states, memory))
                except Exception:                           # the broken core ran into the weeds
                    found = True
                if found:
                    break
        finally:
            if own:
                setattr(cls, attribute, original)
            else:
                delattr(cls, attribute)
        print(f"{'found ' if found else 'MISSED'} {name}", flush=True)
        if not found:
            missed.append(name)
    print(f"{len(mutants) - len(missed)} of {len(mutants)} deliberate errors found")
    return bool(missed)


def registers() -> int:
    """Ask gpsim which register it keeps at every address of the chip tables."""
    alias = {"PORTA": "porta gpio", "TRISA": "trisa trisio", "WPUA": "wpua wpu", "IOCA": "ioca ioc", "EEDATA": "eedata eedat eedatl pmdatl",
             "EEDATH": "eedath eedatah pmdath", "EEADR": "eeadr eeadrl pmadr", "EEADRH": "eeadrh pmadrh", "EECON1": "eecon1 pmcon1",
             "SSPBUF": "sspbuf ssp1buf", "SSPADD": "sspadd ssp1add", "SSPCON": "sspcon sspcon1 ssp1con ssp1con1",
             "SSPCON2": "sspcon2 ssp1con2", "SSPCON3": "sspcon3 ssp1con3", "SSPMSK": "sspmsk ssp1msk", "SSPSTAT": "sspstat ssp1stat",
             "SPBRG": "spbrg spbrgl", "BAUDCON": "baudcon baudctl", "VRCON": "vrcon cvrcon", "OPTION": "option_reg",
             "CMCON": "cmcon cmcon0", "ADRESH": "adresh adres", "WREG": "wreg w", "APFCON": "apfcon apfcon0", "PWM1CON": "pwm1con eccp1del"}
    runtime = WslRuntime()
    wrong = 0
    with tempfile.TemporaryDirectory(prefix="pyvsm_cmp_") as folder:
        firmware = Path(folder) / "nop.hex"
        firmware.write_text(":020000000000FE\n:00000001FF\n", encoding="ascii")
        for name, chip in CHIPS.items():
            processor = name.lower().replace("pic", "p").replace("p16f84a", "p16f84")
            script = Path(folder) / "ask.stc"
            script.write_bytes("".join(f"reg(0x{a:x})\n" for a in chip.regs.values()).encode() + b"quit\n")
            result = execute(runtime.command(runtime.simulator("PIC"), ["-i", "-p", processor, to_wsl(firmware), "-c", to_wsl(script)]), 120)
            found = {int(a, 16): n.lower().split(".")[-1] for n, a in re.findall(r"([A-Za-z_0-9.]+)\[0x([0-9a-f]+)\] =", result.stdout)}
            if not found:
                print(f"{name}: gpsim does not know this chip")
                continue
            differ = [f"{reg}@{at:X}={found.get(at)}" for reg, at in chip.regs.items()
                      if found.get(at) not in alias.get(reg, reg.lower()).split()]
            print(f"{name}: {len(chip.regs) - len(differ)} of {len(chip.regs)} agree", *differ, flush=True)
            wrong += sum(not d.split("=")[1].startswith("invreg") for d in differ)
    return bool(wrong)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seeds", type=int, default=6)
    parser.add_argument("--family", choices=FAMILIES, action="append")
    parser.add_argument("--prove", action="store_true")
    parser.add_argument("--record", type=Path, metavar="FILE")
    parser.add_argument("--registers", action="store_true")
    args = parser.parse_args()
    if args.registers:
        return registers()
    if args.prove:
        return prove(args.seeds)
    recorded, failed = [], 0
    for family in args.family or FAMILIES:
        total = 0
        for seed in range(args.seeds):
            chip, hex_text, extra, states, memory = reference(family, seed)
            found = differences(core_for(chip, hex_text), extra, states, memory)
            total += len(states)
            failed += bool(found)
            for line in found:
                print(f"{family} seed {seed}: {line}")
            recorded.append({"family": family, "seed": seed, "chip": chip, "steps": len(states), "hex": zlib.crc32(hex_text.encode()),
                             **checksum(chip, states, memory)})
        print(f"{family}: {args.seeds} programs, {total} instructions compared", flush=True)
    print(f"{failed} programs differ")
    if args.record and not failed:
        args.record.parent.mkdir(parents=True, exist_ok=True)
        args.record.write_text(json.dumps({"source": "gpsim 0.32.1, recorded by scripts/compare_gpsim.py --record", "programs": recorded},
                                          indent=1) + "\n", encoding="utf-8", newline="\n")
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
