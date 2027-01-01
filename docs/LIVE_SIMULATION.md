# Live simulation

**Run (F12)** starts one uninterrupted ngspice transient and keeps it running. Up to version 0.3.1 the window solved a new 1 ms analysis for every slice, which reached about 2 % of real time and lost the state of everything except capacitors and inductors; circuits with a waveform, a timer or logic could not run interactively at all.

## How it works

- The window starts a worker process (`python -m pyvsm.live.worker`). It owns libngspice and the controllers and sends about 30 result frames per second. A solver crash ends the worker, not the editor.
- An edit that changes a value (switch, button, potentiometer, supply, logic state) is applied to the running analysis with ngspice's `alter`. Time, charges, digital state and source phase go on.
- A pushbutton and the keys of the keypad are closed while the mouse button is down; Ctrl+click holds them until the next click. Each position lasts at least 50 ms of simulated time, so the circuit sees a click that was shorter than one look of the program at the mouse, and quick clicks follow each other. Runs from Python and through MCP take every edit at its exact time.
- An edit that changes the wiring starts a new analysis from the present node voltages and coil currents. Controllers keep their state. The internal state of logic parts and the charge inside device models start anew. An edit that cannot be simulated yet, such as a circuit without ground, is reported, and the previous circuit goes on.
- At power-on capacitors are empty and coils carry no current. The operating point is solved under that condition.
- A pin of a controller is a resistance to one of its supply rails (100 ohm driven, 20 kohm pull-up), so it draws its current from the supply. Pin changes of the built-in cores happen at the exact clock cycle. ngspice asks the worker before every time step, and the worker then applies the pin changes that are due and ends the step at the next one; a pin change costs about two solver points. When a program reads an input after it changed an output, the circuit is solved up to that cycle first, so a keypad scan works. A change that comes from the circuit alone reaches the program at most 1 ms late; a pulse that is shorter than that can be missed, also by a pin interrupt.
- Controller pins without a wire, a probe or another part are not solved, and neither are buses that join only controllers, peripheral parts and pull-up resistors. The window shows their level; a probe there starts a new analysis from the present state.
- Peripheral parts such as sensors, memories and displays answer before the program reads its next input. See [PERIPHERALS.md](PERIPHERALS.md).

- Breakpoints on source lines and on net conditions are evaluated in the worker, so they pause the simulation at the moment itself and not at the next frame. See [SOURCE_DEBUGGING.md](SOURCE_DEBUGGING.md).

## Pace

The status bar shows simulated time per real time. *Real time* limits the speed to 1; slower settings and *Maximum speed* are in the toolbar. When the computer is too slow the simulation runs slower; its results do not change.

Measured on a Windows 11 laptop that was busy with other work, without the window, 0.5 to 1.5 s per circuit:

| Circuit | Speed relative to real time |
|---|---|
| Voltage divider, potentiometer + LED | above 200 |
| 7805 + relay + motor | about 60 |
| H-bridge + motor + sensor | about 26 |
| Bridge rectifier, 50 Hz | about 13 |
| 0-99 counter (4518, 7448, displays) | about 13 |
| 555 astable | about 10 |
| 1 kHz generator + RC filter + instruments | about 2.5 |
| 741 amplifier at 10 kHz | about 0.1 |
| AT89C51, 12 MHz, toggling a pin at 1 kHz | about 1 |
| ATmega328P demos: LED feedback, CHA-102 | about 3 |
| ATmega328P demo CHC-102 | about 1.2 |
| ATmega328P demo `uno_io` (ADC, UART, 8 kHz PWM into an RC filter), averaged PWM | about 1.4 |
| The same with every PWM edge | 0.4 to 0.5 |
| StandardFirmata in the same circuit | about 0.6 |
| The same demo through simavr in WSL | about 0.4 |
| ATmega328P weather station (BME280, DS3231, OLED on I2C) | 1.1 to 1.4 |
| ATmega328P LCD thermometer (DS18B20, HC-SR04, HD44780) | about 1 |
| ATmega328P signal generator (MCP3008, MAX7219, AD9833 with a 1 kHz sine) | about 0.7 |
| STM32F407 oscillator demo, 16 MHz (SysTick every 0.1 ms, ADC, GPIO) | about 0.45 |
| ATmega328P source debugging sample, 16 MHz (timer interrupts, ADC, port) | about 1 with the compiled core, 0.4 without |
| MSP430G2553 oscillator demo, 1 MHz (timer every 0.2 ms, ADC, port) | about 0.7 |
| PIC16F877A, 4 / 20 MHz, blinking an LED from a delay loop | 3.2 / 2.7 |
| PIC16F877A, 4 / 20 MHz, sending on the UART without a pause at 9600 baud | 0.9 / 1.0 |
| PIC16F877A, 4 / 20 MHz, Timer0 interrupt every 256 cycles and a hardware PWM of 10 / 50 kHz | 0.4 / 0.09 |
| PIC16F84A through gpsim in WSL | 0.1 to 0.7 |

