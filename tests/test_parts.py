"""The peripheral parts on a board: real firmware on the built-in controllers against what is set at the parts.

The firmware (`fixtures/parts`) follows the data sheets of the parts and controllers, not the models. Each
board runs with `only_connected`, where unobserved buses exchange whole bytes, and in part with all waveforms.
"""
import numpy as np
import pytest

from board import Bench, run_until
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.catalog import MCP4725
from pyvsm.live.cores import FLOATING, HIGH, LOW
from pyvsm.live.devices import PART_CLASSES, make_device
from pyvsm.model import DEVICE_KINDS, SPECS, CircuitGraph, ComponentKind as K, create_component, validate_param
from pyvsm.model.parts import part_of
from pyvsm.netlist import NetlistCompiler

POWER = {"VCC": "VCC", "GND": "GND"}
I2C = {**POWER, "SCL": "SCL", "SDA": "SDA"}
live = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def lines_of(text: str) -> dict[str, str]:
    """First word of each line -> the rest."""
    return {word: rest for word, _, rest in (line.partition(" ") for line in text.splitlines())}


def volts(session, ref: str, pin: str) -> float:
    return session.voltages()[session.ext.pin_to_node[f"{ref}.{pin}"]]


def messages(session) -> dict[str, list[str]]:
    return {ref: unit.messages() for ref, unit in session.units.items() if unit.messages()}


# ------------------------------------------------------------------------- the catalog
def test_every_part_is_placeable_and_its_pins_are_wired():
    assert set(PART_CLASSES) == DEVICE_KINDS and len(DEVICE_KINDS) == 60
    for kind in DEVICE_KINDS:
        comp = create_component(kind, "U1", (0, 0))
        names = [pin.name for pin in comp.pins]
        assert len(set(names)) == len(names) and len({pin.rel for pin in comp.pins}) == len(names)
        device = make_device(comp)
        deck = " ".join(device.lines(lambda pin: f"<{pin}>"))
        assert all(f"<{name}>" in deck for name in names), (kind, [n for n in names if f"<{n}>" not in deck])


@pytest.mark.parametrize("old, new", [("0x3c", "0x3C"), ("3C", "0x3C"), ("3d", "0x3D"), ("60", "0x3C"), ("0x7A", "0x3D"), ("?", "0x3C")])
def test_an_old_project_with_any_display_address_opens(old, new):
    circuit = CircuitGraph()
    ref = circuit.add_component(K.OLED_128X64, (0, 0))
    data = circuit.to_dict()
    data["components"][0]["params"]["address"] = old
    circuit.load_dict(data)
    assert circuit.components[ref].params["address"] == new


def test_a_static_netlist_needs_no_image_file():
    b = Bench()
    b.supply(3.3)
    for kind in (K.EEPROM_24C256, K.W25Q32, K.SD_CARD):
        b.part(kind, POWER, image="beside_the_project.bin")
    assert NetlistCompiler().to_spice(b.circuit).count("_supply") == 3


def test_mcp4725_takes_repeated_groups_in_one_message():
    model, message = MCP4725(), bytes((0x40, 0x80, 0x00, 0x42, 0xFF, 0xF0, 0x60, 0x12, 0x30))
    codes = []
    for n in range(1, len(message) + 1):                                # as the part gets it: after every byte
        model.i2c_write(message[:n])
        codes.append((model.dac_code, model.power_down, model.eeprom_code))
    assert codes[1] == (0, 0, 0) and codes[2:5] == [(0x800, 0, 0)] * 3
    assert codes[5:8] == [(0xFFF, 1, 0)] * 3 and codes[8] == (0x123, 0, 0x123)


def test_every_part_exports_to_a_static_netlist():
    b = Bench()
    b.supply(3.3)
    for kind in sorted(DEVICE_KINDS):
        b.part(kind, POWER)
    compiler = NetlistCompiler()
    ext = compiler.extract(b.circuit)
    assert not [d for d in ext.diagnostics if d.code == "ERC_FLOATING_PIN"]      # only the supply pins are mandatory
    assert compiler.to_spice(b.circuit, ext).count("_supply") == 60


@live
@pytest.mark.parametrize("fast", [True, False])
def test_every_part_runs_with_nothing_but_its_supply(fast):
    b = Bench()
    b.supply(3.3)
    b.supply(5, "V5")
    refs = {b.part(kind, {"VCC": "VCC" if part_of(kind).volts[0] <= 3.3 else "V5", "GND": "GND"}): kind for kind in sorted(DEVICE_KINDS)}
    with b.session(only_connected=fast) as s:
        s.advance(20e-3)
        assert all(s.devices[ref].powered for ref in refs)
        assert {refs[ref]: text for ref, (text,) in messages(s).items()} == dict.fromkeys((K.MCP3008, K.MCP3208, K.PCF8591), "VREF has no voltage: every conversion gives 0")
        assert all(isinstance(s.devices[ref].status(), str) for ref in refs)
        shown = {refs[ref] for ref in refs if s.devices[ref].display()}
        assert shown == {kind for kind in DEVICE_KINDS if part_of(kind).screen}


@pytest.mark.parametrize("kind, name, good, bad", [
    (K.DS3231, "start", "2027-02-28 10:00:00", "2027-02-30 10:00:00"), (K.RFID, "tag", "04A1B2C3D4", "4A1"),
    (K.CAP1188, "touched", "1, 8", "9"), (K.BME280, "address", "0X77", "0x78")])
