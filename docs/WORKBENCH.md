# The window

![The window with a running circuit](renders/workbench_light.png)

The window is laid out like the schematic editors that most simulation courses use, so that a user of Proteus finds the modes, the object selector and the keys where they expect them. The icons and symbols are our own.

| Place | What it does |
|---|---|
| Mode column at the left edge | what a click on the sheet does: select, place a device, a net label or text; then terminals, graphs, generators, probes, instruments |
| Object selector next to it | the objects of the present mode. In device mode it lists the devices of this design with a picture; **P** opens *Pick Devices* and **L** the library manager |
| Overview above the selector | the whole sheet or the chosen part; a click moves the view |
| Transport buttons at the bottom left | Run, Step, Pause, Stop |
| Status bar | the hint for the next click, the messages of the circuit check, the simulated time and the pace |

Panels for the graph, the oscilloscope, the other instruments and the debugger open when the circuit needs them and close when another project does not. **View > Panels** opens them by hand.

## Coming from Proteus

| In Proteus | Here |
|---|---|
| Pick devices from the libraries, then place them from the selector | the same: **P** or `Ctrl+P`, then click on the sheet |
| `F5` to `F8`: pan, zoom in, zoom out, whole sheet | the same keys |
| Rotate and mirror buttons | `R`, `X`, `Y`; `R` also while a part hangs on the mouse |
| Property Assignment Tool | **Edit > Search and Assign Properties** (`Ctrl+Shift+F`), with a preview of the parts that match |
| Transport controls, `F12` | the same; values, switches and wiring can be changed during the run |
| Graph objects on the sheet | the graph panel and the **Graph** menu: transient, digital, frequency, transfer, noise, parametric, Monte Carlo, temperature |
| Virtual instruments | instrument mode; each has its panel, see [the logic analyser](#logic-analyser) |

Buses and subcircuit sheets work much as in Proteus, with `B` and `S` for the two modes and `Ctrl+PgDown` / `Ctrl+PgUp` for the child and parent sheet: [BUSES_AND_SHEETS.md](BUSES_AND_SHEETS.md).

The sheet has 2D graphics, and you can make your own devices and symbols from them or from a SPICE file, print with a preview, choose sheet sizes and change the keyboard shortcuts: [DRAWING_AND_DEVICES.md](DRAWING_AND_DEVICES.md).

Parts with several units and their hidden supply pins are described in [PARTS.md](PARTS.md#packages-with-several-units).

Not available: active popups and the PCB side.

## Parts that are left out

**Edit Properties** and the right-click menu have two switches for a part, as in Proteus: **Exclude from Simulation** and **Exclude from Parts List**. The first takes the part out of every analysis and of the live run, for example a connector, a load you want to try without, or a second version of a stage. It stays on the sheet, pale and crossed out, and the wires at its pins stay joined. The second keeps it out of the bill of materials. The units of a package go together; terminals and sheet symbols always take part.

## Signals from a file, noise, and listening

The generator mode has three sources beside the usual ones: **RANDOM** (white noise with a seed, so that a run can be repeated), **AUDIO** (a WAV file) and **FILE** (a CSV table of time and volts). They can start late, repeat, and be scaled and shifted. **Listen** in the graph panel plays the selected trace through the loudspeaker, so a filter or an amplifier can be judged by ear. A recording at 8 kHz runs faster than real time on the test computer; at 44.1 kHz it took about eight times as long as it lasts.

## Probes that stop the run

Double-click a voltage probe, or choose **Edit Probe** from its menu. It can pause the simulation when the voltage is above or below a level or crosses it, from a given time on, and it can load the net with a resistor, as a real instrument does. A probe that pauses has a red dot, and the debugger lists it with the other conditions.

## Options of the solver

**Graph > Simulation Options** sets the tolerances, iteration limits, temperature and integration method of ngspice for this project. Empty fields keep the defaults of ngspice. The options are saved with the project and used by every analysis.

## Calculated traces

A trace that you calculate from others in the graph panel, such as `V(OUT)-V(IN)`, is kept and calculated again with every run until you remove it. The spectrum offers several windows, among them a flat top for reading amplitudes.

## Groups

Select two or more objects and press `Ctrl+G` (**Edit > Group**). A click on any of them then selects all, a dashed frame shows the group, and it moves, turns, mirrors, copies and deletes as one. `Ctrl+Shift+G` takes off the outermost level, so groups inside a group stay. `Ctrl+click` on a member of a selected group deselects the group. A group belongs to one sheet and is saved with it, as `"groups": [{"id": "G1", "members": [...]}]`.

## Quicker than a menu

- **Home** (`Ctrl+H`) shows the samples with pictures and the recent projects.
- The circuit is checked while you draw. The button in the status bar counts the messages; a click lists them, and a click on a message shows its part.
- `Ctrl+Space` places the last device again. `Ctrl+F` finds a part, also on another sheet.
- During a run, the keys `1` to `9` operate the switches, buttons and logic inputs of the sheet.
- `Ctrl+T` changes between light and dark. Sheet, symbols, graphs and instruments follow.
- **Graph > Save Results as Reference** keeps the results with the project, and `Ctrl+R` compares the circuit with them after a change: [REFERENCE_RESULTS.md](REFERENCE_RESULTS.md).
- **Debug > Port for GDB or LLDB** lets another debugger control the firmware: [GDB.md](GDB.md).

## Large sheets

Only what an edit touches is drawn anew. On a sheet of 1000 parts, measured in processor time on a busy Windows 11 laptop:

| | Before | Now |
|---|---|---|
| Undo or a change of wiring | 3.4 s | 0.08 s |
| Move one part | 3.0 s | 0.11 s |
| Draw the visible part at 100 % | 63 ms | 31 ms |
| Click a part, 500 wires | 2.5 s | 0.1 s |

## Logic analyser

The part `LOGIC_ANALYSER` has the channels D0 to D7.

| Trigger | Condition |
|---|---|
| D0 to D7 | rising or falling edge of one channel |
| Pattern | up to eight characters, D7 first: `0`, `1`, `X` any, `/` rises, `\` falls, `*` changes, all at the same moment; or a value of the whole bus, `=0x3F`. For levels also a length: *longer* `2u` waits until they have held for 2 us, *shorter* `500n` finds pulses that end before 500 ns |
| Byte | a decoded UART, SPI or I2C byte: `0x41`, `65` or `'A'`; `@0x48` is an I2C address |

The buttons `<` and `>` go to the previous and the next place where the condition is met. During a live run *Auto* always shows the latest signals, *Normal* keeps the picture until the next trigger, and *Single* stops at the first one until you press *Arm*; the simulation goes on meanwhile. *Window* sets the length of the picture, a fifth of it before the trigger.

*Decode* writes the bytes of an I2C, SPI or UART line above the lanes. Any channel can be any line. The baud rate *Auto* is the usual rate that fits the shortest pulse; set it by hand if a byte pattern such as `0x00` has no single bit in it. UART frames have eight bits without parity.

*Export* writes CSV, or a value change dump (`.vcd`) for GTKWave and similar programs.
