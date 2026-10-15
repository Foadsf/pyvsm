# Editable firmware circuit integration - 2026-10-15

PIC12F629, ATmega328P and PIC18F452 now participate in the editable schematic.
Place the MCU, set its firmware and clock, connect supply, ground and an LED with
ballast, and press the normal Run action. The voltage graph, wire colors and LED
brightness use the returned circuit results. This extends the earlier separate
firmware workbenches documented in `FINAL_ACCEPTANCE.md`.

## Reproduce

Windows PowerShell, from the package directory:

```powershell
python -m pyvsm
# Choose Demos > PIC12F629 firmware + LED, then Run (F12).
# Equivalent headless circuit capture:
python -m pyvsm pyvsm/mcu/examples/PIC12F629/high.json --simulate --duration .004 --output capture.json
# Full native acceptance:
powershell -NoProfile -File scripts/accept.ps1
```

The demo menu opens an editable copy and Save asks for a user project path.
`pyvsm/mcu/examples/<TARGET>/high.json`, `inverted.json` and `input-low.json` are
portable JSON/HEX examples. Firmware sources accompany the images. Regenerate
them with installed gpasm and AVR GCC using
`python -m pyvsm --create-mcu-examples DIRECTORY`.

## Measurement

Final strict regression command: `powershell -NoProfile -File scripts/accept.ps1`.
Exit **0**; exact final output from `coupling/full-acceptance.log`:

```text
163 passed in 274.52s (0:04:34)
```

Verdict: **PASS for the complete exercised regression**, including both real
ngspice engines, persistent native MCU adapters, editable firmware circuits,
packaged-demo menu actions and the existing analog editor/workbenches. No skipped
test or test fallback counts as native verification.

Independent combined circuit/UI command (real native backends, no analog fallback):

```powershell
$env:TMP = (Resolve-Path .tmp).Path
$env:TEMP = $env:TMP
$env:RUN_MCU_INTEGRATION = '1'
python -m pytest tests/test_schematic_coupling.py tests/test_schematic_ui.py -q -s --tb=short --basetemp=.pytest_coupled_final
```

Exit **0**; exact line from `coupling/schematic-combined.log`:

```text
12 passed in 176.92s (0:02:56)
```

This run preceded the three additional packaged-demo menu checks. The complete
final regression is recorded separately in `coupling/full-acceptance.log`.

Measured final LED currents after 4 ms in the editable feedback circuits:

| MCU | Normal firmware, input HIGH | Inverted firmware | Input LOW | LED wire removed |
|---|---:|---:|---:|---:|
| PIC12F629, 3 V | 2.874736 mA | below 1 uA | below 1 uA | below 1 uA |
| ATmega328P, 5 V | 7.366566 mA | below 1 uA | below 1 uA | below 1 uA |
| PIC18F452, 5 V | 7.366566 mA | below 1 uA | below 1 uA | below 1 uA |

The **same expected-LED-on assertion raises AssertionError** for changed HEX and
removed wire. Input LOW is an actual electrical net change fed into each native
CPU. All resulting node vectors must be finite. The corrected test also bounds
LED current below 12 mA: the first AVR/PIC18 example accidentally bypassed its
330-ohm resistor and measured 29.86 mA. That result was rejected, the ground route
was corrected, and the measured final values above include the ballast.

A fresh native bypass control deliberately shorts the resistor terminals in the
corrected AVR graph. Exact measurement from `coupling/ballast-control.log`:
`BALLAST BYPASS measured_LED_A= 0.029863842392108486 same_current_bound_assertion_failed= True`.
The same 0.5..12 mA acceptance bound therefore rejects the known-bad circuit.

Verdict: **PASS for the exercised three-target GPIO/LED workflow**. This does not
qualify every MCU peripheral or arbitrary analog topology.

The Qt tests place components and wire through viewport events, invoke the same
Run action as the user, and inspect actual graph/probe/LED data. AVR/PIC18 compare
compiled high/low HEX on the wired LED. PIC12 captures its native startup/output
transition, then a missing HEX must clear the previous graph and show failure.
Additional tests exercise firmware Browse, relative-path persistence, finite
positive clocks, locked editing, snapshot isolation and cooperative Stop.
Inspected renders: `renders/schematic_pic12_capture.png`,
`renders/schematic_atmega328p_capture.png`, `renders/schematic_pic18f452_capture.png`.

All three shipped `high.json` examples also completed via `--simulate`, producing
`coupling/pic12-example.json`, `avr-example.json` and `pic18-example.json` with
actual backend names, firmware SHA-256, CPU trace, node vectors and pin mapping.

The first complete regression measured `1 failed, 159 passed in 260.92s`.
The failure was an obsolete contract: `test_every_part_emits_spice` also included
the newly added firmware MCUs. Requiring a static export to execute a CPU would
contradict the implementation's explicit error above. The amended test retains
all static-part checks and adds a failing-export control for each real MCU.
Its focused rerun exited 0: `15 passed in 1.17s`, recorded in
`coupling/static-export-guard.log`. The original full log is preserved as
`coupling/full-acceptance-before-static-contract-update.log`.

