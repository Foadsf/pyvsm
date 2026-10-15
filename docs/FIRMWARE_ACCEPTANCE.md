# Optional PIC firmware workbench

The workbench executes real PIC12F629 Intel HEX using the existing external
`pic14_cosim` instruction-set simulator inside ngspice XSPICE `d_cosim`. This
is one batch transient of a fixed 3 V reference circuit. The editor's generic
MCU placeholders do not run this firmware.

The dialog shows the original HEX filename, six measured pin-voltage waveforms,
three measured LED currents, and native GPIO-change events with actual PC,
cycle, latch, driver, pull-up and input values. Events are not an instruction
trace, live stepping, breakpoints, or source-line mapping. There is no invented
debugger state. Native work runs on a QThread; Qt slots update widgets. Failed
captures clear previous data and display the native error.

## Reused source and model

Windows-only installed reference source paths used for this adaptation:

| Artifact | Source |
| --- | --- |
| Existing PIC simulator | `C:\dev\scripts\ngspice_cosim\pic14.c`, `pic14_cosim.c`, `pic14.h` |
| Runtime interface and limitations | `C:\dev\scripts\ngspice_cosim\README.md` |
| Analog pin model copied per run | `C:\dev\scripts\ngspice_cosim\pic12f629.lib` |
| Reference LED circuit adapted | `C:\dev\scripts\ngspice_qual\mcu_poc_circuit.inc`, `mcu_poc_data.cir` |
| Real firmware positive/control fixtures | `C:\dev\scripts\ngspice_cosim\build\tester.hex`, `tester_swapped.hex` |
| Original assembly source | `C:\dev\scripts\ngspice_cosim\firmware\tester.asm` |

Exact source evidence: `ngspice_cosim/README.md:18` says:
"The trace file records every change of latch, driver and pull-up with time, PC and cycle count."
The installed `pic12f629.lib:18` says:
"Re-derive the thresholds for any other VDD. Supply current of the core itself is not modelled."
The adapted circuit preserves the existing LED model and driver assumptions;
GP3-5 now use independently configurable 0/3 V sources through 1 kohm resistors.
Each input can change once at a user-selected time. LED ballast is adjustable.
The reference supply remains fixed at 3 V so the inherited input thresholds
keep their stated voltage range. This is not a USB cable qualification claim.

License of the custom PIC core, pin model and tester firmware: **NOT STATED** in
the inspected source headers and README. No native binary or fixture is bundled
in this project; the runner privately copies the installed runtime, HEX and pin
model only for a run, and deletes its staging directory afterwards. Distribution
rights and the complete upstream licensing chain remain unverified.

## Runtime discovery and portability

- `NGSPICE_EXE`: select the installed native console executable.
- `PIC14_COSIM_DLL`: select an existing PIC14 co-simulation runtime explicitly.
- `PIC14_COSIM_HOME`: installed source tree containing `build/pic14_cosim.dll`
  and the optional tester fixture. Default Windows-only location is
  `C:\dev\scripts\ngspice_cosim`; on other platforms it is
  `$HOME/dev/scripts/ngspice_cosim`.
- `PIC14_PIN_MODEL`: override the installed `pic12f629.lib` path. Default is
  one directory above the DLL's build/prebuilt directory.
- `NGSPICE_DIGITAL_CM`: override the digital code-model prerequisite path.
  The ngspice executable must load XSPICE through its own standard `spinit`.
  The exercised Qucs-S console does this. The override checks a prerequisite;
  it does not reconfigure ngspice's loader.
- `FirmwareRunner(temp_root=...)`: select a writable private staging parent.
  Normal operation uses the operating system's `TMP`/`TEMP` location.

Measured platform: Windows x64, installed Qucs-S ngspice 46 and existing PIC14
DLL. Native architecture/ABI compatibility is required. macOS/Linux, other
ngspice distributions and PIC targets beyond this reference are not verified.
The Python API exposes the run settings and returns plain result/event objects;
the dialog accepts a runner injection for later adapters.

The HEX validator checks complete record lengths, checksums, supported record
types, address bounds, overlaps, reset data, EOF and explicit internal-oscillator
config before native launch. It cannot establish a binary's intended device
from Intel HEX alone; users must supply PIC12F629 firmware. Oscillator frequency
is fixed at 4 MHz. Unsupported external oscillator config fails explicitly.
The inherited model does not model brown-out, core supply current, oscillator
waveforms, comparator offset/hysteresis/response time or Timer1 LP oscillator.
GPRs start at zero rather than unknown silicon values.

Native ngspice logs contain inherited XSPICE event scheduling warnings. They
are preserved verbatim. The GPIO event timestamp is the PIC core's timestamp;
the analog solution is sampled on ngspice's grid and must not be presented as a
verified sub-microsecond edge alignment. ngspice 46 also prints
`Error unloading co-simulation: The operation completed successfully.` after
the successful run; only that exact contradictory diagnostic is excluded from
the error gate. Other analysis errors, absent/short/nonfinite waveforms, missing
trace, nonzero exits and timeouts raise `FirmwareError`.

## Acceptance, 2026-10-14

Windows PowerShell command (run from the project root; existing Python and
native engines are prerequisites):

```powershell
$env:TEMP = Join-Path (Get-Location) '.firmware_tmp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Path $env:TEMP -Force | Out-Null
& "$env:USERPROFILE\scoop\apps\miniconda3\current\python.exe" -m pytest tests/test_firmware.py -q -s
```

Acceptance exit: **0**. Actual output is retained in
[firmware-acceptance.log](firmware-acceptance.log); its final line is
`9 passed in 14.23s`. The retained logs contain a harmless Scoop shim location
warning before pytest output. No skipped tests occurred on this host.
The native raw event and engine logs are retained as
[firmware-native-trace.log](firmware-native-trace.log) and
[firmware-native-engine.log](firmware-native-engine.log).
An offscreen Qt screenshot of the measured capture is
[firmware-dialog.png](firmware-dialog.png).
The native positive/control measurements were:

```text
MEASUREMENT baseline pc=0x016 cycle=48830 t=0.120830000 GP0=2.773900467V LED0=2.260995327mA; swapped latch=0x02 GP1=2.773900467V
VERDICT PASS native HEX drives GPIO and analog LED; changed HEX fails baseline latch control
MEASUREMENT GP3 LOW gives latch=0x04; GP3 rise at 100ms gives latch=0x01; 1kohm LED0=0.975061519mA
VERDICT PASS native stimulus and load affect captured results
```

The unchanged reference model and settings were used for the two HEX runs.
The acceptance test explicitly requires the baseline latch criterion to raise
an assertion for the swapped HEX. Source HEX/DLL hashes remain unchanged,
and private staging directories are empty after both successful and failed runs.
Malformed HEX checksum, nonexistent runtime DLL, actual wrong-executable
nonzero exit and Qt missing-HEX capture are separate negative controls. The Qt
positive exercise clicks Run, waits for the native worker, and checks actual
waveforms and the PC/cycle event table. EOF removal and external oscillator
configuration are refused, and real native staging/source paths containing
spaces are exercised. No synthetic solver is used.

Native tests report skips on systems lacking the external fixtures/runtime;
such a result is **NOT VERIFIED**, never firmware acceptance.

Not verified: arbitrary schematic-to-MCU connections, live instruction stepping,
breakpoints, source mapping, arbitrary PIC/AVR targets, hardware accuracy beyond
the reference model, non-Windows runtime ABI, or source redistribution licenses.
