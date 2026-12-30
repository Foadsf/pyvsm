"""Compare the built-in megaAVR core with libsimavr, instruction by instruction.

    python scripts/compare_simavr.py FIRMWARE [--chip ATmega2560] [--ms 20] [--adc 2.5] [--pind 4] [--uart TEXT --uart-ms 5]

    python scripts/compare_simavr.py --record tests/fixtures/avr/simavr_reference.json
    python scripts/compare_simavr.py --build-chips        (tests/fixtures/avr/mega_check.*, needs avr-gcc)
    python scripts/compare_simavr.py --check-chips        (the same program on the larger chips against simavr)
    python scripts/compare_simavr.py --build-small        (tests/fixtures/avr/chip_check_*.hex, needs avr-gcc)
    python scripts/compare_simavr.py --check-small        (the same program without what simavr does otherwise, against simavr)

Both run the same firmware with the same constant inputs. The script compares the program counter,
all registers, the stack pointer and SREG before every instruction, then the data space and the pin
changes. The clocks of the two may differ by the few cycles at which an event is noticed: the
largest difference is printed. It needs libsimavr like the simavr bridge does (WSL on Windows).
simavr reports the levels that a program writes to a port, but not those of a PWM output or of TXD:
such pins show up as different.

`--record` stores what simavr does with the random programs of `tests/avr_random.py`; the test suite
compares the core with that file and needs no simavr.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import tempfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import os                                                                       # noqa: E402
import shutil                                                                   # noqa: E402
import subprocess                                                               # noqa: E402

from pyvsm.backends.common import WslRuntime, to_wsl                            # noqa: E402
from pyvsm.mcu.avr_build import _compile                                        # noqa: E402
from pyvsm.silicon.avr_chips import CHIPS                                       # noqa: E402
from pyvsm.silicon.avr_core import AvrCore                                      # noqa: E402

RECORD = struct.Struct("<IIBxH32s")
SOURCE = ROOT / "tests/fixtures/avr/simavr_trace.c"
# Data addresses where the two differ by design: registers that simavr keeps elsewhere or does not mask.
NOT_COMPARED = {*range(0x20), 0x5D, 0x5E, 0x5F}


class SimavrTiming(AvrCore):
    """The core with the simplifications of simavr, so that both programs take the same path.

    simavr starts the prescaler of a timer when its clock is selected and an ADC conversion at once; in
    the chip both prescalers run freely. It reads a counter at the begin of the instruction, computes
    V * 1023 / Vref where the datasheet has 1024, and does not clear ADIF by writing a one.
    """

    def _start_conversion(self, at, triggered=False):
        self._adc_origin = at = self.cycles
        super()._start_conversion(at, triggered)
        self._adc_result = int(self.adc_volts[self.mem[self._admux] & 7] * 1023 / self.vcc)

    def io_write(self, address, value):
        self.now = self.cycles
        if address == self._adcsra:
            value &= ~0x10
        for timer in self.timers:
            if address == timer.control + 1 and (self.mem[address] ^ value) & 7:
                timer.run(self.now)
                timer.origin, timer.ticks = self.now, 0
        super().io_write(address, value)

    def io_read(self, address):
        self.now = self.cycles
        return super().io_read(address)

    def read_data(self, address, cycles=1):
        if 0x20 <= address < 0x5D or 0x60 <= address < self.ram_start:
            self.peripheral_read = True
        return super().read_data(address, cycles)

    def reset(self, cause: int = 1):
        super().reset(cause)
        self.flags[3] = self.ram_end            # simavr starts the ATmega8, 16 and 32 with SP at the end, the chips with 0


def reference_command(workdir: Path) -> tuple[list[str], dict]:
    environment = {**os.environ, "WSL_UTF8": "1"}
    if os.name == "nt":
        runtime = WslRuntime()
        root = to_wsl(runtime.root)
        library = root + "/usr/lib/x86_64-linux-gnu"
        program = _compile(SOURCE, workdir, lambda output: runtime.prefix() + [
            "gcc", "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2", "-I" + root + "/usr/include/simavr", to_wsl(SOURCE),
            "-L" + library, "-Wl,-rpath," + library, "-l:libsimavr.so.2", "-o", to_wsl(output)], environment)
        return runtime.command(to_wsl(program), []), environment
    program = _compile(SOURCE, workdir, lambda output: [shutil.which("cc") or "cc", "-std=c11", "-D_POSIX_C_SOURCE=200809L",
                                                        "-O2", "-I/usr/include/simavr", str(SOURCE), "-lsimavr", "-o", output])
    return [str(program)], environment


def reference_trace(firmware: Path, cycles: int, clock: int, adc_v: float, pins, uart: bytes, uart_cycle: int,
                    chip: str = "ATmega328P"):
    with tempfile.TemporaryDirectory() as folder:
        command, environment = reference_command(Path(folder))
        path = to_wsl(firmware) if os.name == "nt" else str(firmware)
        arguments = [chip.lower().replace("atmega8535", "atmega8"), path, str(clock), str(cycles), str(round(adc_v * 1000)), *map(str, pins)]
        if uart:
            arguments += [str(uart_cycle), uart.hex()]
        result = subprocess.run(command + arguments, capture_output=True, env=environment, timeout=300)
    if result.returncode:
        raise SystemExit("simavr_trace failed: " + result.stderr.decode(errors="replace"))
    return result.stdout


def compare(firmware: Path, cycles: int, clock: int = 16_000_000, adc_v: float = 2.5, pins=(0, 0, 0), uart: bytes = b"",
            uart_cycle: int = 0, limit: int = 5, quiet: bool = False, chip: str = "ATmega328P") -> dict:
    data = reference_trace(firmware, cycles, clock, adc_v, pins, uart, uart_cycle, chip)
    core = SimavrTiming(clock, chip)
    size = core.chip.ram_end + 1
    core.load_file(firmware)
    core.set_analog([adc_v] + [0.0] * (len(core.chip.adc) - 1) if core.chip.adc else [], 5.0)
    for port, value in zip("BCD", pins):
        if port in core.chip.ports:
            core.set_input(port, value)
    core.take_events()
    position, count, drift, differences, history = 0, 0, 0, [], []
    sent = not uart
    waiting = latency = readings = 0
    core.peripheral_read = False
    while data[position:position + 4] != b"\xff\xff\xff\xff":
        pc, cycle, sreg, sp, registers = RECORD.unpack_from(data, position)
        position += RECORD.size
        if not sent and core.cycles >= uart_cycle:
            core.send_uart(uart)
            sent = True
        if count == 0:
            core._refresh()
        # simavr decides when an interrupt is taken; here it only has to be pending at that moment.
        # The chip executes one more instruction after the I flag was set, simavr sometimes not.
        waiting = waiting + 1 if core.irq and core.iflag else 0
        if waiting and pc == 2 * core.chip.vector_words * core.irq and pc != 2 * core.pc:
            core._enter_interrupt()
            core.cycles -= 5 if core.chip.big else 4                                # simavr does not count the interrupt response
            core._refresh()
            latency, waiting = max(latency, waiting - 1), 0
        core.defer = True
        reading, core.peripheral_read = core.peripheral_read, False
        mine = 2 * core.pc, core.sreg, core.sp, bytes(core.mem[:32])
        history.append((pc, cycle, core.cycles))
        if mine != (pc, sreg, sp, registers) and reading and (mine[1:3] == (sreg, sp)) and sum(
                x != y for x, y in zip(mine[3], registers)) <= 1 and abs(mine[0] - pc) <= 4:
            # A status flag or counter was read at the edge of its change. Take the reading of the reference.
            readings += 1
            core.pc, core.cycles, core.mem[:32] = pc // 2, cycle, registers
        elif mine != (pc, sreg, sp, registers):
            wrong = [f"r{i}={mine[3][i]:02x}/{registers[i]:02x}" for i in range(32) if mine[3][i] != registers[i]]
            differences.append(f"instruction {count}: pc {mine[0]:04x}/{pc:04x} sreg {mine[1]:02x}/{sreg:02x} "
                               f"sp {mine[2]:04x}/{sp:04x} {' '.join(wrong)} cycle {core.cycles}/{cycle}; "
                               f"after {[hex(h[0]) for h in history[-6:-1]]}")
            if len(differences) >= limit or mine[0] != pc:
                break
            core.mem[:32] = registers                       # go on from the state of the reference
            core.sreg = sreg
        drift = max(drift, abs(core.cycles - cycle))
        core.step()
        while core.sleeping and core.cycles < cycles:
            core.step()
        count += 1
    out = {"instructions": count, "cycles": core.cycles, "drift": drift, "latency": latency, "readings": readings, "differences": differences,
           "uart": bytes(core.uart_tx), "interrupts": core.interrupt_count}
    if not differences:
        # The same firmware on its own, translated and with the timing of the chip.
        core, end = AvrCore(clock, chip), position
        core.load_file(firmware)
        core.set_analog([adc_v * 1023 / 1024 + 1e-4] + [0.0] * (len(core.chip.adc) - 1) if core.chip.adc else [], 5.0)
        for port, value in zip("BCD", pins):
            if port in core.chip.ports:
                core.set_input(port, value)
        core.take_events()
        if uart:
            core.run_until(uart_cycle)
            core.send_uart(uart)
        core.run_until(cycles)
        out["free_uart"], out["free_interrupts"] = bytes(core.uart_tx), core.interrupt_count
        memory = data[end + 4:end + 4 + size]
        out["memory"] = {f"0x{a:03X}": (core.mem[a], memory[a]) for a in range(0x20, size)
                         if a not in NOT_COMPARED and core.mem[a] != memory[a]}
        number, = struct.unpack_from("<I", data, end + 4 + size)
        theirs = [struct.unpack_from("<IBBB", data, end + 8 + size + 8 * k) for k in range(number)]
        out["reference_edges"] = _edges((cycle, f"P{chr(65 + port)}{bit}", level) for cycle, port, bit, level in theirs)
        out["edges"] = _edges((cycle, core.names[pin], int(code > 0)) for cycle, pin, code in core.take_events() if code in (2, -2))
    if not quiet:
        report(firmware, out)
    return out


def _edges(changes) -> dict[str, list[tuple[int, int]]]:
    edges: dict[str, list[tuple[int, int]]] = {}
    for cycle, pin, level in changes:
        track = edges.setdefault(pin, [])
        if (track[-1][1] if track else 0) != level:
            track.append((cycle, level))
    return edges


def record(target: Path, cycles: int = 40_000) -> None:
    """Results of simavr for random programs: a checksum over every instruction and the final state."""
    sys.path.insert(0, str(ROOT / "tests"))
    from avr_asm import intel_hex
    from avr_random import random_program, small_program
    out = []
    with tempfile.TemporaryDirectory() as folder:
        for seed, chip in [*((k, "ATmega328P") for k in range(8)), (8, "ATmega1284P"), (9, "ATmega2560"), (10, "ATmega2560"),
                           *enumerate(("ATtiny13", "ATtiny85", "ATtiny84", "ATtiny2313", "ATtiny4313", "ATmega8", "ATmega16", "ATmega32"), 11),
                           (19, "ATmega32U4")]:
            size = CHIPS[chip].ram_end + 1
            generate = small_program if CHIPS[chip].ram_start == 0x60 else random_program
            code = generate(1000 + seed, chip=CHIPS[chip])
            firmware = Path(folder) / f"random{seed}.hex"
            firmware.write_text(intel_hex(code))
            data = reference_trace(firmware, cycles, 16_000_000, 0.0, (0, 0, 0), b"", 0, chip)
            end = data.index(b"\xff\xff\xff\xff" + data[-4 - size:-4]) if data[-4:] == b"\0\0\0\0" else -1
            if end < 0 or end % RECORD.size:
                raise SystemExit("unexpected pin changes in a random program")
            memory = data[end + 4:end + 4 + size]
            out.append({"chip": chip, "code": code.hex(), "cycles": cycles, "instructions": end // RECORD.size, "crc32": zlib.crc32(data[:end]),
                        "registers": memory[:32].hex(), "sram_crc32": zlib.crc32(memory[CHIPS[chip].ram_start:])})
    target.write_text(json.dumps({"source": "libsimavr, recorded by scripts/compare_simavr.py --record", "programs": out}, indent=1) + "\n",
                      encoding="utf-8", newline="\n")
    print(f"{len(out)} programs recorded in {target}")


def build_chips(folder: Path | None = None) -> None:
    """The peripheral check for the larger chips; in a folder of its own the variant for simavr."""
    source = ROOT / "tests/fixtures/avr/mega_check.c"
    for chip in ("ATmega1284P", "ATmega2560"):
        target = (folder or source.parent) / f"mega_check_{chip.lower()}.hex"
        elf = target.with_suffix(".elf")
        far = ["-Wl,--section-start=.far_data=0x21000,--section-start=.far_code=0x22000"] if chip == "ATmega2560" else []
        subprocess.run(["avr-gcc", f"-mmcu={chip.lower()}", "-DF_CPU=16000000UL", "-Os", "-std=gnu11", "-Wall", *(["-DREFERENCE"] if folder else []), *far, "-o", str(elf), str(source)], check=True)
        subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", str(elf), str(target)], check=True)
        target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        elf.unlink()
        if folder:
            compare(target, 400_000, chip=chip)


# The chips of tests/fixtures/avr/chip_check.c, one of each kind.
SMALL = ("ATtiny13", "ATtiny85", "ATtiny84", "ATtiny2313", "ATtiny4313", "ATmega8", "ATmega16", "ATmega32", "ATmega32U4")


def build_small(folder: Path | None = None) -> None:
    """The peripheral check for the ATtiny, the ATmega8/16/32 and the ATmega32U4; in a folder of its own the variant for simavr."""
    source = ROOT / "tests/fixtures/avr/chip_check.c"
    for chip in SMALL:
        target = (folder or source.parent) / f"chip_check_{chip.lower()}.hex"
        elf = target.with_suffix(".elf")
        mcu = {"ATtiny13": "attiny13a"}.get(chip, chip.lower())
        # The results are at the start of the SRAM, so initialised data goes behind them.
        data = f"-Wl,--section-start=.data=0x{0x800000 + CHIPS[chip].ram_start + 16:X}"
        subprocess.run(["avr-gcc", f"-mmcu={mcu}", "-DF_CPU=8000000UL", "-Os", "-std=gnu11", "-Wall", data,
                        *(["-DREFERENCE"] if folder else []), "-o", str(elf), str(source)], check=True)
        subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", str(elf), str(target)], check=True)
        target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        elf.unlink()
        if folder:
            compare(target, 900_000, clock=8_000_000, adc_v=0.25, chip=chip)
    for chip in () if folder else ("ATtiny85", "ATtiny84", "ATtiny4313"):      # the USI, which simavr does not have
        source = ROOT / "tests/fixtures/avr/usi_bus.c"
        target = source.parent / f"usi_bus_{chip.lower()}.hex"
        elf = target.with_suffix(".elf")
        data = f"-Wl,--section-start=.data=0x{0x800000 + CHIPS[chip].ram_start + 16:X}"
        subprocess.run(["avr-gcc", f"-mmcu={chip.lower()}", "-DF_CPU=8000000UL", "-Os", "-std=gnu11", "-Wall", data, "-o", str(elf),
                        str(source)], check=True)
        subprocess.run(["avr-objcopy", "-O", "ihex", "-R", ".eeprom", str(elf), str(target)], check=True)
        target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        elf.unlink()


def report(firmware: Path, out: dict) -> None:
    print(f"{firmware.name}: {out['instructions']} instructions, {out['cycles']} cycles, {len(out['differences'])} differences; "
          f"{out['readings']} peripheral readings at another moment, largest clock difference {out['drift']}, "
          f"{out['interrupts']} interrupts, taken up to {out['latency']} instructions apart")
    for line in out["differences"]:
        print("  DIFFERENT", line)
    if "memory" in out:
        print("  free run:", out["free_interrupts"], "interrupts; data space differs at", out["memory"] or "no address")
        for pin in sorted({*out["edges"], *out["reference_edges"]}):
            mine, theirs = out["edges"].get(pin, []), out["reference_edges"].get(pin, [])
            same = [v for _, v in mine] == [v for _, v in theirs]
            shift = max((abs(a - b) for (a, _), (b, _) in zip(mine, theirs)), default=0)
            print(f"  {pin}: {len(mine)} edges, simavr {len(theirs)}" + (f", at most {shift} cycles apart" if same else " (different)"))
        if out["free_uart"]:
            print("  UART:", len(out["free_uart"]), "bytes", out["free_uart"][:80])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("firmware", type=Path, nargs="?")
    parser.add_argument("--record", type=Path, metavar="FILE")
    parser.add_argument("--build-chips", action="store_true")
    parser.add_argument("--check-chips", action="store_true")
    parser.add_argument("--build-small", action="store_true")
    parser.add_argument("--check-small", action="store_true")
    parser.add_argument("--chip", choices=sorted(CHIPS), default="ATmega328P")
    parser.add_argument("--ms", type=float, default=20)
    parser.add_argument("--clock", type=int, default=16_000_000)
    parser.add_argument("--adc", type=float, default=2.5)
    for port in "bcd":
        parser.add_argument(f"--pin{port}", type=lambda v: int(v, 0), default=0)
    parser.add_argument("--uart", default="")
    parser.add_argument("--uart-ms", type=float, default=5)
    args = parser.parse_args()
    if args.record:
        record(args.record)
        return 0
    if args.build_small:
        build_small()
        return 0
    if args.check_small:
        with tempfile.TemporaryDirectory() as folder:
            build_small(Path(folder))
        return 0
    if args.build_chips:
        build_chips()
        return 0
    if args.check_chips:
        with tempfile.TemporaryDirectory() as folder:
            build_chips(Path(folder))
        return 0
    if not args.firmware:
        parser.error("which firmware?")
    out = compare(args.firmware.resolve(), round(args.ms * 1e-3 * args.clock), args.clock, args.adc, (args.pinb, args.pinc, args.pind),
                  args.uart.encode().decode("unicode_escape").encode("latin-1"), round(args.uart_ms * 1e-3 * args.clock), chip=args.chip)
    return bool(out["differences"])


if __name__ == "__main__":
    raise SystemExit(main())