def test_parameters_with_a_form_of_their_own(kind, name, good, bad):
    spec = next(p for p in SPECS[kind].params if p.name == name)
    validate_param(spec, good)
    with pytest.raises(ValueError, match=spec.label.split(" (")[0]):
        validate_param(spec, bad)


# ------------------------------------------------------------- ATmega328P: twenty parts on one I2C bus
def i2c_board() -> tuple[Bench, dict[str, str]]:
    b, r = Bench(), {}
    b.supply(3.3)
    r["mcu"] = b.part(K.ATMEGA328P, {**POWER, "PC5": "SCL", "PC4": "SDA", "PD4": "ALERT"}, firmware="i2c_board.hex")
    for net in ("SCL", "SDA", "ALERT"):
        b.resistor(net, "VCC", "2.2k")
    b.part(K.ADS1115, {**I2C, "A0": "DIV", "A1": "DAC", "A2": "POT"})
    b.resistor("DIV", "VCC", "10k")
    b.resistor("DIV", "GND", "10k")
    b.part(K.MCP4725, {**I2C, "VOUT": "DAC"})
    r["dac"] = b.part(K.MCP4728, {**I2C, "VOUTA": "QA", "VOUTB": "QB"}, address="0x61")
    b.part(K.AD5241, {**I2C, "A": "VCC", "W": "POT", "B": "GND"})
    b.resistor("VCC", "SHUNT", "0.1")
    b.resistor("LOAD", "GND", "33")
    b.part(K.INA219, {**I2C, "IN+": "VCC", "IN-": "SHUNT"})
    b.part(K.INA260, {**I2C, "IN+": "SHUNT", "IN-": "LOAD"}, address="0x41")
    b.part(K.PAC1921, {**I2C, "SENSE+": "VCC", "SENSE-": "SHUNT"})
    b.part(K.BME280, I2C, temp_c="21.5", humidity="62", pressure_hpa="987.6")
    b.part(K.BMP280, I2C, address="0x77", temp_c="-12.3", pressure_hpa="701.1")
    b.part(K.LM75, I2C, address="0x49", temp_c="-7.25")
    b.part(K.MCP9808, I2C, temp_c="-10.5")
    b.part(K.SHT31, I2C, temp_c="30", humidity="40")
    b.part(K.CAP1188, {**I2C, "ALERT": "ALERT"}, touched="1,3")
    b.part(K.DS3231, I2C, start="2028-02-28 23:59:59", temp_c="19.25")
    b.part(K.PCF8563, I2C, start="2027-12-31 23:59:59")
    b.part(K.EEPROM_24C256, {**I2C, "WP": "GND"})
    b.part(K.MCP23017, {**I2C, "GPA0": "GA0", "GPA1": "GA1", "GPB0": "GA0", "GPB7": "GA1"})
    b.part(K.PCF8574, {**I2C, "P0": "GND"})
    r["pwm"] = b.part(K.PCA9685, {**I2C, "OE": "GND", "LED0": "SERVO", "LED1": "LED"}, address="0x42")
    r["oled"] = b.part(K.OLED_128X64, I2C)
    return b, r


@live
def test_twenty_parts_on_one_i2c_bus():
    b, r = i2c_board()
    with b.session(only_connected=True) as s:
        text = run_until(s, r["mcu"], b"done", 0.2)
        got = lines_of(text)
        assert got["found"] == "20" and "missing" not in got
        v = 3.3
        ads = [int(x) for x in got["ads"].split()]
        assert ads == pytest.approx([v / 2 / 4.096 * 32768, v * 2560 / 4096 / 4.096 * 32768, v * 2560 / 10120 / 4.096 * 32768], abs=8)
        current = v / (33 + 0.1 + 0.002)
        shunt, bus, amps, watts = (int(x) for x in got["ina219"].split())
        assert (shunt, bus, amps, watts) == pytest.approx((current * 0.1 / 10e-6, 33 * current / 4e-3, current / 1e-4, 33 * current ** 2 / 2e-3), abs=1.5)
        assert [int(x) for x in got["ina260"].split()[:3]] == pytest.approx([current / 1.25e-3, 33 * current / 1.25e-3, 33 * current ** 2 / 10e-3], abs=1)
        assert [int(x) for x in got["pac1921"].split()] == pytest.approx([1023 * v / 32, 1023 * current * 0.1 / 0.1], abs=1.5)
        rows = [line.split() for line in text.splitlines() if line.startswith("bosch")]
        for row, (address, chip, t, p, h) in zip(rows, (("76", "60", 21.5, 98760, 62), ("77", "58", -12.3, 70110, 0)), strict=True):
            assert row[1] == address and row[3] == chip                          # with the integer formulas of the data sheet
            assert int(row[5]) / 100 == pytest.approx(t, abs=0.011) and int(row[7]) == pytest.approx(p, abs=5)
            assert int(row[9]) / 1024 == pytest.approx(h, abs=0.02)
        assert got["lm75"] == "-58" and got["mcp9808"] == "3F58 id 0054"
        assert got["sht31"] == f"early 0 t {round(75 / 175 * 65535)} h {round(0.4 * 65535)} crc 8D 93"
        assert got["cap1188"] == "05 pin 1"
        assert "ds3231 2028-02-28 23:59:59 day 2" in text and "ds3231 t 77" in text
        assert got["pcf8563"] == "2027-12-31 23:59:59 day 5"
        assert "eeprom VSM polls" in text and "eeprom Py" in text               # a write wraps within its page
        assert int(text.split("polls ")[1].split()[0]) == pytest.approx(5e-3 / 128e-6, rel=0.1)
        assert got["mcp23017"] == "A5 7F" and got["pcf8574"] == "0E"
        assert (volts(s, r["dac"], "VOUTA"), volts(s, r["dac"], "VOUTB")) == pytest.approx((v / 4, 2.048), abs=2e-3)
        kind, image = s.devices[r["oled"]].display()
        assert kind == "oled" and image[:128] == b"\xFF" * 128 and image[128:137] == b"\x18" + bytes(7) + b"\x18" and image[-128:] == b"\x80" * 128
        assert messages(s) == {}


