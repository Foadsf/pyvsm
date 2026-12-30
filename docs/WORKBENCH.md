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
| Virtual instruments | instrument mode; each has its panel |

Buses and subcircuit sheets work much as in Proteus, with `B` and `S` for the two modes and `Ctrl+PgDown` / `Ctrl+PgUp` for the child and parent sheet: [BUSES_AND_SHEETS.md](BUSES_AND_SHEETS.md).

The sheet has 2D graphics, and you can make your own devices and symbols from them or from a SPICE file, print with a preview, choose sheet sizes and change the keyboard shortcuts: [DRAWING_AND_DEVICES.md](DRAWING_AND_DEVICES.md).

Parts with several units and their hidden supply pins are described in [PARTS.md](PARTS.md#packages-with-several-units).

Not available: active popups and the PCB side.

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