A signal of frequency f needs at least 40 time steps per period, about 60 000 to 100 000 steps per second are possible, and that decides the pace of analog circuits.

## Controllers

| Part | Runs as | Notes |
|---|---|---|
| AT89C51, AT89C52, AT89S51, AT89S52 | built in | complete MCS-51 instruction set, interrupts, timers 0/1, UART. The 52 types also have 256 bytes of RAM and timer 2 (reload, capture, up and down, counter, baud rate; not its clock output). One part has all ports and the reset pin, a smaller AT89C51 symbol has P1.0 to P1.5 and P3. External memory works as data only, without bus signals on P0 and P2. The watchdog, second data pointer and SPI programming of the S types are missing |
| AT89C2051, AT89C4051 | built in | the same CPU, timers and UART on ports 1 and 3, 2 or 4 KB of program, and the comparator on P1.0 and P1.1 (no pull-ups there) read as P3.6. No external data memory |
| STM32F407 | built in | complete Cortex-M4F instruction set with floating-point unit and DSP instructions, NVIC, SysTick, GPIO, EXTI, USART1/2, TIM2-5, ADC1, SPI1 and I2C1 as the only controller of a bus. Analog inputs are PA0-7, PB0 and PB1; the symbol does not have PC0-5, channels 10 to 15. No DMA. FPSCR does not report inexact results and underflow, and arithmetic always rounds to nearest |
| STM32F103C8, CB, RB | built in | Cortex-M3: floating-point and DSP instructions fault. NVIC, SysTick, GPIO on the port pins, AFIO with remapping, EXTI, USART1-3, TIM1-4, ADC1 and ADC2, SPI1/2 and I2C1/2 as controllers and targets, DMA1, CRC, IWDG, WWDG, RTC, backup registers. See [STM32 port pins](#stm32-port-pins) and [STM32 units](#stm32-units) |
| STM32F401CC, F401RE, F405RG, F411CE, F411RE | built in | the Cortex-M4F of the STM32F407 with the memories and port pins of each chip; GPIO, EXTI, the chip's USARTs, timers, SPI and I2C units (controllers and targets), ADC1, DMA1 and DMA2, DAC (F405), CRC, IWDG, WWDG, RTC. See [STM32 port pins](#stm32-port-pins) and [STM32 units](#stm32-units) |
| MSP430G2553 | built in | complete instruction set, low-power modes, Timer_A, ADC10, USCI as UART, SPI and I2C controller, watchdog |
| MSP430G2211, G2231, G2452, G2253, G2353, G2453, G2513 | built in | the same CPU with the memories, pins (14 or 20 pin package), timers, USCI and ADC10 that each chip has; the UART is on P1.1 and P1.2. The USI (G2231, G2452) and the comparator are not simulated |
| PyBoard | built in | a Python script, called every simulated millisecond |
| ATmega48, 88, 168, 328P; 164P, 324P, 644P, 1284P; 640, 1280, 2560 | built in | complete instruction set, all interrupts, timers 0/1/2 with every PWM mode, input capture, ADC, analog comparator, USART, external and pin-change interrupts, EEPROM, watchdog, sleep modes. Reads Intel HEX and ELF. SPI and TWI as controllers and targets. No asynchronous Timer 2, synchronous USART or clock prescaler (CLKPR) |
| ATmega8, 16, 32 | built in | the classic registers (UBRRH and UCSRC at one address, MCUCR, GICR, TIMSK), timers 0/1/2 as these chips have them (Timer0 of the ATmega8 only counts), ADC, analog comparator, USART, SPI, TWI, EEPROM, watchdog, sleep. Same limits as above |
| ATmega32U4 | built in | as the large ATmega chips, with timers 0, 1 and 3 and USART1. **No USB**, and no Timer4; a program that uses them gets a message |
| ATtiny13, 25, 45, 85, 24, 44, 84, 2313, 4313 | built in | the instructions these chips have, their vectors, timers (Timer1 of the ATtiny25/45/85 with PWM, complementary outputs and the PLL clock), ADC, analog comparator, external and pin-change interrupts, EEPROM, watchdog, sleep; USI for SPI and I2C, USART on the ATtiny2313/4313. See [the ATtiny chips and the classic ATmega](#the-attiny-chips-and-the-classic-atmega) |
| ATmega328P, parameter *Core* = simavr | libsimavr | through WSL on Windows; pins are exchanged every 1 to 8 ms, a pin that switched in between is shown as one pulse of the measured length |
| PIC12F, PIC16F, PIC18F (see [the PIC chips](#the-pic-chips)) | built in | instruction set, ports, timers, CCP, ADC, comparator, USART, SPI and I2C as the only controller of a bus, EEPROM, watchdog, sleep. Assembler source debugging from the .cod file of gputils, see [SOURCE_DEBUGGING.md](SOURCE_DEBUGGING.md#pic) |
| PIC18F452, PIC16F84A, parameter *Core* = gpsim | gpsim | through WSL on Windows; only the pin level at each exchange (1 to 8 ms) is known |

### The AVR chips

The instructions run in a [compiled core](NATIVE_CORE.md) where it is there, as in the release programs. Without it, code that runs often is translated to Python functions and a slower interpreter does the rest. Idle loops and delay loops are skipped in one step. All give the same state at the same clock cycle. How the core was checked:

- Against libsimavr, instruction by instruction: program counter, registers, stack pointer, flags and clock cycle are equal over 237 349 instructions of eight random programs. `tests/fixtures/avr/simavr_reference.json` holds the results of simavr, so the test needs no simavr.
- The ATmega1284P and the ATmega2560 in the same way, over 220 402 and 218 589 instructions of three more programs. They cover the larger memories, the 3-byte return addresses, `ELPM`, the added timers, ports and USARTs. The other chips are the same core with the memory sizes and vectors of their datasheets.
- `python scripts/compare_simavr.py FIRMWARE` does the same with any firmware. The six example programs show no difference in registers, stack pointer or flags over 64 000 to 328 000 instructions each. For this the core imitates four simplifications of simavr (prescaler phase, ADC start and scale, the ADIF flag), and where a program reads a status flag or counter just when it changes, the reading of simavr is taken over; the script counts these. simavr does not report PWM and TXD levels as port changes, so those pins cannot be compared.
- The decoder against `avr-objdump`, for all 65 536 opcodes.
- Timers, PWM, USART, ADC, interrupts, EEPROM, sleep and watchdog against values computed from the datasheet. The core was not compared with a real chip.

A PWM output switches the circuit twice per period, and that takes most of the time: 8 kHz are 16 000 changes per second. The parameter *PWM above 2 kHz* = average replaces such an output by its mean conductance. A filtered voltage, a dimmed LED or a motor then behaves the same without ripple; do not use it to look at the pulses, or where the pulses drive a transistor that is either on or off. The default is every edge; only the demo `uno_io`, whose PWM feeds an RC filter, has the average selected.

Captures use simavr where it works, and otherwise this core; the result names the one that was used. A part with *Core* = simavr never falls back. Board Link and the debugger workbench still need simavr.

### The PIC chips

Each part chooses the chip with its parameter *chip*.

| Part | Chips |
|---|---|
| PIC12F629 (8 pins) | 12F629, 12F675, 12F683, 12F1840 |
| PIC16F676 (14 pins) | 16F630, 16F676, 16F684, 16F1823, 16F1825 |
| PIC16F84A (18 pins) | 16F84A |
| PIC16F628A (18 pins) | 16F627A, 16F628A, 16F648A, 16F819, 16F88, 16F1847 |
| PIC16F690 (20 pins) | 16F690 |
| PIC16F876A (28 pins) | 16F73, 16F76, 16F873A, 16F876A, 16F883, 16F886 |
| PIC16F877A (40 pins) | 16F74, 16F77, 16F874A, 16F877A, 16F884, 16F887 |
| PIC18F2550 (28 pins) | 18F242, 18F252, 18F2520, 18F2550 |
| PIC18F452 (40 pins) | 18F442, 18F452, 18F4520, 18F4550 |

Load the Intel HEX file of MPASM, XC8 or gpasm; its configuration words select the oscillator, the watchdog and the use of MCLR. The power-up timer and brown-out bits have no effect: the chip is held in reset below 1.8 V. Set *Clock* to the oscillator frequency; if the firmware selects another frequency of the internal oscillator or a PLL, the part says so. The parts with 8 to 20 pins have no MCLR pin of their own: where the configuration gives a port pin to MCLR, that pin resets the chip.

Not simulated: USB, the slave modes of SPI and I2C, the synchronous USART, the gate of Timer1, moving a function to other pins (APFCON), the extra outputs of the enhanced CCP, writing program memory, the extended instruction set of the PIC18, the second comparator of the 12F683 and some other chips (the part says so), and on the 16F1847 the second MSSP and CCP3/CCP4. The 16F73 to 16F77, 16F819, 16F88 and 16F690 have no I2C master, as the chips themselves. The power-up timer is not modelled, and a supply below 1.8 V acts as a power-on reset (the memory is lost), whatever the brown-out settings say. C source is not shown, only [assembler source](SOURCE_DEBUGGING.md#pic). Captures of another chip than the one the part is named after use the live simulation; Board Link and captures of the 12F629, 16F84A and 18F452 work as before, with gpsim and the XSPICE model.

How they were checked:

- Instruction by instruction against gpsim 0.32.1: W, STATUS, program counter, RAM and instruction cycles are equal over 18 000 instructions each of the mid-range, enhanced mid-range and PIC18 cores on random programs (16F877A, 16F1847, 18F452). `python scripts/compare_gpsim.py` repeats it, and `tests/fixtures/pic/gpsim_reference.json` holds the results, so the tests need no gpsim. Where gpsim differs from the data sheet (`CLRW` 0x0100, the cycle of `MOVWI` to a missing address, the overflow flag and `DAW` of the PIC18, read-modify-write through `POSTINC`), the data sheet was followed.
- Ports, timers, PWM, ADC, comparator, USART, SPI, I2C, EEPROM, watchdog and sleep by tests against computed values (`tests/test_pic_core.py`, `tests/test_pic_live.py`). The peripherals were not compared with gpsim or with a real chip.

### The ATtiny chips and the classic ATmega

The part chooses the chip with its parameter *chip*; set the clock to what the fuses of the real part give (a new ATtiny25/45/85 runs at 1 MHz because of CKDIV8, the part starts with 8 MHz). Sizes and vectors are those of the data sheets. Samples: **ATtiny85 LED Fade**, **ATmega8 Voltmeter** and **ATmega32U4 Fade**.

A message appears when a program uses something that is not simulated: the clock prescaler CLKPR, the dead time of Timer1 and the USI clocked by Timer0 (ATtiny), the differential channels of the ADC, the pin RESET used as a port, USB and Timer4 of the ATmega32U4, the synchronous modes of the USART. Without a message: the calibration register OSCCAL is ignored, the multiplexer of the analog comparator is not simulated, an external voltage on AREF exists only where AREF is a port pin (ATtiny), and JTAG is absent.

How these chips were checked:

- Against libsimavr, instruction by instruction, on random programs for the ATtiny13, 85, 84, 2313, 4313 and the ATmega8, 16, 32 and 32U4: equal over 264 543 instructions, recorded in `simavr_reference.json`.
- `python scripts/compare_simavr.py --build-small --check-small` builds `tests/fixtures/avr/chip_check.c` for these nine chips and compares 386 000 to 418 000 instructions of each with no difference. The free-running comparison differs where simavr simplifies (it writes PWM toggles into PORT, has no Timer1 of the ATtiny85 and no USI, and other reset values).
- Timers, PWM, ADC, USART, interrupts, EEPROM, watchdog, sleep and USI (with a PCF8574 and an MCP3008 on the bus) against values computed from the data sheets (`tests/test_avr_small.py`). The ATtiny25, 45, 24 and 44 were not compared with simavr; they are the same cores as the 85 and 84 with other memory sizes. No real chip was used.

### STM32 port pins

The STM32F103 and the F401, F405 and F411 parts have the pins of their packages: PA0-15, PB0-15 and PC13-15 for the 48 pin F103 (PB11 is missing on the 48 and 64 pin F401 and F411), with PC0-15 and PD2 in addition on the 64 pin chips. A USART, timer, SPI or I2C appears on a pin when the firmware gives the pin to it, as on the chip: alternate function numbers on the F4, output configuration and AFIO_MAPR on the F103. The pins of the debug port are held after a reset until the firmware frees them (SWJ_CFG on the F103, MODER on the F4). The older part *STM32F407VG* has PA0-7, PB0-7, TX and RX only.

The part parameter *Clock* is the CPU clock that the firmware sets up; if the RCC registers say otherwise (F103: assuming the usual 8 MHz crystal) the part says so. Timer clocks and baud rates follow the APB prescalers, on the STM32F407VG too.

What the firmware uses and the simulation does not have is reported: a unit of the chip that is missing (for example CAN, USB, SDIO, RNG or flash programming), a unit the chip does not have, and within the simulated units what is listed under [STM32 units](#stm32-units). The peripherals of these chips were not compared with a real chip. They were checked against RM0368 (the F401) and RM0041 (the F100, for what the F103 shares with it), and their addresses against ST's device headers; the manuals of the F103, F405 and F411 themselves (RM0008, RM0090, RM0383) were not read, so where those chips differ an error is more likely. QEMU 10.2 has no model of their DMA, CRC, I2C, DAC or watchdogs, so there was nothing to compare these with either.

Sample: **Samples > STM32F103 Blue Pill (LED, ADC, UART)** blinks the LED on PC13, measures a potentiometer on PA0 and sends the value to a terminal; its source is `pyvsm/examples/source_debug/bluepill.c`.

### STM32 units

These belong to the parts with a chip choice (STM32F103, STM32F4), not to the older *STM32F407VG*, which has no DMA and no target modes.

- DMA: the channels of the F1 and the streams of the F4 with their fixed request maps, circular mode, half, complete and error flags with their interrupts, widths and increments, memory to memory, and the F4 double buffer. Requests come from USART, SPI, I2C, ADC, the timers and the DAC. A transfer takes no time, the F4 FIFO only packs and bursts are ignored. With DMA and nobody asking after each conversion, ADC results reach the memory in groups at most 100 us late. The request maps are those of each chip; what the F411 has beyond the F401 comes from stm32-data, not from its manual.
- ADC: scan, continuous and injected conversions, triggers from timers, analog watchdog, overrun on the F4. No discontinuous or dual mode.
- Timers: input capture, encoder modes, reset, gated, trigger and external clock slave modes from their own pins, complementary outputs of TIM1 and TIM8. No counting down or centre-aligned counting, dead times, input filters, ETR, connections between timers or DMA bursts.
- Also: CRC, IWDG and WWDG (they reset the chip), RTC (F1 counter, F4 calendar with alarm A and wake-up), backup registers, DAC on PA4 and PA5 with triggers and DMA, unique ID, flash size and debug ID registers, the idle-line flag of the USARTs.

### Controllers that talk to each other

Join TX of one controller to RX of another. The receiver reads the simulated voltage of its net at its own baud rate, so a wrong rate, a missing ground or a level that is too low gives wrong characters, as on the bench. Seven to nine data bits and parity work; a wrong parity sets the error flag of the receiver, and frames without a stop bit give a message. This works between all built-in cores, and any other part can send too.

I2C and SPI work between two controllers too, one of them as the target: the I2C1/2/3 and SPI units of the STM32 parts, TWI and SPI of the ATmega chips, USCI of the MSP430G2x3 chips (B0 as I2C or SPI target, A0 as SPI target), and the USI of the ATtiny chips as an SPI target. Wire them pin to pin; I2C needs its pull-ups. A target that holds SCL makes the controller wait. While a controller is a target, the controllers run in turns of 2 us, which makes the simulation slower only then. Pins that the programs read back through the circuit, and net breakpoints, work as without a target.

Tested (`tests/test_stm32_dma.py`): writes, reads after a repeated start, an address nobody has, and clock stretching over I2C, and SPI modes 0 and 3, between STM32F103 and STM32F405 both ways, STM32F103 with ATmega328P and with MSP430G2553 both ways, and an ATtiny85 as SPI target. I2C was run at 100 kHz, and at about 380 kHz from an STM32 to an STM32 or ATmega328P target. SPI was run up to 8 MHz between the STM32s and 4 MHz to an ATmega328P, with pauses between the bytes; real chips allow a target less than that, which the simulation does not check.

- A target sees the edges of a whole byte at once and its program runs up to 2 us behind or ahead of them, so flags are only as exact as that. It has to load its reply before the controller starts the next byte.
- A USI cannot be the I2C target of the I2C unit of another controller: that unit reads the acknowledge before the program of the ATtiny can drive it. The part says so.
- The MSP430 as I2C target acknowledges a byte before it holds the clock. `UCTXNACK` set while SCL is held lets the bus go at once, as on the chip, but it is the next byte that is refused.
- Two controllers on one I2C bus as controllers (arbitration between them) is not supported.

### The samples with firmware

`python scripts/measure_live.py` measures the samples in processor time, solved as the window does it. Best of three runs on the same laptop, which was two thirds busy:

| Sample | Simulated seconds per second of processor time |
|---|---|
| ATmega328P Weather Station (I2C) | 2.8 |
| ATmega328P Signal Generator (SPI, with the waveform of the AD9833) | 1.2 |
| ATmega328P LCD Thermometer | 1.35 |
| STM32 Source Debugging, 10 000 interrupts per second | 0.7 |
| MSP430 Source Debugging | 0.95 |
| Signal generator, RC filter, oscilloscope and counter | 4.3 |

The window needs processor time of its own, but in another process. With `--all-pins` also the nets that nobody looks at are solved, which costs a multiple on a busy bus.

### The other cores

Code of the STM32F407 and the MSP430 that runs often is translated to Python functions as well; waiting loops and delay loops are skipped in one step. Calculations then run at these speeds, measured in processor time with small test programs (checksum, sorting, filter, matrix product, delay) that a compiler built with and without optimization:

| Core | Interpreter only | With translation |
|---|---|---|
| STM32F407, integers | 0.6 to 0.8 million cycles per second | 3 to 13 |
| STM32F407, floating point | 0.3 to 0.6 | 2 to 3.4 |
| MSP430G2553 | 0.3 to 0.6 | 6 to 16 |

With the compiled core ([NATIVE_CORE.md](NATIVE_CORE.md), which also exists for the MSP430 and the 8051) the STM32F407 calculates 11 to 21 times as fast as with translation on small test loops; the figures and their conditions are in that document. So an MSP430 at 1 MHz has time to spare, while an STM32F407 that calculates without a pause stays below real time without the compiled core, and the more so the faster its clock. Every interrupt and every access to a peripheral costs additional time; that decides the pace of the two demos. The first runs of a piece of code are interpreted, and its translation takes a few milliseconds. Breakpoints do not slow the program down, single steps are interpreted.

The interpreter remains the reference: `tests/test_translation.py` runs random programs with both and compares registers, flags, memory, timers and pin changes at random clock cycles, also at breakpoints and after going back to a snapshot. During development this covered more than a thousand programs for each core, and deliberate errors in the translators were used to find out what the test programs miss.

The Cortex-M core gives the same output as QEMU for the test programs in `tests/fixtures/arm`; 36 randomly generated integer programs at three optimization levels were compared during development. The STM32F103 runs a test program like that with registers of the F1 and gives the output of QEMU's `stm32vldiscovery` machine, and of 667 single 32-bit instructions it faults on those that QEMU refuses on a Cortex-M3; QEMU also runs some DSP instructions there, which the ARM architecture gives to the Cortex-M4 only, and PyVSM faults on them. The F405 and F411 run the Cortex-M4 test programs with the output of QEMU's `netduinoplus2` (an STM32F405). For floating point and DSP, 189 instruction forms were compared on 96 sets of operands each, among them infinities, NaNs, denormal numbers and ties, and also with an interrupt that uses the same registers.

The instructions of the MSP430 and 8051 cores were compared with the processor models that [binspec](https://github.com/Foadsf/binspec) takes from Ghidra: `python scripts/compare_binspec.py msp430 --binspec PROGRAM --replay binspec/tests/replay.py`. All instructions agree in every addressing mode that was tried, alone and in sequences. The few differences were examined one by one and are errors of the reference: `@Rn+` with the same register in the destination, a comparison that overflows, and adding #255 with carry. Ghidra does not model the AC and P flags and the overflow of an addition on the 8051; those, clock cycles and peripherals are tested against computed results only. None of the cores was compared with a real chip.

## Limits

- Logic parts (4518, 7448, flip-flop) cannot be moved to a new analysis. Their one analysis may use up to 320 MB, less when the computer is short of memory; the run then ends with a message. The 0-99 counter gets there after about 15 minutes of simulated time.
- Instruments show a rolling window of 20 000 to 300 000 samples. The I2C, SPI and logic decoders see that window, not the whole run. The logic analyser searches all new data for its trigger, so none is missed between two pictures. The serial terminal decodes everything.
- The live mode needs the ngspice shared library. With only the command-line program, Run falls back to short slices.
- Python parts run with the rights of the user. The window asks before it runs the scripts of an opened file.

## Several sheets

All sheets of a project are one circuit. Net labels, power rails and ground symbols of the same name connect them, references are unique in the project, and a run goes on while you look at another sheet. References used twice in an older file are renumbered when it is opened.
