"""Build the Cortex-M self test and record QEMU's output as the reference.

    python tests/fixtures/arm/build.py [seed] [-O2]     the committed file: seed 7, -O2
    python tests/fixtures/arm/build.py fpu [NUMBER]     floating point and DSP; NUMBER prints one instruction in detail
    python tests/fixtures/arm/build.py f1               the self test for a Cortex-M3 with STM32F1 registers
    python tests/fixtures/arm/build.py m3               which encodings fault on a Cortex-M3

The Cortex-M3 files run on the stm32vldiscovery machine of QEMU, the others on netduinoplus2.

Needs clang, ld.lld and qemu-system-arm. The random block is generated from the seed: straight-line
data processing, IT blocks, multiplies, bit fields and memory accesses, whose registers are printed.
"""
import random
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


DSP = ("smlabt", "smultb", "smmul", "uxtab", "uxtah", "sxtab", "sxtah")


def random_block(seed: int, count: int = 900, dsp: bool = True) -> str:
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
        choices = [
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
            f"smlabt {r()},{r()},{r()},{r()}", f"smultb {r()},{r()},{r()}", f"smmul {r()},{r()},{r()}", f"mrs {r()},apsr"]
        return rnd.choice(choices if dsp else [c for c in choices if not c.startswith(DSP)])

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


