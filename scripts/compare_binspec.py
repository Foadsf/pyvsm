#!/usr/bin/env python3
"""Compare the built-in controller cores with the processor models of binspec (https://github.com/Foadsf/binspec).

    python scripts/compare_binspec.py msp430 --binspec PATH/TO/binspec --replay PATH/TO/binspec/tests/replay.py

binspec turns machine code into a description of what it computes, from Ghidra's processor models, which
were written independently of PyVSM. Each instruction is put into a small function that loads its operands
from memory and stores all results and flags. The function runs in the PyVSM core, and its description is
evaluated by binspec's own interpreter, both from the same memory. `--write FILE.json.gz` keeps the results that
agree, so that the tests can repeat the comparison without binspec.
"""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import random
import re
import struct
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

WORDS = (0x0000, 0x0001, 0x7FFF, 0x8000, 0xFFFF, 0x0080, 0x007F, 0x00FF, 0x0100, 0x9999, 0x1234, 0xA5C3)


class Program:
    """A function under test: its code, a name, and the memory that it reads and writes."""

    def __init__(self, name: str, code: bytes) -> None:
        self.name, self.code, self.address = name, code, 0


# ---------------------------------------------------------------------------------------------- MSP430
class MSP430:
    arch, origin, end = "msp430", 0xC000, 0xFF00
    # 0x300: r4, r5, r9 and flags in; 0x310: r4..r9 and flags out; 0x320 and 0x330: operands in memory.
    window = range(0x300, 0x340)
    # Ghidra adds to r6 at the end of the instruction, TI's manual says after the operand was read. And an
    # address in r6 that was computed can lead to peripherals or flash.
    uncertain = re.compile(r"@r6\+,(r6|0\(r6\))|r6;.*r6")

    def __init__(self) -> None:
        from pyvsm.silicon.msp430_core import MSP430Core
        self.core = MSP430Core()

    @staticmethod
    def program(name: str, *body: int) -> Program:
        words = [0x4214, 0x300, 0x4215, 0x302, 0x4219, 0x304,           # mov &0x300,r4  &0x302,r5  &0x304,r9
                 0x4036, 0x320, 0x4037, 0x330, 0x4308,                  # mov #0x320,r6  #0x330,r7  #0,r8
                 0x4212, 0x306, *body]                                  # mov &0x306,sr
        for i, reg in enumerate((4, 5, 6, 7, 8, 9, 2)):
            words += [0x4082 | reg << 8, 0x310 + 2 * i]
        return Program(name, struct.pack(f"<{len(words) + 1}H", *words, 0x4130))

    def programs(self, rng: random.Random):
        two = ("mov", "add", "addc", "subc", "sub", "cmp", "dadd", "bit", "bic", "bis", "xor", "and")
        sources = {"r4": (4, 0, ()), "2(r6)": (6, 1, (2,)), "@r6": (6, 2, ()), "@r6+": (6, 3, ()), "#n": (0, 3, (0x9A57,)),
                   "&abs": (2, 1, (0x324,)), "#0": (3, 0, ()), "#1": (3, 1, ()), "#2": (3, 2, ()), "#-1": (3, 3, ()),
                   "#4": (2, 2, ()), "#8": (2, 3, ()), "r5": (5, 0, ())}
        targets = {"r5": (5, 0, ()), "2(r7)": (7, 1, (2,)), "&abs": (2, 1, (0x334,)), "r6": (6, 0, ()), "0(r6)": (6, 1, (0,))}
        singles = []
        for number, mnemonic in enumerate(two, 4):
            for byte in (0, 1):
                for sname, (sreg, smode, sext) in sources.items():
                    for dname, (dreg, dmode, dext) in targets.items():
                        op = number << 12 | sreg << 8 | dmode << 7 | byte << 6 | smode << 4 | dreg
                        singles.append((f"{mnemonic}{'.b' * byte} {sname},{dname}", (op, *sext, *dext)))
        for number, mnemonic in enumerate(("rrc", "swpb", "rra", "sxt")):
            for byte in (0, 1) if mnemonic in ("rrc", "rra") else (0,):
                for sname in ("r4", "2(r6)", "@r6", "@r6+", "&abs"):
                    reg, mode, ext = sources[sname]
                    singles.append((f"{mnemonic}{'.b' * byte} {sname}", (0x1000 | number << 7 | byte << 6 | mode << 4 | reg, *ext)))
        for byte in (0, 1):                                             # push X, pop r8
            for sname, (reg, mode, ext) in sources.items():
                singles.append((f"push{'.b' * byte} {sname}", (0x1200 | byte << 6 | mode << 4 | reg, *ext, 0x4138)))
        for number, mnemonic in enumerate(("jnz", "jz", "jnc", "jc", "jn", "jge", "jl", "jmp")):
            singles.append((mnemonic, (0x2000 | number << 10 | 1, 0x4318)))     # skips `mov #1,r8`
        for name, words in singles:
            yield self.program(name, *words)
        for _ in range(250):                                            # flags that go from one to the next
            picked = [rng.choice(singles) for _ in range(4)]
            yield self.program("; ".join(p[0] for p in picked), *(w for p in picked for w in p[1]))

    def inputs(self, rng: random.Random):
        data = bytearray(0x40)
        for at in range(0, 0x40, 2):
            struct.pack_into("<H", data, at, rng.choice(WORDS) if rng.random() < 0.6 else rng.randrange(65536))
        struct.pack_into("<H", data, 6, rng.randrange(8) | rng.randrange(2) << 8)      # C, Z, N and V
        return bytes(data)

    @staticmethod
    def place(name: str) -> int | None:
        named = re.search(r"RAM([0-9a-f]{4,})$", name)
        return int(named[1], 16) if named else None

    @staticmethod
    def relevant(_program: Program, result: bytes) -> bytes:
        return result

    def run(self, program: Program, data: bytes) -> bytes:
        core, low, high = self.core, self.window.start, self.window.stop
        core.load_code(program.code)
        core.mem[0x120] = 0x80                                          # no watchdog
        core.mem[low:high] = data
        core.regs[1] = 0x3FE - 0x40
        core.mem[0x3BE:0x3C0] = b"\x00\x80"                             # returns to 0x8000
        for _ in range(100):
            core.step()
            if core.regs[0] == 0x8000:
                return bytes(core.mem[low:high])
        raise RuntimeError("did not return")


