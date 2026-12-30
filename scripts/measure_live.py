"""Speed of the live simulation: simulated seconds per second of processor time, for the bundled samples.

    python scripts/measure_live.py [NAME ...] [--span 1.0] [--profile] [--all-pins]

Processor time is used because other programs on the computer change the wall clock time.
The circuit is solved as the window does it, without the pins that nobody looks at; --all-pins solves them too."""

from __future__ import annotations

import argparse
import cProfile
import pstats
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pyvsm.live.session import LiveSession  # noqa: E402
from pyvsm.model.demos import FIRMWARE_DEMOS, INSTRUMENT_DEMOS  # noqa: E402
from pyvsm.model.peripheral_demos import PERIPHERAL_DEMOS  # noqa: E402

DEMOS = {**PERIPHERAL_DEMOS, **FIRMWARE_DEMOS, **INSTRUMENT_DEMOS}
FRAME = 0.02        # simulated seconds per step, about one picture of the window


def measure(name: str, span: float, profile: bool = False, all_pins: bool = False) -> float:
    with LiveSession(DEMOS[name](), only_connected=not all_pins) as session:
        while session.time < 0.3:               # start-up and the first translation of the firmware
            session.advance(FRAME)
        begin, watch = session.time, cProfile.Profile() if profile else None
        cpu = time.process_time()
        if watch:
            watch.enable()
        while session.time < begin + span - FRAME / 2:
            session.advance(FRAME)
            session.samples()
        if watch:
            watch.disable()
        cpu = time.process_time() - cpu
        done = session.time - begin
        assert abs(done - span) < 2 * FRAME, f"simulated {done} s instead of {span} s"
    if watch:
        pstats.Stats(watch).sort_stats("tottime").print_stats(26)
    return done / max(cpu, 1e-9)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="part of the name of a sample")
    parser.add_argument("--span", type=float, default=1.0)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--all-pins", action="store_true")
    args = parser.parse_args()
    for name in DEMOS:
        if not args.names or any(part.casefold() in name.casefold() for part in args.names):
            print(f"{name[:58]:58s} {measure(name, args.span, args.profile, args.all_pins):6.2f} x real time", flush=True)


if __name__ == "__main__":
    main()
