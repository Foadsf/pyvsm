# Simulation core audit, 2026-10-14

Historical core gate. The later editable MCU circuit integration is measured in `SCHEMATIC_ACCEPTANCE.md`; placeholder-only statements below describe this earlier core snapshot.

The first MVP has a working graph -> connectivity -> generated SPICE -> real ngspice -> probe/results pipeline. The verified backend on this Windows host is the Qucs-S ngspice console executable, version 46. This audit covers the simulation core; the parent task owns GUI verification.

Evidence: `engine-acceptance.log`, `engine-backend-version.log`, `tests/test_core_regressions.py`, and the existing engine/netlist/model tests. The final acceptance command exited **0** and printed:

```text
72 passed in 21.63s
```

Reproduce in Windows PowerShell, from the project directory:

```powershell
$env:TMP = Join-Path (Get-Location) '.tmp'
$env:TEMP = $env:TMP
New-Item -ItemType Directory -Force -Path $env:TMP | Out-Null
Remove-Item Env:NGSPICE_OPTIONAL -ErrorAction SilentlyContinue
python -m pytest tests/test_core_regressions.py tests/test_engine.py tests/test_netlist.py tests/test_model_and_io.py -q -s
```

The initial sandbox run failed because the redirected Windows temporary directory refused `deck.cir` writes. With a writable project-local TMP/TEMP, the unmodified core baseline produced `43 passed in 16.38s`. This was a filesystem issue, not an observed ngspice solver failure. The interpreter also emits a Scoop path warning and sometimes a pyreadline shutdown warning; the acceptance exit code and assertions were independently observed.

The existing project code and tests were retained and amended. The RC reference comes from the locally installed qualification corpus, Windows-only `C:\dev\scripts\ngspice_qual\tran_rc_tau.cir`, copied to `tests/fixtures/ngspice_tran_rc_tau.cir`. It is a local qualification case, not a claimed vendor demo. The regression adapts its analysis duration and mutates the capacitor for a deliberate failure.

| Capability/control | Measurement | Verdict |
| --- | --- | --- |
| RC, 1 ms / 1 ms time constant | Expected 0.632120559 V; measured 0.632120406 V | PASS, absolute error below 1 mV |
| Wrong capacitor control, same RC checker | 10x C measured 0.0951625368 V; the positive circuit's assertion raised AssertionError | PASS, control actually rejected |
| RL, 1 ms / 1 ms time constant | Expected 0.00316060279 A; measured 0.00316068346 A | PASS, absolute error below 5 uA |
| Inductor slice boundary | Difference 0.000000151621755 A | PASS, below 5 uA |
| Live source edit during RC run | Before 1.9674132 V; after 1.19327026 V; expected after 1.19329642 V | PASS, preserved state and exponential discharge |
| BJT capture-to-SPICE switch | Saturated collector 0.0738734934 V; off collector 4.99999999 V | PASS for this model/circuit |
| Invalid backend deck | `ngspice exited 1`, `unknown parameter (nonsense)`, `no simulations run!`; SimulationError observed | PASS, failure exposed |
| Missing nodes / partial transient controls | SimulationError observed; no clock advance or valid probe publication | PASS for injected failure cases |
| Crossing-wire probe | Separate wire nodes remain separate; `ERC_AMBIGUOUS_PROBE`; no probe-node mapping | PASS |
| No backend control | Real selection first found ngspice; disabled availability then returned `[]` / `None` | PASS, no runtime test-fallback substitution |
| Divider, switch, pot, LED, op-amp, capacitor continuity, DC seeding, topology edits, persistence | Remaining existing and added assertions included in the 72-test run | PASS within those assertions |

Correctness repairs:

- Probes no longer short two crossing wires. `pyvsm/netlist/extractor.py:118`: `# A voltage probe observes a net; placing one at a crossing must never create a short.` Ambiguous and unconnected probes warn and have no valid measurement.
- Missing probe/current values return NaN instead of fabricated zero; missing required backend nodes fail. `pyvsm/engine/coordinator.py:56`: `raise SimulationError(f"simulation returned no samples or missing nodes: {sorted(missing)}")`.
- Structural edits restart slice time/state/history so reused `n1`/`n2` names cannot inherit measurements from another topology. Parameter edits preserve capacitor voltage and inductor current. DC solves now seed reactive state for subsequent slices.
- CLI failures, incomplete rawfiles, non-finite/unequal vectors and early transient termination are rejected. `pyvsm/engine/coordinator.py:90`: `raise SimulationError("ngspice returned a partial transient before the requested stop time")`.
- Creation, loading and generation validate part parameters; invalid passive values, non-finite numbers, injected line breaks, duplicate loaded IDs and invalid references are rejected. Unicode micro is emitted as ASCII `u` in SPICE. Failed placement does not add an undo entry.
- The library adapter retains its Windows dependency-directory handle and refuses to reuse a singleton DLL for a different library path. Those defensive changes are not claimed as a measured DLL-backend capability.

Claims that exceed the verified MVP:

- **The captured MCU component remains a static placeholder.** `pyvsm/model/mcu.py:1`: `"""Hardware-agnostic MCU interface. In the MVP the MCU is only a placeholder with static pin levels;`. `pyvsm/model/mcu.py:32`: `"""No firmware: pins just remember what they were told. Used until a real core is plugged in."""`. Firmware execution and debugging were subsequently added as separate workbenches; see `MCU_BACKENDS.md`. General editor-node/firmware analog lockstep coupling is NOT FOUND in this core.
- **A continuously paused/resumed SPICE process is not implemented.** `pyvsm/engine/ngspice_lib.py:4`: `singleton. Honest limitation: slices are fresh runs seeded with IC= values, not a paused background run.` Only explicit capacitor voltage and inductor current are carried between slices. Nonlinear junction charge, internal subcircuit state and arbitrary time-dependent stimulus phase are not qualified across slice boundaries.
- **The op-amp is an approximate behavioral model.** `pyvsm/netlist/spice_writer.py:17`: `Behavioural: open-loop gain 1e5, output clamped 1.5 V inside the rails`. The `OPAMP_741` name does not establish a vendor-qualified 741 model, frequency response, slew rate or silicon accuracy.
- **The capture palette's source is DC.** `pyvsm/netlist/spice_writer.py:70` emits `DC {p['dc']}`. The backend can run a direct PULSE deck, as the corpus test shows, but capture-side waveform editing is outside this verified MVP.
- **The optional test solver is not ngspice.** `pyvsm/engine/fallback_solver.py:2`: `Anything else raises: this is not a simulator.` None of the reported 72-test acceptance used `NGSPICE_OPTIONAL`; runtime selection is tested separately from this fallback.

Not verified by this core gate: libngspice operation on this host, MCU execution (covered separately in `MCU_BACKENDS.md`), nonlinear state continuity across sliced transients, arbitrary waveform capture/phase continuity, hardware/device-model accuracy, real-time wall-clock performance, and the GUI in this core-only audit. No simulator or dependency was installed for this core gate, and no commit/push was performed.

## Parent verification update

The subsequent independent host acceptance exercised both the KiCad libngspice DLL and the Qucs-S console engine: `docs/final-acceptance.log` ends with `131 passed in 66.01s (0:01:06)`, exit 0. This supersedes this subsystem report's earlier DLL-not-verified status for the tested analog cases. The actual launcher render separately produced 990 CLI samples and an RC probe of 1.295908769174584 V. Broader device, hardware and state limitations still apply.
