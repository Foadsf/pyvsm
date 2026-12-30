"""Translation of AVR code that runs often into Python functions.

A translated block follows the program from one address through branches, calls and returns until a
path ends or gets long. It keeps the registers in local variables under a new name for every
result, so a flag can be computed later, or never, from the operands that are still there. A path
that returns to the start of the block becomes a `while` loop.

A block is called as `block(cycle, limit)` and returns `(next pc, cycle)`. It never executes an
instruction that would end after `limit`; when the next piece does not fit it returns early, and
the interpreter does the rest. It also returns before every instruction it cannot do itself: an
access to an I/O register through a pointer, `sleep`, `spm`. Therefore both engines give the same
state at the same cycle, which `tests/test_avr_core.py` checks with random programs.
"""

from __future__ import annotations

import re

from .avr_decode import decode, is_two_words

# Instructions per block, all paths together, and cycles covered by one look at the limit. Code gets the
# long form when it turns out to take much of the time: translating costs up to 0.1 ms per instruction.
SHORT, LONG = (50, 14), (260, 28)
UNROLL = 2              # a path may pass the same place so many times more
REST = 600              # a loop with side effects returns after so many cycles, see AvrCore._execute
_NAME = re.compile(r"\b[A-Za-z_]\w*")
_WORDS = {"and", "or", "not", "if", "else", "True", "False", "min", "m", "fl"}
_SLOT = {"C": 0, "H": 1, "Z": 2, "N": 2, "V": 2, "S": 2}
_BIT = {"C": 0, "Z": 1, "N": 2, "V": 3, "S": 4, "H": 5}
_FLAG = "CZNVSHTI"
_recipes: dict[str, object] = {}


class _Info:
    """What the whole block uses; known after a first pass."""

    def __init__(self) -> None:
        self.loop = self.impure = self.uses_sp = self.sets_t = self.reads_t = False
        self.registers: set[int] = set()
        self.dirty: set[int] = set()            # registers that differ from memory when the loop starts again
        self.slots: set[int] = set()            # the same for groups of flags
        self.entry: set[str] = set()            # flags of the caller that are used
        self.lowest, self.highest, self.longest = 0, 0, 1

    def key(self):
        return (self.loop, self.impure, self.uses_sp, self.sets_t, self.reads_t, frozenset(self.registers), frozenset(self.dirty),
                frozenset(self.slots), frozenset(self.entry), self.lowest, self.highest, self.longest)


class _Path:
    __slots__ = ("registers", "dirty", "pairs", "flags", "touched", "t", "k", "checked", "sp", "base", "stack", "pure", "seen", "safe",
                 "conditions")

    def __init__(self) -> None:
        self.registers: dict[int, object] = {}
        self.dirty: set[int] = set()
        self.pairs: dict[int, str] = {}         # low register: variable with the 16-bit value
        self.flags: dict[str, object] = {}
        self.touched: set[int] = set()
        self.t = None
        self.k = self.checked = 0               # cycles since the start; up to where the limit was checked
        self.sp, self.base = 0, "sp"            # stack pointer = base + sp
        self.stack: list[int] = []              # return addresses of the calls that were followed
        self.pure = True
        self.seen: dict = {}
        self.safe: dict[str, int] = {}
        self.conditions: list[tuple[str, bool]] = []    # what was decided on the way, and how

    def copy(self) -> "_Path":
        new = _Path()
        for name in self.__slots__:
            value = getattr(self, name)
            setattr(new, name, value.copy() if isinstance(value, (dict, set, list)) else value)
        return new


def _fold(expression):
    """The value of an expression without variables, else the expression."""
    if isinstance(expression, int):
        return int(expression)
    if all(word in ("and", "or", "not", "True", "False") for word in _NAME.findall(expression)):
        return int(eval(expression, {"__builtins__": {}}))
    return expression