@live
def test_the_same_i2c_bus_with_every_waveform():
    """Edge by edge through ngspice, the firmware reads the same as with whole bytes."""
    b, r = i2c_board()
    texts = []
    for fast in (True, False):
        with b.session(only_connected=fast) as s:
            texts.append(run_until(s, r["mcu"], b"pac1921", 0.1, 1e-3).split("pac1921")[0])
            assert any(net.unseen for net in s.board.nets) == fast
    assert texts[0] == texts[1] and "found 20" in texts[0]


# --------------------------------------------------------------------- ATmega328P: SPI, SD, CAN
def spi_board() -> tuple[Bench, dict[str, str]]:
    b, r = Bench(), {}
    b.supply(3.3)
    selects = {f"PD{2 + i}": f"S{i}" for i in range(6)} | {f"PC{i}": f"S{6 + i}" for i in range(4)}
    r["mcu"] = b.part(K.ATMEGA328P, {**POWER, **selects, "PB5": "SCK", "PB3": "MOSI", "PB4": "MISO", "PB0": "INT"}, firmware="spi_board.hex")
    adc = {**POWER, "VREF": "VCC", "CLK": "SCK", "DIN": "MOSI", "DOUT": "MISO"}
    b.part(K.MCP3008, {**adc, "CS": "S0", "CH0": "QA", "CH1": "QB", "CH7": "VCC"})
    b.part(K.MCP3208, {**adc, "CS": "S1", "CH0": "QA", "CH5": "POT", "CH7": "GND"})
    b.resistor("VCC", "REF", "10k")
    b.resistor("REF", "GND", "10k")
    b.part(K.MCP4922, {**POWER, "CS": "S2", "SCK": "SCK", "SDI": "MOSI", "LDAC": "GND", "VREF": "REF", "VOUTA": "QA", "VOUTB": "QB"})
    r["dds"] = b.part(K.AD9833, {**POWER, "FSYNC": "S3", "SCLK": "SCK", "SDATA": "MOSI", "VOUT": "WAVE"})
    b.part(K.MCP41010, {**POWER, "CS": "S4", "SCK": "SCK", "SI": "MOSI", "A": "VCC", "W": "POT", "B": "GND"})
    b.part(K.MAX31855, {**POWER, "CS": "S5", "SCK": "SCK", "SO": "MISO"}, thermocouple_c="-40.5", internal_c="21.25")
    memory = {**POWER, "CLK": "SCK", "DI": "MOSI", "DO": "MISO"}
    r["flash"] = b.part(K.W25Q32, {**memory, "CS": "S6"})
    r["card"] = b.part(K.SD_CARD, {**memory, "CS": "S7"})
    can = {**POWER, "SCK": "SCK", "SI": "MOSI", "SO": "MISO", "CANH": "CANH", "CANL": "CANL"}
    r["can1"] = b.part(K.MCP2515, {**can, "CS": "S8"})
    r["can2"] = b.part(K.MCP2515, {**can, "CS": "S9", "INT": "INT"})
    b.resistor("CANH", "CANL", "60")
    return b, r


@live
def test_ten_parts_on_one_spi_bus():
    b, r = spi_board()
    with b.session(only_connected=True) as s:
        text = run_until(s, r["mcu"], b"done", 0.4)
        got = lines_of(text)
        a, c = 1.65 * 1000 / 4096, 1.65 * 2 * 1500 / 4096                        # the outputs of the MCP4922
        assert [int(x) for x in got["adc10"].split()] == pytest.approx([a / 3.3 * 1024, c / 3.3 * 1024, 1023], abs=1)
        assert [int(x) for x in got["adc12"].split()] == pytest.approx([a / 3.3 * 4096, 4096 * 7552 / 10104, 0], abs=2)
        assert got["max31855"] == f"{round(-40.5 / 0.25)} {round(21.25 / 0.0625)} 0"
        assert "flash id EF4016" in text and "flash A0 A1 FF  A2 A3 FF" in text     # programming wraps within the page
        assert "sd 0 ocr C0" in text and "sd read 0 55AA FAT16" in text and "sd write 0 read 0 wrong 0" in text
        assert "can 1 1 int 1" in text and "can filtered, int 1" in text            # the acceptance filter works
        line = next(line for line in text.splitlines() if line.startswith("can id"))
        assert line.startswith("can id 123 count 8 hello AA after ") and line.endswith("int 1")
        assert 222 <= int(line.split()[-4]) < 270                                   # 111 bits at 500 kbit/s and the SPI transfer
        s.advance(1e-3)
        s.samples()
        s.advance(3e-3)
        t, v, _ = s.samples()
        wave = v[s.ext.pin_to_node[f"{r['dds']}.VOUT"]]
        rising = [t0 + (0.344 - x) / (y - x) * (t1 - t0) for t0, t1, x, y in zip(t, t[1:], wave, wave[1:]) if x < 0.344 <= y]
        assert 1 / np.diff(rising).mean() == pytest.approx(10737 * 25e6 / 2 ** 28, rel=1e-4)
        assert (wave.min(), wave.max()) == pytest.approx((0.038, 0.650), abs=2e-3)
        assert messages(s) == {}


