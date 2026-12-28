"""Translation of machine code that runs often into Python functions, for the Cortex-M4 and MSP430 cores.

A block follows the program from one address through branches and calls until its paths end or get
long. Registers are local variables under a new name for every result, so flags are computed where
they are used, or on the way out. A path that returns to the start of the block is a `while` loop.

A block is called as `block(cycle, limit)` and returns `(next pc, cycle)` with all registers and flags
stored. It starts an instruction only before `limit`, exactly like the interpreter, and leaves the
rest to it: instructions it does not know, addresses outside of memory, the last cycles before the
limit. Both give the same state at the same cycle; `tests/test_translation.py` compares them.

Loops that only wait are skipped up to the limit, loops that only count up to the last passes.
"""

from __future__ import annotations

import re

STEP = 24               # cycles covered by one look at the limit
REST = 2000             # a loop with side effects returns after so many cycles, so that `Translator` sees repetitions
_NAME = re.compile(r"\b[A-Za-z_]\w*")
_WORDS = {"and", "or", "not", "if", "else", "True", "False"}
_recipes: dict[str, object] = {}
LOOK = 2                # see `Translator._dirty`


def fold(expression):
    """The value of an expression without variables, else the expression."""
    if type(expression) is int:
        return expression
    if isinstance(expression, bool):
        return int(expression)
    for match in _NAME.finditer(expression):
        if match[0] not in _WORDS:
            return expression
    return int(eval(expression, {"__builtins__": {}}))


class Info:
    """What the whole block uses. It grows over a few passes until nothing is new."""

    def __init__(self) -> None:
        self.loop = self.impure = self.polls = False
        self.registers: set[int] = set()        # loaded at the start
        self.stale: set[int] = set()            # differ from the register file when the loop starts again
        self.flags: set[str] = set()            # flags of the caller that are used
        self.loose: set[str] = set()            # flags that are not stored when the loop starts again
        self.longest = 0                        # latest start of an instruction, in cycles from the start of a pass
        self.frame: tuple[int, int] | None = None           # what is used of the stack, relative to its pointer

    def copy(self) -> "Info":
        new = Info()
        for name, value in vars(self).items():
            setattr(new, name, value.copy() if isinstance(value, (set, dict)) else value)
        return new

    def __eq__(self, other) -> bool:
        return vars(self) == vars(other)


class Path:
    __slots__ = ("values", "stale", "flags", "loose", "k", "checked", "depth", "pure", "polls", "calls", "conditions", "compared",
                 "result", "known", "safe", "it", "ask")

    def __init__(self) -> None:
        self.values: dict[int, object] = {}     # registers with another value than at the start
        self.stale: set[int] = set()
        self.flags: dict[str, object] = {}
        self.loose: set[str] = set()

        self.k = self.checked = 0               # start of the present instruction; up to where the limit was checked
        self.depth = 2
        self.pure = True                        # nothing was written
        self.polls = False                      # a peripheral was read
        self.calls: list[int] = []              # return addresses of the calls that were followed
        self.conditions: list[tuple] = []       # what was decided on the way: (kind, x, y, whether it held)
        self.compared: tuple | None = None      # the flags come from a comparison of these two
        self.result = None                      # N and Z describe this value
        self.known: dict[int, bool] = {}        # conditions decided since the flags changed
        self.safe: dict[str, str] = {}          # sums that have a variable, and addresses that were checked
        self.it = 0                             # IT state of the Cortex-M
        self.ask = False                        # a peripheral was touched: look at `_dirty` after the instruction

    def copy(self) -> "Path":
        new = Path.__new__(Path)                # this runs for every instruction
        new.values, new.stale, new.flags, new.loose = self.values.copy(), self.stale.copy(), self.flags.copy(), self.loose.copy()
        new.calls, new.conditions, new.known, new.safe = self.calls[:], self.conditions[:], self.known.copy(), self.safe.copy()
        new.k, new.checked, new.depth, new.it, new.ask = self.k, self.checked, self.depth, self.it, self.ask
        new.pure, new.polls, new.compared, new.result = self.pure, self.polls, self.compared, self.result
        return new


class Refused(Exception):
    """The first instruction cannot be translated."""


