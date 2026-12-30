# GDB port

PyVSM can offer the controllers of a circuit to a debugger, with or without its window: GDB, LLDB or a development environment that drives one of them connects over TCP and debugs the firmware that runs in the simulated circuit. The circuit stops together with the controller: while the debugger has the controller halted, simulated time does not advance.

| Controller (built-in core) | Debuggers it was tested with |
|---|---|
| STM32F407 (Cortex-M4F) | `gdb-multiarch` 17.1, `lldb` 23.1 |
| STM32F103 (Cortex-M3), STM32F401/F405/F411 | the same port; not tried with a debugger yet (the Cortex-M3 has no FPU registers) |
| MSP430G2553 | `gdb-multiarch` 17.1, `lldb` 23.1 |
| ATmega328P | `avr-gdb` 17.2, `lldb` 23.1 |
| ATtiny85, ATmega8 | `avr-gdb` 17.2 |

The 8051, the PIC controllers, the Python script part and the ATmega328P through libsimavr have no GDB port. The other AVR chips of the built-in core use the same port, but only the three in the table were tried with a debugger.

## Start in the window

Switch on **Debug > Port for GDB or LLDB** and press Run. The status bar names the port of every controller, 3333 for the first one, or other free ports if a program uses these. Only programs on this computer reach them. Connecting halts the circuit, as a debugger expects; the time display then shows who holds it, and the instruments keep their contents. Pause in the window halts the controller for the debugger too, and *continue* in the debugger ends the pause. While a debugger is connected, the breakpoints and steps of the window are off for this controller.

## Start without a window

```
pyvsm project.json --gdb U1:3333
```

`U1` is the reference of the controller and 3333 the TCP port; port 0 takes any free one, which is printed. Repeat `--gdb` for more controllers, each with its own port.

| Option | Effect |
|---|---|
| `--gdb-nowait` | run at once; without it the circuit starts when the first debugger says continue |
| `--speed 1` | simulated seconds per second at most (default 1, 0: as fast as possible) |
| `--firmware FILE` | run this file instead of the one named in the project (with one `--gdb`) |
| `--host 127.0.0.1` | address to listen on. There is no password: whoever reaches the port controls the simulation |
| `--exit-with-stdin` | end when standard input closes, for scripts |

Ctrl-C in this terminal, or `monitor shutdown` in the debugger, ends the simulation. After `detach`, `kill` or a lost connection the breakpoints are removed and the circuit runs on.

To get a project with firmware and source, open **Samples > STM32 Source Debugging (RC oscillator)** in the window and save it, or:

```
python -c "from pyvsm.model.demos import stm32_source_debugging as demo; from pyvsm.model.io import save_project; save_project(demo(), 'oscillator.json')"
pyvsm oscillator.json --gdb U1:3333
```

## With GDB

In a second terminal, in `pyvsm/examples/source_debug`. This session was run on Windows with `gdb-multiarch`:

```
$ gdb-multiarch
(gdb) set osabi none
(gdb) file stm32_oscillator.elf
(gdb) target remote 127.0.0.1:3333
Reset_Handler () at ./stm32_oscillator.c:73
(gdb) break control
Breakpoint 1 at 0x80001be: file ./stm32_oscillator.c, line 45.
(gdb) continue
Breakpoint 1, control (millivolts=3) at ./stm32_oscillator.c:45
45          if (direction == CHARGING && millivolts > limits.high_mv) {
(gdb) backtrace
#0  control (millivolts=3) at ./stm32_oscillator.c:45
#1  0x080000f8 in main () at ./stm32_oscillator.c:69
(gdb) next
48          } else if (direction == DISCHARGING && millivolts < limits.low_mv) {
(gdb) finish
main () at ./stm32_oscillator.c:63
63          for (;;) {
(gdb) print periods
$1 = 0
(gdb) monitor time
t = 0.0001383125 s, 2053 cycles of U1
(gdb) monitor reset
U1 is reset and halted. The circuit keeps its state.
(gdb) maintenance flush register-cache
(gdb) detach
```

`set osabi none` only silences a warning of GDB on Windows. For the ATmega328P use `avr-gdb`, for the MSP430 `gdb-multiarch` or `msp430-elf-gdb` (the latter was not tested).

## With LLDB

```
$ lldb
(lldb) target create stm32_oscillator.elf
(lldb) gdb-remote 127.0.0.1:3333
Process 1 stopped
      frame #0: 0x08000214 stm32_oscillator.elf`Reset_Handler at stm32_oscillator.c:73
(lldb) breakpoint set --name control
(lldb) process continue
* thread #1, stop reason = breakpoint 1.1
      frame #0: 0x080001be stm32_oscillator.elf`control(millivolts=3) at stm32_oscillator.c:45:9
