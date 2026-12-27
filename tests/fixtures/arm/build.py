"""Build the Cortex-M self test and record QEMU's output as the reference.

    python tests/fixtures/arm/build.py [seed] [-O2]     the committed file: seed 7, -O2

Needs clang, ld.lld and qemu-system-arm. The random block is generated from the seed: straight-line
data processing, IT blocks, multiplies, bit fields and memory accesses, whose registers are printed.
"""
import random
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def random_block(seed: int, count: int = 900) -> str:
    rnd = random.Random(seed)
    low, regs = [f"r{i}" for i in range(8)], [f"r{i}" for i in range(12)]
    conds = "eq ne cs cc mi pl vs vc hi ls ge lt gt le".split()
    out = [".syntax unified", ".thumb", ".globl random_block", ".type random_block,%function", "random_block:",
           "push {r4-r11,lr}", "sub sp,#64", "str r0,[sp,#60]", "mov lr,r0", "ldm lr,{r0-r12}", "mov lr,r12"]

    def imm():
        byte = rnd.randrange(128, 256)
        return rnd.choice([rnd.randrange(256), byte << rnd.randrange(1, 24), byte * 0x10001, byte * 0x01000100, byte * 0x01010101])

    def one(cond="") -> str:
        r, l = (lambda: rnd.choice(regs)), (lambda: rnd.choice(low))
        s = rnd.choice(["", "s"])
        sh = rnd.choice(["", f",lsl #{rnd.randrange(1, 32)}", f",lsr #{rnd.randrange(1, 33)}", f",asr #{rnd.randrange(1, 33)}",
                         f",ror #{rnd.randrange(1, 32)}", ",rrx"])
        lsb = rnd.randrange(32)
        width = rnd.randrange(1, 33 - lsb)
        op3 = rnd.choice("add adc sub sbc rsb and orr eor bic orn".split())
        if cond:
            s16 = rnd.choice("add sub".split())
            return rnd.choice([f"{s16}{cond} {l()},{l()},{l()}", f"mov{cond} {l()},#{rnd.randrange(256)}", f"lsl{cond} {l()},{l()},#{rnd.randrange(1, 32)}",
                               f"{op3}{cond}.w {r()},{r()},{r()}{sh}", f"cmp{cond} {l()},{l()}", f"mul{cond} {(x := l())},{l()},{x}"])
        return rnd.choice([
            f"{op3}{s}.w {r()},{r()},{r()}{sh}", f"{op3}{s}{'' if op3 in ('adc', 'sbc', 'orn') else '.w'} {r()},{r()},#{imm()}", f"{rnd.choice(['mov', 'mvn'])}{s}.w {r()},#{imm()}",
            f"{rnd.choice(['lsl', 'lsr', 'asr', 'ror'])}{s}.w {r()},{r()},{r()}", f"{rnd.choice('cmp cmn tst teq'.split())}.w {r()},{r()}{sh}",
            f"{rnd.choice(['adds', 'subs'])} {l()},{l()},{l()}", f"{rnd.choice(['adds', 'subs'])} {(x := l())},{x},#{rnd.randrange(256)}",
            f"{rnd.choice('adcs sbcs ands orrs eors bics lsls lsrs asrs rors'.split())} {(x := l())},{x},{l()}", f"mvns {l()},{l()}", f"rsbs {l()},{l()},#0",
            f"add {(x := r())},{x},{r()}", f"cmp {r()},{r()}", f"movw {r()},#{rnd.randrange(65536)}", f"movt {r()},#{rnd.randrange(65536)}",
            f"addw {r()},{r()},#{rnd.randrange(4096)}", f"subw {r()},{r()},#{rnd.randrange(4096)}",
            f"mla {r()},{r()},{r()},{r()}", f"mls {r()},{r()},{r()},{r()}", f"udiv {r()},{r()},{r()}", f"sdiv {r()},{r()},{r()}",
            "{} {},{},{},{}".format(rnd.choice("umull smull umlal smlal".split()), *rnd.sample(regs, 2), r(), r()),
            f"{rnd.choice('uxtb uxth sxtb sxth rev rev16 revsh'.split())} {l()},{l()}", f"{rnd.choice('uxtb uxth sxtb sxth'.split())}.w {r()},{r()},ror #{8 * rnd.randrange(4)}",
            f"{rnd.choice('uxtab uxtah sxtab sxtah'.split())} {r()},{r()},{r()},ror #{8 * rnd.randrange(1, 4)}", f"clz {r()},{r()}", f"rbit {r()},{r()}",
            f"{rnd.choice(['ubfx', 'sbfx'])} {r()},{r()},#{lsb},#{width}", f"bfi {r()},{r()},#{lsb},#{width}", f"bfc {r()},#{lsb},#{width}",
            f"usat {r()},#{rnd.randrange(32)},{r()},lsl #{rnd.randrange(1, 32)}", f"ssat {r()},#{rnd.randrange(1, 33)},{r()},asr #{rnd.randrange(1, 32)}",
            f"smlabt {r()},{r()},{r()},{r()}", f"smultb {r()},{r()},{r()}", f"smmul {r()},{r()},{r()}", f"mrs {r()},apsr"])

    slot = lambda size: rnd.randrange(0, 48, size)
    n = islands = 0
    while n < count:
        kind = rnd.random()
        if kind < .12:
            cond = rnd.choice(conds)
            other = conds[conds.index(cond) ^ 1]
            pattern = rnd.choice(["", "t", "e", "tt", "te", "et", "ee", "ttt", "tee", "ete"])
            out.append(f"it{pattern} {cond}")
            body = [one(cond), *(one(cond if x == "t" else other) for x in pattern)]
            body = [b if not b.startswith("cmp") or i == len(body) - 1 else "nop" + b[3:5] for i, b in enumerate(body)]
            out += body
            n += len(body)
        elif kind < .25:
            size, suffix = rnd.choice([(4, ""), (2, "h"), (1, "b")])
            a, b, off = rnd.choice(regs), rnd.choice(regs), slot(size)
            sign = rnd.choice(["", "s"]) if size < 4 else ""
            out += [f"str{suffix}.w {a},[sp,#{off}]", f"ldr{sign}{suffix}.w {b},[sp,#{off}]"]
            if rnd.random() < .3:
                x, y = rnd.sample(regs, 2)
                off = slot(8)
                out += [f"strd {x},{y},[sp,#{off}]", f"ldrd {y},{x},[sp,#{off}]"]
            n += 2
        else:
            out.append(one())
            n += 1
        # Fold the flags and one register into lr after every step, so nothing can be masked later.
        out += ["mrs r12,apsr", "eor.w lr,r12,lr,ror #29", f"add.w lr,lr,r{len(out) % 12}"]
        if rnd.random() < .25:
            x = rnd.choice(regs)
            out += [f"movw {x},#{rnd.randrange(65536)}", f"movt {x},#{rnd.randrange(65536)}"]
        if len(out) // 200 != islands:
            islands = len(out) // 200
            out += ["b.w 1f", ".ltorg", "1:"]
    # Flags become part of the state; the stack slots were written before they are ever read.
    out[11:11] = [f"str r{i % 12},[sp,#{4 * i}]" for i in range(15)]
    out += ["mov r12,lr", "ldr lr,[sp,#60]", "stm lr,{r0-r12}", "add sp,#64", "pop {r4-r11,pc}"]
    return "\n".join(out) + "\n"


