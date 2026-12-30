# Buses and subcircuit sheets

The sample **Samples > Buses and subcircuits > Buses and two subcircuits** shows both: two 4-bit converters made from one child circuit, each fed by its own bus.

## Buses

A bus is a thick line that carries named members. It is not a wire: a member connects because it has a name.

1. Choose the bus mode in the mode column, or press **B**. Click where the bus starts and at each bend. It ends when you click on another bus or on a bus port, click the same point again, or right-click.
2. Label the bus: place a net label on it (**L**, click on the line). You are asked for the members, for example `D[0..7]`, `A[15..0]` or `D[0..3],CS,CLK`. A label with such a name at the end of a bus is a bus terminal. A bus segment also has **Label This Bus...** in its right-click menu.
3. Wire a pin into the bus: start at the pin and click on the bus. The wire bends in at 45 degrees.
4. Give the wire its member name with an ordinary net label, `D3`.

To label many members in a row, press **A**, give the first name (`D0`) and click the wires one after the other. After a single label that ends in a number, **Place Again** (`Ctrl+Space`) places the next number.

Rules:

- Members connect by name, as all net labels do. Two bus lines with the same label are the same bus, also on different sheets.
- Where one bus carries two lists with other names and the same number of members, they are joined one by one in the order written. So a branch from `D[0..3]` labelled `X[0..3]` makes `X0` the same net as `D0`. A label with some of the members of the bus (`D[0..1]` on `D[0..7]`) is a branch with those members.
- Wires that enter a bus at the same point are joined to each other, as any two wires that end at one point.
- A bus has at most 256 members.

The circuit check reports a wire that enters a bus without a member label, a name the bus does not carry, a member that is used only once, two members joined where a wire enters, a bus without a label, and labels whose widths do not fit.

## Subcircuit sheets

A sheet symbol is a rectangle with ports that stands for a child sheet.

1. Choose the subcircuit mode in the mode column, or press **S**. Click two opposite corners. Give the sheet a name (its reference, for example `AMP1`), a circuit name and, if you like, its ports: one per line, `name in|out|bidir [left|right|top|bottom] [position]`.
2. To add a port later, click on the edge of the symbol in subcircuit mode. A name such as `D[0..7]` makes a bus port; draw a bus to it. **Edit Properties** in the right-click menu changes name, circuit, size and ports.
3. Double-click the symbol, or press `Ctrl+PgDown` (**Design > Go to Child Sheet**), to draw inside. A new child sheet starts with a terminal for each port. A net label with the name of a port is connected to that port. `Ctrl+PgUp` goes back to the parent.

Symbols with the same circuit name share one child sheet: a change in it changes all of them. Each symbol is its own instance in the simulation:

- A part `R1` on the child sheet is `R1_AMP1` in the instance `AMP1`, and `R1_STAGE_AMP1` when `AMP1` sits on the child sheet of `STAGE`. These names appear in the netlist, the bill of materials, the messages and the MCP server.
- Net labels and probes of a child sheet are local to the instance: the net `OUT` of `AMP1` is `AMP1/OUT`. Ground symbols, power terminals, and net labels that carry the name of a power terminal are global. A port is an exception: a port `VCC` belongs to its symbol, whatever else is called `VCC` in the project, unless the child sheet has a power terminal of that name itself; the circuit check then points it out.
- A bus port connects member by member to the bus that ends at it, so a port `D[0..3]` can be fed by a bus `A[0..3]`.

The child sheet shows the voltages and probe readings of the instance you came from. Clicking its tab shows the instance seen last.

A circuit cannot contain itself, directly or through others; the window refuses it and the circuit check reports it in a file. A project can have 500 instances. A child sheet that no symbol uses is not simulated. Renaming the tab of a child sheet renames the circuit in all its symbols.

Program code on child sheets counts as code of the project: an opened file is asked about before it runs, also for a child sheet that is not yet used.

### Values per instance

A child sheet can have parameters, so that its instances differ. On the child sheet choose **Design > Sheet Parameters** and write one per line, `name = default`. A value of a part on that sheet names a parameter in braces: a resistor of `{R}`, a capacitor of `{C}`. In the parent, the properties of each sheet symbol have a field for every parameter; an empty field takes the default. The sheet shows the values of the instance you came from.

The sample **Samples > Buses and subcircuits > Units and sheet values** uses one filter circuit twice, with another resistor in the second instance.

Values of sources, resistors, capacitors, inductors, potentiometers, Zener diodes, signal and clock generators, transformers, DC motors and transmission lines can name a parameter. A parameter is replaced by its text; there is no arithmetic. A sheet symbol inside a child sheet can hand a parameter on, `R={R}`. The circuit check reports a name that no sheet declares.

## Limits

- A sheet symbol cannot be turned or mirrored, and ports cannot be dragged: edit its properties instead.
- A bus cannot be dragged; delete the segment and draw it again. It has no diagonal segments.
- Undo works sheet by sheet. Undoing the placement of a sheet symbol leaves its empty child sheet; remove it from the tab menu if you do not want it.
- Old versions of PyVSM open such a project with the child sheets as ordinary sheets and cannot simulate the sheet symbols.

## File format

A sheet with buses has a `buses` list of `{wire_id, start, end}`. A child sheet has `"child": true` and its name in the sheet list is the circuit name. A sheet symbol is a part of kind `SHEET_SYMBOL` with the parameters `circuit`, `ports` (`name:direction:side:position;...`), `width`, `height` and, when the instance sets values, `values` (`R=2k2;C=10n`). A child sheet with parameters has `"parameters": {"R": "1k"}`. Projects without these features are saved as before.

## MCP server

`bus_add` draws and labels a bus, `sheet_symbol_add` places a sheet symbol and makes its child sheet; parts go into it with `component_add` and `sheet=<circuit name>`. `sheet_parameters` declares the parameters of a child sheet, and `component_set` on the sheet symbol sets `values`.