class _Generator:
    def __init__(self, core, head: int, info: _Info, size: int, step: int) -> None:
        self.size, self.step = size, step
        self.core, self.head, self.old = core, head, info
        self.info = _Info()
        self.info.loop = info.loop
        self.lines: list[str] = []
        self.names = 0
        self.used: dict[str, object] = {}
        self.count = 0
        self.defined: dict[str, str] = {}       # variable: its expression
        self.compared: dict[str, tuple] = {}    # text of a flag: (kind, bytes of x, bytes of y) of the comparison behind it
        self.stepped: dict[tuple, tuple] = {}   # bytes of a sum: (bytes it was made from, constant that was added)

    # ----------------------------------------------------------------- helpers
    def emit(self, depth: int, text: str) -> None:
        self.lines.append(" " * depth + text)

    def new(self, depth: int, expression) -> object:
        """A new variable with this value, unless it is a constant or a name already."""
        expression = _fold(expression)
        if isinstance(expression, int) or expression.isidentifier():
            return expression
        self.names += 1
        name = f"v{self.names}"
        self.emit(depth, f"{name}={expression}")
        self.defined[name] = expression
        return name

    @staticmethod
    def lazy(expression: str):
        """A result that is computed where it is used; often only on the way out."""
        return _fold(f"({expression})")

    def register(self, path: _Path, r: int):
        if r in path.registers:
            return path.registers[r]
        self.info.registers.add(r)
        return f"r{r}"

    def atom(self, depth: int, path: _Path, r: int):
        value = self.register(path, r)
        if isinstance(value, str) and not value.isidentifier():
            value = path.registers[r] = self.new(depth, value)
        return value

    def set(self, path: _Path, r: int, value) -> None:
        path.registers[r] = value
        path.dirty.add(r)
        path.pairs.pop(r & ~1, None)

    def pair(self, depth: int, path: _Path, r: int):
        if r in path.pairs:
            return path.pairs[r]
        low, high = self.register(path, r), self.register(path, r + 1)
        if isinstance(low, int) and isinstance(high, int):
            return high << 8 | low
        name = self.new(depth, f"{high}<<8|{low}")
        path.pairs[r] = name
        return name

    def set_pair(self, path: _Path, r: int, value) -> None:
        if isinstance(value, int):
            self.set(path, r, value & 0xFF)
            self.set(path, r + 1, value >> 8)
        else:
            self.set(path, r, f"({value}&255)")
            self.set(path, r + 1, f"({value}>>8)")
            path.pairs[r] = value

    def flag(self, path: _Path, name: str):
        if name == "T":
            if path.t is None:
                self.info.reads_t = True
                return "T0"
            return path.t
        if name in path.flags:
            return path.flags[name]
        self.info.entry.add(name)
        return f"{name}0"

    def set_flags(self, path: _Path, **flags) -> None:
        for name, value in flags.items():
            path.flags[name] = _fold(value)
            path.touched.add(_SLOT[name])

    def recipe(self, path: _Path, slots) -> str:
        """An expression that stores how to compute the flags, without computing them."""
        parts = []
        for name, bit in _BIT.items():
            if _SLOT[name] in slots:
                value = self.flag(path, name)
                if value != 0:
                    parts.append(f"({value})<<{bit}" if bit else f"({value})")
        text = _fold("|".join(parts) or "0")
        if isinstance(text, int):
            return str(text)
        names = sorted({n for n in _NAME.findall(text) if n not in _WORDS})
        order = {n: f"p{i}" for i, n in enumerate(names)}
        text = _NAME.sub(lambda match: order.get(match[0], match[0]), text)
        if text not in _recipes:
            _recipes[text] = eval(f"lambda {','.join(order.values())}:{text}", {})
        label = next((k for k, v in self.used.items() if v is _recipes[text]), f"L{len(self.used)}")
        self.used[label] = _recipes[text]
        return f"({label},{','.join(names)})"

    def leave(self, depth: int, path: _Path, target, k: int | None = None, one_line: bool = False) -> None:
        """Store the state and return."""
        old, out = self.old, []
        dirty = path.dirty | (old.dirty if old.loop else set())
        for r in sorted(dirty):
            out.append(f"m[{r}]={self.register(path, r)}")
        if path.touched:
            recipe = self.recipe(path, path.touched)
            if recipe.isdigit():
                out += [f"F[{slot}]={int(recipe) & (0x01, 0x20, 0x1E)[slot]}" for slot in sorted(path.touched)]
            else:
                out.append("".join(f"F[{slot}]=" for slot in sorted(path.touched)) + recipe)
        if old.loop:
            out += [f"F[{slot}]=f{slot}" for slot in sorted(old.slots - path.touched)]
        if path.t is not None:
            out.append(f"F[4]={path.t}")
        elif old.loop and old.sets_t:
            self.info.reads_t = True
            out.append("F[4]=T0")
        if path.base != "sp" or path.sp:
            out.append(f"F[3]={self.stack_pointer(path)}")
        k = path.k if k is None else k
        self.info.longest = max(self.info.longest, k)
        out.append(f"return {target},c+{k}")
        self.emit(depth, ";".join(out))

    def stack_pointer(self, path: _Path) -> str:
        return path.base if not path.sp else f"{path.base}{path.sp:+d}"

    def again(self, depth: int, path: _Path) -> None:
        """Back to the start of the block."""
        info, old, k = self.info, self.old, path.k
        info.loop = True
        info.longest = max(info.longest, k)
        info.dirty |= path.dirty
        info.slots |= path.touched
        info.sets_t |= path.t is not None
        if path.pure and path.t is None and not old.entry & set(path.flags):
            same = " and ".join(f"{path.registers[r]}==r{r}" for r in sorted(path.dirty)) or "True"
            skip = f"if {same}:c+=(lim-c-{k})//{k}*{k}"     # nothing changed: nothing will change until the limit
        else:
            skip = ""
            info.impure = True
        if path.touched & old.slots:
            targets = "".join(f"f{slot}=" for slot in sorted(path.touched))
            recipe = self.recipe(path, path.touched)
            if recipe.isdigit():
                for slot in sorted(path.touched):
                    self.emit(depth, f"f{slot}={int(recipe) & (0x01, 0x20, 0x1E)[slot]}")
            else:
                self.emit(depth, targets + recipe)
        if skip:
            self.emit(depth, skip)
            self.count_on(depth, path)
        moves = [(f"r{r}", path.registers[r]) for r in sorted(path.dirty) if path.registers[r] != f"r{r}"]
        moves += [(f"{name}0", path.flags[name]) for name in sorted(old.entry) if name in path.flags]
        if path.t is not None:
            moves.append(("T0", path.t))
        for r in path.dirty:
            info.registers.add(r)
        if moves:
            self.emit(depth, ",".join(a for a, _ in moves) + "=" + ",".join(str(b) for _, b in moves))
        self.emit(depth, f"c+={k};continue")

    def plain(self, value) -> str:
        """The expression behind a variable that only names a byte of a sum."""
        text = self.defined.get(value, "") if isinstance(value, str) else ""
        return text if re.fullmatch(r"\(\w+&255\)", text) else str(value)

    def depends(self, text, sources: set[str], known: dict[str, bool]) -> bool:
        """Whether an expression changes when one of these registers does."""
        for name in _NAME.findall(str(text)):
            if name not in known:
                known[name] = name in sources or name in self.defined and self.depends(self.defined[name], sources, known)
            if known[name]:
                return True
        return False

    def count_on(self, depth: int, path: _Path) -> None:
        """Skip passes of a loop in which only one counter moves, up to the pass before a decision changes.

        The passes that follow run as usual, so they leave the right flags behind.
        """
        now = {r: self.plain(value) for r, value in path.registers.items() if r in path.dirty and value != f"r{r}"}
        for results in sorted((key for key in self.stepped if key[0] != "carry"), key=len, reverse=True):
            before, delta = self.stepped[results]
            registers = [int(name[1:]) for name in before if isinstance(name, str) and re.fullmatch(r"r\d+", name)]
            if len(registers) == len(before) and all(now.get(r) == result for r, result in zip(registers, results, strict=True)):
                break
        else:
            return
        full = 1 << 8 * len(registers)
        delta = delta % full if delta % full < full // 2 else delta % full - full
        sources, known = {f"r{r}" for r in registers}, {}
        others = [r for r in sorted(path.dirty) if r not in registers]
        if not delta or any(self.depends(path.registers[r], sources, known) for r in others):
            return
        size, bounds = abs(delta), [f"({full - 1}-w)//{delta}" if delta > 0 else f"w//{-delta}"]
        for text, true in path.conditions:
            if not self.depends(text, sources, known):
                continue
            kind, xs, ys = self.compared.get(text, ("", (), ()))
            if tuple(self.plain(x) for x in xs) != results or any(self.depends(y, sources, known) for y in ys):
                return
            y = "(" + "|".join(f"{byte}<<{8 * i}" if i else f"{byte}" for i, byte in enumerate(ys)) + ")"
            if kind == "=" and not true:
                bounds.append(f"({y}-w if {delta}>0 else w-{y})%{full}//{size}-1")
            elif kind == "<" and true == (delta > 0):
                bounds.append(f"({y}-1-w)//{size}" if true else f"(w-{y})//{size}")
            elif kind != "<":
                return
        same = " and ".join(f"{path.registers[r]}==r{r}" for r in others) or "True"
        k = path.k
        self.emit(depth, f"if {same}:")
        self.emit(depth + 1, "w=" + "|".join(f"{path.registers[r]}<<{8 * i}" for i, r in enumerate(registers)))
        self.emit(depth + 1, f"n=min((lim-c-{k + self.old.longest})//{k},{','.join(bounds)})")
        self.emit(depth + 1, "if n>1:")
        self.emit(depth + 2, f"w+=n*{delta};c+=n*{k};" + ";".join(f"r{r}=w>>{8 * i}&255" for i, r in enumerate(registers)))
        for r, value in ((r, path.registers[r]) for r in others):
            if value != f"r{r}":
                self.emit(depth + 2, f"r{r}={value}")
        self.emit(depth + 2, f"c+={k};continue")

    # ------------------------------------------------------------------ memory
    def read(self, depth: int, path: _Path, address: int, cost: int, pc: int):
        """Value of a data address known in advance."""
        from .avr_core import SPH, SPL, SREG
        core = self.core
        if address < 0x20:
            return self.register(path, address)
        if address > core.ram_end:
            return None
        if address in (SPL, SPH):
            self.info.uses_sp = True
            sp = self.stack_pointer(path)
            return self.new(depth, f"({sp})&255" if address == SPL else f"({sp})>>8")
        if address == SREG:
            if not path.touched and path.t is None and not self.old.loop:
                return self.new(depth, "rs()")
            parts = [f"({self.flag(path, name)})<<{bit}" for name, bit in _BIT.items()]
            return self.new(depth, "|".join([*parts, f"{self.flag(path, 'T')}<<6", "core.iflag<<7"]))
        if address in core.pin_registers:
            self.synchronise(depth, path, pc)
            return self.new(depth, f"rp({address},c+{path.k + cost - 1}) if S[2]&{core.chip.port_bit[address]} else m[{address}]")
        if address in core.chip.timer_flags:
            # Once a program has read the flags, every change of them is an event that ends the block.
            self.emit(depth, f"if not S[{3 + core.chip.timer_flags.index(address)}]:")
            self.leave(depth + 1, path, pc)
            return self.new(depth, f"m[{address}]")
        if address in core.counters:
            path.pure = False
            return self.new(depth, f"t{core.counters[address]}(c+{path.k + cost - 1})")
        if address in core.volatile:
            path.pure = False
            self.emit(depth, f"core.now=c+{path.k + cost - 1}")
            return self.new(depth, f"rd({address})")
        return self.new(depth, f"m[{address}]")

    def synchronise(self, depth: int, path: _Path, pc: int) -> None:
        self.emit(depth, "if S[0]:")
        self.leave(depth + 1, path, pc)

    def write(self, depth: int, path: _Path, address: int, value, cost: int, pc: int, after: int) -> bool:
        """Store to a data address known in advance; False if the block has to end before it."""
        from .avr_core import SPH, SPL, SREG
        core = self.core
        if address < 0x20:
            self.set(path, address, value)
            return True
        if address > core.ram_end:
            return False
        if address >= core.ram_start or address in core.plain:
            path.pure = False
            self.emit(depth, f"m[{address}]={value}")
            return True
        path.pure = False
        if address in (SPL, SPH):
            self.info.uses_sp = True
            sp = self.stack_pointer(path)
            path.base = self.new(depth, f"({sp})&65280|{value}" if address == SPL else f"({sp})&255|({value}&{core.chip.stack_mask})<<8")
            path.sp = 0
            path.stack.clear()
            if isinstance(path.base, int):
                path.base = str(path.base)
            return True
        if address == SREG:
            self.set_flags(path, C=f"({value}&1)", Z=f"({value}>>1&1)", N=f"({value}>>2&1)", V=f"({value}>>3&1)", S=f"({value}>>4&1)",
                           H=f"({value}>>5&1)")
            path.t = _fold(f"({value}>>6&1)")
            path.k += cost
            self.emit(depth, f"if {value}>127:")
            self.enable_interrupts(depth + 1, path, after)
            self.emit(depth, "else:core.iflag=0")
            path.k -= cost
            return True
        moment = f"core.now=c+{path.k + cost};"
        if address in core.chip.port_registers and address not in core.pin_registers:
            self.emit(depth, f"if m[{address}]!={value}:")
            depth += 1
            self.emit(depth, f"{moment}wr({address},{value})")
        else:
            if address in core.sync_writes:
                self.synchronise(depth, path, pc)
            self.emit(depth, f"{moment}wr({address},{value})")
        self.ended(depth, path, after, path.k + cost)
        return True

    def ended(self, depth: int, path: _Path, after: int, k: int) -> None:
        self.emit(depth, "if S[1]:")
        self.leave(depth + 1, path, after, k)

    def enable_interrupts(self, depth: int, path: _Path, after: int) -> None:
        self.emit(depth, "if core.irq and not core.iflag:")
        self.emit(depth + 1, "core.iflag=1;core.defer=True;S[1]=1")
        self.leave(depth + 1, path, after)
        self.emit(depth, "core.iflag=1")

    def stack_at(self, path: _Path, offset: int) -> str:
        self.info.uses_sp = True
        at = path.sp + offset
        self.info.lowest, self.info.highest = min(self.info.lowest, at), max(self.info.highest, at)
        return f"sp{at:+d}" if at else "sp"

    # ------------------------------------------------------------- arithmetic
    def add(self, depth, path, d, y, carry) -> None:
        x = self.atom(depth, path, d)
        t = self.new(depth, f"{x}+{y}" + (f"+({carry})" if carry != 0 else ""))
        r = _fold(f"({t}&255)")
        n, v = f"(({t}&128)!=0)", f"((({x}^{t})&({y}^{t})&128)!=0)"
        self.set_flags(path, C=f"({t}>255)", Z=f"({r}==0)", N=n, V=v, S=f"({n}!={v})", H=f"((({x}^{y}^{t})&16)!=0)")
        self.set(path, d, r)

    def subtract(self, depth, path, x, y, carry=0, chained=False, d=None) -> None:
        zero = self.flag(path, "Z") if chained else None
        if d is None and carry == 0:
            t = f"({x}-{y})"
        else:
            t = self.new(depth, f"{x}-{y}" + (f"-({carry})" if carry != 0 else ""))
        r = _fold(f"({t}&255)")
        below = f"({t}<0)" if carry != 0 or d is not None else f"({x}<{y})"
        first = ("<", (), ()) if carry == 0 else self.compared.get(carry)
        if first:
            xs, ys = (*first[1], x), (*first[2], y)
            self.compared[below] = ("<", xs, ys)
            if d is not None:
                before = self.stepped.get(("carry", carry), ()) if len(xs) > 1 else ()
                if len(before) == len(xs) - 1:
                    self.stepped["carry", below] = results = (*before, r)
                    if all(isinstance(byte, int) for byte in ys):
                        self.stepped[results] = xs, -sum(byte << 8 * i for i, byte in enumerate(ys))
        if d is not None:
            self.set(path, d, r)
        if chained:
            z = 0 if zero == 0 else f"({zero} and {r}==0)"
        else:
            z = f"({x}=={y})"
        if first and (not chained or zero in self.compared):
            self.compared[z] = ("=", *self.compared[below][1:])
        s = f"(({x}^128)-({y}^128)" + (f"-({carry})" if carry != 0 else "") + "<0)"
        self.set_flags(path, C=below, Z=z, N=f"(({t}&128)!=0)",
                       V=f"((({x}^{y})&({x}^{t})&128)!=0)", S=s, H=f"((({x}^{y}^{t})&16)!=0)")

    def logic(self, path, d, r) -> None:
        self.set(path, d, r)
        self.set_flags(path, Z=f"({r}==0)", N=f"({r}>127)", V=0, S=f"({r}>127)")

    # -------------------------------------------------------------------- code
    def fetch(self, pc: int) -> tuple:
        flash = self.core.flash
        after = 2 * pc + 2 & len(flash) - 1
        return decode(flash[2 * pc] | flash[2 * pc + 1] << 8, flash[after] | flash[after + 1] << 8, pc, len(flash) // 2)

    def follow(self, depth: int, path: _Path, pc: int, allowed: int) -> None:
        """Generate the code of one path; every path ends with `return` or `continue`."""
        breakpoints, limit, big = self.core.breakpoints, self.count + allowed, self.core.chip.big
        last = self.core.word_mask
        while True:
            if pc == self.head and path.k:
                if path.base == "sp" and not path.sp and 2 * pc not in breakpoints:
                    self.again(depth, path)
                else:
                    self.leave(depth, path, pc)
                return
            place = (pc, tuple(path.stack))
            if self.count >= limit or path.seen.get(place, 0) > UNROLL or path.k and 2 * pc in breakpoints or depth > 60:
                self.leave(depth, path, pc)
                return
            path.seen[place] = path.seen.get(place, 0) + 1
            self.count += 1
            op, a, b, c, words = self.fetch(pc)
            following = pc + words & last
            cost = {"ADIW": 2, "SBIW": 2, "LD": 2, "ST": 2, "LDS": 2, "STS": 2, "SBI": 2, "CBI": 2, "PUSH": 2, "POP": 2, "RJMP": 2,
                    "IJMP": 2, "JMP": 3, "RCALL": 3, "ICALL": 3, "CALL": 4, "RET": 4, "RETI": 4, "LPM": 3, "LPM0": 3, "MUL": 2, "MULS": 2,
                    "MULSU": 2, "FMUL": 2, "FMULS": 2, "FMULSU": 2, "BRBS": 2, "BRBC": 2}.get(op, 3 if op[:3] in ("SBR", "SBI", "CPS") else 1)
            if big and op in ("CALL", "RCALL", "ICALL", "RET", "RETI"):
                cost += 1
            if path.k + cost > path.checked:
                path.checked = path.k + self.step
                self.emit(depth, f"if c+{path.checked}>lim:")
                self.leave(depth + 1, path, pc)
            condition = None
            if op in ("SLEEP", "SPM", "ILLEGAL", "ELPM", "ELPM0", "EIJMP", "EICALL") or op in self.core.chip.missing:
                self.leave(depth, path, pc)
                return
            if op in ("ADD", "ADC"):
                y = self.atom(depth, path, b)
                self.add(depth, path, a, y, self.flag(path, "C") if op == "ADC" else 0)
            elif op in ("SUB", "SBC", "SUBI", "SBCI", "CP", "CPC", "CPI"):
                y = b if op in ("SUBI", "SBCI", "CPI") else self.atom(depth, path, b)
                x = self.atom(depth, path, a)
                chained = op in ("SBC", "SBCI", "CPC")
                self.subtract(depth, path, x, y, self.flag(path, "C") if chained else 0, chained, None if op[0] == "C" else a)
            elif op == "NEG":
                self.subtract(depth, path, 0, self.atom(depth, path, a), d=a)
            elif op in ("AND", "OR", "EOR", "ANDI", "ORI"):
                x = self.atom(depth, path, a)
                y = b if op in ("ANDI", "ORI") else self.atom(depth, path, b)
                sign = {"A": "&", "O": "|", "E": "^"}[op[0]]
                same = op in ("AND", "OR", "EOR") and a == b
                self.logic(path, a, (0 if op == "EOR" else x) if same else self.lazy(f"{x}{sign}{y}"))
            elif op == "COM":
                self.logic(path, a, self.lazy(f"{self.atom(depth, path, a)}^255"))
                self.set_flags(path, C=1)
            elif op in ("INC", "DEC"):
                r = self.new(depth, f"{self.atom(depth, path, a)}{'+' if op == 'INC' else '-'}1&255")
                self.set(path, a, r)
                n, v = f"({r}>127)", f"({r}=={128 if op == 'INC' else 127})"
                self.set_flags(path, Z=f"({r}==0)", N=n, V=v, S=f"({n}!={v})")
            elif op in ("LSR", "ROR", "ASR"):
                x = self.atom(depth, path, a)
                r = {"LSR": f"{x}>>1", "ASR": f"{x}>>1|{x}&128"}.get(op) or f"{x}>>1|({self.flag(path, 'C')})<<7"
                r = self.new(depth, r)
                self.set(path, a, r)
                n = f"({r}>127)"
                self.set_flags(path, C=f"({x}&1)", Z=f"({r}==0)", N=n, V=f"({n}!=({x}&1))", S=f"({x}&1)")
            elif op == "SWAP":
                x = self.atom(depth, path, a)
                self.set(path, a, self.lazy(f"{x}>>4|{x}<<4&240"))
            elif op == "MOV":
                self.set(path, a, self.register(path, b))
            elif op == "MOVW":
                low, high, joined = self.register(path, b), self.register(path, b + 1), path.pairs.get(b)
                self.set(path, a, low)
                self.set(path, a + 1, high)
                if joined:
                    path.pairs[a] = joined
            elif op == "LDI":
                self.set(path, a, b)
            elif op in ("ADIW", "SBIW"):
                w = self.pair(depth, path, a)
                t = self.new(depth, f"{w}{'+' if op == 'ADIW' else '-'}{b}")
                r = self.new(depth, f"{t}&65535")
                self.set_pair(path, a, r)
                if op == "ADIW":
                    self.set_flags(path, C=f"({t}>65535)", V=f"({r}>32767 and {w}<32768)", S=f"({r}>32767 and {w}>32767)")
                else:
                    self.set_flags(path, C=f"({t}<0)", V=f"({w}>32767 and {r}<32768)", S=f"({r}>32767 or {w}>32767)")
                self.set_flags(path, Z=f"({r}==0)", N=f"({r}>32767)")
            elif "MUL" in op:
                x, y = self.atom(depth, path, a), self.atom(depth, path, b)
                x = f"(({x}^128)-128)" if op.endswith(("S", "SU")) else x
                y = f"(({y}^128)-128)" if op.endswith("S") else y
                product = self.new(depth, f"{x}*{y}" + ("&65535" if op.endswith(("S", "SU")) else ""))
                self.set_flags(path, C=f"({product}>32767)")
                if op[0] == "F":
                    product = self.new(depth, f"{product}<<1&65535")
                keep = {name: self.flag(path, name) for name in "NVS"}
                self.set_flags(path, Z=f"({product}==0)", **keep)
                self.set_pair(path, 0, product)
            elif op in ("IN", "LDS"):
                value = self.read(depth, path, b, cost, pc)
                if value is None:
                    self.leave(depth, path, pc)
                    return
                self.set(path, a, value)
                if isinstance(value, str) and self.lines[-1].lstrip().startswith(f"{value}=rd("):
                    self.ended(depth, path, following, path.k + cost)
            elif op in ("OUT", "STS"):
                if not self.write(depth, path, b, self.atom(depth, path, a), cost, pc, following):
                    self.leave(depth, path, pc)
                    return
            elif op in ("SBI", "CBI"):
                self.set_bit(depth, path, op, a, 1 << b, following)
            elif op in ("SBIC", "SBIS"):

                value = self.read(depth, path, a, 1, pc)
                condition = f"{value}&{1 << b}" if op == "SBIS" else f"not {value}&{1 << b}"
            elif op in ("SBRC", "SBRS"):
                value = self.register(path, a)
                condition = f"{value}&{1 << b}" if op == "SBRS" else f"not {value}&{1 << b}"
            elif op == "CPSE":
                condition = "1" if a == b else f"{self.register(path, a)}=={self.register(path, b)}"
            elif op in ("LD", "ST"):
                if not self.indirect(depth, path, op, a, b, c, pc, following):
                    self.leave(depth, path, pc)
                    return
            elif op in ("LPM", "LPM0"):
                z = self.pair(depth, path, 30)
                value = self.core.flash[z & 2 * last + 1] if isinstance(z, int) else self.new(depth, f"fl[{z}&{2 * last + 1}]")
                if op == "LPM" and b:
                    self.set_pair(path, 30, self.new(depth, f"{z}+1&65535"))
                self.set(path, a if op == "LPM" else 0, value)
            elif op == "BST":
                path.t = self.new(depth, f"{self.atom(depth, path, a)}>>{b}&1")
            elif op == "BLD":
                self.set(path, a, self.new(depth, f"{self.atom(depth, path, a)}&{255 ^ 1 << b}|({self.flag(path, 'T')})<<{b}"))
            elif op in ("BSET", "BCLR"):
                name = _FLAG[a]
                if name == "I":
                    path.pure = False
                    if op == "BSET":
                        path.k += 1
                        self.enable_interrupts(depth, path, following)
                        path.k -= 1
                    else:
                        self.emit(depth, "core.iflag=0")
                elif name == "T":
                    path.t = int(op == "BSET")
                else:
                    keep = {n: self.flag(path, n) for n in "ZNVS"} if _SLOT[name] == 2 else {}
                    self.set_flags(path, **{**keep, name: int(op == "BSET")})
            elif op == "WDR":
                path.pure = False
                self.emit(depth, f"core.wdt_from=c+{path.k + 1}")
            elif op in ("PUSH", "POP", "CALL", "RCALL", "ICALL", "RET", "RETI") and path.base != "sp":
                self.leave(depth, path, pc)                 # the new stack pointer has not been checked
                return
            elif op == "PUSH":
                path.pure = False
                self.emit(depth, f"m[{self.stack_at(path, 0)}]={self.register(path, a)}")
                path.sp -= 1
            elif op == "POP":
                path.sp += 1
                self.set(path, a, self.new(depth, f"m[{self.stack_at(path, 0)}]"))
            elif op in ("RJMP", "JMP"):
                path.k += cost
                pc = a
                continue
            elif op == "IJMP":
                z = self.pair(depth, path, 30)
                self.leave(depth, path, f"{z}&{last}", path.k + cost)
                return
            elif op in ("CALL", "RCALL", "ICALL"):
                path.pure = False
                z = self.pair(depth, path, 30) if op == "ICALL" else a
                self.emit(depth, f"m[{self.stack_at(path, 0)}]={following & 255};m[{self.stack_at(path, -1)}]={following >> 8 & 255}"
                          + (f";m[{self.stack_at(path, -2)}]={following >> 16}" if big else ""))
                path.sp -= 3 if big else 2
                path.k += cost
                if op == "ICALL" and not isinstance(z, int):
                    self.leave(depth, path, f"{z}&{last}")
                    return
                path.stack.append(following)
                pc = z & last
                continue
            elif op in ("RET", "RETI"):
                places = [self.stack_at(path, k) for k in range(1, 4 if big else 3)]        # from the high byte to the low one
                stored = "|".join(f"m[{at}]" + (f"<<{8 * k}" if k else "") for k, at in enumerate(reversed(places)))
                path.sp += len(places)
                path.k += cost
                if op == "RETI":
                    target = self.new(depth, f"({stored})&{last}")
                    self.enable_interrupts(depth, path, target)
                    self.leave(depth, path, target)
                    return
                if not path.stack:
                    self.leave(depth, path, f"({stored})&{last}")
                    return
                expected = path.stack.pop()
                self.emit(depth, "if " + " or ".join(f"m[{at}]!={expected >> 8 * k & 255}" for k, at in enumerate(reversed(places))) + ":")
                self.leave(depth + 1, path, f"({stored})&{last}")
                pc = expected
                continue
            elif op in ("BRBS", "BRBC"):
                value = "core.iflag" if a == 7 else self.flag(path, _FLAG[a])
                if a == 7:
                    path.pure = False
                condition = str(value) if op == "BRBS" else f"not {value}"
            elif op not in ("NOP", "BREAK"):
                raise AssertionError(op)
            if condition is None:
                path.k += cost
                pc = following
                continue
            if op in ("BRBS", "BRBC"):
                target, extra = b, 2
            else:
                at = 2 * following
                size = 2 if is_two_words(self.core.flash[at] | self.core.flash[at + 1] << 8) else 1
                target, extra = following + size & last, 1 + size
            condition = _fold(condition)
            if isinstance(condition, int):
                path.k += extra if condition else 1
                pc = target if condition else following
                continue
            self.emit(depth, f"if {condition}:")
            other = path.copy()
            other.k += extra
            text, straight = (condition[4:], False) if condition.startswith("not ") else (condition, True)
            other.conditions.append((text, straight))
            path.conditions.append((text, not straight))
            self.follow(depth + 1, other, target, max(0, (limit - self.count) // 2))
            path.k += 1
            pc = following

    def set_bit(self, depth, path, op, address, mask, after) -> None:
        core = self.core
        single = address in core.flag_registers or address in core.pin_registers
        if single and op == "CBI":
            return
        path.pure = False
        moment = f"core.now=c+{path.k + 2};"
        if single:
            self.emit(depth, f"{moment}wr({address},{mask})")
        elif address in core.chip.port_registers:
            self.emit(depth, f"if {'not ' if op == 'SBI' else ''}m[{address}]&{mask}:")
            depth += 1
            self.emit(depth, f"{moment}wr({address},m[{address}]^{mask})")
        else:
            self.emit(depth, f"{moment}wr({address},m[{address}]" + (f"|{mask})" if op == "SBI" else f"&{255 ^ mask})"))
        self.ended(depth, path, after, path.k + 2)

    def indirect(self, depth, path, op, r, pointer, detail, pc, after) -> bool:
        """LD and ST through X, Y or Z. Everything outside of the SRAM is left to the interpreter."""
        register, step = pointer
        p = self.pair(depth, path, register)
        value = self.atom(depth, path, r) if op == "ST" else None
        if isinstance(p, int):
            address = p + (step if step < 0 else 0) + detail & 0xFFFF
            if op == "LD":
                if address in (0x5D, 0x5E, 0x5F) or 0x20 <= address < self.core.ram_start:
                    return False
                value = self.read(depth, path, address, 2, pc)
                if value is None:
                    return False
                if step:
                    self.set_pair(path, register, p + step & 0xFFFF)
                self.set(path, r, value)
                return True
            if 0x20 <= address < self.core.ram_start or not self.write(depth, path, address, value, 2, pc, after):
                return False
            if step:
                self.set_pair(path, register, p + step & 0xFFFF)
            return True
        if step < 0:
            p = self.new(depth, f"{p}-1")
        if p not in path.safe or path.safe[p] < detail:
            self.emit(depth, f"if not {self.core.ram_start - 1}<{p}<{self.core.ram_end + 1 - detail}:")
            path.conditions.append((p, True))
            self.leave(depth + 1, path, pc)
            path.safe[p] = detail
        place = f"m[{p}+{detail}]" if detail else f"m[{p}]"
        if op == "ST":
            path.pure = False
            self.emit(depth, f"{place}={value}")
        else:
            value = self.new(depth, place)
        if step:
            self.set_pair(path, register, p if step < 0 else self.new(depth, f"{p}+1"))
        if op == "LD":
            self.set(path, r, value)
        return True

    # ----------------------------------------------------------- whole blocks
    def delay_loop(self) -> tuple[list[int], int] | None:
        """(counter registers from low to high, cycles) of a loop that only counts down to zero."""
        pc, cycles, counter = self.head, 0, []
        for _ in range(12):
            op, a, b, _, words = self.fetch(pc)
            if op == "BRBC" and a == 1 and b == self.head and counter:
                self.loop_end = pc + 1
                return counter, cycles + 2
            if op == "NOP":
                cycles += 1
            elif op == "RJMP" and a == pc + 1:
                cycles += 2
            elif op == "DEC" and not counter:
                counter, cycles = [a], cycles + 1
            elif op == "SBIW" and b == 1 and not counter:
                counter, cycles = [a, a + 1], cycles + 2
            elif op == "SUBI" and b == 1 and not counter:
                counter, cycles = [a], cycles + 1
                while True:
                    op, a, b, _, _ = self.fetch(pc + 1)
                    if op != "SBCI" or b or a in counter:
                        break
                    counter.append(a)
                    cycles += 1
                    pc += 1
            else:
                return None
            pc += words
        return None

    def in_delay_loop(self) -> bool:
        """Whether `head` lies within such a loop, but is not its beginning. An exchange with the circuit may end there."""
        head = self.head
        try:
            for self.head in range(max(0, head - 7), head):
                if self.delay_loop() and self.loop_end > head:
                    return True
        finally:
            self.head = head
        return False

    def source(self) -> str:
        old = self.old
        depth = 1
        path = _Path()
        path.checked = min(self.step, old.longest) if old.longest > 1 else self.step
        top = path.checked
        self.follow(depth + 1, path, self.head, self.size)
        body, self.lines = self.lines, []
        self.emit(0, "def block(c,lim,m=m,F=F,S=S,core=core,rd=rd,wr=wr,fl=fl):")
        self.emit(depth, f"if c+{top}>lim:return {self.head},c")
        if old.uses_sp:
            self.emit(depth, f"sp=F[3]\n if not {self.core.ram_start - old.lowest}<=sp<={self.core.ram_end - old.highest}:return {self.head},c")
        for r in sorted(old.registers | (old.dirty if old.loop else set())):
            self.emit(depth, f"r{r}=m[{r}]")
        if old.entry:
            self.emit(depth, "ff=rs()")
            self.emit(depth, ";".join(f"{name}0=ff>>{_BIT[name]}&1" for name in sorted(old.entry)))
        if old.reads_t or old.sets_t and old.loop:
            self.emit(depth, "T0=F[4]")
        if old.loop:
            for slot in sorted(old.slots):
                self.emit(depth, f"f{slot}=F[{slot}]")
            if old.impure:
                self.emit(depth, f"rest=c+{REST}")
            self.emit(depth, f"while c+{top}<=lim" + (" and c<rest:" if old.impure else ":"))
            delay = self.delay_loop()
            if delay:
                counter, period = delay
                full = 1 << 8 * len(counter)
                self.emit(depth + 1, "v=" + "|".join(f"r{r}<<{8 * i}" for i, r in enumerate(counter)))
                self.emit(depth + 1, f"n=min((v or {full})-1,(lim-c-{top})//{period})")
                self.emit(depth + 1, "if n>0:")
                self.emit(depth + 2, f"v=v-n&{full - 1};c+=n*{period};"
                          + ";".join(f"r{r}=v>>{8 * i}&255" for i, r in enumerate(counter)))
        else:
            self.emit(depth, "if 1:")
        self.lines += body
        if old.loop:
            self.leave(depth, _Path(), self.head, 0)
        return "\n".join(self.lines)


def translate(core, head: int, long: bool = False):
    """The function for the code at word address `head`, or None if there is nothing to gain."""
    info = _Info()
    if _Generator(core, head, info, *SHORT).in_delay_loop():
        return None                             # a few single steps lead to the block that skips the passes
    for _ in range(6):
        generator = _Generator(core, head, info, *(LONG if long else SHORT))
        text = generator.source()
        if generator.info.key() == info.key():
            break
        info = generator.info
    else:
        return None
    if generator.count < 2:
        return None

    def read_pin(address: int, now: int) -> int:
        core.now = now
        return core.io_read(address)

    space = {"m": core.mem, "F": core.flags, "S": core.state, "core": core, "rd": core.io_read, "wr": core.io_write,
             "fl": core.flash, "rs": lambda: type(core).sreg.fget(core), "rp": read_pin,
             **{f"t{timer.number}": timer.read for timer in core.timers if timer.cnt in core.counters}, **generator.used}
    exec(compile(text, f"<AVR code at 0x{2 * head:04X}>", "exec"), space)
    block = space["block"]
    block.source = text
    return block
