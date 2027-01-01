# Source-level debugging

The **VSM Debugger** shows the C source of the firmware next to the running circuit. A breakpoint on a source line or on a net pauses the whole simulation, circuit and controller, at that moment.

![A breakpoint in the STM32 example](ui/source_debugging.png)

Try it: **Samples > STM32 Source Debugging (RC oscillator)**, or the ATmega328P or MSP430 version of the same circuit. The firmware charges a capacitor through a resistor, measures it and turns at 1 V and 2 V.

## Use

1. Compile the firmware with `-g` and choose the **ELF** file in the properties of the part. HEX and BIN files do not contain source lines.
2. Open the debugger with **View > Panels > VSM DEBUGGER**. The *Source* tab shows the file that contains `main()`.
3. Click a line number to set or remove a breakpoint, or press **F9** in the text. Bold numbers have machine code; a click on another line uses the next one that has.
4. Run (F12). At a breakpoint the line, the call stack and the variables are shown. Values that changed since the previous pause are highlighted.

| Command | Key | Runs until |
|---|---|---|
| Step into | F11 | the next source line, also in a called function |
| Step over | Ctrl+F11 | the next source line of this function or its caller |
| Step out | Shift+F11 | the function returns |
| Run | F12 | the next breakpoint |

A step runs the circuit too, at the selected speed. Interrupts are served during a step but do not end it. A step that waits for something, for example over `while (!ready) {}`, takes until it happens; Pause ends it.

### Conditions on nets

The *Breakpoints* tab lists all breakpoints and adds conditions: choose a probe, a net name or a pin (`R1.B`), the kind and a voltage.

| Kind | Pauses when |
|---|---|
| goes above / goes below | the voltage passes the limit in that direction |
| rising / falling / any edge | the net changes its logic level; below 30 % of the given supply is low, above 70 % is high |

A condition is met when it *becomes* true. One that already holds has to end first. Conditions work in circuits without a controller as well.

## How exact it is

- A line breakpoint stops before the first instruction of the line, and the circuit stops at the clock cycle of that instruction.
- A net condition stops at the solver step that contains the crossing. The steps are shortened on the way there: in the example circuit the pause is less than 1 mV beyond the limit. A net that jumps within one step, such as a switched output, is caught at the end of the edge.
- The controller is computed up to 1 ms ahead of the circuit. When a net condition is met in between, it goes back and repeats its run up to that moment, so the source line belongs to the same instant. Controllers in external simulators (simavr, gpsim) cannot go back and stay up to one exchange ahead.
- Breakpoints do not change what the firmware does. Breakpoints on lines have no measurable effect on the speed; a step runs at a tenth of it or less while the CPU calculates. A net condition makes the run slower, because the solver stops at least once per millisecond.

## The 8051

The AT89C51, AT89C52, AT89S51, AT89S52, AT89C2051 and AT89C4051 have no ELF file. Choose the **HEX** file as firmware and keep the file with the source information next to it, under the same name. The first of these that exists is used:

| File | Written by | The Source tab shows |
|---|---|---|
| `name.cdb` | SDCC with `--debug` | the C source, functions and variables |
| `name.rst` | SDCC, the listing with the addresses after linking | the listing, one line for each instruction |
| `name.lst` | ASEM-51 | the listing |

The `.lst` file of SDCC has the addresses before linking; it is refused because its bytes are not those of the HEX file. Breakpoints, steps, net conditions, registers and memory work as on the other controllers. What differs:

- Neither format describes the stack. The call stack is found by looking for a return address behind a call of the current function, so it ends at an interrupt handler and at a function that was reached by a jump.
- With a CDB file, variables in internal, external and register memory are shown. Variables that SDCC keeps on the stack (`--stack-auto`, reentrant functions) are named but not read, and neither are bit fields.
- With a listing there are no variables. Functions are the targets of `CALL` instructions, named by their labels.
- The [GDB port](GDB.md) is not offered: GDB and LLDB have no 8051 target.