@live
def test_the_same_spi_bus_with_every_waveform():
    b, r = spi_board()
    with b.session() as s:
        text = run_until(s, r["mcu"], b"flash id EF4016", 0.02, 1e-3)
        assert "adc10 125 375 1023" in text and "max31855 -162 340 0" in text and "flash id EF4016" in text


# -------------------------------------------------------------- ATmega328P: protocols of their own
@live
@pytest.mark.parametrize("fast", [True, False])
def test_one_wire_dht_ultrasonic_load_cell_displays_clock_and_gps(fast):
    b, r = Bench(), {}
    b.supply(5)
    r["mcu"] = b.part(K.ATMEGA328P, {
        **POWER, "PD0": "GPS", "PD2": "OW", "PD3": "DHT", "PD4": "TRIG", "PD5": "ECHO", "PD6": "HCK", "PD7": "HDT", "PC0": "TCK",
        "PC1": "TIO", "PB0": "E", "PB2": "RW", "PC2": "RS", "PB4": "D4", "PB6": "D5", "PB7": "D6", "PC3": "D7", "PB1": "CS", "PB5": "SCK",
        "PB3": "MOSI", "PC4": "SDA", "PC5": "SCL"}, firmware="misc_board.hex")
    for net in ("OW", "DHT", "SDA", "SCL", "TCK"):
        b.resistor(net, "VCC", "4.7k")
    b.part(K.DS18B20, {**POWER, "DQ": "OW"}, temp_c="-10.25", serial="A1B2C3D4E5F6")
    b.part(K.DS18B20, {**POWER, "DQ": "OW"}, temp_c="85.5", serial="A0B2C3D4E5F6")
    b.part(K.DHT22, {**POWER, "DATA": "DHT"}, temp_c="23.4", humidity="56.7")
    b.part(K.HC_SR04, {**POWER, "TRIG": "TRIG", "ECHO": "ECHO"}, distance_cm="50")
    for a, c, value in (("VCC", "AP", "1k"), ("AP", "GND", "1.002k"), ("VCC", "AN", "1k"), ("AN", "GND", "1k")):
        b.resistor(a, c, value)
    b.part(K.HX711, {**POWER, "DT": "HDT", "SCK": "HCK", "A+": "AP", "A-": "AN", "B+": "AN", "B-": "AP"}, rate="80")
    r["tm"] = b.part(K.TM1637, {**POWER, "CLK": "TCK", "DIO": "TIO"})
    r["lcd"] = b.part(K.HD44780, {**POWER, "RS": "RS", "RW": "RW", "E": "E", "D4": "D4", "D5": "D5", "D6": "D6", "D7": "D7"}, size="20x2")
    r["max"] = b.part(K.MAX7219, {**POWER, "DIN": "MOSI", "CS": "CS", "CLK": "SCK"})
    b.part(K.DS1307, I2C)
    b.part(K.GPS, {**POWER, "TXD": "GPS"}, baud="115200", start="2027-06-30 08:15:00")
    with b.session(only_connected=fast) as s:
        text = run_until(s, r["mcu"], b"ds1307 28-01-01 52:00:00", 3.5, 10e-3)
        assert f"ds18b20 A0..9B t {round(85.5 * 16)} crc 0" in text and f"ds18b20 A1..AC t {round(-10.25 * 16)} crc 0" in text
        assert "dht 0 h 567 t 234" in text
        assert int(text.split("echo ")[1].split()[0]) == pytest.approx(2 * 0.5 / 343 * 1e6, abs=2)
        bridge = 5 * (1.002 / 2.002 - 0.5)
        codes = [int(x) for x in text.split("hx711 ")[1].split()[:3]]
        assert codes == pytest.approx([bridge / (2.5 / 128) * 2 ** 23, -bridge / (2.5 / 32) * 2 ** 23, bridge / (2.5 / 128) * 2 ** 23], rel=1e-3)
        assert "tm1637 acknowledged 7" in text
        assert s.devices[r["tm"]].display() == ("digits", b"\x06\x5B\xCF\x66", 0.5)
        kind, rows, patterns, cursor = s.devices[r["lcd"]].display()
        assert rows == [b"PyVSM HD44780\x00      ", b"   4-bit, busy flag "] and patterns[:4] == b"\x1F\x0F\x07\x03" and cursor == -1
        # Digits 1 to 4 are decoded, 5 to 8 raw with their point; the first digit is on the right.
        assert s.devices[r["max"]].display()[1][4:] == b"\x66\x4F\x5B\x06" and all(s.devices[r["max"]].display()[1][k] & 0x80 for k in range(4))
        assert "ds1307 ram 10 CA FE" in text
        assert "gps $GPGGA,081501.00,5213.2900,N,00653.6220,E,1,08,0.9,42.0,M,0.0,M,,*6E" in text and "gps $GPRMC,081501.00,A," in text
        assert "ds1307 27-12-31 71:59:59" in text and "ds1307 28-01-01 52:00:00" in text     # 11:59:59 PM, then 12:00:00 AM
        assert messages(s) == {}