# ----------------------------------------------------------------------------------------------- 8051
class MCS51:
    arch, origin, end = "8051:BE:16:default", 0, 0x7F00
    XRAM, BITS = 0x20000, 0x30000                                       # apart from the internal RAM of the reference
    window = (*range(0x20, 0x58), *range(XRAM + 0x200, XRAM + 0x208))
    # Ghidra adds the carry to #255 in eight bits and loses it there.
    uncertain = re.compile("(addc|subb) #255")

    def __init__(self) -> None:
        from pyvsm.mcu.mcs51_core import MCS51Core
        self.core = MCS51Core()

    @staticmethod
    def program(name: str, *body: int) -> Program:
        # 0x28: a, b, psw, r2..r5 in. 0x40: a, b, psw, dpl, dph, mark and 0x48: r0..r7 out. 0x50..0x53 and
        # bits 0x20..0x27: operands in memory. r0 = 0x50, r1 = 0x51, dptr = 0x0202.
        code = [0x75, 0x45, 0x00, 0x78, 0x50, 0x79, 0x51, 0x90, 0x02, 0x02, 0x7E, 0x6E, 0x7F, 0x7F]
        for i in range(4):
            code += [0xAA + i, 0x2B + i]                                # mov r2..r5,direct
        code += [0xE5, 0x28, 0x85, 0x29, 0xF0, 0x85, 0x2A, 0xD0, *body, 0x85, 0xD0, 0x42, 0xF5, 0x40, 0x85, 0xF0, 0x41,
                 0x85, 0x82, 0x43, 0x85, 0x83, 0x44]
        for i in range(8):
            code += [0x88 + i, 0x48 + i]
        return Program(name, bytes([*code, 0x22]))

    def programs(self, rng: random.Random):
        singles = []
        rows = (("inc", 0x00), ("dec", 0x10), ("add", 0x20), ("addc", 0x30), ("orl", 0x40), ("anl", 0x50), ("xrl", 0x60),
                ("mov a,", 0xE0), ("subb", 0x90), ("xch", 0xC0))
        for name, row in rows:
            singles += [(f"{name} direct", (row | 5, 0x53)), (f"{name} @r0", (row | 6,)), (f"{name} @r1", (row | 7,)),
                        (f"{name} r2", (row | 10,)), (f"{name} r5", (row | 13,))]
        for name, op in (("add", 0x24), ("addc", 0x34), ("orl", 0x44), ("anl", 0x54), ("xrl", 0x64), ("subb", 0x94), ("mov a,", 0x74)):
            singles += [(f"{name} #{n}", (op, n)) for n in (0x00, 0x01, 0x80, 0xFF, 0x5A)]
        singles += [("nop", (0x00,)), ("inc a", (0x04,)), ("dec a", (0x14,)), ("rr a", (0x03,)), ("rrc a", (0x13,)), ("rl a", (0x23,)), ("rlc a", (0x33,)),
                    ("swap a", (0xC4,)), ("clr a", (0xE4,)), ("cpl a", (0xF4,)), ("mul ab", (0xA4,)), ("div ab", (0x84,)),
                    ("inc dptr", (0xA3,)), ("mov dptr", (0x90, 0xAB, 0xCD)),
                    ("orl direct,a", (0x42, 0x53)), ("orl direct,#", (0x43, 0x53, 0x3C)), ("anl direct,a", (0x52, 0x53)),
                    ("anl direct,#", (0x53, 0x53, 0x3C)), ("xrl direct,a", (0x62, 0x53)), ("xrl direct,#", (0x63, 0x53, 0x3C)),
                    ("mov direct,#", (0x75, 0x53, 0x77)), ("mov @r0,#", (0x76, 0x77)), ("mov r3,#", (0x7B, 0x77)),
                    ("mov direct,direct", (0x85, 0x53, 0x52)), ("mov direct,@r1", (0x87, 0x52)), ("mov direct,r4", (0x8C, 0x52)),
                    ("mov @r0,direct", (0xA6, 0x53)), ("mov r4,direct", (0xAC, 0x53)), ("mov direct,a", (0xF5, 0x53)),
                    ("mov @r1,a", (0xF7,)), ("mov r3,a", (0xFB,)), ("xchd a,@r0", (0xD6,)), ("xchd a,@r1", (0xD7,)),
                    ("push acc, pop direct", (0xC0, 0xE0, 0xD0, 0x53)), ("push direct, pop b", (0xC0, 0x53, 0xD0, 0xF0)),
                    ("movx a,@dptr", (0xE0,)), ("movx @dptr,a", (0xF0,)),
                    ("clr c", (0xC3,)), ("setb c", (0xD3,)), ("cpl c", (0xB3,))]
        for bit in (0x00, 0x0D, 0xE3, 0xF6):                            # 0x20.0, 0x21.5, acc.3 and b.6
            singles += [(f"{n} 0x{bit:02x}", (op, bit)) for n, op in (
                ("clr", 0xC2), ("setb", 0xD2), ("cpl", 0xB2), ("mov c,", 0xA2), ("mov bit,c", 0x92), ("orl c,", 0x72),
                ("orl c,/", 0xA0), ("anl c,", 0x82), ("anl c,/", 0xB0))]
            singles += [(f"{n} 0x{bit:02x}", (op, bit, 3, 0x75, 0x45, 1)) for n, op in (("jb", 0x20), ("jnb", 0x30), ("jbc", 0x10))]
        mark = (0x75, 0x45, 1)                                          # what a taken jump leaves out
        singles += [(n, (*op, 3, *mark)) for n, op in (
            ("jz", (0x60,)), ("jnz", (0x70,)), ("jc", (0x40,)), ("jnc", (0x50,)), ("sjmp", (0x80,)),
            ("djnz r2", (0xDA,)), ("djnz direct", (0xD5, 0x53)), ("cjne a,direct", (0xB5, 0x53)), ("cjne a,#", (0xB4, 0x80)),
            ("cjne @r0,#", (0xB6, 0x80)), ("cjne r4,#", (0xBC, 0x01)))]
        for name, code in singles:
            yield self.program(name, *code)
        plain = [s for s in singles if s[1][-3:] != mark]
        for _ in range(250):
            picked = [rng.choice(plain) for _ in range(4)]
            if not any(p[0].startswith(("mov dptr", "inc dptr", "movx")) for p in picked):
                yield self.program("; ".join(p[0] for p in picked), *(b for p in picked for b in p[1]))

    def inputs(self, rng: random.Random):
        data = bytearray(rng.choice((0, 1, 0x7F, 0x80, 0xFF, 0x0F, 0xF0, rng.randrange(256))) for _ in self.window)
        data[0x2A - 0x20] = rng.choice((0, 0x80))                       # carry; register bank 0
        return bytes(data)

    @classmethod
    def place(cls, name: str) -> int | None:
        named = re.search(r"(INTMEM|EXTMEM|BITS)([0-9a-f]+)$", name)
        return int(named[2], 16) + {"INTMEM": 0, "EXTMEM": cls.XRAM, "BITS": cls.BITS}[named[1]] if named else None

    @staticmethod
    def relevant(program: Program, result: bytes) -> bytes:
        # Ghidra models neither AC, OV of an addition and P, nor user flags after arithmetic.
        flags = 0x84 if program.name in ("mul ab", "div ab") else 0x80
        at = 0x42 - 0x20
        return result[:at] + bytes([result[at] & flags]) + result[at + 1:]

    def run(self, program: Program, data: bytes) -> bytes:
        core = self.core
        core.load_binary(program.code)
        for at, value in zip(self.window, data):
            if at < self.XRAM:
                core.iram[at] = value
            else:
                core.xram[at - self.XRAM] = value
        core.iram[0x60:0x62] = b"\x00\xF0"                              # returns to 0xF000
        core.sfr[1] = 0x61
        for _ in range(100):
            core.step()
            if core.pc == 0xF000:
                return bytes(core.iram[a] if a < self.XRAM else core.xram[a - self.XRAM] for a in self.window)
        raise RuntimeError("did not return")


