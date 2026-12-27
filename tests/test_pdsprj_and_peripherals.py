"""Clean-room tests for pyvsm.pdsprj (.pdsprj container, ROOT.DSN/CDB/.LIB, event kernel, I2C, INA226, TP4056)."""

from __future__ import annotations

import json
import struct

import pytest

from pyvsm.__main__ import main as pyvsm_main
from pyvsm.pdsprj.container import open as open_container
from pyvsm.pdsprj.container.model import Project, Timestamp
from pyvsm.pdsprj.devices.ina226 import INA226, REG_BUS_VOLTAGE, REG_CALIBRATION, REG_CONFIG, REG_CURRENT, REG_DIE_ID, REG_MANUFACTURER_ID, REG_POWER, REG_SHUNT_VOLTAGE
from pyvsm.pdsprj.devices.registry import lookup
from pyvsm.pdsprj.devices.tp4056 import TP4056
from pyvsm.pdsprj.errors import ContainerError, DeviceError, KernelError
from pyvsm.pdsprj.i2c.bus import Bus
from pyvsm.pdsprj.kernel.events import EventQueue
from pyvsm.pdsprj.kernel.simulator import Simulator
from pyvsm.pdsprj.schematic import (
    CdbReader,
    CdbRecord,
    DsnDocument,
    DsnReader,
    GraphicPrimitive,
    Label,
    LibHeader,
    LibReader,
    Marker,
    PinDef,
    PlacedComponent,
    Placement,
    SchematicModel,
    SchematicNetlistReader,
    SchematicWriter,
    Wire,
)
from pyvsm.pdsprj.schematic.errors import FormatError


def _sample_project() -> Project:
    return Project(
        title="Clean-Room Demo",
        timestamp=Timestamp(filever=917, modified=1700000000, created=1699999000, release=902),
        description_text="Synthetic test fixture",
        keywords=["vsm", "clean-room"],
        scripts=["REQUIRES.DAT"],
        variants=[],
        debug={},
    )


def _sample_model() -> SchematicModel:
    dsn = DsnDocument(
        magic="ISIS SCHEMATIC FILE",
        title="Root Sheet",
        dates=["26-Dec-26", "12/26/26"],
        objects=[
            PlacedComponent(
                refdes="U1",
                value="RES",
                placement=Placement(10.0, 20.0, 0.0),
                pins=[PinDef(1, "A", 0.0, 0.0), PinDef(2, "B", 5.0, 0.0)],
                labels=[Label("R1", "Default Font", Placement(10.0, 20.0))],
            ),
            PlacedComponent(
                refdes="U2",
                value="RES",
                placement=Placement(40.0, 20.0, 0.0),
                pins=[PinDef(1, "A", 0.0, 0.0)],
                labels=[],
            ),
            Wire(vertices=[Placement(15.0, 20.0), Placement(40.0, 20.0)], labels=[]),
            Marker(kind="$MKR*", label="m1", guid="00112233445566778899aabbccddeeff",
                   placement=Placement(7.0, 8.0), labels=[]),
            GraphicPrimitive(blob=b"\xde\xad\xbe\xef", labels=[]),
        ],
        labels=[],
        markers=[
            Marker(kind="$MKR*", label="m1", guid="00112233445566778899aabbccddeeff",
                   placement=Placement(7.0, 8.0), labels=[])
        ],
        graphs=[],
    )
    cdb = [
        CdbRecord(refdes="U1", type="R", value="10k", properties={"footprint": "0805"}, pins=["1", "2"]),
        CdbRecord(refdes="U2", type="R", value="10k", properties={}, pins=["1"]),
    ]
    return SchematicModel(project=_sample_project(), dsn=dsn, cdb=cdb, graphs=[])


def test_pdsprj_container_dsn_cdb_lib_roundtrip_and_netlist(tmp_path):
    model = _sample_model()
    raw = SchematicWriter.build(model)
    pds = tmp_path / "demo.pdsprj"
    pds.write_bytes(raw)

    proj = open_container(pds)
    assert proj.title == "Clean-Room Demo"
    assert set(proj.entry_names()) >= {"PROJECT.XML", "ROOT.DSN", "ROOT.CDB"}

    dsn = DsnReader.read(proj.read_entry("ROOT.DSN"))
    cdb = CdbReader.read(proj.read_entry("ROOT.CDB"))
    assert dsn == model.dsn
    assert cdb == model.cdb

    netlist = SchematicNetlistReader.build(dsn, cdb)
    assert netlist.source == "schematic"
    assert [c.ref for c in netlist.components] == ["U1", "U2"]
    assert all(p.net is not None for c in netlist.components for p in c.pins)
    # U1 pin 2 and U2 pin 1 share a wire net
    assert netlist.components[0].pins[1].net == netlist.components[1].pins[0].net

    # .LIB header reader
    lib_bytes = b"DEVICE LIBRARY\x1a" + struct.pack("<8I", 5, 0, 2, 0, 0, 0, 0, 0)
    hdr = LibReader.header(lib_bytes)
    assert hdr == LibHeader(kind="DEVICE", counts=[5, 0, 2, 0, 0, 0, 0, 0])
    with pytest.raises(FormatError):
        LibReader.header(b"INVALID\x1a" + struct.pack("<8I", *([0] * 8)))

    # Malformed ZIP raises ContainerError
    bad = tmp_path / "bad.pdsprj"
    bad.write_bytes(b"not-a-zip")
    with pytest.raises(ContainerError):
        open_container(bad)


