# Persistent PIC18F452 electrical session

`pyvsm.mcu.pic18_session.Pic18Session` retains one real gpsim CPU across
advances. It loads the supplied HEX/COD, applies external voltages through native
electrical nodes, runs firmware, and measures native cycles, PC, SFRs and GPIO
driver states. It does not write a PORT/LAT register to imitate an external input.

The shared contract is `Snapshot(cycles, pc, pins)` containing `Drive(level,
pullup)` for each pin. `level=None` means the CPU releases the pin; `pullup=True`
describes an enabled native PORTB weak pullup. Output levels come from native
pin `Driving`/`drivingState` measurements, which also reflect peripheral and
analog-mode overrides. Native TRIS/LAT/PORT values remain available in
`session.registers`. RA4 is open collector: high releases its driver.

The mapping covers PA0..PA6, PB0..PB7, PC0..PC7, PD0..PD7 and PE0..PE2 (34 native
pin symbols). Actual direction measurements decide whether a pin drives; a
mapped symbol alone does not make an oscillator or analog-function pin GPIO.

`clock_hz` is oscillator frequency, with PIC18 instruction-cycle frequency
`clock_hz / 4`. `advance(n, inputs)` requests additional instruction cycles.
gpsim can finish a two-cycle instruction at the requested boundary, so the
returned cumulative cycle count is measured and may exceed the request by one.
`advance(0, inputs)` applies and measures voltages without executing firmware.
One-cycle requests use native `step 1`: gpsim ignores a cycle breakpoint at the
current cycle. Invalid, negative or excessively large budgets are rejected.

Each electrical source uses gpsim's shipped pullup module with an adjustable
voltage and 1 kohm resistance. A removed input is released through a very high
source resistance. The schematic coordinator must supply solved node voltages
and use the measured cycle count for timing. Each call observes the endpoint;
it does not return every edge occurring within a multi-instruction interval.

Commands use binary LF-only stdin. Windows text-mode CRLF input gives gpsim an
empty second line, which repeats its last command, including `run`. The
bounded reader uses a native integer synchronization symbol (gpsim displays its
low 16 bits), reads all requested measurements, and rejects missing or invalid
results. `close()` sends `quit`, with bounded process termination on failure.
Native transcripts are written to `<workdir>/pic18_session.log`.

## HEX images

gpsim 0.32.1 reads only complete 16-bit words at even addresses. A record which
begins at an odd address is misplaced, and a single byte is dropped. gputils
always writes the PIC18F452 configuration that way (`:03000100...` at 0x300001),
so gpsim used to keep the watchdog enabled and reset the program after 2,304,001
cycles at 4 MHz. `pyvsm.backends.gpsim_hex` therefore gives gpsim a temporary
copy with aligned records, in which missing halves of words are erased bytes
(0xFF). The firmware file is only read. This applies to `Pic18Session`,
`Pic16F84Session` and the batch route `run_pic18`. Images with a wrong checksum
or without an end-of-file record are rejected; gpsim itself would run whatever it
had loaded until then. COD images are passed on unchanged.

## Existing native source used

The implementation and test fixtures adapt these installed examples, preserving
a copy of the instruction example in each fixture directory:

- `_local/backends/root/usr/share/doc/gpsim/examples/instructions_16bit/instructions_16bit.asm`:
  `list    p=18f452` and `include <p18f452.inc>` (processor/include convention).
- `_local/backends/root/usr/share/doc/gpsim/examples/instructions_12bit/netlist.stc`:
  `module load pullup pu`, `pu.resistance = 10000`, `pu.voltage = 5`, and
  `attach vcc pu.pin sr0.MR sr1.MR sr2.MR sr3.MR sr4.MR sr5.MR` (real electrical
  source and node attachment). The adaptation changes resistance/voltage and
  attaches the module to the selected PIC18 native pin.

## Measured acceptance

Windows PowerShell, with the staged native gpsim 0.32.1 and gpasm toolchain:

```powershell
$env:RUN_MCU_INTEGRATION='1'
python -m pytest -q -s tests/test_pic18_session.py
```

Observed output on 2026-10-14 (exit 0):

```text
PIC18_INPUT_OUTPUT measured=[(100, 0.0, 0), (200, 5.0, 1), (300, 0.0, 0), (400, 5.0, 1)] zero_step_cycles=400 verdict=PASS
PIC18_HEX_CONTROL measured=[1, 0] same_expected_high=FAIL_FOR_WRONG_HEX verdict=PASS
PIC18_TRIS_CONTROL measured=output1->high_impedance cycles=222 verdict=PASS
PIC18_PORT_MATRIX measured={'PA0': Drive(level=1, pullup=False), 'PA4': Drive(level=None, pullup=False), 'PB0': Drive(level=1, pullup=False), 'PB1': Drive(level=None, pullup=True), 'PC7': Drive(level=1, pullup=False), 'PD7': Drive(level=1, pullup=False), 'PE2': Drive(level=1, pullup=False)} mapped_pins=34 verdict=PASS
8 passed in 10.22s
```

The first measurement is `(cumulative native cycles, external PB1 volts, PB0
driver level)`. The altered-HEX negative control feeds the same high voltage to
different real firmware and requires the original expected-high assertion to
fail. The direction control changes TRIS from firmware while LAT remains high.
The port matrix also exercises outputs outside PORTB, open-collector release,
and a PORTB input with its native weak pullup enabled.

Unverified by this adapter-specific acceptance: the complete GUI/schematic
workflow, analog ADC accuracy, interrupt timing qualification, serial protocol
fidelity, brownout behavior, and every peripheral configuration of all 34 pins.