@live
def test_dmx_receiver_decodes_the_line():
    b = Bench()
    b.supply(5)
    b.part(K.ATMEGA328P, {**POWER, "PD1": "DMX"}, firmware="dmx_board.hex")
    dmx = b.part(K.DMX512, {**POWER, "RXD": "DMX"}, first="17")
    with b.session(only_connected=True) as s:
        s.advance(5e-3)
        assert s.devices[dmx].display() == ("bars", bytes(1 + 10 * n for n in range(17, 25)), 17)
        assert s.devices[dmx].model.slots[25] == 0


# ------------------------------------------------------------------------ the other controllers
def small_board(mcu: K, nets: dict, firmware: str, buses: str) -> tuple[Bench, str, str]:
    b = Bench()
    b.supply(3.3)
    ref, dac = b.part(mcu, nets, firmware=firmware), ""
    if "i2c" in buses:
        b.resistor("SCL", "VCC", "2.2k")
        b.resistor("SDA", "VCC", "2.2k")
        b.part(K.LM75, I2C, address="0x49", temp_c="19.5")
        b.part(K.DS3231, I2C, start="2029-10-05 17:20:30")
    if "spi" in buses:
        b.part(K.W25Q32, {**POWER, "CS": "CS", "CLK": "SCK", "DI": "MOSI", "DO": "MISO"})
        dac = b.part(K.MCP4922, {**POWER, "CS": "CSD", "SCK": "SCK", "SDI": "MOSI", "LDAC": "GND", "VREF": "VCC", "VOUTA": "OUT"})
    return b, ref, dac


@live
@pytest.mark.parametrize("fast", [True, False])
def test_stm32_i2c1_and_spi1(fast):
    b, mcu, dac = small_board(K.STM32F407, {"VDD": "VCC", "VSS": "GND", "PB6": "SCL", "PB7": "SDA", "PA5": "SCK", "PA6": "MISO", "PA7": "MOSI",
                                            "PA3": "CS", "PA4": "CSD"}, "arm_board.elf", "i2c spi")
    with b.session(only_connected=fast) as s:
        got = lines_of(run_until(s, mcu, b"done", 0.02, 1e-3))
        assert got["absent"] == "0" and got["lm75"] == "13 80" and got["limit"] == "12 80" and got["config"] == "00"
        assert got["ds3231"] == "30 20 17 06 05 10 29" and got["date"] == "05 10 29"
        assert got["flash"] == "EF 40 16" and got["interrupts"] == "1"
        assert volts(s, dac, "VOUTA") == pytest.approx(1.65, abs=1e-3) and messages(s) == {}


@live
@pytest.mark.parametrize("fast", [True, False])
def test_msp430_usci_b0_as_i2c(fast):
    b, mcu, _ = small_board(K.MSP430G2553, {**POWER, "P1_6": "SCL", "P1_7": "SDA"}, "msp_board_i2c.elf", "i2c")
    with b.session(only_connected=fast) as s:
        got = {name: rest.strip() for name, rest in lines_of(run_until(s, mcu, b"done", 0.2)).items()}
        assert got == {"absent": "00", "lm75": "13 80", "limit": "12 80", "config": "00", "ds3231": "30 20 17 06 05 10 29", "done": ""}


@live
@pytest.mark.parametrize("fast", [True, False])
def test_msp430_usci_b0_as_spi(fast):
    b, mcu, dac = small_board(K.MSP430G2553, {**POWER, "P1_5": "SCK", "P1_6": "MISO", "P1_7": "MOSI", "P2_0": "CS", "P2_1": "CSD"}, "msp_board_spi.elf", "spi")
    with b.session(only_connected=fast) as s:
        assert "flash EF 40 16" in run_until(s, mcu, b"done", 0.1)
        s.advance(1e-3)
        assert volts(s, dac, "VOUTA") == pytest.approx(1.65, abs=1e-3)


def intel_hex(code: bytes) -> str:
    rows = []
    for at in range(0, len(code), 16):
        row = bytes((len(code[at:at + 16]), at >> 8, at & 0xFF, 0)) + code[at:at + 16]
        rows.append(f":{row.hex().upper()}{-sum(row) & 0xFF:02X}")
    return "\n".join([*rows, ":00000001FF"]) + "\n"


