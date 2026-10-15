# MVP schematic workspace acceptance

This records the initial analog editor. Editable firmware MCU symbols and the integrated Run workflow were subsequently added; see `SCHEMATIC_ACCEPTANCE.md` and `SCHEMATIC_UI.md`.

The modular `pyvsm` application now opens a working Voltage Divider schematic.
Its UI uses light compact chrome, a pale dotted schematic, blue symbols,
burgundy component labels, green idle wires, a left DEVICES bin and overview,
vertical schematic modes and bottom-left Run/Pause/Step/Stop controls.
All toolbar artwork is original or Qt standard artwork.

Reference: vsmtut.pdf, physical p12, says
"use the play button on the animation control panel in ISIS."
The UI follows that control arrangement and interactive schematic workflow.
It is an MVP adaptation; pixel-for-pixel Proteus equivalence has not been proven.

## Exercised workflows

Measurement: Windows PowerShell, installed Python and PySide6, Qt offscreen,
actual `ngspice-cli` (no fallback), command:

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONIOENCODING = 'utf-8'
$env:TEMP = (Get-Location).Path
$env:TMP = (Get-Location).Path
python -m pytest tests/test_ui_smoke.py tests/test_ui_workflow.py -q --basetemp=.pytest_ui_acceptance
```

Output:

```text
........................                                                 [100%]
24 passed in 25.25s
```

Exit code: 0. Raw log: [ui-tests.log](ui/ui-tests.log).
The host Python runtime also printed its pre-existing location warning and
an ignored `pyreadline3` console destructor `OSError` after pytest completed;
this UI work did not repair that Python-runtime issue.

Verdict: the exercised UI workflows passed. The tests cover component palette
search and Enter selection, actual viewport placement and wiring, full-symbol
placement preview, cancellation, selection, rotation, deletion, undo/redo,
JSON save/load, dirty-state save/discard/cancel guards, rejected malformed
project input, overview navigation, graph cursor measurements, live switch
and potentiometer changes, and unavailable measurements.

The viewport test discovered a pre-existing palette defect: Qt item data
converted `ComponentKind` to `str`, then serialization failed at
`ComponentInstance.to_dict` with `'str' object has no attribute 'value'`.
`CircuitScene.begin_placement` now restores the enum before model creation.

Negative-control measurement: a separate process replaced
`CircuitScene.begin_placement` with a wrapper that deliberately changed
`self.placing` back to its plain `.value` string, then ran the same palette
workflow test. The test rejected it:

```text
1 failed, 1 error in 9.27s
NEGATIVE_CONTROL pytest exit: 1
```

Verdict: this control demonstrated that the workflow test detects the actual
palette regression. The harness itself exited 0 only after requiring pytest
exit 1. Raw trace: [ui-negative-control.log](ui/ui-negative-control.log).

## Visual inspection and measurements

The final screenshots were rendered at 1400 x 900 and inspected visually:

- [Starter schematic](ui/editor-starter.png): the entire 13-device bin is
  visible; all schematic labels, mode controls and graph instructions are
  readable; Run/Pause/Step/Stop sit at the bottom left.
- [Transient and cursors](ui/editor-transient.png): an actual RC circuit with
  SW1 closed shows coloured wires and increasing capacitor voltage.

Raw render log: [ui-render.log](ui/ui-render.log).

```text
starter screenshot: 1400 900 components 4
engine: ngspice-cli state: paused samples: 990 voltage: 1.295908769174584
cursor: Primary t=24 ms   |   Reference t=8 ms   |   Δt=16 ms   |   VC: 1.07 V / 384 mV ΔV=682 mV   |   VIN: 5 V / 5 V ΔV=0 V
```

Verdict: the shown voltage and waveform are engine results, and both cursor
readouts are legible. This visual inspection does not prove all possible
component layouts, monitor sizes or native desktop interactions.

The offscreen Qt font database initially contained no families, producing
unreadable square glyphs. The render harness loaded Windows' local Segoe UI,
Consolas and Arial font files using `QFontDatabase.addApplicationFont` before
capturing these screenshots. Native Qt's Windows font loading is separate.

## Capability boundaries

The editor's MCU device is a manual digital-pin placeholder. Its palette
tooltip explicitly states "Manual digital pin levels only; no firmware
execution" (`pyvsm/ui/palette_dock.py`). Its schematic body says
"MCU I/O" and "PLACEHOLDER" (`pyvsm/ui/graphics_items.py`). It does not claim
firmware execution or a cycle debugger. A separate firmware testbench, if
available from the application menu, has its own capability and evidence.

Unavailable probe values render as `--`; unavailable LED current cannot light
the LED. Structural edits and simulation errors clear the displayed graph
and results rather than leaving stale output on the schematic.

Not verified here: native mouse/keyboard on a visible desktop window, hardware
or physical circuit correspondence, pixel-level Proteus identity, firmware
execution in the general schematic editor, or every topology/window size.
The checkout has no Git metadata; `git diff --check` was unavailable.

## Parent launch verification

The delivered OpenVSM launcher was exercised after integration: the actual window and firmware menu were shown, the real CLI backend produced 990 samples and RC probe 1.295908769174584 V, and the screenshot was inspected. The package entry-point test then required a real 2.5 V divider solve and passed: `2 passed in 18.95s`, exit 0, in `docs/launch-acceptance.log`. The complete native acceptance has `131 passed in 66.01s (0:01:06)`, exit 0. See `docs/FINAL_ACCEPTANCE.md` for the final scope.