CORES = {"msp430": MSP430, "8051": MCS51}


# ------------------------------------------------------------------------------------------- reference
def load_replay(path: Path):
    spec = importlib.util.spec_from_file_location("binspec_replay", path)
    replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay)

    class Machine(replay.Machine):
        def primitive(self, name, args):
            if name == "nop":
                return 0, "int32_t"
            for prefix in ("CARRY", "SCARRY", "SBORROW"):
                if name.startswith(prefix) and name[len(prefix):] in ("1", "2", "4"):
                    bits = 8 * int(name[len(prefix):])
                    a, b = (x[0] & (1 << bits) - 1 for x in args)
                    if prefix == "CARRY":
                        return a + b >> bits, "bool"
                    r = a + b if prefix == "SCARRY" else a - b
                    same = ~(a ^ b) if prefix == "SCARRY" else a ^ b
                    return (same & (a ^ r)) >> bits - 1 & 1, "bool"
            return super().primitive(name, args)
    return Machine


def describe(binspec: Path, core, programs: list[Program]) -> dict:
    code = bytearray()
    for p in programs:
        p.address = core.origin + len(code)
        code += p.code
    with tempfile.TemporaryDirectory() as folder:
        blob = Path(folder) / "code.bin"
        blob.write_bytes(code)
        command = [str(binspec), str(blob), "--arch", core.arch, "--base", hex(core.origin), "-f", "json", "-o", str(blob) + ".json"]
        for p in programs:
            command += ["--entry", hex(p.address)]
        subprocess.run(command, check=True, capture_output=True)
        return json.loads(Path(str(blob) + ".json").read_text(encoding="utf-8"))