@live
@pytest.mark.parametrize("fast", [True, False])
def test_8051_moves_every_bit_by_software(tmp_path, fast):
    """P1.0 SCL, P1.1 SDA: write 0x3C to a PCF8574 and read its pins back into RAM."""
    def out(pin, level):
        return [0xD2 if level else 0xC2, 0x90 + pin]                    # SETB / CLR

    def bit(level):
        return [*out(1, level), *out(0, 1), *out(0, 0)]

    def byte(value):                                                    # the acknowledge goes through C into A
        return sum((bit(value >> k & 1) for k in range(7, -1, -1)), []) + [*out(1, 1), *out(0, 1), 0xA2, 0x91, 0x33, *out(0, 0)]

    start, stop = [*out(1, 1), *out(0, 1), *out(1, 0), *out(0, 0)], [*out(1, 0), *out(0, 1), *out(1, 1)]
    read = sum(([*out(1, 1), *out(0, 1), 0xA2, 0x91, 0x33, *out(0, 0)] for _ in range(8)), [])          # MOV C,P1.1; RLC A
    code = bytes([*start, *byte(0x4E), *byte(0x3C), *stop, 0xF5, 0x30, *start, *byte(0x4F), *read, 0xF5, 0x31, *bit(1), *stop, 0x80, 0xFE])
    path = tmp_path / "a.hex"
    path.write_text(intel_hex(code))
    b = Bench()
    b.supply(5)
    mcu = b.part(K.AT89C51, {**POWER, "P1_0": "SCL", "P1_1": "SDA"}, firmware=str(path))
    b.resistor("SDA", "VCC", "4.7k")
    port = b.part(K.PCF8574, {**I2C, "P2": "GND", "P7": "VCC"}, address="0x27")
    with b.session(only_connected=fast) as s:
        s.advance(2e-3)
        ram = s.cores[mcu].cpu.iram
        assert ram[0x30] & 3 == 0                                       # address and data acknowledged
        assert ram[0x31] == 0x3C & ~4 | 0x80 & 0x3C and s.devices[port].model.latch == 0x3C
        assert volts(s, port, "P3") > 4 and volts(s, port, "P0") < 0.1


@live
@pytest.mark.parametrize("fast", [False, True])
def test_all_ports_of_an_at89s52_and_its_reset_pin(fast, tmp_path):
    # Timer 2 toggles P2.7 every 200 cycles in its interrupt; P0 = 0xFE is open drain, only P0.1 has a pull-up.
    rom = bytearray(0x60)
    rom[0:2] = bytes([0x80, 0x3E])
    rom[0x2B:0x30] = bytes([0xC2, 0xCF, 0xB2, 0xA7, 0x32])
    main = [0x75, 0x80, 0xFE, 0x75, 0xCA, 0x38, 0x75, 0xCB, 0xFF, 0x75, 0xCD, 0xFF, 0x75, 0xA8, 0xA0, 0xD2, 0xCA, 0x80, 0xFE]
    rom[0x40:0x40 + len(main)] = bytes(main)
    path = tmp_path / "a.hex"
    path.write_text(intel_hex(bytes(rom)))
    b = Bench()
    b.supply(5)
    pins = {**POWER, "P2_7": "OUT", "P0_0": "LOW", "P0_1": "PULLED", "P0_2": "OPEN"}
    run, held = (b.part(K.AT89S52, {**pins, **more}, firmware=str(path)) for more in
                 ({}, {"RST": "VCC", "P2_7": "OUT2", "P0_0": "LOW2", "P0_1": "PULLED2", "P0_2": "OPEN2"}))
    for net in ("LOW", "PULLED", "LOW2"):
        b.resistor(net, "VCC", "10k")
    b.resistor("OPEN", "GND", "10k")
    with b.session(only_connected=fast) as s:
        s.advance(5e-3)
        assert volts(s, run, "P0_0") < 0.2 and volts(s, run, "P0_1") > 4.8 and volts(s, run, "P0_2") < 0.2
        assert s.cores[run].cpu.cycles >= 4990 and s.cores[run].cpu.sfr[0xA0 - 0x80] in (0x7F, 0xFF)
        assert s.cores[held].cpu.pc == 0 and volts(s, held, "P2_7") > 4.5 and volts(s, held, "P0_0") > 4.5
        seen = set()
        for _ in range(8):
            s.advance(1.1e-4)
            seen.add(volts(s, run, "P2_7") > 2.5)
        assert seen == {True, False}

# ------------------------------------------------------------- the electrical side of a digital part
def scanner(**parts) -> tuple[Bench, str]:
    b = Bench()
    b.supply(3.3)
    return b, b.part(K.STM32F407, {"VDD": "VCC", "VSS": "GND", "PB6": "SCL", "PB7": "SDA"}, firmware="arm_board.elf")


@live
def test_a_bus_without_pull_up_says_so_and_recovers():
    b, mcu = scanner()
    r1 = b.resistor("SCL", "VCC", "2.2k")
    b.part(K.LM75, I2C, address="0x49", temp_c="19.5")
    b.part(K.DS3231, I2C)
    with b.session(only_connected=True) as s:
        s.advance(5e-3)
        assert any("pull-up" in text for text in messages(s)[mcu]) and b"lm75" not in s.cores[mcu].uart_out
        b.resistor("SDA", "VCC", "2.2k")
        s.update(b.circuit)
        assert "lm75 13 80" in run_until(s, mcu, b"config", 0.02, 1e-3) and mcu not in messages(s)
    assert r1


