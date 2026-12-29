# PyVSM and Proteus VSM

An honest comparison for choosing a tool. The Proteus column repeats what Labcenter states on its own pages ([simulation](https://www.labcenter.com/simulation/), [microcontrollers](https://www.labcenter.com/microprocessors/), [VSM Studio](https://www.labcenter.com/vsmstudio/), [products](https://www.labcenter.com/products/), [prices](https://www.labcenter.com/pricing/comm/), read on 27 December 2026, and [Proteus 9.1](https://www.labcenter.com/whatsnew/9.1/) and [PCB](https://www.labcenter.com/pcb/) on 28 December 2026); rows where it gives no figure are general knowledge of the product. The two programs were not measured against each other, so this page makes no claim about which of them is faster. The PyVSM column is covered by the tests in this repository.

**Proteus is ahead** in the number of controllers and parts, in the breadth of firmware debugging and in proven accuracy. **PyVSM is ahead** in openness, price and platforms. Both can be automated, in different ways.

| | PyVSM | Proteus VSM |
|---|---|---|
| Controllers | 8 | over 750 |
| Parts and models | 114 schematic parts, plus any SPICE subcircuit | over 10 000 |
| Firmware debugging | [source-level](SOURCE_DEBUGGING.md) for two of the 8 controllers (Cortex-M4, MSP430; ELF with DWARF): lines, steps, call stack, variables; breakpoints on net voltages and edges; registers, memory, pins; a [GDB port](GDB.md) for GDB and LLDB on the built-in Cortex-M4, ATmega328P and MSP430 cores | source-level debugging, breakpoints on circuit conditions, integrated IDE |
| Peripheral models (displays, SD cards, Ethernet, ...) | [42 parts](PERIPHERALS.md) on I2C, SPI, 1-Wire and other lines: sensors, converters, displays, memories, clocks, CAN, GPS; no Ethernet, no USB | large commercial libraries |
| Analog engine | ngspice | ProSPICE, commercial |
| Regression tests of a circuit | [reference results](REFERENCE_RESULTS.md) stored with the project and compared after a change, also from the command line | no figure |
| Live edits during a run | values and wiring | see the vendor's manual |
| Instruments | scope, logic analyser, counter, generator, terminal, I2C, SPI and CAN tools, meters | the same kinds and more |
| Analyses | operating point, AC, DC, noise, transfer function, parametric, Monte Carlo, temperature | Advanced Simulation option |
| ATmega328P without another program | yes, built in, checked against simavr | yes |
| Several controllers in one circuit | yes | yes |
| Automation | Python API, command line, [Board Link](BOARD_LINK.md) for external programs, readable JSON files, an [MCP server](MCP.md) for AI agents that works without the window | the ProPilot assistant, and agents on the same computer through MCP |
| Platforms | Windows (tested); Linux and macOS from source | Windows |
| PCB layout | no | yes |
| Window | [mode column, object selector, overview and keys as in Proteus](WORKBENCH.md), light and dark; no buses, subcircuit sheets, 2D graphics or symbol editor | the original, with all of these |
| Source code | GPL-3.0-or-later | closed |
| Price | free | from several hundred dollars per controller family |

Choose Proteus if you need a controller or peripheral that is not in our list, source-level debugging of another controller than the Cortex-M4 and the MSP430, an integrated compiler, or a PCB from the same tool. Choose PyVSM for teaching and analog or mixed-signal work with the supported controllers, for automated tests, and where the tool itself must be open.

## What would close the gap

1. Speed of the STM32F407: 2 to 13 million clock cycles per second, while the chip runs at 16 to 168 MHz. Programs that mostly wait are fast enough, long calculations are not ([figures](LIVE_SIMULATION.md#the-other-cores)).
2. Speed of firmware with many interrupts: a controller that is interrupted ten thousand times per second runs below real time ([figures](LIVE_SIMULATION.md#pace)).
3. Buses, subcircuit sheets, a symbol editor and grouping of parts in the schematic editor.
4. Source-level debugging for the other controllers, and for firmware without DWARF information.
5. DMA and target (slave) modes in the built-in cores, and a comparison of the peripheral parts with published driver libraries and real parts.
6. More controllers and peripheral parts.