def evaluate(machine, function, core, data: bytes) -> bytes:
    machine.memory = dict(zip(core.window, data))
    bits = getattr(core, "BITS", None)
    if bits:                                                            # Ghidra: a memory of its own, one bit per address
        given = {bits + n: machine.memory[0x20 + n // 8] >> n % 8 & 1 for n in range(16)}
        machine.memory.update(given)
    machine.top = 0x7000_0000
    machine.enter(function, [])
    for n in range(16 if bits else 0):
        if machine.memory[bits + n] != given[bits + n]:
            machine.memory[0x20 + n // 8] ^= 1 << n % 8
    return bytes(machine.memory.get(a, 0) for a in core.window)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("core", choices=CORES)
    parser.add_argument("--binspec", type=Path, required=True)
    parser.add_argument("--replay", type=Path, required=True)
    parser.add_argument("--inputs", type=int, default=12, help="sets of operands per program")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--show", type=int, default=12, help="differences to print")
    parser.add_argument("--write", type=Path, help="keep the agreeing results for the tests")
    args = parser.parse_args()
    machine_type, core, rng = load_replay(args.replay), CORES[args.core](), random.Random(args.seed)
    programs = [p for p in core.programs(rng) if not (core.uncertain and core.uncertain.search(p.name))]
    batches, batch, size = [], [], 0
    for p in programs:
        if size + len(p.code) > core.end - core.origin:
            batches.append(batch)
            batch, size = [], 0
        batch.append(p)
        size += len(p.code)
    batches.append(batch)
    good, bad, unknown, failed = [], defaultdict(list), defaultdict(int), {}
    for batch in batches:
        model = describe(args.binspec, core, batch)
        for g in model["globals"]:                                      # binspec 0.8.1 gives 0x0 outside of the file
            if (at := core.place(g["name"])) is not None:
                g["address"] = hex(at)
        machine = machine_type(model)
        functions = {int(f["address"], 16): f for f in model["functions"]}
        for p in batch:
            f = functions.get(p.address)
            for _ in range(args.inputs):
                data = core.inputs(rng)
                try:
                    if f is None or f["recovery"] == "failed":
                        raise NotImplementedError("binspec found no function")
                    expected = evaluate(machine, f, core, data)
                except Exception as exc:                                # the reference cannot tell
                    unknown[f"{type(exc).__name__}: {exc}"[:90]] += 1
                    break
                try:
                    result = core.run(p, data)
                except Exception as exc:
                    failed[p.name] = f"{type(exc).__name__}: {exc}"
                    break
                if core.relevant(p, result) == core.relevant(p, expected):
                    good.append((p, data, result))
                else:
                    bad[p.name].append((data, result, expected))
    print(f"{args.core}: {len(programs)} programs, {len(good)} runs agree, {len(bad)} programs differ, "
          f"{len(failed)} stop in PyVSM, {sum(unknown.values())} without a reference")
    for reason, count in sorted(unknown.items(), key=lambda x: -x[1])[:8]:
        print(f"  no reference {count} x {reason}")
    for name, reason in list(failed.items())[:args.show]:
        print(f"  stops: {name}: {reason}")
    for name, cases in list(bad.items())[:args.show]:
        data, result, expected = cases[0]
        print(f"  differs in {len(cases)} of {args.inputs}: {name}\n    input {data.hex(' ', 2)}")
        for at, r, e in zip(core.window, result, expected):
            if r != e:
                print(f"    0x{at:x}: PyVSM {r:02x}, binspec {e:02x}")
    if args.write:
        kept = {}
        for p, data, result in good:
            kept.setdefault(p.code.hex(), {"name": p.name, "runs": []})["runs"].append([data.hex(), result.hex()])
        text = json.dumps({"core": args.core, "programs": kept}, separators=(",", ":")) + "\n"
        args.write.write_bytes(gzip.compress(text.encode("ascii"), 9, mtime=0))
    return 1 if bad or failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