Both readers were written from the descriptions of the formats ([CDB](https://sourceforge.net/p/sdcc/wiki/CDB%20File%20Format/), [ASEM-51 listing](https://plit.de/asem-51/listfile.htm)) and tested with files written by hand. No output of SDCC or ASEM-51 itself was tried, so expect faults with real files.

## PIC

Assembler source of the [built-in PIC cores](LIVE_SIMULATION.md#the-pic-chips) is shown from the **.cod** file that gpasm and gplink (gputils) write next to the HEX file, with the same name. Choose the HEX file in the properties of the part. Breakpoints, Step into, over and out work as for C; a line is one step, and in a macro the lines of the macro are shown. `gpasm -o blink.hex blink.asm` writes both files; with relocatable code the .cod file comes from `gplink -o name.hex a.o b.o`.

- The call stack is the hardware stack of the chip, so it is exact, also through interrupts. A function is what a CALL or RCALL goes to; the reset code and the interrupt code are shown as functions too.
- The variables are the registers W, STATUS and BSR, the hardware stack, the data variables that the .cod file names (`cblock`, `res`) and the first 64 bytes of the EEPROM. The size of a variable is read from its declaration in the source.
- The debugger panel and the MCP server show the registers with the stack (`STACK0` is the newest return address) and the data memory of every PIC, also without a .cod file; the EEPROM is below the memory in the panel and is `live_read` with `"space": "eeprom"` for MCP. Captures hold the registers.
- Not supported: C source of XC8, whose ELF file has DWARF with address spaces of its own that our reader has not been checked against; .lst and .cof files; the [GDB port](GDB.md), because GDB and LLDB have no PIC target.

The .cod format was read off files that gpasm and gplink 1.5.2 produced (`tests/fixtures/pic/debug`), checked against the listing of `gpvc`. No file of MPASM or of another version was tried; a .cod file that does not match the HEX file is refused.

## Limits

- Built-in Cortex-M3 and M4, AVR (all [ATmega parts](LIVE_SIMULATION.md#the-other-cores)), MSP430, MCS-51 and PIC cores only. The points below about DWARF do not apply to the 8051 and the PIC.
- DWARF versions 2 to 5, 32-bit, in the ELF file itself. Split debug information (`-gsplit-dwarf`) is not read.
- Shown are parameters, local variables, and the global and static variables of the current source file: numbers, enumerations, pointers, arrays (first 64 elements), structures, unions and bit fields. Values cannot be changed. There are no expressions.
- In optimized code variables may be shown as *optimized out*, and steps can jump back and forth between lines. That is what the compiler recorded. `-Og` or `-O0` avoids it.
- The call stack ends at an exception that interrupted code on the process stack (PSP), as under an RTOS.
- Breakpoints belong to the open window and are not saved in the project.

The source is searched at the recorded path, next to the ELF file, in its parent folders, and in the folders given with *Locate source...*. Network paths in a firmware file are ignored.

## How it is tested

`tests/test_source_debug.py` checks line lookup, steps through recursion, inlined functions and interrupts, variables, and both kinds of breakpoints on those three cores; `tests/test_source_debug_ui.py` does the same through the window. `tests/test_source_debug_mcs51.py` covers the 8051 with a hand-assembled program and hand-written CDB and listing files, and `tests/test_pic_debug.py` the PIC with programs built by gpasm and gplink. During development the source line of all 4351 code addresses of the three test programs was compared with `llvm-symbolizer`, without a difference. The STM32 and MSP430 programs were compiled by LLVM, those for the ATmega by avr-gcc 16: there the lines were compared with `avr-addr2line` for three chips, three optimization levels and DWARF 2, 4 and 5. They differ only at addresses for which the compiler recorded several lines, where PyVSM shows the last statement. In interrupt handlers GCC leaves the status register out of its call frame information; PyVSM reads the saved registers from the code instead, so the call stack goes on into the interrupted function. GCC files for the Cortex-M4 and the MSP430 were not tested.

`pyvsm/examples/source_debug/build.py` and `tests/fixtures/arm/build.py` rebuild the programs. They refuse to write files that contain paths of the build computer.

To debug with GDB, LLDB or another development environment instead, use the [GDB port](GDB.md).

## From Python

```python
from pyvsm.live import LiveSession
from pyvsm.model.demos import stm32_source_debugging

with LiveSession(stm32_source_debugging()) as session:
    session.set_breakpoints([("U1", "stm32_oscillator.c", 47)], [("C1.A", "above", 1.5, "VC")])
    session.advance(1.0)                    # ends at the first breakpoint
    print(session.time, session.halt)
    print(session.source_state("U1")["variables"])
```
