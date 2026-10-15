# First MVP acceptance - 2026-10-14

This report records the first release before editable MCU integration. The newer three-target schematic integration and its acceptance are recorded in `SCHEMATIC_ACCEPTANCE.md`.

The delivered scope is VSM circuit simulation and its schematic workflow. PCB design/layout, board routing, footprints and fabrication are excluded. The OpenVSM entry point launches the modular PyVSM package; original demonstrations are preserved behind `--prototype` and in the historical files.

## Measurement and verdict

Final independent Windows host gate, with native integration enabled:

```powershell
powershell -NoProfile -File scripts/accept.ps1
```

The command exited **0**. Exact output from `docs/final-acceptance.log`:

```text
131 passed in 66.01s (0:01:06)
```

Verdict: PASS for the exercised MVP contract. No skipped test or Python test fallback was counted as native-backend verification. This count includes parameterized runs on both real ngspice engines.

The source snapshot then received an additional assertion in the entry-point test, requiring a real 2.5 V divider result rather than just a visible window. Its targeted rerun exited 0 with `2 passed in 18.95s`, recorded in `docs/launch-acceptance.log`; application runtime source was unchanged by this test-only strengthening.

| Area | Measurement | Verdict |
|---|---|---|
| Real analog backends | libngspice from KiCad 10 and Qucs-S ngspice CLI; each exercised by the final host gate | PASS for tested circuits |
| Generic schematic/editor | Real viewport placement/wiring, parameters, rotate/delete, undo/redo, ERC, JSON round-trip and graph/probes | PASS for exercised workflows |
| Analog falsification | 10x capacitor produces 0.0951625368 V rather than expected 0.632120559 V; same assertion rejects it | PASS, negative control fires |
| PIC12F629 analog + firmware | Actual HEX produces GPIO event at PC 0x016, cycle 48830, t=0.120830000 s; GP0=2.773900467 V and LED0=2.260995327 mA | PASS in the fixed 3 V / 4 MHz reference testbench |
| PIC12 changed firmware | Swapped HEX moves output from GP0 to GP1 and fails the baseline criterion | PASS, firmware controls observed behavior |
| ATmega328P | Actual simavr/avr-gdb stop at address 0xa; DDRB=PORTB=32; alternate HEX drives zero and is rejected by the same high-output assertion | PASS for standalone digital execution/debug |
| PIC18F452 | Actual gpsim stop at address 0xa; TRISB=0 and LATB/PORTB=0x20; alternate HEX drives zero and is rejected | PASS for standalone digital execution/debug |
| Firmware UI failures | Both digital dialogs show genuine completed native runs, then replace them with a missing-file error; PIC12 clears failed captures | PASS, no stale success is retained |
| Actual OpenVSM launcher | Visible actual window, ngspice-cli, 990 samples, RC probe 1.295908769174584 V; screenshot inspected | PASS, source launcher exercised |
| Editable install | `Successfully installed pyvsm-0.1.0` after `pip install -e . --no-deps --no-build-isolation --target ...` | PASS for local package installation |
| Built wheel | Installed into a separate ignored directory; isolated Python imports that copy and compiles its packaged AVR sample; wheel source bytes match delivered source | PASS for exercised package paths |
| Wheel assets | Both MCU assembly sources and both dialogs present; no native DLL or Debian package bundled | PASS |
| Regression controls | Broken palette placement fails pytest; malformed HEX/missing runtime/wrong executable/partial data and probe crossing controls exercised | PASS |

The first sandbox run had 13 temporary-file failures and 44 passes. A writable project-local TMP/TEMP resolved that environment issue. During final launcher capture, the local temporary folder was initially missing; the UI correctly showed a native error and no graph samples. That capture was rejected, the folder was created, and the rerun required 500+ real samples plus the independently expected RC range before saving the delivered screenshot. It now records 990 samples. Initial green source tests were not used as a substitute for this launcher exercise.

## Discovery and history

Both responsible Antigravity chats and both supplied blueprints were inspected. The original unsupported claims, controls, paths and exact quotations are in the sibling `OpenVSM/docs/HISTORY_AUDIT.md`. Raw local chat exports are ignored under `OpenVSM/_local/history`.

Everything `es.exe` was tried as requested. The sandbox could not launch it because of a DLL relocation error; host retries did not provide a working IPC query, and the HTTP index refused connection. Scoped `es.py` fallback searches hit their 100,000-file bound and therefore do not establish global tool absence. Canonical installed routes and direct probes then found Qucs-S/KiCad ngspice, WSL simavr, native AVR GDB/compiler and gpasm. Official Ubuntu gpsim/simavr packages and shipped examples were staged under ignored `_local/backends`, without sudo or system installation.

## Artifacts

- `README.md`: launch, usage and backend setup.
- `scripts/accept.ps1`: strict native acceptance command.
- `scripts/setup-backends.ps1`: exercised project-local Ubuntu package staging.
- `docs/examples/`: editable JSON starter projects and exported divider netlist.
- `docs/ENGINE_AUDIT.md`, `docs/UI_ACCEPTANCE.md`, `docs/FIRMWARE_ACCEPTANCE.md`, `docs/MCU_BACKENDS.md`: subsystem evidence.
- `docs/final-acceptance.log`, `docs/launch-acceptance.log`, `docs/package-acceptance.log`, `docs/wheel-content-acceptance.txt`, `docs/installed-wheel-acceptance.log`: raw acceptance outputs.
- Sibling `OpenVSM/docs/screenshots/mvp-entry-point.png`: independently inspected actual-launch render.

All work is local. No repository was published or pushed. The modular source folder did not have a Git repository; the existing OpenVSM repository retains the historical source and the updated launcher. The core/UI/PIC/MCU delegation outcomes were recorded in the canonical local model-profile ledger after independent verification.

## Not verified / remaining scope

- General-editor MCU parts still provide static placeholder pins. Firmware execution is in separate workbenches; arbitrary schematic-to-MCU analog lockstep integration is not implemented for all targets.
- PIC12 analog co-simulation is a fixed reference circuit. AVR/PIC18 are standalone digital debugger runs.
- General source-file/line debugging, retained debug-session resume/step, universal peripheral coverage, additional MCU families and exact hardware timing/analog agreement.
- Interactive slices preserve tested linear C/L state; all nonlinear device state, waveform phase and large-circuit real-time performance are not qualified.
- Pixel-identical Proteus appearance, every monitor/OS configuration and commercial Proteus project compatibility.
- Native PIC14 runtime redistribution licenses are NOT STATED; it remains an external local dependency and was not bundled.

These limits are visible in the product and documentation. The broad completion claims in the original prototypes were not promoted into current capability claims.