def test_cli_inspect_pdsprj(tmp_path):
    pds = tmp_path / "demo.pdsprj"
    pds.write_bytes(SchematicWriter.build(_sample_model()))
    out_json = tmp_path / "report.json"

    assert pyvsm_main(["--inspect-pdsprj", str(pds), "--output", str(out_json)]) == 0
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["project"]["title"] == "Clean-Room Demo"
    assert len(report["components"]) == 2
    assert report["warnings"] == []

    bad = tmp_path / "bad.pdsprj"
    bad.write_bytes(b"broken")
    assert pyvsm_main(["--inspect-pdsprj", str(bad)]) == 1

    # Convert .pdsprj directly into a native PyVSM JSON schematic
    out_circuit = tmp_path / "converted.json"
    assert pyvsm_main(["--convert-pdsprj", str(pds), "--output", str(out_circuit)]) == 0
    assert out_circuit.exists()
    data = json.loads(out_circuit.read_text(encoding="utf-8"))
    assert len(data["components"]) == 2
    assert len(data["wires"]) >= 1


def test_event_kernel_simulator_and_registry():
    assert lookup("ina226") is INA226
    assert lookup("tp4056") is TP4056

    q = EventQueue()
    q.push(2e-3, "B", 1.0, 1.0)
    q.push(1e-3, "A", 1.0, 1.0)
    first = q.pop()
    second = q.pop()
    assert first is not None and first.pin == "A"
    assert second is not None and second.pin == "B"

    sim = Simulator(dt=1e-3, horizon=5e-3)
    states = sim.run(3)
    assert len(states) == 3
    assert sim.time == pytest.approx(3e-3)
    with pytest.raises(KernelError):
        sim.run(10)


def test_ina226_register_accurate_i2c_model():
    bus = Bus()
    dev = INA226()
    dev.initialize({"r_shunt": 0.1, "max_current": 3.2768, "address": 0x40, "mode": "Shunt+Bus Voltage Continuous"})
    dev.attach_i2c(bus, 0x40)

    # Manufacturer ID (TI = 0x5449) and Die ID (0x2270)
    assert dev.register_read(REG_MANUFACTURER_ID) == 0x5449
    assert dev.register_read(REG_DIE_ID) == 0x2270
    assert (dev.register_read(REG_CONFIG) & 0x1FFF) == (0x399F & 0x1FFF)

    # Calibration register is auto-computed from r_shunt=0.1, max_current=3.2768 -> current_lsb = 100 uA -> cal = 512
    assert dev.register_read(REG_CALIBRATION) == 512
    assert dev.current_lsb() == pytest.approx(1e-4)
    assert dev.power_lsb() == pytest.approx(2.5e-3)

    # Apply 10 mV shunt voltage and 12.5 V bus voltage; advance past default 64-sample conversion time (~0.304 s)
    dev.step(0.0, {"shunt_voltage": 0.01, "bus_voltage": 12.5})
    assert dev.conversion_ready() is False
    ports = dev.step(0.5, {"shunt_voltage": 0.01, "bus_voltage": 12.5})
    assert dev.conversion_ready() is True
    assert dev.register_read(REG_SHUNT_VOLTAGE) == 4000   # 10 mV / 2.5 uV = 4000
    assert dev.register_read(REG_BUS_VOLTAGE) == 10000    # 12.5 V / 1.25 mV = 10000
    assert dev.register_read(REG_CURRENT) == 4000
    assert dev.register_read(REG_POWER) == 160
    assert ports["ina226.shunt_voltage_v"] == pytest.approx(0.01)
    assert ports["ina226.bus_voltage_v"] == pytest.approx(12.5)

    with pytest.raises(DeviceError):
        dev.attach_i2c(bus, 0x70)  # outside 0x40..0x4F


def test_tp4056_charging_state_machine():
    chg = TP4056()
    chg.initialize({"r_prog": 1200.0, "vbat": 2.5, "ce": True})
    assert chg.i_chg == pytest.approx(1.0)

    # Below 2.9 V -> uvlo, then CC at 3.7 V, CV at 4.2 V
    chg.step(0.1, {"vbat": 2.5})
    assert chg.phase == "uvlo"
    chg.step(0.2, {"vbat": 3.7})
    assert chg.phase == "cc"
    assert chg.chrgl_pin() == 0.0
    assert chg.stdby_pin() == 1.0
    chg.step(0.3, {"vbat": 4.2})
    assert chg.phase in ("cv", "done")
