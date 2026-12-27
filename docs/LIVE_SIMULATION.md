# Live simulation

**Run (F12)** starts one uninterrupted ngspice transient and keeps it running. Up to version 0.3.1 the window solved a new 1 ms analysis for every slice, which reached about 2 % of real time and lost the state of everything except capacitors and inductors; circuits with a waveform, a timer or logic could not run interactively at all.

## How it works

- The window starts a worker process (`python -m pyvsm.live.worker`). It owns libngspice and the controllers and sends about 30 result frames per second. A solver crash ends the worker, not the editor.
- An edit that changes a value (switch, button, potentiometer, supply, logic state) is applied to the running analysis with ngspice's `alter`. Time, charges, digital state and source phase go on.
- An edit that changes the wiring starts a new analysis from the present node voltages and coil currents. Controllers keep their state. The internal state of logic parts and the charge inside device models start anew. An edit that cannot be simulated yet, such as a circuit without ground, is reported, and the previous circuit goes on.
- At power-on capacitors are empty and coils carry no current. The operating point is solved under that condition.
- A pin of a controller is a resistance to one of its supply rails (100 ohm driven, 20 kohm pull-up), so it draws its current from the supply. Pin changes of the built-in cores happen at the exact clock cycle. When a program reads an input after it changed an output, the circuit is solved up to that cycle first, so a keypad scan works.

- Breakpoints on source lines and on net conditions are evaluated in the worker, so they pause the simulation at the moment itself and not at the next frame. See [SOURCE_DEBUGGING.md](SOURCE_DEBUGGING.md).

## Pace

The status bar shows simulated time per real time. *Real time* limits the speed to 1; slower settings and *Maximum speed* are in the toolbar. When the computer is too slow the simulation runs slower; its results do not change.

Measured on a Windows 11 laptop that was busy with other work, without the window, 1.5 s per circuit:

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
| ATmega328P through simavr in WSL | about 0.4 |
| PIC16F84A through gpsim in WSL | 0.1 to 0.7 |

A signal of frequency f needs at least 40 time steps per period, about 60 000 to 100 000 steps per second are possible, and that decides the pace of analog circuits.

## Controllers

| Part | Runs as | Notes |
|---|---|---|
| AT89C51 | built in | complete MCS-51 instruction set, interrupts, timers 0/1, UART |
| STM32F407 | built in | ARMv7-M integer instructions, NVIC, SysTick, GPIO, USART1/2, TIM2-5, ADC1. No floating-point unit, DMA, SPI or I2C; code that uses the FPU stops with its address |
| MSP430G2553 | built in | complete instruction set, low-power modes, Timer_A, ADC10, UART, watchdog |
| PyBoard | built in | a Python script, called every simulated millisecond |
| ATmega328P | libsimavr | through WSL on Windows; pins are exchanged every 1 to 8 ms, a pin that switched in between is shown as one pulse of the measured length |
| PIC18F452, PIC16F84A | gpsim | through WSL on Windows; only the pin level at each exchange (1 to 8 ms) is known |
| PIC12F629 | external XSPICE model | batch capture only |

The Cortex-M core gives the same output as QEMU for the test program in `tests/fixtures/arm`; 36 randomly generated programs at three optimization levels were compared during development. The 8051 and MSP430 cores are tested against hand-computed results, not against a second simulator or hardware.

## Limits

- Logic parts (4518, 7448, flip-flop) cannot be moved to a new analysis. Their one analysis may use up to 320 MB, less when the computer is short of memory; the run then ends with a message. The 0-99 counter gets there after about 15 minutes of simulated time.
- Instruments show a rolling window of 20 000 to 300 000 samples. The I2C, SPI and logic decoders see that window, not the whole run. The serial terminal decodes everything.
- The live mode needs the ngspice shared library. With only the command-line program, Run falls back to short slices.
- Python parts run with the rights of the user. The window asks before it runs the scripts of an opened file.

## Several sheets

All sheets of a project are one circuit. Net labels, power rails and ground symbols of the same name connect them, references are unique in the project, and a run goes on while you look at another sheet. References used twice in an older file are renumbered when it is opened.