def fpu_probes() -> str:
    """One small function per instruction. s0 to s3 and r4 to r7 are its operands and results."""
    plain, flush, up, down, zero = 0, 0x03000000, 0x00400000, 0x00800000, 0x00C00000
    code = [(f"{op}.f32 s0,s1,s2", mode) for op in ("vadd", "vsub", "vmul", "vnmul", "vdiv", "vmla", "vmls", "vnmla", "vnmls", "vfma",
                                                    "vfms", "vfnma", "vfnms") for mode in (plain, flush)]
    code += [(f"{op}.f32 s0,s1", plain) for op in ("vabs", "vneg", "vmov", "vsqrt", "vcmp", "vcmpe")] + [("vsqrt.f32 s0,s1", flush)]
    code += [("vcmp.f32 s0,#0", plain), ("vcmpe.f32 s0,#0", plain), ("vcmp.f32 s0,s1; vmrs apsr_nzcv,fpscr", plain)]
    code += [(f"vcvt.{to}.f32 s0,s1", plain) for to in ("s32", "u32")] + [(f"vcvt.f32.{of} s0,s1", plain) for of in ("s32", "u32")]
    code += [(f"vcvtr.{to}.f32 s0,s1", mode) for to in ("s32", "u32") for mode in (plain, up, down, zero)]
    code += [(f"vcvt.{kind}.f32 s0,s0,#{n}", plain) for kind in ("s16", "u16", "s32", "u32") for n in (1, 9, 16)]
    code += [(f"vcvt.f32.{kind} s0,s0,#{n}", plain) for kind in ("s16", "u16", "s32", "u32") for n in (1, 9, 16)]
    code += [(f"vcvt{half}.{kind} s0,s1", mode) for half in "bt" for kind in ("f16.f32", "f32.f16") for mode in (plain, 0x04000000)]
    code += [("vmov.f32 s0,#-1.9375; vmov.f32 s1,#0.125; vmov.f32 s2,#31.0", plain), ("vmov r4,s1; vmov s2,r5", plain),
             ("vmov r4,r5,s1,s2; vmov s0,s1,r6,r7", plain), ("vmov r4,r5,d1; vmov d0,r6,r7", plain),
             ("vmov.32 r4,d0[1]; vmov.32 d1[0],r5; vmov.32 d1[1],r6", plain), ("vpush {s0-s2}; vpop {s1-s3}", plain),
             ("vpush {d0-d1}; vldr s3,[sp,#4]; vldr d0,[sp,#8]; add sp,#16", plain),
             ("sub sp,#16; mov r6,sp; vstmia r6!,{s0-s3}; vldmdb r6!,{s1-s2}; vstr s0,[r6,#4]; vldr s3,[r6,#4]; ldrd r4,r5,[sp,#8]; movs r6,#0; add sp,#16", plain),
             ("vmsr fpscr,r4; vmrs r5,fpscr", plain), ("movs r5,#0; cmp r5,#0; it ne; vaddne.f32 s0,s1,s2; it eq; vsubeq.f32 s3,s1,s2", plain)]
    three = [p + k for p in ("s", "q", "sh", "u", "uq", "uh") for k in ("add8", "add16", "asx", "sax", "sub8", "sub16")]
    code += [(f"{op} r7,r4,r5", plain) for op in (*three, "qadd", "qdadd", "qsub", "qdsub", "smuad", "smuadx", "smusd", "smusdx", "usad8",
                                                  "smmul", "smmulr", "smulbb", "smulbt", "smultb", "smultt", "smulwb", "smulwt")]
    code += [(f"{op} r7,r4,r5,r6", plain) for op in ("smlabb", "smlabt", "smlatb", "smlatt", "smlawb", "smlawt", "smlad", "smladx", "smlsd",
                                                     "smlsdx", "smmla", "smmlar", "smmls", "smmlsr", "usada8")]
    code += [(f"{op} r6,r7,r4,r5", plain) for op in ("smlalbb", "smlalbt", "smlaltb", "smlaltt", "smlald", "smlaldx", "smlsld", "smlsldx", "umaal")]
    code += [(f"{op} r7,r4,ror #{n}", plain) for op in ("sxtb16", "uxtb16") for n in (8, 24)]
    code += [(f"{op} r7,r4,r5,ror #{n}", plain) for op in ("sxtab16", "uxtab16", "sxtab", "uxtah") for n in (8, 16)]
    code += [(f"{op} r7,#{n},r4", plain) for op, n in (("ssat16", 1), ("ssat16", 9), ("ssat16", 16), ("usat16", 0), ("usat16", 7), ("usat16", 15))]
    code += [("usub8 r7,r4,r5; sel r6,r4,r5", plain), ("sadd16 r7,r4,r5; mrs r6,apsr; sel r5,r5,r4", plain), ("msr apsr_g,r4; mrs r5,apsr; sel r6,r5,r7", plain),
             ("pkhbt r7,r4,r5,lsl #5; pkhtb r6,r4,r5,asr #11", plain)]
    out = [".syntax unified", ".thumb", ".fpu fpv4-sp-d16", ".text"]
    for i, (body, _) in enumerate(code):
        out += [".p2align 1", ".thumb_func", f"probe_{i}:", "push {r4-r7,lr}", "vldmia r0,{s0-s3}", "ldrd r4,r5,[r0,#16]", "ldrd r6,r7,[r0,#24]",
                "ldr r1,[r0,#32]", "vmsr fpscr,r1", "mov.w r1,#0", "msr apsr_nzcvqg,r1", *body.split("; "),
                "mrs r1,apsr", "vmrs r2,fpscr", "vstmia r0,{s0-s3}", "strd r4,r5,[r0,#16]", "strd r6,r7,[r0,#24]", "strd r2,r1,[r0,#32]",
                "mov.w r1,#0", "vmsr fpscr,r1", "pop {r4-r7,pc}"]
    out += [".section .rodata", ".p2align 2", ".globl probes, probes_end", "probes:"]
    for i, (_, mode) in enumerate(code):
        out += [f".word probe_{i}, name_{i}, {mode}"]
    out += ["probes_end:"]
    for i, (body, mode) in enumerate(code):
        name = body.replace(" ", "_").replace(";", "") + (f"/{mode >> 20:x}" if mode else "")
        out += [f'name_{i}: .asciz "{i}:{name}"']
    return "\n".join(out) + "\n"


