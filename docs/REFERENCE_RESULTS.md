# Reference results: regression tests for circuits

Record the results of a circuit once. After a change, PyVSM runs the same analysis again and reports what differs.

```text
pyvsm project.json --save-reference
pyvsm project.json --check-reference
```

`--check-reference` ends with exit code 0 when everything matches, 1 on a deviation and 2 when it cannot run (no reference, broken circuit, no ngspice). `--json` prints the report as JSON. This fits a build server as it is.

## What is stored

The reference is part of the project file, under the key `reference`. Older versions of PyVSM open such a file and ignore the key. It holds the analysis settings, the signals with compact waveforms, the digital results and the tolerances.

Signals are those given with `--signal` (probe label, net label, `R1.A`, `V(R1.A,R1.B)`, `I(R1)`). Without any, the probes are recorded. A circuit without probes records its net labels, or else one pin of every net, but not when it already has UART text or displays to compare.

| Analysis (`--analysis`) | Settings (`--setting NAME=VALUE`) | Compared |
|---|---|---|
| `tran` | `duration_s`, `max_step_s`, `uic` | waveforms over time |
| `live` (default with a controller or peripheral part) | `duration_s`, `max_step_s` | waveforms, UART text, what the peripheral parts show, chosen registers |
| `op` | none | one value per signal |
| `dc` | `source`, `start`, `stop`, `step` | values over the swept source |
| `ac` | `source`, `f_start`, `f_stop`, `points_per_decade` | gain and phase over frequency |

`--duration` and `--max-step` set the two times of `tran` and `live`. `--register U1.R16` adds a controller register to a live reference. Saving again without options records with the settings, signals and tolerances of the previous reference.

## Tolerances

| Name (`--tolerance NAME=VALUE`) | Default | Meaning |
|---|---|---|
| `rel` | 0.01 | share of the value that may differ |
| `abs_v`, `abs_a` | 0.02 V, 20 uA | difference that may always occur, added to the relative part |
| `time_s` | duration / 1000 | how much earlier or later an edge may come |
| `abs_db`, `abs_deg` | 0.2 dB, 2 degrees | AC gain and phase |

ngspice chooses its own time points, so waveforms are compared by interpolation, in both directions: every stored point must lie near the new waveform, and every new point near the stored one. A new short spike is therefore found even between two stored points.

UART text, displays and registers must be exactly equal. A part that shows the present time (`start: now` of a clock or a GPS receiver) differs in every run; give it a fixed start time. A controller that prints measured values can change its text with a change that is within the voltage tolerance.

## From Python

```python
from pyvsm.model import reference

reference.save_reference("project.json")             # and analysis=, signals=, tolerance=, registers=
report = reference.check_reference("project.json")   # report["passed"]
print(reference.report_text(report))
```

Both take `circuit=` for a circuit with changes that are not saved yet. `reference.make(circuit, base_dir)` and `reference.check(circuit, stored, base_dir)` work without files.

`pyvsm.model.save_project` keeps the reference of the file it overwrites. For "save as", pass the old file: `save_project(circuit, new_path, keep_from=old_path)`.
