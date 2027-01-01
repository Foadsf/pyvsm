# Compiled processor core

The built-in controller cores are written in Python. An optional shared library, written in C99 without dependencies, runs most instructions of the Cortex-M3 and M4 (the STM32 parts), of all AVR chips, of the MSP430 and of the 8051 family instead.

## How it works

The Python core stays the reference and owns everything outside of the processor: peripherals, exceptions, events, faults, the debugger. `pyvsm/silicon/native/cortex_m.c` gets the addresses of the core's own flash, SRAM, CCM RAM and FPU registers (the same `bytearray` objects, nothing is copied), the core registers and flags, and a cycle limit, which is the next event the Python side has computed. It executes instructions until:

- the limit is reached;
- a load or store goes outside of memory. Python performs exactly that access (`read` or `write` of the core, so peripherals behave as before) and the library then finishes the instruction. A loop that polls a flag and changes nothing is skipped to the limit, as the Python cores do;
- an instruction is one it does not do. The interpreter executes it. This covers CPS, MSR, MRS, SVC, WFI, WFE, SEV, BKPT, exception returns, bit banding of the SRAM, writes to the flash or to the reset register, half precision and fixed point conversions, unpredictable forms and every case that raises a fault;
- an address with a breakpoint comes next.

An instruction that is handed back has had no effect. Exception entry, priorities, SysTick and all peripherals are Python. Single steps through source code (the debugger's `watch` function) and code that runs from the RAM use the Python core alone.

The AVR part, `avr.c`, works in the same way with these differences:

- there is no second decoder. When the library meets an instruction for the first time it asks Python, whose decoder fills in the entry;
- Python tells it for every address of the I/O space whether a read is plain memory, whether a write changes anything, or whether a peripheral has to be asked. A port that is written with the value it has already, and a pin that no timer drives, need no Python;
- bytes for the SPI are queued with their cycles, up to 4096, while every selected device only listens, as a display does that gets its picture. The library then sets SPIF itself. Python hands the queue over before anything else happens: another access to a peripheral, an event, the end of a run. So a chip select or a data/command pin still changes between the right bytes;
- SPM, SLEEP, BREAK, accesses beyond the SRAM and a stack that leaves the SRAM go to the interpreter.

The MSP430 part, `msp430.c`:

- registers, RAM, flash and reads of plain peripheral registers are C. A read that changes something, and every write below 0x200, is performed by Python; the library then finishes the instruction;
- DADD, illegal instructions, writes to WDTCTL or beyond the memory, and one-operand instructions on R0, R2 or R3 that have no address go to the interpreter;
- after RETI, and after a change of the status register beyond the flags, it returns so that Python looks at interrupts and low-power modes.

The 8051 part, `mcs51.c`:

- internal and external RAM, code and the CPU registers are C, and reads of the special registers that a read does not change. An instruction that needs a peripheral (a port write that changes the latch, the timers, IE, IP, SCON, PCON, SBUF, MOVX on a chip without external memory) goes to the interpreter as a whole;
- RETI is done in C and reported, for the interrupt logic.

Without a library (not built, another platform, sources newer than the library) everything works as before with the Python cores. `PYVSM_NATIVE=0` switches the library off, `PYVSM_NATIVE_LIB` names another one. `python -m pyvsm --check-backends` and `python -m pyvsm.selftest` say which is used.

## Building

```
python scripts/build_native.py
```

It takes the first of gcc, clang, cc, cl or zig on the PATH that builds for the processor of this computer (a 32-bit gcc, such as that of Free Pascal, is passed over), or MSYS2 on Windows. The result, `pyvsm/silicon/native/pvcore-<system>-<processor>.dll` or `.so` or `.dylib`, is not committed. It carries a digest of the C sources, so a library from older sources is ignored.

The options are `-O2 -ffp-contract=off -fno-fast-math` (the FPU emulation depends on IEEE rounding), hidden symbols, stack protector, `_FORTIFY_SOURCE`, no debug information and no paths; on Windows DLLs with DEP and ASLR, static runtime, and control flow guard where the compiler has it (clang, cl; MinGW gcc has none); on Linux full RELRO and a non-executable stack; on macOS for macOS 11 and later.

For the six release programs, `scripts/build_monolith.py` builds the library before it installs PyVSM into the bundled Python, so it travels as package data. `--require-native` makes a failure fatal and `--cc` names the compiler. `.github/workflows/release.yml` passes both: the system compiler on Linux and macOS, on Windows the MSYS2 gcc (x64) or clang (arm64), which it now installs. This workflow was not run for this change.

## Safety

Firmware is untrusted input. Each access of the library is checked against the length of its buffer, a run cannot pass its cycle limit (every instruction adds at least one cycle), and there is no allocation. Anything unexpected is left to Python.

## How it was checked

`tests/test_native.py` compares the library with the interpreter:

- single instructions of any encoding with random registers, flags, FPU registers and memory: whatever the library executes the interpreter must do in the same way, what it hands back must be untouched;
- streams of random instructions with branches into them;
- generated programs with interrupts, peripherals, IT blocks, FPU and DSP instructions, compared at random clock cycles, and again with breakpoints;
- floating point with ties, denormals, infinities and NaN payloads in every rounding mode;
- deliberate errors: copies of the source with one mistake (a carry, a cycle of a branch, the rounding of a fused multiply-add, a write-back, a loop that is skipped although memory changes) are built, and the comparison has to fail.

`tests/test_native_avr.py` does the same for the AVR: any operation code with registers that point anywhere on each of the 24 chips, random programs, programs with timer interrupts and critical sections, the example firmware, breakpoints, waiting loops, and deliberate errors. Random programs that send by SPI, with and without waiting, with interrupts and pin changes in between, compare the queue, single bytes and the interpreter: the same state, and the same bytes at the same cycles.

`tests/test_native_msp430.py` and `tests/test_native_mcs51.py` do the same for those two: single instructions with any state, random and generated programs with interrupts and sleep modes, breakpoints, and nine deliberate errors each, all of which the comparisons notice.

`PYVSM_FUZZ=20` makes the random tests twenty times as long. CI builds the library with warnings as errors, runs all tests with it, and runs the comparison again with AddressSanitizer and UndefinedBehaviorSanitizer.

## Measured speed

On a Windows 11 laptop (i7-11850H) that other programs kept at 100 % load, built with MinGW gcc 15, processor time, best of three, Python and library alternately. A plain Python loop of 10 million passes took 2.0 s during the measurement, so the machine was several times slower than when idle; take the ratios, not the absolute figures.

| Test loop | Python cores | With the library |
|---|---|---|
| integer: load, add, exclusive or, shift, store | 3.9 million cycles/s | 50 million cycles/s |
| calls: BL, PUSH, POP | 5.6 | 59 |
| floating point: VLDR, VMLA, VADD | 3.2 | 68 |

The AVR samples of the live simulation, simulated seconds per second of processor time, translated Python and library alternately, best of two, on the same laptop while it was busy:

| Sample | Translated Python | With the library |
|---|---|---|
| Source debugging (5000 interrupts per second) | 0.38 | 1.02 |
| LCD thermometer | 0.88 | 1.11 |
| Weather station | 1.83 | 1.97 |
| Signal generator (its time goes into ngspice) | 0.78 | 0.69 |

The last difference is within the scatter of the measurement.

The MSP430 sample and an AT89C51 with a timer interrupt 10 000 times per second, in the live simulation, simulated seconds per second of processor time, best of three, old version and new alternately, on the same laptop (less loaded than for the figures above):

| Circuit | Version 0.6.0 | Now, without the library | Now, with it |
|---|---|---|---|
| MSP430 source debugging sample | 1.11 | 1.19 | 1.66 |
| AT89C51, main program asleep | 1.23 | 1.28 | 1.42 |
| AT89C51, main program calculating | 0.44 | 0.50 | 1.28 |

The voltages, currents, time stamps and the state of the controller of these circuits are identical to those of version 0.6.0, sample for sample over one second.

The STM32 sample of the live simulation gains little, between nothing and a quarter in alternating runs (0.37 to 0.71 simulated seconds per second without the library, 0.43 to 0.74 with it): 10 000 interrupts per second with a few dozen instructions each, so the time goes into exception entry and return, the events of the peripherals, their registers and ngspice, which all stay Python. Its sample-for-sample results, 9.6 million cycles, are identical with and without the library.

Profiled again, it spends its time in the exchange between the library and Python (about 40 000 runs of the library per simulated second), in `CortexMCore._refresh`, and in exception entry and return with their interpreted instructions. Moving exception entry, return and WFI into the library would remove less than a fifth of it by that profile, so it was not done.