def build(seed: int, opt: str, elf: Path, work: Path) -> None:
    """The ELF keeps its debug information. Its paths are relative to this directory, also those of the compiler headers."""
    work.mkdir(parents=True, exist_ok=True)
    asm, obj = work / f"random_{seed}.s", work / f"random_{seed}.o"
    asm.write_text(random_block(seed), encoding="ascii")
    target = ["clang", "--target=thumbv7em-none-eabi", "-mcpu=cortex-m4"]
    resources = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run([*target, "-c", str(asm), "-o", str(obj)], check=True)
    subprocess.run([*target, "-mfloat-abi=soft", "-ffreestanding", "-nostdlib", "-gdwarf-5", "-fdebug-compilation-dir=.",
                    f"-ffile-prefix-map={resources}=clang", "-fuse-ld=lld", "-Wl,-z,max-page-size=16", "-Wno-parentheses", opt,
                    "-T", "selftest.ld", "selftest.c", str(obj.resolve()), "-o", str(elf.resolve())], check=True, cwd=HERE)
    data = elf.read_bytes()
    if str(Path.home()).encode() in data or str(HERE).encode() in data or resources.encode() in data:
        raise SystemExit("the ELF file contains paths of this computer")

def qemu(elf: Path, seconds: float = 4.0) -> str:
    proc = subprocess.Popen(["qemu-system-arm", "-M", "netduinoplus2", "-display", "none", "-monitor", "none", "-serial", "stdio",
                             "-kernel", str(elf)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
    lines = []
    import threading
    killer = threading.Timer(seconds, proc.kill)
    killer.start()
    for line in proc.stdout:
        lines.append(line.rstrip("\r\n"))
        if line.startswith(("done", "fault")):
            break
    killer.cancel()
    proc.kill()
    proc.wait()
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    build(seed, sys.argv[2] if len(sys.argv) > 2 else "-O2", HERE / "selftest.elf", HERE / "_build")
    (HERE / "selftest.expected").write_text(qemu(HERE / "selftest.elf"), encoding="ascii")
    print((HERE / "selftest.expected").read_text())
