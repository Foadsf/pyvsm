"""Tests for CHA-102WR Status & I/O Controller HIL co-simulation (real libsimavr + ngspice)."""
from __future__ import annotations

import json
from pathlib import Path
import socket
import urllib.request

from pyvsm.mcu.hil_server import HilServerRuntime, HilSimulation

PLANT_JSON = (
    Path(__file__).resolve().parents[1]
    / "pyvsm"
    / "mcu"
    / "examples"
    / "ATMEGA328P"
    / "cha102_hmi"
    / "cha102_hmi_plant.json"
)


def test_cha102_closed_loop_cycle_and_high_limit_alarm():
    """Real ATmega328P drives real ngspice actuator RC plant, increments OK/NG/TOTAL, and trips High Limit alarm."""
    with HilSimulation(PLANT_JSON, step_dt_s=0.10) as sim:
        st0 = sim.get_state()
        assert st0["ok"] is True
        assert st0["profile"] == "cha102"
        assert st0["running"] is False
        assert st0["mode_high"] is True
        assert st0["ok_count"] == 4000
        assert st0["ng_count"] == 4000
        assert st0["total_count"] == 3645
        assert st0["time_limit_pct"] == 8.0
        assert st0["high_limit_pct"] == 5.1
        assert 1.5 <= st0["process_pct"] <= 2.5

        # Start cycle in High mode and inject Controller Input 1 + 4 (0x09)
        sim.apply_hmi_update({"running": True, "mode_high": True, "inputs_mask": 0x09})
        for _ in range(18):
            st = sim.step(dt_s=0.10, query=True)

        assert st["running"] is True
        assert (st["inputs_mask"] & 0x09) == 0x09
        assert st["in1_v"] > 4.5
        # Real ngspice RC plant charged past High Limit (5.1 %)
        assert st["process_pct"] > 5.1
        assert st["proc_v"] > 1.3
        # Counters incremented and High Limit alarm tripped (OUT 4 / PB3 HIGH)
        assert st["total_count"] > 3645
        assert st["ng_count"] > 4000
        assert st["alarm"] is True
        assert (st["outputs_mask"] & 0x08) != 0
        assert st["out4_v"] > 3.0
        # OUT 7 mirrors IN 1
        assert (st["outputs_mask"] & 0x40) != 0

        # Stop cycle and acknowledge alarm
        sim.apply_hmi_update({"running": False, "ack_alarm": True})
        st_stop = sim.step(dt_s=0.05, query=True)
        assert st_stop["running"] is False
        assert st_stop["alarm"] is False


def test_cha102_hil_tcp_and_http_servers():
    """Verify TCP JSON-line and HTTP /api/state + /api/command endpoints for CHA-102WR."""
    rt = HilServerRuntime(PLANT_JSON, host="127.0.0.1", port=0, http_port=0, tick_s=0.10, step_dt_s=0.05)
    rt.start()
    try:
        tcp_port = rt.port
        http_port = rt.http_port
        assert tcp_port > 0 and http_port > 0

        # TCP JSON-line update
        with socket.create_connection(("127.0.0.1", tcp_port), timeout=5) as s:
            req = json.dumps({"cmd": "update", "running": True, "time_limit_pct": 9.5, "high_limit_pct": 5.5}) + "\n"
            s.sendall(req.encode("utf-8"))
            line = s.makefile("r", encoding="utf-8").readline()
            resp = json.loads(line)
        assert resp["ok"] is True
        assert resp["running"] is True
        assert resp["time_limit_pct"] == 9.5
        assert resp["high_limit_pct"] == 5.5

        # HTTP /api/state
        with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/api/state", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
        assert st["ok"] is True
        assert st["profile"] == "cha102"
        assert st["time_limit_pct"] == 9.5
    finally:
        rt.stop()
