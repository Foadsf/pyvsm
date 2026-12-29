# 2D graphics, your own devices, blocks, printing and keys

## Graphics on the sheet

The lower group of the mode column holds line, box, circle, arc, closed path, graphic text and device pin; a picture is in the list beside it and in **Design > 2D Graphics**. While a tool is chosen, or graphics are selected, the object selector shows the tools and the styles: line width, dashes, colour and fill. "As the sheet" follows the theme, so the drawing stays readable in light and dark.

| Shape | How to draw it |
|---|---|
| Line, box, picture | click two points, or drag |
| Circle | click the centre, then a point of the rim |
| Arc | click both ends, then a point between them |
| Closed path | click the corners; `Ctrl`+click before a corner bends that side through the point; click the first corner, double-click or `Enter` closes; `Backspace` takes a point back |
| Text | click where it stands; size, bold, italic and alignment in the dialog; double-click to change it |
| Pin | click where wires will connect; `R` turns it; double-click for name, number, electrical type, direction, length, inverted and clock mark |

A tool stays until `Esc` or a right click. Select a shape to see its handles: drag a corner or an end to resize, and on a closed path drag the round handle of a side to curve it. `R`, `X`, `Y`, copy, paste, delete and undo work as for parts. **Edit > Bring to Front** puts a shape over parts and wires, **Send to Back** behind them. New shapes lie behind.

Pictures are PNG, JPEG, BMP or GIF files of at most 2 MB and 4096 pixels a side. Their content is stored in the project; no project refers to a picture file outside it. Graphics are part of the SVG, PDF, PNG and DXF exports (DXF shows a picture as its outline).

## Make a device

1. Draw the body with the graphics and place a pin at each connection.
2. Select all of it and choose **Make Device...** (panel or Library menu).
3. Give a name, a reference prefix, the value text and the package, and choose the model:
   - **No simulation model**: the part only connects nets.
   - **SPICE subcircuit**: paste the text or load a file, then say which pin belongs to which connection of the `.subckt` line. Pins are matched by name first.
   - **Behaves like a built-in part**: the part is simulated as that kind (resistor, 555, a controller, ...) with your symbol; give each connection of the kind a pin, and set the values of a new part.

The device appears under **MY DEVICES** in the object selector and in Pick Devices. Any number of pins is possible, up to 1024.

**The short way for a SPICE model:** **Library > Make Device from SPICE File...** reads the `.subckt` line and proposes a box with one pin for each connection. Check the name and press OK.

**Make Symbol...** keeps graphics without pins; click it in the panel, then on the sheet.

| Command in the Library menu | What it does |
|---|---|
| My Devices and Symbols | place, edit, draw on the sheet, export, import or delete |
| Decompose | turns a placed device back into graphics and pins; change them and Make Device again |
| Import Device File | takes a `.pyvsmdev` file from somebody else |
| Keep Devices of This Project | copies the devices that came with a project into your library |

When you save a new version under an old name, the program asks whether the placed parts take it over. Wires follow the pins by name.

### Where devices are kept

One JSON file per device in the folder `devices` of your user data (`%APPDATA%\PyVSM` on Windows, `~/Library/Application Support/PyVSM` on macOS, `~/.local/share/pyvsm` on Linux; the environment variable `PYVSM_USER_DATA` replaces it). A project carries the definitions of the devices that it uses, so it opens on a computer that does not have them. Each placed part keeps exactly the version that it was placed with, even if the library has moved on.

A device file may hold SPICE text, and ngspice can run commands in such text. PyVSM shows those lines and asks before it takes the device, and the same question comes before an opened project runs them.

A project with drawn devices opened in a PyVSM version without this feature shows them as plain four-pin subcircuits.

## Editing comfort

| Keys | Command |
|---|---|
| `Ctrl+F1` to `Ctrl+F4` | snap step 0.1, 0.5, 1 and 5 grid units; parts and wires always stay on whole grid points |
| `O` | false origin at the cursor; the status bar counts from there, again at the same place to reset |
| `Shift+C` | crosshair cursor |
| `Ctrl+Shift+R` | redraw |
| `Ctrl+Shift+C`, `M` | block copy and block move: the outline follows the mouse, a click sets it down |
| `Shift+R`, `Shift+X` | rotate or mirror the selection as one block, wires included |

**Edit > Tidy** removes from the object selector the parts that the design no longer uses.

**Help > Keyboard Shortcuts** (`F1`) changes any command's key. A key used twice is shown in red and cannot be saved. Changes are kept in `shortcuts.json` beside the device library.

## Sheet size and printing

**Design > Sheet Title Block Properties** chooses A4 to A0 (landscape) or a size such as `210x297` in millimetres. With **Frame of this size**, the page and its frame stand on the sheet with the title block in the lower right corner. One grid unit is 2.54 mm.

**File > Print** (`Ctrl+Shift+P`) asks for paper, scale (fit to the page or a percentage of true size), black and white, and one or all sheets, then shows a preview; **Save as PDF** writes the file directly. Black and white draws lines and text in black; a few fixed colours inside instrument and display symbols remain, and a printer set to grey scale turns them grey.
