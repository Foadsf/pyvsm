# Native waveform and device models

`V_SOURCE` preserves the existing `dc="5"` default and DC card. Its editable `waveform` choice is `DC`, `SIN` or `PULSE`. SIN uses `offset`, nonnegative `amplitude`, positive `frequency`, `phase` in degrees and nonnegative `delay`. PULSE uses `low`, `high`, `delay`, positive `rise`, `fall`, `width` and `period`; rise + width + fall must fit inside the period. All numeric values must be finite SPICE values. Compilation revalidates directly mutated parameters before handing any deck to a native engine. Waveforms are SPICE source cards; Python produces no synthetic result samples. The existing property editor reads these parameter specifications automatically.

`ComponentKind.NE555` is retained as an API identifier for the generic eight-pin555 symbol: GND, TRIG, OUT, RESET, CTRL, THR, DIS, VCC. Its explicit editable `model_variant` defaults to `TLC555ng` (CMOS, qualified for the generic PDF555 MWE); `NE555_bipolar` remains an optional source model with defective reset behavior. The symbol and value label identify the selected technology, and the bipolar label warns that RESET is unqualified. The API identifier does not imply that the CMOS model is physically a bipolar NE555. `ComponentKind.LM741` uses IN+, IN-, OUT, V+, V-. Both devices have optional `model_file` fields. Blank paths resolve `QUCSS_LIBRARY_DIR`, installed Windows Qucs-S libraries under the ProgramFiles environment directories, then /usr/share or /usr/local/share. An explicit missing or unsupported resource fails with a clear error. Multiple timer instances currently must use one common variant/model definition; conflicting definitions reject. The existing OPAMP behavioral model remains unchanged.

## Prior art and provenance

Before editing, opened the installed Windows example `%ProgramFiles%/Qucs-S/share/qucs-s/examples/ngspice/General Electronics/555timer_osc.sch`. Its text says `555 timer oscillator example\nusing library device\nworks with Ngspice`; it uses TLC555ng, not the bipolar model. Also opened the existing locally qualified Windows case `C:/dev/scripts/ngspice_qual/ne555_astable.cir` and its model `models/ne555_qucs.lib`. That baseline supplies the 1k/10k/10n timing configuration used in the native regression.

The NE555 bipolar transistor network is extracted at runtime, without changes, from the installed `%ProgramFiles%/Qucs-S/share/qucs-s/library/555_timer.lib:555`. Its component description at lines 544-545 says `555 timer bipolar model.` and points to the KiCad forum discussion. The library SHA256 measured on this host is `a144e895d136273a2ee141419d0275e0e464198501b9572e4962691d36ec45e1`. A model-specific license or redistribution grant in this component: **NOT FOUND**. The TLC555 component earlier in the same file carries a Texas Instruments copyright notice; it does not establish the bipolar component's license. No third-party model source is bundled in this repository.

The alternate `TLC555ng` choice extracts the same installed library's first `<Spice>` block, preserving its TI copyright, disclaimers, Holger Vogt ngspice adaptation notes and all child subcircuits. The installed line 84 declares `.SUBCKT TLC555 THRES CONT TRIG RESET OUT DISC VCC GND`; the compiler explicitly maps named physical pins into that different order. No transistor values or reset logic are modified. This is the same model family used by the installed oscillator example opened before editing. It is a CMOS adaptation of a generic555 tutorial, not a claim that TLC555 and bipolar NE555 are identical. A permissive model redistribution grant was **NOT FOUND**, so this model remains external too.

The separate LM741 selection is a **741-family educational UA741 Boyle adaptation**, not a vendor-qualified LM741 model. Installed `%ProgramFiles%/Qucs-S/share/qucs-s/library/OpAmps.lib:277-278` states `Boyle model for ua741.` and `Mike Brinson, 2007.` Its SHA256 is `531bc86632a34a0d21868bc7f27c8d4e5c020dbc2b3ebc3bc18ee8d4d8023226`. A model-specific redistribution grant in that component: **NOT FOUND**. `lm741_model()` narrowly translates this locally installed Qucs `.Def:ua741_boyle_cir` network into native SPICE; capacitors, transistor parameters and nonlinear limiters remain in the network. It rejects unsupported elements. This is runtime format adaptation, without copying the third-party model into the source tree.