(lldb) bt
  * frame #0: 0x080001be stm32_oscillator.elf`control(millivolts=3) at stm32_oscillator.c:45:9
    frame #1: 0x080000f8 stm32_oscillator.elf`main at stm32_oscillator.c:69:9
    frame #2: 0x0800027c stm32_oscillator.elf`Reset_Handler at stm32_oscillator.c:78:5
(lldb) frame variable
(int) millivolts = 3
(lldb) thread step-out
      frame #0: 0x080000f8 stm32_oscillator.elf`main at stm32_oscillator.c:63:5
(lldb) target variable periods ticks
(uint32_t) periods = 0
(volatile uint32_t) ticks = 1
(lldb) process detach
```

`lldb` for Windows needs the `python3.dll` of a Python installation on the `PATH`. The monitor commands are sent with `process plugin packet monitor reset`. LLDB keeps the old register values on the screen after a reset, until the program runs or steps.

## With VS Code

**Not tested.** With the C/C++ extension, `.vscode/launch.json`, while `pyvsm ... --gdb U1:3333` runs:

```json
{
  "version": "0.2.0",
  "configurations": [
    {
      "name": "PyVSM U1",
      "type": "cppdbg",
      "request": "launch",
      "program": "${workspaceFolder}/firmware.elf",
      "cwd": "${workspaceFolder}",
      "MIMode": "gdb",
      "miDebuggerPath": "gdb-multiarch",
      "miDebuggerServerAddress": "127.0.0.1:3333"
    }
  ]
}
```

## What the debugger can do

- Read and write registers and memory, breakpoints (software and hardware are the same here, any number), single steps, continue, Ctrl-C.
- A breakpoint stops before the instruction, and the circuit at the clock cycle of that instruction, also in code that runs translated. Breakpoints do not change what the firmware does.
- A single step runs one instruction of the interrupted code. An interrupt that is pending is served on the way and does not end the step; a breakpoint in its handler does.
- Memory of the ARM core: flash, SRAM, CCM and the peripheral registers. Reading a register has not the side effects that it has for the program; writing has them, and pins that change reach the circuit.
- Addresses of the ATmega328P are those of `avr-gdb`: flash from 0, registers, I/O and SRAM from `0x800000`, EEPROM from `0x810000`.
- Writing to flash (`load` of GDB) replaces the program in the simulation, not in the file. `load` itself was not tested.
- A fault of the controller, such as a jump to an address without memory, stops with `SIGSEGV` and the reason as text. The program counter may be behind the faulting instruction. `monitor reset` starts over.

| `monitor` command | Effect |
|---|---|
| `reset` or `reset halt` | reset the controller like its reset pin; the circuit and the RAM of ARM and AVR keep their state |
| `halt` | nothing to do, the controller is halted when a command can be typed |
| `time` | simulated time and clock cycles |
| `shutdown` | end the simulation; GDB then reports the lost connection |

## Limits

- No watchpoints: the port answers that it has none. `set can-use-hw-watchpoints 0` makes GDB watch by single steps, which is only usable over very short distances.
- Time is shared. With two controllers, a step or continue of one of them waits while the other is halted. After a breakpoint, another controller can be ahead by up to the coupling interval (20 µs).
- While a client is connected, the breakpoints and steps of the VSM Debugger for that controller are off.
- The FPU registers `d0`-`d15` and `msp`, `psp`, `primask`, `basepri`, `faultmask`, `control` of the Cortex-M4 are described to the debugger; the FPU ones were not compared with a real chip.
- LLDB on the ATmega328P shows only the innermost frame, so `thread step-out` does not work, and `expression` cannot write variables (`memory write` can).
- Firmware in the tests was compiled with `-g` by clang (ARM, MSP430) and `avr-gcc` (AVR). GCC output for ARM and MSP430 was not tested.

## From Python

`GdbServer` works on a `LiveSession` in the same thread. A program with its own loop calls `poll` for the network and advances only while no debugger holds the circuit:

```python
from pyvsm.debug.gdb_server import GdbServer
from pyvsm.live import LiveSession
from pyvsm.model.demos import stm32_source_debugging

with LiveSession(stm32_source_debugging()) as session, GdbServer(session, {"U1": 3333}, log=print) as server:
    while not server.stopping:
        server.poll(0.1 if server.halted else 0)
        if not server.halted:
            server.advance(0.01)            # up to 10 ms of simulated time, or to a breakpoint
```

`server.serve(speed=1.0)` is this loop with the speed limit. A caller that advances the session itself calls `server.report()` afterwards, which tells the client about a breakpoint.

## How it is tested

`tests/test_gdb_server.py` speaks the protocol itself and needs no debugger: registers, memory, breakpoints, steps, Ctrl-C, detach, reset, a fault, broken packets, two controllers, and a breakpoint in code that is never reached. Where `gdb-multiarch`, `avr-gdb` with `avr-gcc`, or `lldb` are installed, the same file runs a session with each.