@live
def test_a_sensor_changes_while_it_runs_and_loses_its_supply():
    b = Bench()
    b.supply(3.3, "V1")
    supply = b.supply(3.3)
    sensor = b.part(K.LM75, {**I2C, "OS": "OS"}, temp_c="25")
    b.resistor("OS", "V1", "10k")
    clock = b.part(K.DS1307, {**I2C, "SQW": "SQW"})
    b.resistor("SQW", "V1", "10k")
    with b.session() as s:
        s.advance(1e-3)
        assert volts(s, sensor, "OS") > 3.2 and "at least 4.5 V" in messages(s)[clock][0]
        b.circuit.set_param(sensor, "temp_c", "81")
        assert s.update(b.circuit) is False                             # no new analysis
        s.advance(2e-3)
        assert volts(s, sensor, "OS") < 0.1                             # the thermostat output pulls low above 80 C
        b.circuit.set_param(sensor, "temp_c", "77")
        s.update(b.circuit)
        s.advance(2e-3)
        assert volts(s, sensor, "OS") < 0.1                             # hysteresis down to 75 C
        b.circuit.set_param(supply, "dc", "0")
        s.update(b.circuit)
        s.advance(3e-3)
        assert volts(s, sensor, "OS") > 3.2 and s.devices[sensor].states["OS"] == FLOATING
        b.circuit.set_param(supply, "dc", "9")
        s.update(b.circuit)
        s.advance(3e-3)
        assert "takes 5.5 V at most" in messages(s)[sensor][0]


@live
def test_a_probe_on_a_hidden_bus_shows_its_waveform_and_the_firmware_goes_on():
    b, r = i2c_board()
    with b.session(only_connected=True) as s:
        run_until(s, r["mcu"], b"found", 0.1, 1e-3)
        node = s.ext.pin_to_node[f"{r['mcu']}.PC5"]
        assert node not in s.samples()[1] and s.voltages()[node] in (pytest.approx(3.3, abs=0.02), pytest.approx(0.15, abs=0.16))
        b.circuit.add_probe(b.circuit.components[r["mcu"]].world_pins()["PC5"], "SCL")
        assert s.update(b.circuit) is True
        text = run_until(s, r["mcu"], b"lm75", 0.05, 1e-3)
        t, v, _ = s.samples()
        scl = v[s.ext.pin_to_node[f"{r['mcu']}.PC5"]]
        rising = [a for a, x, y in zip(t, scl, scl[1:]) if x < 1.65 <= y]
        assert np.median(np.diff(rising)) == pytest.approx(2.5e-6, rel=0.01)        # 400 kHz
        assert "bosch 76 id 60 t 2150" in text and "missing" not in text


@live
def test_a_net_condition_stops_within_a_transfer_and_the_transfer_goes_on():
    b, mcu, _ = small_board(K.STM32F407, {"VDD": "VCC", "VSS": "GND", "PB6": "SCL", "PB7": "SDA"}, "arm_board.elf", "i2c")
    b.part(K.W25Q32, POWER)
    with b.session(only_connected=True) as s:
        s.set_breakpoints([], [("U1.PB7", "falling", 3.3, "SDA")])
        stops = 0
        for _ in range(12):
            s.advance(5e-3)
            assert s.halt and s.halt["reason"] == "net" and volts(s, mcu, "PB7") < 1.05
            stops += 1
        s.set_breakpoints([], [])
        text = run_until(s, mcu, b"date", 0.05, 1e-3)
        assert "lm75 13 80" in text and "limit 12 80" in text and "ds3231 30 20 17" in text and stops == 12


@live
def test_pwm_driver_edges_have_their_exact_times():
    b, r = i2c_board()
    for pin in ("LED0", "LED1"):
        b.circuit.add_probe(b.circuit.components[r["pwm"]].world_pins()[pin], pin)
    with b.session(only_connected=True) as s:
        run_until(s, r["mcu"], b"done", 0.2)
        s.samples()
        s.advance(45e-3)
        t, v, _ = s.samples()
        period = 4096 * 122 / 25e6
        for pin, width in (("LED0", 307 / 4096), ("LED1", 2048 / 4096)):
            wave = v[s.ext.pin_to_node[f"{r['pwm']}.{pin}"]] > 1.65
            edges = [(b_, x) for b_, x, y in zip(t[1:], wave, wave[1:]) if x != y]
            up = next(k for k, (_, before) in enumerate(edges) if not before)
            assert edges[up + 1][0] - edges[up][0] == pytest.approx(width * period, abs=2e-7)
            assert edges[up + 2][0] - edges[up][0] == pytest.approx(period, abs=2e-7)


@live
@pytest.mark.parametrize("mode2, disabled, off", [(0x04, LOW, LOW), (0x14, LOW, HIGH), (0x05, HIGH, LOW), (0x01, FLOATING, LOW),
                                                  (0x06, FLOATING, LOW), (0x10, LOW, FLOATING)])
def test_pwm_driver_disabled_by_oe(mode2, disabled, off):
    """OUTNE decides on a disabled output, INVRT only on an enabled one."""
    b = Bench()
    b.supply(5)
    refs = [b.part(K.PCA9685, {**POWER, "OE": net}) for net in ("VCC", "GND")]
    with b.session() as s:
        s.advance(1e-3)
        for ref, state in zip(refs, (disabled, off)):
            s.devices[ref].model.regs[1] = mode2
            s.devices[ref].update(s.time)
            assert s.devices[ref].states["LED0"] == state


@live
def test_eeprom_write_protection_follows_the_pin(tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).write_bytes(name.encode())
    b = Bench()
    supply = b.supply(3.3)
    protect = b.supply(3.3, "WP")
    ref = b.part(K.EEPROM_24C256, {**I2C, "WP": "WP"}, image=str(tmp_path / "a"))
    with b.session() as s:
        s.advance(1e-3)
        part = s.devices[ref]
        assert part.model.protected and part.model.mem[0] == ord("a")
        b.circuit.set_param(ref, "image", str(tmp_path / "b"))          # a new chip in the same socket
        s.update(b.circuit)
        assert part.model.protected and part.model.mem[0] == ord("b")
        for volts_, wp in (("0", "0"), ("3.3", "0")):                   # WP goes low while the supply is off
            b.circuit.set_param(supply, "dc", volts_)
            b.circuit.set_param(protect, "dc", wp)
            s.update(b.circuit)
            s.advance(2e-3)
        assert part.powered and not part.model.protected