def build(seed: int | None, opt: str, elf: Path, work: Path, *defines: str) -> None:
    """The ELF keeps its debug information. Its paths are relative to this directory, also those of the compiler headers."""
    work.mkdir(parents=True, exist_ok=True)
    fpu = seed is None
    asm, obj = work / f"random_{seed}.s", work / f"random_{seed}.o"
    asm.write_text(fpu_probes() if fpu else random_block(seed), encoding="ascii")
    target = ["clang", "--target=thumbv7em-none-eabi", "-mcpu=cortex-m4"]
    resources = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True, check=True).stdout.strip()
    target += ["-mfloat-abi=hard", "-mfpu=fpv4-sp-d16"] if fpu else ["-mfloat-abi=soft"]
    subprocess.run([*target, "-c", str(asm), "-o", str(obj)], check=True)
    subprocess.run([*target, *defines, "-ffreestanding", "-nostdlib", "-gdwarf-5", "-fdebug-compilation-dir=.",
                    f"-ffile-prefix-map={resources}=clang", "-fuse-ld=lld", "-Wl,-z,max-page-size=16", "-Wno-parentheses", opt,
                    "-T", "selftest.ld", "fpu.c" if fpu else "selftest.c", str(obj.resolve()), "-o", str(elf.resolve())], check=True, cwd=HERE)
    data = elf.read_bytes()
    if str(Path.home()).encode() in data or str(HERE).encode() in data or resources.encode() in data:
        raise SystemExit("the ELF file contains paths of this computer")

def m3_probes() -> tuple[str, str]:
    """Assembler and C of the probe: single 32-bit instructions on a Cortex-M3, and whether each faulted.

    Every encoding of the two groups with register-register data processing and multiplication (first half 0xFAxx
    and 0xFBxx, always with r4 to r7), and a few of the other groups that the Cortex-M4 added to or that both have."""
    codes = [(0xFA04 | op << 4, 0xF506 | op2 << 4) for op in range(16) for op2 in range(16)]
    codes += [(0xFB04 | op << 4, ra << 12 | 0x0506 | op2 << 4) for op in range(16) for op2 in range(16) for ra in (7, 15)
              if ra == 7 or op < 8 or op2 == 15]             # elsewhere 15 is a destination: the PC
    codes += [(0xEAC4, 0x0506), (0xEAC4, 0x0526), (0xF324, 0x0507), (0xF3A4, 0x0507), (0xF304, 0x0507), (0xF384, 0x0507),
              (0xF364, 0x0507), (0xF344, 0x0507), (0xF3C4, 0x0507), (0xF04F, 0x0501), (0xEA04, 0x0506), (0xEB14, 0x0506),
              (0xEE30, 0x0A81), (0xEE20, 0x0A81), (0xEEB0, 0x0A40), (0xEEF1, 0xFA10), (0xED2D, 0x0A02), (0xEC45, 0x4A10)]
    asm = [".syntax unified", ".thumb", ".text"]
    for i, (hw, hw2) in enumerate(codes):
        asm += [".p2align 2", ".thumb_func", f"probe_{i}:", "push {r4-r7,lr}", "movs r4,#1", "movs r5,#2", "movs r6,#3",
                "movs r7,#4", f".inst.n 0x{hw:04x}", f".inst.n 0x{hw2:04x}", "pop {r4-r7,pc}"]
    asm += [".section .rodata", ".p2align 2", ".globl probes, probes_end", "probes:"]
    asm += [f".word probe_{i}, 0x{hw << 16 | hw2:08x}" for i, (hw, hw2) in enumerate(codes)]
    asm += ["probes_end:"]
    return "\n".join(asm) + "\n", """
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))
extern uint32_t _estack;
struct probe { void (*run)(void); uint32_t code; };
extern const struct probe probes[], probes_end[];
volatile uint32_t faulted;
static void put(char c) { while (!(REG(0x40013800) & 0x80)) {} REG(0x40013804) = (uint8_t)c; }
static void hex(uint32_t v) { for (int i = 28; i >= 0; i -= 4) put("0123456789abcdef"[v >> i & 15]); }
__attribute__((naked)) void skip(void) {
    __asm volatile("mrs r0, msp\\nldr r1, [r0, #24]\\nadds r1, #4\\nstr r1, [r0, #24]\\n"
                   "ldr r2, =faulted\\nmovs r1, #1\\nstr r1, [r2]\\n"
                   "ldr r0, =0xE000ED28\\nldr r1, [r0]\\nstr r1, [r0]\\nbx lr\\n.ltorg");
}
void Reset_Handler(void) {
    REG(0x40021018) |= 1u << 14; REG(0x40013808) = 16; REG(0x4001380C) = 0x200C;
    faulted = 0;
    for (const struct probe *p = probes; p < probes_end; ++p) {
        faulted = 0;
        p->run();
        hex(p->code); put(' '); put('0' + faulted); put('\\n');
    }
    for (const char *s = "done\\n"; *s; ++s) put(*s);
    for (;;) {}
}
__attribute__((section(".vectors"), used)) void *const vectors[16] = { &_estack, Reset_Handler, skip, skip, skip, skip, skip };
"""


