# Board Link 1.0

Board Link connects a front panel or test program to a board simulated by PyVSM. The simulator describes the board and its signals, so a client needs no code for a particular board or circuit. [MyLibreLab](https://github.com/MyLibreLab/MyLibreLab) uses it for its *Board* element.

PyVSM runs the real firmware on a simulated controller in a circuit solved by ngspice. This is *firmware in the loop*. No hardware is involved and nothing runs in real time; each reply says how fast the simulation really is.

This file is the specification. [`pyvsm/link/spec/conformance.json`](../pyvsm/link/spec/conformance.json) contains the same rules as test cases for servers and clients.

## Start a server

```
python -m pyvsm pyvsm/mcu/examples/ATMEGA328P/uno_io/uno_io.json --hil-server --port 19102
```

| Option | Meaning |
|---|---|
| `--host` | address, default `127.0.0.1`. The protocol has no authentication; do not open it to a network. |
| `--port` | TCP port of the protocol, 0 for a free one |
| `--http-port` | port of the old HTTP interface, 0 to switch it off |
| `--uart-port` | raw TCP port connected to the UART of the board, 0 for a free one |
| `--firmware FILE` | use this HEX or ELF file instead of the one in the plant |
| `--step S`, `--speed X` | step of the coupling in seconds; largest speed relative to real time, 0 for no limit |
| `--paused` | wait for the command `run` |
| `--exit-with-stdin` | end when the standard input closes, for programs which start the server |
| `--describe` | print the description and end |

When it can be used, the server prints one line with a JSON object: `{"event":"ready","protocol":"board-link","version":"1.0","host":"127.0.0.1","port":…,"uart_port":…,"http_port":…,"pid":…}`. If it cannot start, it ends with exit code 2 and a message on the standard error output.

## Messages

A client sends one JSON object per line (UTF-8, at most 1 MiB) and gets one reply line for each, in the same order. An `id` in the request is repeated in the reply. Unknown keys are ignored on both sides.

Requests with `op` belong to Board Link. Requests with `cmd` and without `op` belong to the older protocol of PyVSM 0.1, which still works on the same port. An HTTP request closes the connection, so that a web page cannot send commands.

### hello

The first request. A client with another major version is refused with `version_mismatch` and the connection closes. Minor versions only add things.

```json
{"op": "hello", "protocol": "board-link", "version": "1.0", "client": "my panel"}
{"ok": true, "protocol": "board-link", "version": "1.0", "server": {"name": "PyVSM", "version": "…"}, "description": {…}, "time": {…}}
```

### exchange

Writes inputs and reads outputs. All keys except `op` are optional.

```json
{"op": "exchange", "set": {"button": true, "knob": 0.4}, "get": ["led"], "sync": true}
{"ok": true, "time": {"sim_s": 1.25, "step_s": 0.01, "state": "running", "realtime_factor": 0.98}, "values": {"led": true}}
```

`set` is applied completely or, if one value is wrong, not at all. It takes effect at the start of the next step. Without `sync` the reply contains the values of the last finished step at once. With `sync` the reply waits for the end of a step which has used the values of this request. A reaction of the firmware can need more steps. Without `get` all outputs are returned.

`realtime_factor` is simulated time divided by elapsed time over the last two seconds, or `null` if it is not known.

### control

`{"op": "control", "action": "run" | "pause" | "reset" | "step", "duration_s": 0.02}`. `reset` is a power cycle: time 0, initial values of all signals, empty memory. `step` needs a paused simulation; `duration_s` is optional (default one step, at most 10). A failed simulation needs `reset` and then `run`.

### ping and bye

`{"op": "ping"}` returns `{"ok": true}`. `{"op": "bye"}` returns the same and closes the connection.

### Errors

`{"ok": false, "error": {"code": "…", "message": "…"}}`. `message` is for people, `code` for programs.

| Code | Meaning |
|---|---|
| `bad_request` | not a JSON object, a wrong key or a wrong action |
| `hello_required` | another request before `hello` |
| `version_mismatch` | `supported` contains the version of the server |
| `unknown_op`, `unknown_signal` | `signal` contains the name |
| `bad_value` | wrong type, or not one of the `choices` |
| `read_only` | a client writes an output |
| `not_paused` | `step` while the simulation runs |
| `simulation_failed` | the simulator or the circuit solver stopped; `message` has the reason |

## Description

```json
{
  "format": "board-link-description/1",
  "title": "Arduino Uno I/O",
  "board": {"id": "arduino-uno", "name": "Arduino Uno", "mcu": "ATMEGA328P", "clock_hz": 16000000, "supply_v": 5.0},
  "plant": "uno_io.json",
  "firmware": {"name": "uno_io.elf", "sha256": "…"},
  "execution": "firmware in the loop: …",
  "step_s": 0.01,
  "capabilities": ["gpio", "adc", "pwm", "uart", "time", "control"],
  "uart": {"baud": 38400, "line": {"prefix": "B=", "separator": ",", "assign": "="}},
  "signals": [
    {"name": "knob", "direction": "in", "type": "float", "min": 0, "max": 1, "initial": 0.5, "description": "…"},
    {"name": "led", "direction": "out", "type": "bool", "initial": false, "pin": "D13", "mode": "output"}
  ]
}
```

| Key of a signal | Meaning |
|---|---|
| `name` | unique per direction. An input and an output may have the same name, for example a set point and its value read back. |
| `direction` | `in` is written by the client, `out` is read by it |
| `type` | `bool`, `int`, `float`, `string`, or `bytes` (Base64 in the messages) |
| `unit`, `min`, `max`, `initial`, `description`, `choices` | optional. Numbers outside of `min`..`max` are limited, other strings than `choices` are refused. |
| `pin`, `mode` | the pin of the board and its use, if the signal belongs to one: `input`, `output`, `analog` or `pwm`, seen from the board |
| `uart` | how the signal is carried in the lines of the firmware, see below. A client can use this with a real board. |
| `safe` | an input's value when nobody commands it any more, see [Optional capabilities](#optional-capabilities) |

Outputs of type `bytes` are streams: each client gets every byte once. If a client does not read for so long that more than 64 KiB are waiting, the oldest are dropped and the reply contains `"uart_overflow": true`.

### Optional capabilities

A server that has one of them names it in `capabilities`. Clients and servers without them work as before, because unknown keys are ignored. The section `optional` of the conformance cases has the tests.

| Capability | Meaning |
|---|---|
| `safe` | An input may have the key `safe`. When a client that has written any input closes its connection, or sends nothing for longer than `watchdog_s` (a number of seconds in the description), the server sets all inputs that have `safe` to that value. The other inputs keep theirs. A client that has only read changes nothing when it leaves. The server does not return to the old values when the client comes back: it has to write again. A client should send something at least every third of `watchdog_s`. |
| `auxiliary` | The description may have the list `auxiliary` with further outputs, in the form of `signals`. They are sent only when `get` names them, so that a client that creates a pin for every signal does not get them. An output with `size` is a list of that many numbers. |

`safe` lets a motor stop when its panel is gone. It does not replace an emergency stop: with a real machine that is hardware.

## Raw UART port

With `--uart-port` the UART of the board is available as a TCP connection without any framing, for one client at a time. A program for a serial port can be used with it, for example `socket://127.0.0.1:PORT` in pySerial. The baud rate is that of the firmware; it needs no setting.

## Add a new board in 5 steps

No Python or Java code is needed if PyVSM can simulate the controller (ATmega328P, PIC18F452, PIC16F84A).

1. If the board is new, write `my-board.json` next to the plant or in `pyvsm/link/boards/`. `modes` are `input`, `output`, `pullup`, `analog`, `pwm`, `uart.rx` and `uart.tx`.

   ```json
   {"format": "board-link-board/1", "id": "my-board", "name": "My board", "mcu": "ATMEGA328P", "clock_hz": 16000000,
    "pins": [{"name": "LED", "mcu": "PB5", "modes": ["input", "output"]}]}
   ```

2. Draw the circuit around the controller in PyVSM and save it as `my_plant.json`. Set `firmware` of the controller to your HEX or ELF file.
3. Check it with `python -m pyvsm my_plant.json --describe`. Without further files the signals are the connected pins, switches, potentiometers, probes and the UART.
4. For names, units and values from the UART, write a profile `my_plant.link.json` next to the plant (next section). Run `--describe` again; it reports mistakes in the profile.
5. Start the server, or select the plant file in the *Board* element of MyLibreLab and read the description.

A new controller needs a simulator session in `pyvsm/mcu`; see [MCU_BACKENDS.md](MCU_BACKENDS.md).

## Profile

[`uno_io.link.json`](../pyvsm/mcu/examples/ATMEGA328P/uno_io/uno_io.link.json) is a small complete example.

| Key | Meaning |
|---|---|
| `format` | `board-link-profile/1` |
| `board` | id of a board, or a JSON file next to the plant |
| `title` | optional name |
| `timing` | `step_s`, 0.01 by default: pins and circuit exchange values once per step |
| `uart` | `baud`; `line` with `prefix`, `separator` and `assign`; `poll` and `poll_s` for a firmware which answers only when asked |
| `signals` | the signals as in the description, each with a `source` (outputs) or `sink` (inputs, one or a list) |

| Source of an output | Value |
|---|---|
| `{"pin": "D13"}` | `bool`: level of the pin; `float`: voltage of the pin |
| `{"pwm": "D9"}` | duty cycle 0..1 during the last step |
| `{"probe": "FILTERED"}` | voltage of a probe in the circuit |
| `{"uart": {"key": "A", …}}` | a field of the last valid line of the firmware |
| `{"uart_line": true}` | the last line |
| `{"uart_bytes": true}` | all bytes |
| `{"rules": [{"when": {"led": true}, "text": "…"}]}` | text of the first rule which matches the other outputs |

| Sink of an input | Effect |
|---|---|
| `{"param": "SW1.closed"}` | a value of a component in the circuit: switch, potentiometer, DC source |
| `{"pin": "D2"}` | drives the pin directly, for pins without a circuit |
| `{"uart": "L1\n"}` | sends a line when the value changes |
| `{"uart_bytes": true}` | sends the bytes |
| `{"map": {"true": …, "false": …}}` | another sink for each value |

### UART lines

A line such as `B=0,A=512,N=17` is split at `separator` and `assign`. It counts only if it starts with `prefix` and all fields without a `default` are present and valid; otherwise the previous values remain.

A field has a `key` and optionally `default`, `index` (use one character of the text), `equals` (compare with a text, gives `bool`), `map` (translate the text, unknown texts make the line invalid), `base` for `int` (for example 16), and `scale` and `digits` for `float`.

In commands `{value}` is the value of the signal and `{name}` that of another input. Formats are `:d` (rounded half to even), `:X` or `:02X`, and `:.1f`. `scale` multiplies `{value}` first: `{"uart": "T{value:d}\n", "scale": 10}` sends `T215` for 21.5.

## Limits

* Pins and circuit are coupled once per step. A pulse shorter than a step can be missed by the circuit, not by the firmware. PWM outputs drive the circuit with their mean value, so ripple is not simulated.
* PWM is recognised at the hardware timers of the ATmega328P. UART and analog inputs are supported for the ATmega328P only; the PIC controllers have digital pins.
* Parts with their own time behaviour (NE555, digital clock, counters, signal generators) are refused in a server, because the circuit is solved step by step.
* Several clients may be connected. They share the inputs; the last value wins.
* The speed depends on the computer. `python scripts/measure_link.py` measures it. On an Intel Core i7-11850H with Windows, libsimavr in WSL and 30 to 40 % load by other programs, the Uno example ran at 57 % of real time; reading all outputs took 0.4 ms (median), an exchange with `sync` 29 ms, and the way from a button through the firmware to the LED 70 ms (95 %: 88 ms, maximum 101 ms of 83).