## Package measurement

`pip wheel . --no-deps --no-build-isolation --wheel-dir dist` exited 0 and built
`dist/pyvsm-0.1.0-py3-none-any.whl`. A ZIP/source comparison measured **77 matching
source/assets**, including **9 JSON projects, 6 HEX images** and
`pyvsm/mcu/native/avr_bridge.c`; no DLL, EXE or Debian archive was bundled.
The wheel installed into a separate `_local/coupled-wheel` directory. An isolated
Python process imported that installed copy and executed all three bundled
circuits with actual native backends. Exact final line in
`coupling/wheel-native.log`:

```text
INSTALLED WHEEL: all three real MCU circuits captured
```

Its independently checked final LED currents were 2.874736 mA, 7.366566 mA and
7.366566 mA for PIC12, AVR and PIC18 respectively. Verdict: **PASS for the tested
wheel installation, packaged assets and three-target native capture**. Native
dependencies remain external and were supplied through `PYVSM_BACKEND_ROOT`.

## Mechanism and tool evidence

The runner extracts the user's graph and supplies MCU electrical stamps to the
same SPICE writer. Exact guard in `pyvsm/mcu/circuit_runner.py`:
`if len(mcus) != 1:`. A static SPICE export without the firmware runner raises
`firmware MCU requires the circuit firmware runner; a static SPICE export cannot execute it`
in `pyvsm/netlist/spice_writer.py`.

PIC12 uses the installed PIC14 XSPICE DLL and pin subcircuit, connected to actual
extracted nets, with real HEX and clock configuration. Installed prior art
(Windows-only): `C:/dev/scripts/ngspice_qual/mcu_poc_circuit.inc`, retained here as
`prior-art/pic12-installed-circuit.inc`. AVR uses a locally compiled libsimavr
bridge, and PIC18 retains a gpsim process with real input stimulus nodes. See
`AVR_COUPLING.md` and `PIC18_COUPLING.md` for native adapter controls and shipped
example provenance.

The four requested surface tools were exercised locally:

| Tool | Measurement | Verdict/scope |
|---|---|---|
| `websurface.py` | Local verifier selfcheck accepts good input and rejects bad input; `coupling/websurface-selfcheck.log` | Selfcheck only; no website participates in this desktop/CLI workflow |
| `har2api.py` | `48/48 passed`; `coupling/har2api-selftest.log` | Selftest only; no HAR or private browser capture was needed |
| `appsurface.py` | Probe encountered restricted process-table access; host anchor harvested 13 ngspice flags and generated `coupling/surfaces/ngspice_circuit_surface.py` | The original probe did not establish absence; CLI route was exercised subsequently |
| `surfacekit.py` | Generated driver selftest exits 0: `[OK] landmark answered: exit 0, expect '******' found`; native PIC12 capture metadata says `surfacekit.run_cli` | Used for actual native simulation launch, not only discovery |

Windows driver selftest needs `$env:SURFACEKIT_HOME='C:/dev/scripts'` on this host.
The generated driver and native runtime remain external; `PYVSM_SURFACE_TOOLS`
can locate another surfacekit directory. Standard subprocess transport is the
portable fallback when surfacekit is absent, and metadata identifies the route.

## Limits and what remains unverified

- One MCU per schematic; bounded capture up to 2 s and 5000 coupling intervals.
- PIC12 uses continuous native XSPICE co-simulation. AVR/PIC18 exchange actual
  GPIO voltage and driver direction with ngspice at capture intervals (normally
  1 ms). Fast pulses between samples can be missed. This is **not cycle-exact
  SPICE lockstep**; CPU counters themselves are native and cumulative.
- AVR/PIC18 output resistance (100 ohms), input leakage (10 megohms) and enabled
  pullups (20 kohms) are declared approximations. AVR digital input threshold is
  supply/2 without hysteresis. These are not datasheet-qualified device models.
- AVR output drive comes from DDR/PORT, not a loaded PIN sample. Native simavr
  output-PIN reads substitute PORT; physical output-pad readback is unverified.
- ADC, PWM/alternate-function coupling, UART/SPI/I2C fidelity, reset/brownout,
  interrupts under analog feedback, arbitrary nonlinear state carry and hardware
  accuracy are unverified. Default clocks and the exercised firmware are the
  tested envelope.
- AVR/PIC18 symbols expose logical ports rather than complete physical packages.
  The PIC12 symbol exposes its eight named package terminals.
- MCU captures are batch runs. Pause and instruction Step are disabled. Stop
  discards partial data; a running native operation can delay cancellation until
  its bounded return.
- This Windows setup needs local ngspice, external PIC14 runtime/pin model,
  WSL Ubuntu, staged gpsim/libsimavr development files and a C compiler. The
  existing setup script stages official packages without sudo. Wheel installs
  can set `PYVSM_BACKEND_ROOT` to that staged root. External native libraries are
  not bundled; the PIC14 runtime redistribution license is NOT STATED.
- Pixel-identical Proteus appearance, proprietary project import and universal
  MCU support remain unverified. PCB design remains outside the requested scope.