def build_m3(kind: str, work: Path) -> Path:
    """`selftest` or `probe` for the Cortex-M3."""
    work.mkdir(parents=True, exist_ok=True)
    elf = HERE / ("selftest_f1.elf" if kind == "selftest" else "m3_probes.elf")
    asm, obj, source = work / f"m3_{kind}.s", work / f"m3_{kind}.o", HERE / "selftest.c"
    if kind == "selftest":
        asm.write_text(random_block(7, dsp=False), encoding="ascii")
    else:
        source = work / "m3_probes.c"
        text, code = m3_probes()
        asm.write_text(text, encoding="ascii")
        source.write_text(code, encoding="ascii")
    resources = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True, check=True).stdout.strip()
    core = ["clang", "--target=thumbv7em-none-eabi", "-mfloat-abi=soft"]
    subprocess.run([*core, "-mcpu=cortex-m4" if kind == "probe" else "-mcpu=cortex-m3", "-c", str(asm), "-o", str(obj)], check=True)
    subprocess.run(["clang", "--target=thumbv7m-none-eabi", "-mcpu=cortex-m3", "-DSTM32F1", "-ffreestanding", "-nostdlib",
                    "-fdebug-compilation-dir=.", f"-ffile-prefix-map={resources}=clang", "-fuse-ld=lld", "-Wl,-z,max-page-size=16",
                    "-Wno-parentheses", "-O2", "-T", "selftest_f1.ld", str(source.resolve()) if kind == "probe" else source.name,
                    str(obj.resolve()), "-o", str(elf.resolve())], check=True, cwd=HERE)
    data = elf.read_bytes()
    if str(Path.home()).encode() in data or str(HERE).encode() in data or resources.encode() in data:
        raise SystemExit("the ELF file contains paths of this computer")
    return elf


def qemu(elf: Path, seconds: float = 4.0, machine: str = "netduinoplus2") -> str:
    proc = subprocess.Popen(["qemu-system-arm", "-M", machine, "-display", "none", "-monitor", "none", "-serial", "stdio",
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
    if sys.argv[1:2] in (["f1"], ["m3"]):
        elf = build_m3("selftest" if sys.argv[1] == "f1" else "probe", HERE / "_build")
        result = qemu(elf, 20, "stm32vldiscovery")
        elf.with_suffix(".expected").write_text(result, encoding="ascii")
        print(result[-2000:])
        raise SystemExit
    if sys.argv[1:2] == ["fpu"]:
        detail = sys.argv[2:3]
        elf = HERE / "_build" / "detail.elf" if detail else HERE / "fpu.elf"
        build(None, "-O2", elf, HERE / "_build", *(f"-DDETAIL={n}" for n in detail))
        result = qemu(elf, 20)
        (elf if detail else HERE / "fpu").with_suffix(".expected").write_text(result, encoding="ascii")
        print(result)
        raise SystemExit
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    build(seed, sys.argv[2] if len(sys.argv) > 2 else "-O2", HERE / "selftest.elf", HERE / "_build")
    (HERE / "selftest.expected").write_text(qemu(HERE / "selftest.elf"), encoding="ascii")
    print((HERE / "selftest.expected").read_text())