@live
def test_load_cell_amplifier_converts_at_its_rate_after_a_short_power_down():
    b = Bench()
    b.supply(5)
    ref = b.part(K.HX711, {**POWER, "SCK": "SCK", "DT": "DT"}, rate="10")
    with b.session() as s:
        s.advance(1e-3)
        part, board, begin = s.devices[ref], s.board, s.time + 100e-6
        conversions, read = [], part.model.read_raw
        part.model.read_raw = lambda *a: conversions.append(1) or read(*a)
        part.hear("SCK", True, s.time)
        board.run(begin)
        part.hear("SCK", False, begin)
        board.run(begin + 0.3995)
        assert not conversions                                          # 400 ms to settle, counted from the wake-up
        board.run(begin + 1.45)
        assert len(conversions) == 11


@live
def test_devices_work_without_a_controller():
    b = Bench()
    b.supply(5)
    gps = b.part(K.GPS, {**POWER, "TXD": "LINE"}, start="2027-06-30 08:15:00")
    clock = b.part(K.DS1307, {**POWER, "SQW": "SQW"})
    source = b.part(K.V_SOURCE, {"+": "TRIG", "-": "GND"}, waveform="PULSE", low="0", high="5", rise="1u", fall="1u", width="20u", period="50m")
    sonar = b.part(K.HC_SR04, {**POWER, "TRIG": "TRIG", "ECHO": "ECHO"}, distance_cm="34.3")
    with b.session() as s:
        from pyvsm.live.uart import UartDecoder
        decoder, text = UartDecoder(9600, 2.5), b""
        pulses = []
        for _ in range(130):
            s.advance(10e-3)
            t, v, _ = s.samples()
            text += decoder.feed(t, v[s.ext.pin_to_node[f"{gps}.TXD"]])
            echo = v[s.ext.pin_to_node[f"{sonar}.ECHO"]] > 2.5
            pulses += [a for a, x, y in zip(t[1:], echo, echo[1:]) if x != y]
        assert text.startswith(b"$GPGGA,081501.00,5213.2900,N,") and text.count(b"\r\n") == 2
        assert np.diff(pulses[:2])[0] == pytest.approx(2e-3, abs=1e-6)
        assert clock and source


@live
def test_two_can_nodes_need_the_same_bit_rate():
    """The first node of the SPI board alone: nobody acknowledges, and the part says so."""
    b, r = spi_board()
    b.circuit.set_param(r["can2"], "osc_hz", "8e6")
    with b.session(only_connected=True) as s:
        run_until(s, r["mcu"], b"can 1 1", 0.3)
        s.advance(5e-3)
        assert messages(s)[r["can1"]] == ["no other node acknowledges the frames; the bit rates differ"]
        b.circuit.set_param(r["can2"], "osc_hz", "16e6")
        s.update(b.circuit)
        assert "can id 123" in run_until(s, r["mcu"], b"done", 0.1) and r["can1"] not in messages(s)


@live
def test_an_external_simulator_is_no_partner_for_a_bus():
    """simavr and gpsim exchange levels every few milliseconds: the user hears why nothing answers."""
    b, r = i2c_board()
    b.circuit.set_param(r["mcu"], "core", "simavr")
    with b.session(only_connected=True) as s:                           # nothing starts before the first step
        note = messages(s)[r["mcu"]][0]
        assert "need a built-in core, not libsimavr" in note and note.startswith("U2, U3, ")


@live
def test_a_missing_image_file_is_named():
    b = Bench()
    b.supply(3.3)
    b.part(K.W25Q32, POWER, image="nowhere.bin")
    with pytest.raises(Exception, match="nowhere.bin"):
        b.session()


def test_small_24cxx_take_their_block_from_the_device_address():
    """24C08 data sheet: 1024 bytes in pages of 16, one address byte, A8 and A9 in the device address."""
    from pyvsm.catalog import EEPROM24C256
    from pyvsm.model.parts import EEPROM_SIZES

    model = EEPROM24C256(*EEPROM_SIZES["24C08"])
    model.block = 2
    model.i2c_write(bytes([0x0E, 1, 2, 3]))                 # from 0x20E: the third byte wraps to the start of the page
    assert model.mem[0x20E:0x210] == b"\x01\x02" and model.mem[0x200] == 3
    model.i2c_write(bytes([0x0E]))
    assert model.i2c_read(2) == b"\x01\x02"


def test_24cxx_answers_the_addresses_of_its_blocks():
    from pyvsm.live.devices import make_device
    from pyvsm.model import ComponentKind, create_component

    for chip, answers in (("24C02", [0x50]), ("24C04", [0x50, 0x51]), ("24C16", list(range(0x50, 0x58))), ("24C256", [0x50])):
        device = make_device(create_component(ComponentKind.EEPROM_24C256, "U1", (0, 0), params={"chip": chip}))
        assert [a for a in range(0x40, 0x60) if device.addressed(a)] == answers, chip
