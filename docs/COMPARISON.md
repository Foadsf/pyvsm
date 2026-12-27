# PyVSM and Proteus VSM

An honest comparison for choosing a tool. The Proteus column repeats what Labcenter states on its own pages ([simulation](https://www.labcenter.com/simulation/), [microcontrollers](https://www.labcenter.com/microprocessors/), [VSM Studio](https://www.labcenter.com/vsmstudio/), [products](https://www.labcenter.com/products/), [prices](https://www.labcenter.com/pricing/comm/), read on 27 December 2026); rows where it gives no figure are general knowledge of the product. The two programs were not measured against each other. The PyVSM column is covered by the tests in this repository.

**Proteus is ahead** in the number of controllers and parts, in the breadth of firmware debugging and in proven accuracy. **PyVSM is ahead** in openness, price, platforms and automation.

| | PyVSM | Proteus VSM |
|---|---|---|
| Controllers | 8 | over 750 |
| Parts and models | 73 schematic parts, plus any SPICE subcircuit | over 10 000 |
| Firmware debugging | [source-level](SOURCE_DEBUGGING.md) for two of the 8 controllers (Cortex-M4, MSP430; ELF with DWARF): lines, steps, call stack, variables; breakpoints on net voltages and edges; registers, memory, pins | source-level debugging, breakpoints on circuit conditions, integrated IDE |
| Peripheral models (displays, SD cards, Ethernet, ...) | a few | large commercial libraries |
| Analog engine | ngspice | ProSPICE, commercial |
| Live edits during a run | values and wiring | see the vendor's manual |
| Instruments | scope, logic analyser, counter, generator, terminal, I2C, SPI and CAN tools, meters | the same kinds and more |
| Analyses | operating point, AC, DC, noise, transfer function, parametric, Monte Carlo, temperature | Advanced Simulation option |
| Several controllers in one circuit | yes | yes |
| Automation | Python API, command line, [Board Link](BOARD_LINK.md) for external programs, readable JSON files | see the vendor |
| Platforms | Windows (tested); Linux and macOS from source | Windows |
| PCB layout | no | yes |
| Source code | GPL-3.0-or-later | closed |
| Price | free | from several hundred dollars per controller family |

Choose Proteus if you need a controller or peripheral that is not in our list, source-level debugging of another controller than the Cortex-M4 and the MSP430, an integrated compiler, or a PCB from the same tool. Choose PyVSM for teaching and analog or mixed-signal work with the supported controllers, for automated tests, and where the tool itself must be open.

## What would close the gap

1. An ATmega328P core that runs natively on Windows. Today it needs WSL and reaches about 0.4 of real time.
2. Source-level debugging for the other controllers, and for firmware without DWARF information.
3. SPI, I2C and DMA in the built-in cores, and more controllers.
4. Peripheral models that decode their buses in the circuit.
