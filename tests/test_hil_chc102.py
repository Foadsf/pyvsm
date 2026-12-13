"""End-to-end tests for PyVSM ATmega328P ADC + UART0 + ngspice CHC-102WR HIL co-simulation."""
from __future__ import annotations

import json
from pathlib import Path
import socket
import urllib.request

import pytest

from pyvsm.engine import best_engine
from pyvsm.mcu.hil_server import HilServerRuntime, HilSimulation

PLANT_JSON = (
    Path(__file__).resolve().parents[1]
    / "pyvsm"
    / "mcu"
    / "examples"
    / "ATMEGA328P"
    / "chc102_hmi"
    / "chc102_hmi_plant.json"
)


def _require_backends():
    if best_engine() is None:
        pytest.skip("real ngspice backend unavailable")
    if not PLANT_JSON.is_file():
        pytest.skip("chc102_hmi_plant.json missing")


def test_chc102_closed_loop_heating_and_hysteresis():
    _require_backends()
    with HilSimulation(PLANT_JSON, step_dt_s=0.05) as sim:
        st0 = sim.get_state()
        assert st0["ok"] is True
        # Ambient starts around 74.5 degF (V_amb = 2.125 V)
        assert 73.5 <= st0["temp_f"] <= 75.5
        assert st0["setup_temp_f"] == 78.0
        assert st0["heater_on"] is False
        assert st0["mode"] == "MAN"

        # Switch to RUN mode with setpoint 78.0 degF -> real ATmega328P drives PB0 HIGH,
        # real ngspice RC thermal plant heats TEMP_V upward until thermostat reaches >= 78.5 degF
        sim.apply_hmi_update({"mode": "RUN", "setup_temp_f": 78.0, "out34": 75, "out35": 20, "p31": True})
        heated = False
        reached_target = False
        peak_temp = st0["temp_f"]
        for _ in range(30):
            st = sim.step(dt_s=0.05, query=True)
            peak_temp = max(peak_temp, st["temp_f"])
            if st["heater_on"] and st["heater_v"] > 4.0:
                heated = True
            if heated and not st["heater_on"] and st["temp_f"] >= 78.0:
                reached_target = True
                break
        assert heated, "ATmega328P PB0 never turned heater ON in RUN mode"
        assert peak_temp >= 78.0, f"ngspice thermal plant failed to heat to setpoint (peak={peak_temp})"
        assert reached_target, f"closed-loop thermostat failed to cut heater at setpoint (last={st})"
        assert st["out34_on"] is True and st["out34_v"] > 3.5
        assert st["out35_on"] is True and st["out35_v"] > 3.5  # driven by P3.1=True
        assert st["p31"] is True

        # Reset returns to default setpoint and cuts heater
        sim.apply_hmi_update({"mode": "RESET"})
        st_rst = sim.step(dt_s=0.02, query=True)
        assert st_rst["mode"] == "RST"
        assert st_rst["heater_on"] is False
        assert st_rst["setup_temp_f"] == 78.0


def test_hil_tcp_and_http_servers():
    _require_backends()
    rt = HilServerRuntime(PLANT_JSON, host="127.0.0.1", port=0, http_port=0, tick_s=0.5, step_dt_s=0.02)
    rt.start()
    try:
        # 1. TCP JSON-line protocol (used by MyLibreLab PyVSM_HIL element)
        with socket.create_connection(("127.0.0.1", rt.port), timeout=5) as sock:
            sock.sendall((json.dumps({"cmd": "update", "mode": "RUN", "setup_temp_f": 80.5}) + "\n").encode("utf-8"))
            line = sock.makefile("r", encoding="utf-8").readline()
            resp = json.loads(line)
            assert resp["ok"] is True
            assert resp["mode"] == "RUN"
            assert resp["setup_temp_f"] == 80.5
            assert resp["heater_on"] is True

        # 2. HTTP /api/state (verifiable via har2api.py / websurface.py)
        with urllib.request.urlopen(f"http://127.0.0.1:{rt.http_port}/api/state", timeout=5) as r:
            assert r.status == 200
            data = json.loads(r.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["mode"] == "RUN"
            assert "libsimavr" in data["backend"]
    finally:
        rt.stop()
