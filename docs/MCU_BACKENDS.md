# MCU execution and debugger evidence

This report covers the earlier standalone debugger workbenches. Persistent GPIO coupling and editable MCU schematics are now documented in `SCHEMATIC_ACCEPTANCE.md`, `AVR_COUPLING.md` and `PIC18_COUPLING.md`.

ATmega328P and PIC18F452 now execute actual firmware in external FLOSS simulators. These are bounded standalone digital runs with instruction-address breakpoints and GPIO/register inspection. The separate PIC12F629 workbench supplies a fixed analog co-simulation testbench; its evidence is owned by the PIC12 implementation/audit.

`Firmware > MCU target and firmware debugger` opens `BackendDialog`. Select a target, click **Build GPIO-high example**, and click **Run to breakpoint**. The example sets PORTB bit 5 and stops at flash byte address `0x000a`. Editable example sources are packaged under `pyvsm/backends/examples/`. Arbitrary HEX images may be selected; choose a byte address that the firmware actually reaches. ELF images are accepted for AVR and COD images for PIC18, but source-level debugging is not qualified by these tests.

| Target | Simulator / debugger | Qualified operation | Coupling |
| --- | --- | --- | --- |
| ATmega328P | simavr, native avr-gdb | Load real HEX, execute instructions, bind/hit breakpoint, read PINB/DDRB/PORTB and port C/D registers | Standalone digital |
| PIC18F452 | gpsim 0.32.1 CLI | Load real HEX, execute instructions, stop at address with a cycle-budget guard, read PORTB/LATB/TRISB/PC/W | Standalone digital |
| PIC12F629 | Separate ngspice firmware workbench | See the PIC12 firmware evidence | Fixed analog testbench |

Evidence is `docs/mcu-acceptance.log`. The final enabled command exited **0** and printed:

```text
6 passed in 23.36s
```

Reproduce in Windows PowerShell, after staging backends with the project setup script:

```powershell
$env:RUN_MCU_INTEGRATION = '1'
$env:WSL_UTF8 = '1'
$env:QT_QPA_PLATFORM = 'offscreen'
$env:TMP = Join-Path (Get-Location) '.tmp'
$env:TEMP = $env:TMP
New-Item -ItemType Directory -Force -Path $env:TMP | Out-Null
python -m pytest tests/test_mcu_backends.py -q -s
```

The integration tests are opt-in when running on machines without these tools. A skipped test is not a capability claim; the reported acceptance enabled every test. Codex's Windows sandbox denied WSL calls with `Wsl/E_ACCESSDENIED`; the real acceptance used the authorized host execution route. The adapters require ordinary WSL access, not a fabricated fallback.

| Check | Exact measurement from native transcript | Verdict |
| --- | --- | --- |
| AVR initial debugger stop | `0x00000000 in ?? ()` | PASS, firmware held before its first instruction |
| AVR breakpoint binding | `Breakpoint 1 at 0xa` | PASS |
| AVR breakpoint stop | `Breakpoint 1, 0x0000000a in ?? ()` | PASS |
| AVR GPIO-high firmware | `PYVSM_PINB=32`, `PYVSM_DDRB=32`, `PYVSM_PORTB=32` | PASS, bit 5 is configured and driven high |
| AVR alternate HEX control | `PYVSM_PINB=0`, `PYVSM_DDRB=32`, `PYVSM_PORTB=0`; the high-output assertion actually raises AssertionError | PASS, same checker rejects the changed image |
| PIC18 breakpoint stop | `Hit a Breakpoint!`, `0: p18f452 Execution at line_000a(0xa)` | PASS |
| PIC18 GPIO-high firmware | `portb = 0x20`, `latb = 0x20`, `trisb = 0x0`, `pc = 0xa`, `W = 0x20` | PASS |
| PIC18 alternate HEX control | `portb = 0x0`, `latb = 0x0`, `trisb = 0x0`; the high-output assertion actually raises AssertionError | PASS, same checker rejects the changed image |
| Live Qt dialog, both digital targets | `DIALOG_SUCCESS target=... observed_stop=True gpio=0x20` | PASS, real worker/native run displayed in widgets |
| Missing firmware after success, both dialogs | `DIALOG_MISSING_FILE_CONTROL target=... unavailable=True stale_success=False` | PASS, stale success replaced by a failure |
| Missing debugger override | Explicit nonexistent PYVSM_AVR_GDB resolves to None, not a different debugger | PASS |

