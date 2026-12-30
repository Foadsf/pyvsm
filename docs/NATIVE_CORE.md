# Compiled processor core

The built-in controller cores are written in Python. An optional shared library, written in C99 without dependencies, runs most instructions of the Cortex-M3 and M4 (the STM32 parts) instead. The MSP430, AVR and MCS-51 cores have no compiled version.

## How it works

The Python core stays the reference and owns everything outside of the processor: peripherals, exceptions, events, faults, the debugger. `pyvsm/silicon/native/cortex_m.c` gets the addresses of the core's own flash, SRAM, CCM RAM and FPU registers (the same `bytearray` objects, nothing is copied), the core registers and flags, and a cycle limit, which is the next event the Python side has computed. It executes instructions until:

- the limit is reached;
- a load or store goes outside of memory. Python performs exactly that access (`read` or `write` of the core, so peripherals behave as before) and the library then finishes the instruction. A loop that polls a flag and changes nothing is skipped to the limit, as the Python cores do;
- an instruction is one it does not do. The interpreter executes it. This covers CPS, MSR, MRS, SVC, WFI, WFE, SEV, BKPT, exception returns, bit banding of the SRAM, writes to the flash or to the reset register, half precision and fixed point conversions, unpredictable forms and every case that raises a fault;
- an address with a breakpoint comes next.

An instruction that is handed back has had no effect. Exception entry, priorities, SysTick and all peripherals are Python. Single steps through source code (the debugger's `watch` function) and code that runs from the RAM use the Python core alone.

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

`PYVSM_FUZZ=20` makes the random tests twenty times as long. CI builds the library with warnings as errors, runs all tests with it, and runs the comparison again with AddressSanitizer and UndefinedBehaviorSanitizer.

## Measured speed

On a Windows 11 laptop (i7-11850H) that other programs kept at 100 % load, built with MinGW gcc 15, processor time, best of three, Python and library alternately. A plain Python loop of 10 million passes took 2.0 s during the measurement, so the machine was several times slower than when idle; take the ratios, not the absolute figures.

| Test loop | Python cores | With the library |
|---|---|---|
| integer: load, add, exclusive or, shift, store | 3.9 million cycles/s | 50 million cycles/s |
| calls: BL, PUSH, POP | 5.6 | 59 |
| floating point: VLDR, VMLA, VADD | 3.2 | 68 |

The STM32 sample of the live simulation gains little, between nothing and a quarter in alternating runs (0.37 to 0.71 simulated seconds per second without the library, 0.43 to 0.74 with it): 10 000 interrupts per second with a few dozen instructions each, so the time goes into exception entry and return, the events of the peripherals, their registers and ngspice, which all stay Python. Its sample-for-sample results, 9.6 million cycles, are identical with and without the library.

What would speed that sample up next: exception entry and return and WFI in the library, and a cheaper `CortexMCore._refresh`.
