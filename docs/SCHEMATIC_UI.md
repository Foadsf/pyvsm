# Firmware on the editable schematic

Choose PIC12F629, ATmega328P or PIC18F452 in Devices, then click the root sheet to
place it. The U reference, supply terminals and GPIO names belong to the editable
circuit model and participate in wire connectivity. Double-click the part to set
its Intel HEX firmware file and clock. Browse opens the normal local file picker.
An empty firmware field is allowed while constructing a circuit; Run validates
the configured file through the selected firmware backend.

The PIC12F629 XSPICE model checks the connected supply in the schematic and
derives input thresholds from it. The current runner accepts a constant supply
within 1..5.5 V and rejects a disconnected or varying supply explicitly.

Default clocks are 4e6 Hz for PIC12F629 and PIC18F452, and 16e6 Hz for ATmega328P.
Clock values accept SPICE notation, such as 8Meg, and must be finite and positive.
Saved project JSON uses a firmware path relative to the project directory when
possible. Loading resolves that path against the project directory. Move the
firmware and JSON together to preserve the reference.

Wire the MCU to the rest of the circuit and place voltage probes on the desired
nets. Run (F12) captures a transient from the current schematic through
`CircuitFirmwareRunner`; the capture duration field defaults to 150 ms. The
worker receives a model snapshot. The schematic and editing actions stay locked
while the worker runs. Stop requests cooperative cancellation and waits for the
backend to finish safely; closing the window during capture also requests Stop.
Errors leave the graph clear and display the backend's error message.

A successful capture publishes native SimulationResult data to the normal
coordinator, voltage graph, wire colors, LED currents and probe readings. The
status identifies the actual backend and says "MCU transient capture". Editing
after capture clears its results; Run captures the revised circuit. Pause and
F10 are disabled for MCU circuits because this batch capture does not provide
instruction stepping or pause/resume. Circuits without a real MCU retain the
existing analog Run, Pause and Step behavior. The manual MCU placeholder remains
a separate device with explicit voltage-level properties.

The PIC12F629 symbol has its eight named package terminals. The AVR and PIC18
symbols are logical port symbols, with 25 and 35 terminals respectively, rather
than physical-package diagrams. All named terminals appear as editable pins;
which inputs and peripheral modes a backend models is a separate capability of
that backend. The circuit runner initially supports one real MCU per schematic
and rejects multiple real MCUs explicitly.

## Local checks

`tests/test_schematic_ui.py` covers placement through the viewport, named pins,
clock rejection, firmware Browse, portable persistence, worker snapshot and Stop,
and a real PIC12F629 schematic capture followed by a missing-file negative
control. AVR and PIC18 viewport tests compare actual compiled high/low firmware
on the same wired LED circuit. `tests/test_ui_smoke.py` and `tests/test_ui_workflow.py` retain the analog
and editing regressions. On restricted Windows sessions, set TEMP and TMP to a
writable workspace directory before invoking pytest, for example in PowerShell:

```powershell
$env:TMP = (Resolve-Path .tmp).Path
$env:TEMP = $env:TMP
python -m pytest tests/test_schematic_ui.py tests/test_ui_smoke.py tests/test_ui_workflow.py -q --basetemp=.pytest_schematic_ui
```

The symbol overview is in `renders/mcu_symbols.png`. It is a Qt widget render.
Windows font files were loaded locally for offscreen rendering, as the production
entry point already does when the Qt font database is empty.
