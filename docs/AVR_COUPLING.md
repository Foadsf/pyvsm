# Persistent AVR coupling

`pyvsm.mcu.avr_session.AvrSession` runs the actual ATmega328P core in
libsimavr. One native process keeps flash, SRAM, CPU registers, peripherals,
program counter and cycle count across calls. The bridge speaks a bounded
line protocol on stdin/stdout; it does not use GDB or a network port.

```python
from pathlib import Path
from pyvsm.mcu.avr_session import AvrSession

with AvrSession(Path("firmware.hex"), 8_000_000, Path("native-work")) as cpu:
    state = cpu.advance(100, {"PB1": 0.0})
    changed = cpu.advance(100, {"PB1": 5.0})
    print(state.cycles, changed.cycles, changed.pins["PB0"])
```

The input keys are PB0..PB7, PC0..PC6 and PD0..PD7. Measured net voltages
become digital inputs at `supply_v / 2`; this is a documented ideal threshold
without hysteresis. The external state ioctl and `avr_raise_irq` feed the
native GPIO peripheral. Firmware observes input-mode pins through its real
PIN registers and native interrupt machinery. Strong register-GPIO outputs
derive from native DDR and PORT latch; a loaded pad cannot turn off its own
driver merely by pulling the measured PIN voltage low. Input pins return `Drive(None)` and
their native PORT latch determines `pullup`. Electrical loading, finite
output resistance, contention and analog net solving belong to the circuit
coupler. ADC inputs, analog comparators and package RESET behavior are not
exposed by this GPIO contract.

The native simavr v1.6 GPIO read callback masks output-mode PIN bits to PORT:
`(PIN & ~DDR) | (PORT & DDR)`. Thus externally injected output-pad IRQ levels
can change the stored raw PIN sample without changing PORT, but a subsequent
firmware PIN read substitutes its PORT latch for output bits. Physically
accurate output-pad readback is **not qualified** by this backend. Timer/PWM
alternate-function output coupling is also **not qualified**; this contract
qualifies register-driven GPIO. See the upstream
[avr_ioport.c implementation](https://raw.githubusercontent.com/buserror/simavr/v1.6/simavr/sim/avr_ioport.c).

`advance(n, inputs)` requests **additional** native cycles. It returns the
absolute native count and PC. `advance(0, inputs)` injects inputs and samples
state without executing instructions. Positive steps stop after a native
instruction, so the actual cycle increment can exceed the request. The
caller must use the observed increment divided by `clock_hz` for elapsed
electrical time. Each call is bounded to 10,000,000 requested cycles and a
15-second protocol wait. The native clock is configured from `clock_hz`,
independent of ELF metadata. The supply is passed to native VCC/AVCC/AREF in
millivolts, but this contract does not model brownout or power loss.

HEX input must have valid record checksums, EOF, nonempty flash data, and
addresses within the ATmega328P's 32 KiB flash. ELF input must be 32-bit
little-endian AVR, contain loadable flash within that range, and have
matching MCU metadata when present. HEX EEPROM/fuse records outside flash
are rejected; ELF firmware loading uses libsimavr's own loader. Missing
firmware, malformed images, native crashes, failed starts and expired waits
raise `MCUError`. `close()` sends QUIT, waits at most two seconds, then kills
its own wrapper if needed. Context-manager use ensures cleanup.

On Windows the bridge compiles inside WSL Ubuntu against the repository's
staged `_local/backends/root` library and headers. Each build creates a
unique executable in the provided workdir, so concurrent CPUs never
overwrite a running program. Linux uses local `cc`, headers and libsimavr.
No global package install is performed. Configure an existing native bridge
with `PYVSM_AVR_BRIDGE`, and use the existing `PYVSM_WSL_EXE`,
`PYVSM_WSL_DISTRO`, and `PYVSM_BACKEND_ROOT` variables where necessary.
The editable C source is shipped under `pyvsm/mcu/native/avr_bridge.c`.

## Reference and license

The bridge adapts the native core/IRQ idiom from the shipped
`_local/backends/simavr-examples/examples/board_ledramp/ledramp.c`.
Its firmware GPIO reference is the adjacent `atmega48_ledramp.c`:
`DDRB=0xff; // all PORT B output` and `DDRC = 0; // make PORT C input`.
Those examples identify Michel Pollet as copyright holder (2008, 2009) and
state GPL version 3 or later. The adapted bridge preserves that license and
attribution in its source header. The core and peripherals remain libsimavr;
no custom instruction emulator is included.

The staged `usr/include/simavr/avr_ioport.h` defines
`#define AVR_IOCTL_IOPORT_GETSTATE(_name) AVR_IOCTL_DEF('i','o','s',(_name))`
and `#define AVR_IOCTL_IOPORT_SET_EXTERNAL(_name) AVR_IOCTL_DEF('i','o','p',(_name))`.
The adjacent `sim_io.h`, `sim_irq.h`, `sim_hex.h`, and `sim_elf.h` provide the
actual injection and firmware-loader APIs used by the harness.

## Acceptance

Run on Windows PowerShell with local WSL access:

```powershell
python -m pytest tests/test_avr_session.py -q -s
```

The real firmware tests read PB1 and set PB0, with PB2 configured as an input
pull-up. Both HEX and ELF measured PB0 as `0,1,0` for injected PB1 levels
`0 V,5 V,0 V`, and cumulative cycles as `100,200,301`. The extra cycle is a
native instruction-boundary overshoot. Clean session closure is also
asserted against the launched process's exit code.

Measured on 2026-10-14 on Windows with WSL Ubuntu: the acceptance command
exited 0 and printed `5 passed in 24.72s`. Raw output is retained in
`_local/backends/avr_acceptance.txt`. Verdict: PASS for the tested GPIO,
loader, cycle-persistence, negative-control and cleanup boundaries. Debugger
breakpoint acknowledgment/binding is not applicable: no debugger participates.

The post-review acceptance command added
`--basetemp=.pytest_tmp_avr_review` and exited 0 with `6 passed in 32.48s`.
The new loaded-output regression measured `DDRB0=1 PORTB0=1 raw PINB0=0
Drive=1`, proving that a forced-low output pad cannot switch off a high PORT
driver. The previous pad-as-driver interpretation explicitly raised
`AssertionError` on the same native sample. Firmware mirroring its own
output PINB0 read onto PB1 still drove PB1 high under that short; this is the
native output-readback limitation described above, not a claim of physical
pad-readback accuracy. Both acceptance runs are retained in the raw log.

An inverted HEX image measured PB0 as `0,1` for PB1 `5 V,0 V`; the same
follow-input assertion explicitly raised `AssertionError`. Negative
controls also reject missing firmware, malformed HEX checksum, invalid ELF,
unlaunchable bridge, invalid cycle requests, nonexistent pins and NaN
voltage. These tests cover the digital boundary. Analog loads and integrated
editable schematic behavior must be verified through the electrical coupler.
