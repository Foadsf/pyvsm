# PDF exercise UI acceptance

This acceptance uses actual PySide6 widgets and the real native backends (libngspice; gpsim through WSL for the PIC16F84A). The fixtures are the six builders in `pyvsm/model/pdf_mwes.py`; the PDF interpretation boundaries are in `PDF_MWE_ADAPTATIONS.md`. It does not claim Proteus model equivalence.

`tests/test_pdf_mwe_ui.py` owns the checks. Each exercise loads via its real **Demos** QAction, saves an editable project, opens it again and compares the complete graph serialization. Run triggers the real Qt worker; every plotted trace must have the full returned native sample count, finite values, correct V/A units, the requested final time and exactly one legend entry. Pause and Step stay disabled for batch captures. An edit made through the real PropertyDialog (keyboard input, OK button) must invalidate the old capture, and the next Run must change the result quantitatively:

| Exercise | Checked in the window | Edit and required change |
|---|---|---|
| Generator + oscilloscope | scope dock opens on Run; C/D shown "not connected"; scope A/B equal the GEN/DIVIDER probes; A = 2.0 Vpp, 1 kHz; B/A = 1/6; timebase 200 µs/div gives a 2 ms window | R2 = 10k → B/A = 0.5 |
| 555 astable | no OUT chatter (every interval > 0.1 s); period 1.216 s vs ln2·175k·10u | C1 = 5u → period ratio 0.5 ± 3 % |
| Bridge rectifier | VOUT ≥ −0.05 V, peak > 7 V; LOAD current = VOUT/24 | sources at 100 Hz → crossing rate doubles |
| PIC16F84A blinker | RB0 edges every 0.592 s; LED current > 2 mA only while RB0 is high; timeline scrubbing lights/darkens the LED symbol; Animate advances the playhead | clock 8 MHz → edges every 0.296 s |
| 741 amplifier | 1 ms+ swing 0.08-0.15 V around midrail | R4 = 4.7k → swing ratio 0.35-0.7 |
| 0-99 counter | moving the timeline to each k/10 s, the DS1/DS2 schematic symbols (segments lit from the captured segment-net voltages) read k mod 100 for k = 0..104, i.e. 00..99, 00..04; CARRY probe swings 0-5 V; Animate advances the playhead | CLK = 20 Hz → readings k mod 100 at k/20 s (wrap at k = 100, 5 s); then the carry wire cut → tens stay 0, units repeat 0-9 |

Controls: an unconnected probe makes the real worker fail and clears capture and plots (for MCU captures too, since 15 Oct); a negative capacitance is refused by the dialog; Stop cancels a running worker; Animate must start from a mouse click **and** from the accessibility Toggle action (with the earlier `triggered` wiring the latter checked the button but never played, and the test fails).

## Reproduction (Windows PowerShell, from this folder)

```powershell
$env:TEMP = "$PWD\.tmp"; $env:TMP = $env:TEMP; $env:QT_QPA_PLATFORM = 'offscreen'; $env:RUN_MCU_INTEGRATION = '1'
python -m pytest tests/test_pdf_mwe_ui.py -q -s
```

The tests wait for captures in a real `QEventLoop`, as `app.exec()` does. The earlier `processEvents()`/`qWait(10)` polling loop held the GIL against the capture thread and stretched the 2 s gpsim capture from about 22 s to 327 s. The application itself was not affected (21.5 s under `app.exec()`).

Raw measurements: `pdf-mwe-ui.log`. Full-window renders of each successful default capture: `renders/pdf_mwe_<builder>.png`.

## Live entry-point check (hidden desktop)

`python main.py <project>` from the OpenVSM folder was also launched on a private hidden desktop with `C:\dev\scripts\surfacekit.py` (`LaunchedApp(hidden=True)`, UIA worker on that desktop). For the PIC16F84A project, Run (invoked through UIA) completed "MCU transient capture: 2000.0 ms COMPLETE" in about 29 s, with 1000 samples. Focus moved: no. Window on the user's desktop: no. The UIA readout of the timeline label did not change after Animate in that harness, while the in-process click and accessibility tests above show playback running. That live Animate observation is therefore **not confirmed through UIA** (instrument limit or stale read; not separated further).
