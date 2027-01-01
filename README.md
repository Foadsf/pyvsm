# PyVSM - circuit simulation with real firmware

This is the working application. The older `pyvsm.py`, `pyvsm_studio_ux.py` and `vsm_floss_backend.py` scripts remain historical demonstrations. Start the package, not those scripts.

The scope is circuit simulation and schematic capture. PCB design, routing, footprints and fabrication are excluded.

## Download Monolithic Portable Binaries

Every release on [GitHub Releases](https://github.com/Foadsf/pyvsm/releases) ships single-file monolithic portable executables for all 6 major desktop OS/architecture targets (no Python install, no installer, no archive extraction, no FUSE required):

| OS | Architecture | Single-File Executable |
|---|---|---|
| Windows | `x64` (`amd64`) | `pyvsm-<version>-windows-x64.exe` |
| Windows | `arm64` | `pyvsm-<version>-windows-arm64.exe` |
| Linux | `x86_64` | `pyvsm-<version>-linux-x86_64` |
| Linux | `aarch64` (`arm64`) | `pyvsm-<version>-linux-aarch64` |
| macOS 15 or later | `arm64` (Apple Silicon) | `pyvsm-<version>-macos-arm64` |
| macOS 15 or later | `x64` (Intel) | `pyvsm-<version>-macos-x64` |

All binaries include `SHA256SUMS.txt`, built-in `--version`, `--verify`, and `--extract-only` checks, and side-by-side USB portable mode (create an empty `.portable` file next to the binary, or set `PYVSM_CACHE_DIR`; the program unpacks into a subfolder of its own there). The first start unpacks the program and shows its progress. On Windows a double click opens only the PyVSM window; in a terminal the same file is a command-line program. To build locally from source: `python scripts/build_monolith.py` (requires `uv` and Go 1.21+).

Not every release has all six files; the release page lists what was built.

## Run

Windows PowerShell, from this folder:

```powershell
python -m pip install -e .
python -m pyvsm
```

`python -m pyvsm project.json` opens a saved schematic. `python -m pyvsm --check-backends` reports actual ngspice availability. The `python main.py` launcher in the companion [pyvsm-workbench](https://github.com/Foadsf/pyvsm-workbench) repository (developed locally as OpenVSM) opens this same application; `--prototype` explicitly selects the historical demonstration.

## What works

- **Run (F12) is one continuous simulation** in its own process: change switches, values or wiring while it runs, and the status bar shows the pace relative to real time. Twenty-four AVR chips (ATmega and ATtiny), nine STM32 (F103, F401, F405, F407, F411), eight MSP430G2x, six chips of the 8051 family and 37 PICs (PIC12, PIC16, PIC18) run their firmware on built-in cores without any other software. They can talk to each other over UART, I2C and SPI. See [docs/LIVE_SIMULATION.md](docs/LIVE_SIMULATION.md) for the measured speed and the limits, and [docs/COMPARISON.md](docs/COMPARISON.md) for an honest comparison with Proteus VSM.
- Projects of several sheets that simulate as one circuit, joined by net labels and power rails.
- A window that Proteus users know their way around: mode column, object selector with pictures, overview and Run/Step/Pause/Stop at the bottom, in light and dark, with a home page of samples and a circuit check while you draw. See [docs/WORKBENCH.md](docs/WORKBENCH.md).
- **For AI agents**: `python -m pyvsm --mcp --workspace FOLDER` is an MCP server that builds, simulates and measures circuits; see [docs/MCP.md](docs/MCP.md). **For regression tests**: reference results stored with a project, see [docs/REFERENCE_RESULTS.md](docs/REFERENCE_RESULTS.md).
- Place, move, rotate (`R`), mirror horizontal/vertical (`X`/`Y`), copy/paste/duplicate (`Ctrl+C`/`Ctrl+V`/`Ctrl+D`), zoom-to-area (`Z`), delete and wire components (a wire of two clicks goes around parts and other connections); undo/redo; pan/zoom; categorized **Pick Devices...** modal (`Ctrl+P`) with live symbol preview; human-readable JSON projects and SPICE export.
- **Source-level firmware debugging** for all built-in cores: C source from the ELF file (Cortex-M, MSP430, AVR), from the files of SDCC (8051) or assembler source from gputils (PIC), with the current line, breakpoints by a click on a line, step into, over and out, call stack and variables, and breakpoints on net voltages and logic edges that pause circuit and controller at that moment. **Samples > STM32 Source Debugging** shows it; see [docs/SOURCE_DEBUGGING.md](docs/SOURCE_DEBUGGING.md). GDB and LLDB can debug the Cortex-M, MSP430 and AVR cores: [docs/GDB.md](docs/GDB.md).
- **Peripheral parts that answer the firmware**: 60 sensors, converters, memories, clocks, displays, controls and communication parts on I2C, SPI, 1-Wire and serial lines, from BME280, MPU-6050 and SD card to OLED, colour TFT, WS2812B LEDs and CAN. Change what a sensor measures while the program runs. **Samples > ATmega328P Weather Station** shows three of them; see [docs/PERIPHERALS.md](docs/PERIPHERALS.md) for the list and the limits.
- 175 kinds of part and 617 [part numbers](docs/PARTS.md) to search for, among them the 74 and 4000 logic series, and: resistors, capacitors, inductors, voltage & current sources (DC/SIN/PULSE), named net labels (`NET_LABEL`), power rails (`POWER_RAIL`), diodes (1N4148, 1N4733A Zener, 1N5819 Schottky), LED, switch, momentary pushbutton, potentiometer, NPN/PNP BJTs, NMOS/PMOS MOSFETs, op-amps, NE555/TLC555, XSPICE digital logic gates (`AND2`, `OR2`, `NAND2`, `NOR2`, `XOR2`, `NOT1`, `DFF`, `CD4518`, `SN7448`), 7-segment display, `DCLOCK`, 4-bit `PATTERN_GEN`, and 25 controller parts.
- Connectivity and electrical checks; real ngspice DC/transient/AC/DC-sweep/Noise results; voltage-colored wires, current-driven LEDs and probes; graph with primary/reference cursors and delta measurements.
- Interactive switch/pushbutton/logic-state/potentiometer/keypad edits. Value edits keep all state; wiring edits go on from the present voltages and coil currents.
- Editable PIC12F629, ATmega328P, PIC18F452 and PIC16F84A symbols with firmware Browse, clock, actual GPIO nets and the normal Run action, and a docked **VSM Debugger** (live CPU/pin monitor with change highlighting, Watch Window, and Intel HEX memory viewer/export). Samples contains ready-to-run firmware + LED circuits for the first three plus **Samples > CHC-102WR HMI Thermal Controller (ATmega328P)** and **Samples > CHA-102WR Status & I/O Controller (ATmega328P)**; the PIC16F84A runs an original LED blinker (`pyvsm/examples/pdf_mwes/pic16f84a_led/LED.asm`) with the timing of the PROTEUS-d.pdf exercise.
- **Run** uses the built-in AVR core: ATmega48 to 2560, ATmega8/16/32, ATtiny13 to 85 and 2313/4313, ATmega32U4 without USB (all instructions, interrupts, timers with PWM, ADC, USART, EEPROM, sleep, watchdog; HEX and ELF), without WSL or simavr. Tested on Windows and Linux. See `docs/LIVE_SIMULATION.md`.
- For captures and Board Link the ATmega328P native `libsimavr` bridge supports analog ADC sampling (`ADC0..ADC5` coupled from live ngspice node voltages on `PC0..PC5`) and full-duplex UART0 (`USART0` byte RX/TX), so external programs can work with the running board (see **Boards for external programs**).
- Four-channel virtual oscilloscope part (`OSCILLOSCOPE`, inputs A-D against ground): Run opens a DSO dock with V/div, position, DC/AC/GND/OFF coupling per channel, timebase, horizontal position, Auto Setup, edge triggering (source, rising/falling slope, level), X-Y Lissajous mode (A vs B), A+B / C+D math traces, interactive cursors, and Vpp/mean/frequency readouts of the captured nets.
- Eight-channel virtual logic analyser part (`LOGIC_ANALYSER`, inputs D0-D7): digital waveform lanes with configurable threshold, triggers on edges, patterns, pulse lengths and decoded bytes, normal and single sweeps during a run, 8-bit hex bus decoding (`BUS[7:0]`), I2C / SPI / UART decoders on any channel, interactive time/bus cursors, and CSV and VCD export.
- On-sheet Virtual Terminal (`VIRTUAL_TERMINAL` + `VirtualTerminalDock`): ASCII/HEX serial console with interactive TX and automatic 8N1 UART waveform decoding.
- Active schematic instruments: differential DC voltmeter (`VOLTMETER`), DC ammeter (`AMMETER`), DC wattmeter (`WATTMETER`), interactive clickable 0/1 logic state input (`LOGIC_STATE`), and live 0/1 logic probe indicator (`LOGIC_PROBE`).
- Multi-mode graph analysis (`GraphDock`): transient waveforms, Hann-windowed FFT magnitude spectrum (dB), real ngspice AC small-signal frequency sweep (`Graph > AC Frequency Sweep (Bode)...`, decades/octaves/linear with magnitude dB and phase deg), DC transfer sweep (`Graph > DC Transfer Sweep...`), spectral noise analysis (`Graph > Spectral Noise Analysis...`), plus CSV data and PNG image export.
- Workbench diagnostics: **Debug > View Simulation Log...** (`Ctrl+L`, generated SPICE netlist, ERC/node map, and ngspice engine log), **Design > Bill of Materials / Explorer...** (`Ctrl+B`, searchable component/net table with click-to-locate and CSV export), and toggleable schematic grid (`View > Show Grid`, `G`).
- Capture (`Shift+F10`) computes the time span of the toolbar in one batch. Afterwards, or while a live run is paused, drag the timeline or press **Animate** to replay wire colours, LED glow and probe readouts on the schematic (real time for captures of 1 s or more).
- **Samples > PDF: ...** holds six circuits adapted from three tutorial PDFs (exp-6, PROTEUS-d, vsmtut; not included in this repository); see `docs/PDF_MWE_ADAPTATIONS.md` for what follows the source and what was chosen.
- In the Debug menu: PIC12F629 analog circuit transient workbench and AVR/PIC18 standalone firmware debugger workbench. These run real binaries; they describe their measured scope explicitly.

Choose **Samples > PIC12F629 firmware + LED** (or either other target), then **Run / F12**. Double-click U1 to load another HEX. The bundled `pyvsm/mcu/examples` directory also contains inverted-firmware and input-low projects, with editable firmware sources. Edit a wire or firmware and Run again; the graph and LED come from the revised schematic. The separate MCU placeholder remains explicitly static.

The PIC12F629 executes in native XSPICE and runs as a batch capture only, one per schematic. AVR and PIC18/PIC16 use persistent native CPUs and sampled GPIO feedback to ngspice, in captures normally at 1 ms intervals; shorter steps are available through the Python API and headless CLI. These GPIO circuits do not establish universal peripheral support or cycle-exact coupling.

Headless example, in Windows PowerShell from this directory:

```powershell
python -m pyvsm pyvsm/mcu/examples/PIC12F629/high.json --simulate --duration .01 --output capture.json
```

## Boards for external programs

`--hil-server` runs a schematic with real firmware continuously and lets a front panel or a test program read and write it. The server describes the board and its signals, so a client needs no code for a particular board. The protocol is Board Link 1.0: [docs/BOARD_LINK.md](docs/BOARD_LINK.md), which also explains how to add a new board with JSON files only. [MyLibreLab](https://github.com/MyLibreLab/MyLibreLab) uses it for its *Board* element.

```powershell
python -m pyvsm pyvsm/mcu/examples/ATMEGA328P/uno_io/uno_io.json --hil-server --port 19102
```

`--firmware pyvsm/mcu/examples/ATMEGA328P/firmata/StandardFirmata.hex --uart-port 0` runs the unmodified StandardFirmata on the same circuit and offers its serial port over TCP. The older commands of PyVSM 0.1 (`{"cmd": "state"}`, `{"cmd": "update"}`, HTTP `/api/state` on `--http-port`) still work, for example for the CHC-102WR and CHA-102WR plants.

The server listens on 127.0.0.1 by default and has no authentication. The name of the option is historical: this is firmware in the loop with a simulated controller, not hardware in the loop, and it does not run in real time.

## Native backends

The analog runtime uses ngspice, never the test fallback. It discovers Qucs-S and common installations; set `NGSPICE_EXE` or `NGSPICE_LIBRARY_PATH` for another location. If none is usable, the UI stays in edit-only mode and explains setup.

PIC12F629 uses the existing external PIC14 XSPICE runtime and pin model. Override `PIC14_COSIM_DLL` and `PIC14_PIN_MODEL` if needed. The editable schematic supplies its actual power and GPIO nets; the bundled example uses 3 V / 4 MHz. The older dedicated testbench remains fixed at those values. Real analog waveforms and PC/cycle GPIO events are shown; this is batch transient capture.

ATmega328P schematic capture uses a libsimavr bridge, or the built-in core where simavr is not available; Run uses the built-in core (parameter *Core* = simavr selects the bridge for both); its separate debugger workbench uses simavr/AVR GDB. PIC18F452 and PIC16F84A use gpsim (gpsim has no separate 16F84A model, so the PIC16F84A part runs gpsim's `p16f84` core). On this Windows host the Linux simulators run through WSL Ubuntu, with local staged libraries. Missing dependencies produce an error. See `docs/SCHEMATIC_ACCEPTANCE.md`, `docs/AVR_COUPLING.md` and `docs/PIC18_COUPLING.md` for the integration envelope; `docs/MCU_BACKENDS.md` records the earlier standalone benches.

For a Windows host with an existing Ubuntu WSL distribution, stage official packages without changing its system installation:

```powershell
powershell -File scripts/setup-backends.ps1
```

This downloads Ubuntu packages into ignored `_local/backends`; AVR GDB/compiler remain external dependencies. The PIC14 runtime is external and is not redistributed here. Redistribution licenses for that local runtime are NOT STATED; the package contains no copied native DLL.

## Check

Strict Windows acceptance with native MCU integration enabled:

```powershell
powershell -File scripts/accept.ps1
```

This selects a writable local temporary directory and disables the analog test fallback. Native backends must be installed for full acceptance; individual reports distinguish unavailable dependencies from passing tests. Evidence is in `docs/ENGINE_AUDIT.md`, `docs/UI_ACCEPTANCE.md`, `docs/FIRMWARE_ACCEPTANCE.md`, `docs/MCU_BACKENDS.md` and `docs/FINAL_ACCEPTANCE.md`.

Proteus tutorials informed the interaction and layout. Pixel-identical Proteus appearance, universal MCU support and physical hardware accuracy are not verified.

## License

Copyright (C) 2026 Foad S. Farimani.

PyVSM is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. It is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See [LICENSE](LICENSE) for the full text.

Device models are read at run time from your own Qucs-S, KiCad/ngspice, gpsim and simavr installations and are not redistributed here; their own licences apply. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) lists the third-party code and runtime pieces in the repository (simavr-derived bridge, AVR-LibC startup code in the AVR example images).

Proteus and VSM are trademarks of Labcenter Electronics Ltd. PyVSM is an independent project, not affiliated with or endorsed by Labcenter, and it does not contain Labcenter software, libraries or documentation.
