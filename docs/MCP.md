# MCP server: circuits for AI agents
| `bus_add`, `sheet_symbol_add` | Bus lines and subcircuit sheets: [BUSES_AND_SHEETS.md](BUSES_AND_SHEETS.md) |

`pyvsm --mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server on standard input and output. With it an AI agent builds a circuit, checks it, runs it with firmware, measures the result, injects faults and compares with [reference results](REFERENCE_RESULTS.md). It needs no window and no Qt, and no package beyond what PyVSM uses anyway.

## Set up a client

Most MCP clients take a configuration like this:

```json
{
  "mcpServers": {
    "pyvsm": {
      "command": "pyvsm",
      "args": ["--mcp", "--workspace", "C:/Users/me/circuits"]
    }
  }
}
```

From a source checkout, use `"command": "python"`, `"args": ["-m", "pyvsm", "--mcp", "--workspace", "C:/Users/me/circuits"]` and `"env": {"PYTHONPATH": "C:/path/to/pyvsm"}`. `pyvsm --check-backends` shows whether ngspice is found.

## Switches

| Switch | Meaning |
|---|---|
| `--workspace FOLDER` | The only folder the server reads and writes. Default: the current folder. |
| `--allow-scripts` | Also run circuits that carry program code, see below. |

## Tools

| Tools | Purpose |
|---|---|
| `project_new`, `project_open`, `project_save`, `project_info` | A project file in the workspace, with all its sheets |
| `parts_search`, `part_info` | The part catalog, with pins and parameters, and the [devices you made yourself](DRAWING_AND_DEVICES.md) as `device:NAME` |
| `component_add`, `component_set`, `component_remove`, `firmware_set` | Parts and their parameters |
| `unit_set`, `sheet_parameters` | Units of a package (`component_add` places the next free one) and the [values per instance](BUSES_AND_SHEETS.md#values-per-instance) of a child sheet |
| `connect`, `disconnect`, `net_name`, `probe_add`, `probe_remove` | Wiring and probes; the server places parts and routes wires itself |
| `circuit_check`, `netlist_get` | Electrical rule check and SPICE netlist |
| `sim_transient`, `sim_operating_point`, `sim_dc_sweep`, `sim_ac` | Analyses that return measurements |
| `live_start`, `live_step`, `live_read`, `live_send`, `live_stop` | A live run: nets, registers, controller memory, UART, displays |
| `reference_save`, `reference_check` | Regression tests of the circuit |

A signal is named by a probe label, a net label, a pin (`R1.A`), a difference (`V(R1.A,R1.B)`) or a current (`I(R1)`; for resistors, voltage sources, inductors, LEDs and meters). Net names such as `n3` also work, but they change with edits. The current of a voltage source flows into its `+` pin, so a source that delivers power has a negative current.

Analyses return minimum, maximum, mean, RMS, frequency, duty cycle, rise and fall time (10 to 90 % of the span) and values at given times, not the samples. `waveform_points` adds a shortened waveform that keeps the peaks.

## Live runs and faults

A live run advances only when `live_step` asks, so the agent decides what happens between two moments. Every edit made while it runs applies to it: `component_set` changes a sensor reading or a value, an open resistor is `value: "1G"`, a shorted one `value: "1m"`, `disconnect` opens a wire and `connect` makes a short between two nets. A change of values keeps the whole state; a change of wiring continues from the present voltages.

## What the server refuses

File access stays inside the workspace. Paths are followed through links before the check, network paths are refused, and file parameters of a project (firmware, memory image, model files) are checked again before every run. Hard links cannot be told apart from ordinary files.

A circuit with a Python script part (`PYBOARD`) runs that code, and SPICE text of a custom subcircuit or model file can hold commands that ngspice executes. Without `--allow-scripts` the server refuses to simulate or export such circuits; editing them works. The switch gives the circuit the rights of your user account, so use it only for circuits you trust. Firmware of simulated controllers is not affected: it runs in the simulated controller.

The server is not a sandbox against a hostile computer user: whoever can change files in the workspace while it runs can also change what it reads.

## Protocol

Messages are JSON-RPC 2.0, one per line, in UTF-8. The server speaks revision 2026-07-28 (every request carries its version; `server/discover`) and the revisions 2024-11-05 to 2025-11-25 that begin with `initialize`. It offers tools only, no resources or prompts. A request is finished before the next one is read, so a long simulation cannot be cancelled and a `ping` waits for it. A transient analysis is limited to 60 s of simulated time, a `live_step` to 10 s.