The AVR HEX has no source symbols. Its native debugger honestly reports `No executable has been specified`; successful instruction-address stops and direct register reads do not establish source-file/line debugging. The UI says this explicitly. `pyvsm/backends/common.py:31` records the result scope exactly: `scope: str = "Standalone digital firmware execution; no SPICE lockstep coupling"`.

Implementation and runtime boundaries:

- Tool discovery resolves the Windows user profile dynamically, checks PATH, and accepts PYVSM_AVR_GDB / PYVSM_AVR_GCC / PYVSM_AVR_OBJCOPY overrides. gpasm accepts PYVSM_GPASM or GPASM and checks known Windows-only MSYS2 toolchain paths.
- WSL distro defaults to Ubuntu and may be overridden with PYVSM_WSL_DISTRO. PYVSM_WSL_EXE selects the WSL launcher. PYVSM_BACKEND_ROOT defaults to the project-relative `_local/backends/root`. PYVSM_SIMAVR_EXE and PYVSM_GPSIM_EXE accept simulator paths; Windows paths are translated to WSL paths.
- simavr prefers the staged project runtime and falls back to the discovered WSL user's `.local/usr/bin/simavr`. Dependency-library paths are resolved from the staged root and the actual WSL home, without a hardcoded username.
- simavr's CLI GDB port is fixed at 1234. An already occupied port fails instead of attaching to another session. One process-local lock serializes this adapter. The launched Linux wrapper has a bounded `timeout`; cleanup signals only its recorded PID. Native GDB calls also have timeouts.
- simavr does not implement the GDB remote detach packet. The adapter disconnects locally and then stops its own simulator process. It does not ignore a nonzero debugger exit to claim success.
- gpsim uses the shipped `p18f452` core. Execution/address and cycle breakpoints bound the run. A cycle stop before the requested PC is an error, not a successful address stop.
- No emulator is simulated in Python. Missing runtime, debugger, assembler, firmware, backend output or observed stop is surfaced as unavailable/failed.

Reuse provenance:

- Existing host route `C:\dev\scripts\simavr.py` (Windows-only) established WSL path translation, dependency-library requirements and real simavr access. The portable adapter replaces that wrapper's hardcoded WSL username with `printenv HOME`.
- Shipped `libsimavr-examples` source: `_local/backends/simavr-examples/examples/board_ledramp/atmega48_ledramp.c`, lines 84 and 101-103, uses DDRB and PORTB. The package's source and GPL-3+ notice remain in the staged corpus. The new small ATmega328P assembly example reduces the task to output direction, a known output value and a stable loop; it does not claim the original timer/UART/peripheral demonstration.
- Shipped gpsim source: `_local/backends/root/usr/share/doc/gpsim/examples/instructions_16bit/instructions_16bit.asm`, lines 8-9, specifies `list p=18f452` and `include <p18f452.inc>`. Its native processor/include convention was adapted for the PORTB exercise. Original source and package copyright remain in the staged corpus.

Not verified: general schematic-to-AVR/PIC18 analog lockstep coupling; interactive stepping/resume between retained debugger sessions; source-file/line debugging; arbitrary peripherals, interrupts, timing accuracy or real hardware; executing the full shipped peripheral/instruction-test suites. PIC12 analog co-simulation results and full application launch/packaging are verified by the parent task, not this adapter gate.
