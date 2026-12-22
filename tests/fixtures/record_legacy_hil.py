"""Record the replies of the machine-specific HIL server for a fixed sequence of commands.

The fixtures legacy_hil_*.json were written by PyVSM 0.1.1, the last version with a parser
written for each machine. test_link_legacy.py replays them against the generic server.

    python tests/fixtures/record_legacy_hil.py CHECKOUT_OF_0.1.1
"""
import json
from pathlib import Path
import sys

SEQUENCES = {
    "chc102": [
        None, {"mode": "RUN", "setup_temp_f": 78.0, "out34": 75, "out35": 20, "p31": True}, None, None, None,
        {"temp_offset_f": -1.25}, None, {"mode": "TIMER"}, None, {"mode": "TMR", "timer_ticks": 2}, None, None, None,
        {"mode": "MANUAL", "p30": True, "p31": False, "out34": 0.5, "out35": 150}, None,
        {"setup_temp_f": 500}, None, {"mode": "RESET"}, None],
    "cha102": [
        None, {"running": True, "mode_high": True, "inputs_mask": 9}, None, None, None, None, None, None, None, None,
        {"time_limit_pct": 9.55, "high_limit_pct": 250}, None, {"mode_high": False}, None,
        {"running": False, "ack_alarm": True}, None, {"reset_counters": True, "inputs_mask": 0x86}, None],
}


def record(simulation_class, plant, sequence):
    replies = []
    with simulation_class(plant, step_dt_s=0.05) as sim:
        replies.append(sim.get_state())
        for command in sequence:
            if command is not None:
                sim.apply_hmi_update(command)
            replies.append(sim.step(dt_s=0.02 if command else 0.1, query=True))
    return replies


if __name__ == "__main__":
    sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
    from pyvsm.mcu.hil_server import HilSimulation
    examples = Path(sys.argv[1]).resolve() / "pyvsm/mcu/examples/ATMEGA328P"
    for name, commands in SEQUENCES.items():
        result = record(HilSimulation, examples / f"{name}_hmi/{name}_hmi_plant.json", commands)
        target = Path(__file__).with_name(f"legacy_hil_{name}.json")
        target.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        print(target, len(result), "replies")
