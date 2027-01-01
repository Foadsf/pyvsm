# PyVSM and Proteus VSM

An honest comparison for choosing a tool. The Proteus column repeats what Labcenter states on its own pages ([simulation](https://www.labcenter.com/simulation/), [microcontrollers](https://www.labcenter.com/microprocessors/), [VSM Studio](https://www.labcenter.com/vsmstudio/), [products](https://www.labcenter.com/products/), [prices](https://www.labcenter.com/pricing/comm/), read on 27 December 2026, and [Proteus 9.1](https://www.labcenter.com/whatsnew/9.1/) and [PCB](https://www.labcenter.com/pcb/) on 28 December 2026); rows where it gives no figure are general knowledge of the product. The two programs were not measured against each other, so this page makes no claim about which of them is faster. The PyVSM column is covered by the tests in this repository.

**Proteus is ahead** in the number of controllers and parts, in the breadth of firmware debugging and in proven accuracy. **PyVSM is ahead** in openness, price and platforms. Both can be automated, in different ways.

| | PyVSM | Proteus VSM |
|---|---|---|
| Controllers | 84 chips of five families: 37 PIC (PIC12, PIC16, PIC18), 24 AVR (15 ATmega and 9 ATtiny), 9 STM32, 8 MSP430G2x, 6 of the 8051 family ([list](LIVE_SIMULATION.md#controllers)); also a Python script as a controller | over 750 |
| Parts and models | 175 kinds of part, with 617 [part numbers](PARTS.md) (74 and 4000 logic, diodes, transistors, op-amps, regulators), your own devices and any SPICE subcircuit | over 10 000 |
| Firmware debugging | [source-level](SOURCE_DEBUGGING.md) for all built-in controllers: C from ELF files with DWARF (AVR, Cortex-M3 and M4, MSP430), C and assembler for the 8051 from SDCC debug files and listings (tried with files written by hand, not yet with those of the compiler), assembler for the PIC from gputils; lines, steps, call stack, variables; breakpoints on net voltages and edges; registers, memory, pins; a [GDB port](GDB.md) for GDB and LLDB on the same cores (the AVR tried with the ATmega328P, ATmega8 and ATtiny85) | source-level debugging, breakpoints on circuit conditions, integrated IDE |
| Peripheral models (displays, SD cards, Ethernet, ...) | [60 parts](PERIPHERALS.md) on I2C, SPI, 1-Wire and other lines: sensors, converters, character, graphic and colour displays, LED strips, memories, clocks, controls, CAN, GPS; no Ethernet, no USB | large commercial libraries |
| Analog engine | ngspice | ProSPICE, commercial |
| Regression tests of a circuit | [reference results](REFERENCE_RESULTS.md) stored with the project and compared after a change, also from the command line | no figure |
| Live edits during a run | values and wiring | see the vendor's manual |
| Signal sources | DC, sine, pulse, clock, pattern, noise, WAV and CSV files, a [Python script](LIVE_SIMULATION.md#controllers) | the same kinds and more |
| Instruments | scope, [logic analyser](WORKBENCH.md#logic-analyser) with pattern, pulse-length and byte triggers, counter, generator, terminal, I2C, SPI and CAN tools, meters | the same kinds and more |
| Analyses | operating point, AC, DC, noise, transfer function, parametric, Monte Carlo, temperature | Advanced Simulation option |
| AVR without another program | yes, built in, checked instruction by instruction against simavr | yes |
| Several controllers in one circuit | yes, also [talking to each other](LIVE_SIMULATION.md#controllers-that-talk-to-each-other) over UART, I2C and SPI (STM32, AVR and MSP430 as targets; no arbitration between several I2C controllers) | yes |
| Automation | Python API, command line, [Board Link](BOARD_LINK.md) for external programs, readable JSON files, an [MCP server](MCP.md) for AI agents that works without the window | the ProPilot assistant, and agents on the same computer through MCP |
| Platforms | Windows (tested); Linux and macOS from source | Windows |
| PCB layout | no | yes |
| Window | [mode column, object selector, overview and keys as in Proteus](WORKBENCH.md), light and dark; [buses and subcircuit sheets](BUSES_AND_SHEETS.md), [2D graphics, own devices and symbols, printing](DRAWING_AND_DEVICES.md); [parts with several units and hidden supply pins](PARTS.md#packages-with-several-units), [values per instance of a subcircuit](BUSES_AND_SHEETS.md#values-per-instance), grouping, parts left out of the simulation or the parts list; relay coil and contacts are not separate units, packages have no pin numbers, and there are no active popups | the original, with all of these |
| Source code | GPL-3.0-or-later | closed |
| Price | free | from several hundred dollars per controller family |

Choose Proteus if you need a controller or peripheral that is not in our list, C source debugging of a PIC, an integrated compiler, or a PCB from the same tool. Choose PyVSM for teaching and analog or mixed-signal work with the supported controllers, for automated tests, and where the tool itself must be open.

## What would close the gap

1. Speed of the STM32 chips: a [compiled core](NATIVE_CORE.md) calculates 11 to 21 times as fast as the Python core, but the chips run at up to 168 MHz ([figures](LIVE_SIMULATION.md#the-other-cores)). The AVR, MSP430 and 8051 chips have a compiled core too; the PIC chips have none.
2. Speed of firmware with many interrupts: an STM32 that is interrupted ten thousand times per second runs below real time, and so does a PIC with a fast timer interrupt and hardware PWM ([figures](LIVE_SIMULATION.md#pace)).
3. C source of XC8 for the PIC, and a trial of the 8051 debugger with the output of real compilers.
4. DMA in the older STM32F407VG part (the STM32F4 parts have it), target modes of the PIC, arbitration between several I2C controllers, and a comparison of the peripheral parts with published driver libraries and real parts.
5. More controllers and peripheral parts, among them Ethernet and USB.