class Generator:
    FLAGS = "nzcv"
    MASK, SIGN = 0xFFFFFFFF, 0x80000000
    STACK = ""                                  # variable of the stack pointer
    PARAMETERS = ""

    def __init__(self, core, head: int, info: Info, size: int) -> None:
        self.core, self.head, self.old, self.info, self.size = core, head, info, info.copy(), size
        self.lines: list[str] = []
        self.names = self.count = 0
        self.used: dict[str, object] = {}
        self.defined: dict[str, str] = {}       # variable: its expression
        self.steps: dict[str, tuple] = {}       # variable: (variable, constant that was added)

    # What a processor defines ------------------------------------------------------
    def load_flag(self, name: str) -> str:
        raise NotImplementedError

    def store_flags(self, values: dict[str, object]) -> list[str]:
        raise NotImplementedError

    def space(self) -> dict[str, object]:
        raise NotImplementedError

    def translatable(self, pc: int) -> bool:
        raise NotImplementedError

    def instruction(self, path: Path, pc: int) -> int | None:
        """Generate one instruction. Returns the next address, or None if the path has ended."""
        raise NotImplementedError

    # ----------------------------------------------------------------- variables
    def emit(self, path: Path, text: str) -> None:
        self.lines.append(" " * path.depth + text)

    def name(self, expression: str = "") -> str:
        self.names += 1
        name = f"v{self.names}"
        self.defined[name] = expression
        return name

    def new(self, path: Path, expression):
        """A variable with this value, unless it is a constant or a name already."""
        expression = fold(expression)
        if isinstance(expression, int) or expression.isidentifier():
            return expression
        name = self.name(expression)
        self.emit(path, f"{name}={expression}")
        return name

    def register(self, path: Path, n: int):
        if n not in path.values:
            self.info.registers.add(n)
            return f"r{n}"
        return path.values[n]

    def put(self, path: Path, n: int, value) -> None:
        path.values[n] = value if value in self.steps else self.new(path, value)
        path.stale.add(n)

    def offset(self, path: Path, value, delta: int):
        """`value` + `delta`, related to where the value comes from."""
        base, before = self.root(value)
        delta = delta + before & self.MASK
        if isinstance(base, int):
            return base + delta & self.MASK
        if not delta:
            return base
        key = f"({base}+{delta}&{self.MASK})"
        if base == self.STACK:                  # moves often, and is seldom needed itself
            self.steps[key] = base, delta
            return key
        if key not in path.safe:
            path.safe[key] = name = self.new(path, key)
            self.steps[name] = base, delta
        return path.safe[key]

    def flag(self, path: Path, name: str):
        if name not in path.flags:
            self.info.flags.add(name)
            return f"{name}0"
        return path.flags[name]

    def set_flags(self, path: Path, **flags) -> None:
        for name, value in flags.items():
            path.flags[name] = fold(value)
            path.loose.add(name)
        path.known.clear()
        path.compared = path.result = None

    # ------------------------------------------------------------------ the way out
    def state(self, path: Path) -> list[str]:
        """Statements that store what the register file does not have yet."""
        out = [f"r[{n}]={self.register(path, n)}" for n in sorted(path.stale)]
        if path.loose:
            values = {}
            missing = [f for f in self.FLAGS if f in path.loose and f not in path.flags and f not in self.old.flags]
            if missing:
                self.names += 1
                out.append(",".join(f"x{self.names}{f}" for f in self.FLAGS) + "=ff[0](*ff[1:])")
            for f in self.FLAGS:
                if f in path.loose:
                    values[f] = path.flags[f] if f in path.flags else f"x{self.names}{f}" if f in missing else f"{f}0"
            out += self.store_flags(values)
        return out

    def flush(self, path: Path) -> None:
        for f in self.FLAGS:                    # what comes from an earlier pass gets a name of this one
            if f in path.loose and f not in path.flags and f not in self.old.flags:
                self.unpack(path)
                break
        out = self.state(path)
        if out:
            self.emit(path, ";".join(out))
        path.stale.clear()
        path.loose.clear()

    def unpack(self, path: Path) -> None:
        self.names += 1
        self.emit(path, ",".join(f"x{self.names}{f}" for f in self.FLAGS) + "=ff[0](*ff[1:])")
        for f in self.FLAGS:
            if f in path.loose and f not in path.flags and f not in self.old.flags:
                path.flags[f] = f"x{self.names}{f}"

    def leave(self, path: Path, target) -> None:
        """Store the state and return; the instruction at `target` starts at `path.k`."""
        out = self.state(path)
        if path.it:
            out.append(f"core.it={path.it}")
        self.emit(path, ";".join([*out, f"return {target},c+{path.k}"]))

    def refuse(self, path: Path, pc: int) -> None:
        if not path.k:
            raise Refused
        self.leave(path, pc)

    # ----------------------------------------------------------------------- loops
    def recipe(self, values: dict[str, object]) -> str:
        """Flags as a function and its arguments, computed only if somebody asks for them."""
        text = "(" + ",".join(f"{values.get(f, 0)}" for f in self.FLAGS) + ")"
        names = sorted({n for n in _NAME.findall(text) if n not in _WORDS})
        order = {n: f"p{i}" for i, n in enumerate(names)}
        text = _NAME.sub(lambda match: order.get(match[0], match[0]), text)
        if text not in _recipes:
            _recipes[text] = eval(f"lambda {','.join(order.values())}:{text}", {})
        label = next((k for k, v in self.used.items() if v is _recipes[text]), f"L{len(self.used)}")
        self.used[label] = _recipes[text]
        return f"({','.join([label, *names])},)"

    def late(self) -> list[str]:
        return [f for f in self.FLAGS if f in self.old.loose and f not in self.old.flags]

    def again(self, path: Path) -> None:
        """Back to the start of the block."""
        info, old, k = self.info, self.old, path.k
        info.loop = True
        info.stale |= path.stale
        info.registers |= path.stale
        info.loose |= path.loose
        info.impure |= not path.pure
        info.polls |= path.polls
        moves = [(f"r{n}", self.register(path, n)) for n in sorted(old.registers)]
        moves += [(f"{f}0", self.flag(path, f)) for f in self.FLAGS if f in old.flags]
        moves = [(name, value) for name, value in moves if value != name]
        late = self.late()
        if any(f in path.flags for f in late):
            if any(f not in path.flags for f in late):
                self.unpack(path)
            self.emit(path, "ff=" + self.recipe({f: path.flags[f] for f in late}))
        if path.pure and k and not (moves and not path.polls and self.count_on(path, moves)):
            same = "".join(f" and {name}=={value}" for name, value in moves) + (" and core.effects==e" if path.polls else "")
            self.emit(path, f"if c+{k}<lim{same}:c+=(lim-1-c-{k})//{k}*{k}")      # nothing changed: nothing will until the limit
        if moves:
            self.emit(path, ",".join(name for name, _ in moves) + "=" + ",".join(str(value) for _, value in moves))
        self.emit(path, f"c+={k};continue")

    def depends(self, text, sources: set[str], known: dict[str, bool]) -> bool:
        """Whether an expression changes when one of these variables does."""
        for name in _NAME.findall(str(text)):
            if name not in known:
                known[name] = name in sources or name in self.defined and self.depends(self.defined[name], sources, known)
            if known[name]:
                return True
        return False

    def root(self, value) -> tuple:
        """(variable, constant): the sum a value consists of."""
        delta = 0
        while value in self.steps:
            value, step = self.steps[value]
            delta += step
        return value, delta

    def count_on(self, path: Path, moves: list) -> bool:
        """Skip passes in which only counters move, up to the last one before a decision changes.

        Two passes then run as usual, so everything they leave behind is right."""
        full, half, k = self.MASK + 1, self.SIGN, path.k
        counters = {}
        for name, value in moves:
            base, delta = self.root(value)
            if base == name and delta % full:
                counters[name] = (value, delta % full if delta % full < half else delta % full - full)
        if not counters:
            return False
        sources, known = set(counters), {}
        others = [(name, value) for name, value in moves if name not in counters]
        if any(self.depends(value, sources, known) for _, value in others):
            return False
        bounds = [f"(lim-1-c-{self.old.longest})//{k}"]
        for kind, x, y, true in path.conditions:
            moving = [self.depends(side, sources, known) for side in (x, y)]
            if not any(moving):
                continue
            if all(moving) or kind == "?":
                return False
            if moving[1]:
                x, y = y, x
                if kind != "=":                         # a < x  is  not x < a + 1
                    y, true = (f"({y}+1)" if kind == "<" else f"({y}+1)" if isinstance(y, int) and y != half - 1 else None), not true
                    if y is None:
                        return False
            base, _ = self.root(x)
            if base not in counters:
                return False
            delta = counters[base][1]
            size = abs(delta)
            if kind == "=":
                if true:
                    return False
                bounds.append(f"(({y}-{x if delta > 0 else y})%{full}-1)//{size}" if delta > 0 else f"(({x}-{y})%{full}-1)//{size}")
                continue
            if kind == "s<":
                x, y = f"({x}^{half})", f"({y}^{half})"
            if delta > 0:
                bounds.append(f"({y}-1-{x})//{size}" if true else f"({full - 1}-{x})//{size}")
            else:
                bounds.append(f"{x}//{size}" if true else f"({x}-{y})//{size}")
        same = " and ".join(f"{name}=={value}" for name, value in others)
        depth = path.depth
        if same:
            self.emit(path, f"if {same}:")
            path.depth += 1
        self.emit(path, f"n=min({bounds[0]},{','.join(bounds[1:])})" if len(bounds) > 1 else f"n={bounds[0]}")
        self.emit(path, "if n>1:")
        path.depth += 1
        targets = [name for name, _ in moves]
        values = [f"{counters[name][0]}+(n-1)*{counters[name][1]}&{full - 1}" if name in counters else str(value) for name, value in moves]
        self.emit(path, f"c+=n*{k};{','.join(targets)}={','.join(values)};continue")
        path.depth = depth
        return True

    # ------------------------------------------------------------------------ paths
    def check(self, path: Path, pc: int) -> None:
        self.info.longest = max(self.info.longest, path.k)
        if path.k > path.checked:
            path.checked = max(path.k, min(path.k + STEP, self.old.longest))
            self.emit(path, f"if c+{path.checked}>=lim:")
            path.depth += 1
            self.leave(path, pc)
            path.depth -= 1

    def follow(self, path: Path, pc: int, allowed: int) -> None:
        """Generate the code of one path; every path ends with `return` or `continue`."""
        stops, end = self.core.breakpoints, self.count + allowed
        while True:
            if path.k:
                if pc == self.head and not path.it and pc not in stops:
                    self.again(path)
                    return
                if pc in stops or self.count >= end or not self.translatable(pc):
                    self.leave(path, pc)
                    return
            self.check(path, pc)
            self.count += 1
            self.remaining = end - self.count
            pc = self.instruction(path, pc)
            if pc is None:
                return

    def jump(self, path: Path, pc: int, target: int) -> int | None:
        """Go on at a known address. The start of another loop is left to a block of its own."""
        if target <= pc and target != self.head:
            self.leave(path, target)
            return None
        return target

    def branch(self, path: Path, test: tuple, pc: int, target: int, after: int, cost: int, taken: int) -> int | None:
        """Both ways of a conditional branch. `test` is (text, kind, x, y, whether the text means that `kind` holds)."""
        text, kind, x, y, plain = test
        value = fold(text)
        if isinstance(value, int):
            path.k += taken if value else cost
            return self.jump(path, pc, target) if value else after
        remaining = self.remaining
        self.emit(path, f"if {text}:")
        side = path.copy()
        side.depth += 1
        side.k += taken
        side.conditions.append((kind, x, y, plain))
        path.conditions.append((kind, x, y, not plain))
        goal = self.jump(side, pc, target)
        if goal is not None:
            self.follow(side, goal, remaining // 2)
        path.k += cost
        return after

    # ------------------------------------------------------------------------ result
    def source(self) -> str:
        old, path = self.old, Path()
        first = path.checked = min(STEP, old.longest)
        if old.loop:
            path.stale, path.loose = set(old.stale), set(old.loose)
        self.follow(path, self.head, self.size)
        body, self.lines, top = self.lines, [], Path()
        top.depth = 0
        self.emit(top, f"def block(c,lim,r=r,core=core{self.PARAMETERS}):")
        top.depth = 1
        self.emit(top, f"if c+{first}>=lim:return {self.head},c")
        for n in sorted(old.registers):
            self.emit(top, f"r{n}=r[{n}]")
        for f in self.FLAGS:
            if f in old.flags:
                self.emit(top, f"{f}0={self.load_flag(f)}")
        if old.loop:
            late = self.late()
            if late:
                self.emit(top, "ff=(ID," + ",".join(self.load_flag(f) if f in late else "0" for f in self.FLAGS) + ")")
            if old.impure:
                self.emit(top, f"rest=c+{REST}")
            self.emit(top, f"while c+{first}<lim" + (" and c<rest:" if old.impure else ":"))
            if old.polls:
                self.emit(top, " e=core.effects")
        else:
            self.emit(top, "if 1:")
        self.lines += body
        if old.loop:
            path = Path()
            path.stale, path.loose, path.depth = set(old.stale), set(old.loose), 1
            self.leave(path, self.head)
        return "\n".join(self.lines)


def translate(kind: type[Generator], core, head: int, size: int):
    """The function for the code at `head`, or None if there is nothing to gain."""
    info = Info()
    for _ in range(12):
        generator = kind(core, head, info, size)
        try:
            text = generator.source()
        except Refused:
            return None
        if generator.info == info:
            break
        info = generator.info
    else:
        return None
    if generator.count < 2:
        return None
    space = {"r": core.regs, "core": core, "ID": lambda *flags: flags, **generator.space(), **generator.used}
    exec(compile(text, f"<{kind.__name__} code at 0x{head:X}>", "exec"), space)
    block = space["block"]
    block.source = text
    return block


class Translator:
    """What a CPU needs to run blocks: the blocks themselves and the search for repetitions."""
    SIZE, LARGE = 16, 200       # instructions per block, all paths together: at first, and where much of the time goes
    generator: type[Generator]
    PC = 0                      # its number in the register file
    it = 0                      # IT state of a Cortex-M; blocks begin outside of IT instructions only
    skip, stopped = -1, False   # the breakpoint to pass once; whether `run_until` ended at one
    hot = 50                    # so many visits before an address is translated
    translate = True
    _runs = _sample_at = 0
    # Ends the present block. True: a peripheral has changed. LOOK: only what decides about interrupts has.
    _dirty: bool | int = True

    def begin(self) -> None:
        self.blocks: dict[int, object] = {}
        self._heat: dict[int, int] = {}
        self._share: dict[int, int] = {}
        self.at = 0             # address of the instruction that a block hands to the bus
        self.effects = 0        # counts reads that change something or depend on the time
        self._breakpoints: frozenset[int] = frozenset()

    @property
    def breakpoints(self) -> frozenset[int]:
        """Addresses at which `run_until` stops before the instruction."""
        return self._breakpoints

    @breakpoints.setter
    def breakpoints(self, addresses) -> None:
        if addresses != self._breakpoints:
            self._breakpoints = frozenset(addresses)
            self.forget()

    def forget(self) -> None:
        """The program or the breakpoints have changed."""
        self.blocks.clear()
        self._heat.clear()
        self._share.clear()

    def warm(self, pc: int):
        """Count a visit of an address without a block; perhaps it gets one."""
        visits = self._heat[pc] = self._heat.get(pc, 0) + 1
        if visits != self.hot or not self.translate:
            return None
        block = self.blocks[pc] = translate(self.generator, self, pc, self.SIZE)
        return block

    def one(self) -> None:
        """Interpret one instruction."""
        raise NotImplementedError

    def look(self) -> tuple:
        """The state apart from RAM that decides how the program goes on."""
        raise NotImplementedError

    def memory_image(self) -> bytes:
        """The contents of the RAM."""
        raise NotImplementedError

    def run_blocks(self, limit: int) -> None:
        """Run until `limit`, an event or a breakpoint, in blocks where there are some.

        A state that repeats itself without an effect on a peripheral repeats until `limit`."""
        r, blocks, stops, counter = self.regs, self.blocks, self._breakpoints, self.PC
        cycle, count, take = self.cycles, 0, 8
        mark, since, seen, image = -1, 0, None, None
        while cycle < limit and not self._dirty:
            pc = r[counter]
            if stops and pc in stops and pc != self.skip:
                self.skip, self.stopped = pc, True
                return
            if not self.it:
                if pc == mark and self.look() == seen:
                    before, image = image, self.memory_image()
                    if before == image:
                        period = cycle - since
                        self.cycles = cycle = cycle + (limit - 1 - cycle) // period * period
                        mark = -1
                    since = cycle
                block = blocks.get(pc) or self.warm(pc)
                if block is not None:
                    count += 1
                    if count == take:
                        take *= 2
                        mark, since, seen, image = pc, cycle, self.look(), None
                    self._runs += 1
                    if self._runs >= self._sample_at:   # not at a fixed distance: programs repeat themselves
                        self._sample_at = self._runs + 33 + (cycle * 2654435761 >> 16 & 63)
                        self.sample(pc)
                    try:
                        r[counter], after = block(cycle, limit)
                    except Exception:           # in a peripheral, which knows the cycle but not the address
                        r[counter] = self.at
                        raise
                    if after != cycle:
                        self.cycles = cycle = after
                        if pc == self.skip:
                            self.skip = -1
                        continue
            self.one()
            cycle = self.cycles
            if pc == self.skip:
                self.skip = -1

    def sample(self, pc: int) -> None:
        """Look now and then which block runs. Those that are seen again and again get a large one."""
        seen = self._share[pc] = self._share.get(pc, 0) + 1
        if seen == 8:
            self.blocks[pc] = translate(self.generator, self, pc, self.LARGE)


__all__ = ["Generator", "Info", "LOOK", "Path", "Refused", "Translator", "fold", "translate"]