Qucs terminal conventions were checked against primary upstream implementation: [VCCS::spice_netlist](https://github.com/ra3xdh/qucs_s/blob/master/qucs/components/vccs.cpp) orders terminals 1,2,0,3; [Diode::spice_netlist](https://github.com/ra3xdh/qucs_s/blob/master/qucs/components/diode.cpp) orders 1,0. Translation also reverses Qucs Idc terminals and converts BJT B,C,E,substrate into C,B,E,substrate. Qucs Vtf=0 is omitted. No numeric device values were fitted to acceptance measurements.

## Measurement and verdict

Acceptance on Windows PowerShell, project working directory:

```powershell
$env:TMP = Join-Path (Get-Location) '.tmp'
$env:TEMP = $env:TMP
$env:PYTHONIOENCODING = 'utf8'
python -m pytest tests/test_waveform_models.py -q -s --basetemp=.tmp/pytest-models
```

Use host access for the installed libngspice DLL; sandbox-only discovery sees only the CLI on this machine. Saved output: [mwe-models.log](mwe-models.log). Native tests execute one uninterrupted transient per capture, with no sliced restart.

The qualified CMOS oscillator uses explicit `uic=True` initialization from zero state. Its ideal switched upstream network is not robust with a DC operating-point startup: the doubled-capacitor control failed at 1.84623 s under that alternative initialization. No solver failure is suppressed; this initialization boundary is part of the qualified circuit. XSPICE `aswitch` is in each installation's `xtradev.cm` (positive binary inventory on this host), not `analog.cm`; loading a code model from a different build is not supported. The library engine must load its matching model modules before parsing this model. A zero return from `codemodel` alone does not verify loading: the command retains quotes literally in the filename and can return zero while logging an error; real aswitch operation is the acceptance check.

- Measurement: bipolar555 period 152.152940 us versus ln(2)(1k + 2*10k)*10n = 145.560908 us. Verdict: within the explicitly bounded 6 percent timing tolerance. Doubling C gives 302.208832 us and fails the original criterion; ratio 1.986 is within 2 percent of doubling.
- Measurement: native TLC555ng with 39k/68k/10u gives period 1.21555114 s versus 1.21300757 s theoretical; doubled C gives 2.42957126 s and fails the original 3 percent baseline criterion. RESET grounded gives maximum 1.014e-10 V after startup, below the unchanged 0.5 V physical criterion. Verdict: this variant is qualified for the measured generic PDF555 circuit and its falsifiers with UIC startup. Exact backend measurements are retained in the acceptance log.
- Measurement: native SIN sample error below 1.1e-14 V; native PULSE sampled low/high -1/3 V at two periods. Verdict: finite source cards reproduce the requested samples, phase and delay. Wrong-phase and inverted-level controls fail the same checks.
- Measurement: UA741 Boyle closed-loop gain 10.9984 at 1 kHz and 1.0143 at 1 MHz with a nominal resistor gain of 11. Verdict: qualified for this educational small-signal circuit; the high-frequency control fails the static-gain criterion and confirms dynamic behavior.
- Measurement: source validation rejects 14 invalid configurations, directly mutated invalid parameters, missing resources and unrelated model files. Verdict: these controls fail before native simulation.

## Limits and unverified behavior

The installed **NE555_bipolar reset behavior is defective**: an independent raw-source 39k/68k/10u astable with RESET hard-grounded produced OUT about 3.50143 V steady, while DIS was about 0.03695 V. The normal RESET=VCC case oscillated. The extracted eight-pin order is correct and the source is unchanged. The strict physical requirement OUT < 0.5 V with RESET low is therefore **NOT VERIFIED / model fails**. Stopping oscillation alone is not sufficient. No external library files were patched and no hidden output clamp was added. The parent PDF fixture tests retain a strict reset falsifier.

Neither device is qualified across supply, load, temperature, reset/control-voltage modes or production tolerances. The UA741 adaptation has not been proven byte-equivalent against the original Qucs solver; only the documented native educational operating envelope and terminal mappings are measured. Model resources are external dependencies and are not guaranteed to exist on another host.
