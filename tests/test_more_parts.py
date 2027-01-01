"""Displays, memories, expanders, sensors and controls of `live/more_devices.py` with real firmware (`fixtures/parts`)."""
import numpy as np
import pytest

from board import Bench, run_until
from pyvsm.catalog import DS1302, ILI9341, MCP23S17, MPU6050, PCF8591, PCD8544, SPIEEPROM, ST7735, TMP102, WS2812
from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.model import ComponentKind as K

POWER = {"VCC": "VCC", "GND": "GND"}
I2C = {**POWER, "SCL": "SCL", "SDA": "SDA"}
live = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")


def lines_of(text: str) -> dict[str, str]:
    return {word: rest for word, _, rest in (line.partition(" ") for line in text.splitlines())}


def volts(session, ref: str, pin: str) -> float:
    return session.voltages()[session.ext.pin_to_node[f"{ref}.{pin}"]]


def glass(session, ref: str) -> np.ndarray:
    kind, width, height, rgb = session.devices[ref].display()
    assert kind == "pixels"
    return np.frombuffer(rgb, np.uint8).reshape(height, width, 3)


def places(picture: np.ndarray, colour) -> tuple | None:
    """(left, top, width, height) of all dots of one colour, which have to fill that rectangle."""
    hit = np.argwhere((picture == np.array(colour, np.uint8)).all(axis=2))
    if not len(hit):
        return None
    (top, left), (bottom, right) = hit.min(0), hit.max(0)
    assert len(hit) == (bottom - top + 1) * (right - left + 1)
    return int(left), int(top), int(right - left + 1), int(bottom - top + 1)


# ------------------------------------------------------------------------- with firmware
def bus_board() -> tuple[Bench, dict[str, str]]:
    b, r = Bench(), {}
    b.supply(3.3)
    r["mcu"] = b.part(K.ATMEGA328P, {**POWER, "PC5": "SCL", "PC4": "SDA", "PB3": "MOSI", "PB4": "MISO", "PB5": "SCK", "PC0": "DC", "PC1": "RST",
                                     "PC2": "IMU", "PC3": "EXP", **{f"PD{n}": f"CS{n}" for n in range(2, 8)}}, firmware="more_board.hex")
    for net in ("SCL", "SDA"):
        b.resistor(net, "VCC", "2.2k")
    spi = {**POWER, "SCK": "SCK", "SI": "MOSI", "SO": "MISO"}
    r["s17"] = b.part(K.MCP23S17, {**spi, "CS": "CS2", "GPB3": "GND"}, hardware_address="3")
    b.part(K.EEPROM_25LC, {**spi, "CS": "CS3"})
    b.part(K.SRAM_23LC1024, {**spi, "CS": "CS4"})
    r["nokia"] = b.part(K.PCD8544, {**POWER, "RST": "RST", "CE": "CS5", "DC": "DC", "DIN": "MOSI", "CLK": "SCK"})
    r["st"] = b.part(K.ST7735, {**POWER, "RST": "RST", "CS": "CS6", "DC": "DC", "SDA": "MOSI", "SCK": "SCK"})
    r["ili"] = b.part(K.ILI9341, {**POWER, "RST": "RST", "CS": "CS7", "DC": "DC", "SDI": "MOSI", "SCK": "SCK", "SDO": "MISO"})
    b.part(K.MCP23008, {**I2C, "INT": "EXP", "GP0": "JOIN", "GP4": "JOIN"}, address="0x21")
    b.part(K.PCF8575, {**I2C, "P01": "GND"}, address="0x22")
    r["adc"] = b.part(K.PCF8591, {**I2C, "VREF": "VCC", "AGND": "GND", "AOUT": "A0", "AIN0": "A0", "AIN1": "VCC", "AIN2": "QUARTER", "AIN3": "HALF"}, address="0x4A")
    for net, low in (("QUARTER", "1k"), ("HALF", "3k")):
        b.resistor("VCC", net, "3k")
        b.resistor(net, "GND", low)
    b.part(K.TMP102, I2C, address="0x49", temp_c="-12.5")
    b.part(K.BH1750, I2C, lux="1000")
    b.part(K.MPU6050, {**I2C, "INT": "IMU"}, ax="0.5", ay="-0.25", az="1", gx="100", gy="-50", temp_c="30")
    return b, r


def check_text(text: str) -> None:
    got = lines_of(text)
    assert got["s17"] == "FF 00" and got["s17port"] == "F7"
    status, _, polls, rest = got["25lc"].split(" ", 1)[0], None, int(got["25lc"].split()[3]), got["25lc"].split()[4:]
    assert status == "02" and got["25lc"].split()[1] == "03" and rest == ["C2", "C3", "C0", "C1", "FF", "FF"] and polls > 300
    assert got["25lcprotect"] == "04 FF"
    assert got["23lc"] == "70 71 72 73 70 71 00 00 mode 80"
    assert got["ili"] == "9C 28 55"
    assert got["m08"] == "1 0 10 84 84 1"
    assert got["p75"] == "FC 7F FC 7F"
    assert [int(x) for x in got["p91"].split()] == pytest.approx([128, 255, 64, 128, 128], abs=1)
    assert int(got["p91diff"]) == pytest.approx(-64, abs=1)
    assert got["tmp"] == "F380 60A0" and got["tmpext"] == "F9C1"
    assert got["lux"] == "0 1200"
    assert "mpu 68 asleep 0000" in text and "mpu 2048 -1024 4096 t -2220 g 6554 -3277 0" in text
    count, state = int(got["fifo"].split()[0]), got["fifo"].split()[2]
    assert count in (30, 36, 42) and state == "0" and got["released"] == "1"


@live
def test_displays_memories_expanders_and_sensors_answer_firmware():
    b, r = bus_board()
    with b.session(only_connected=True) as s:
        check_text(run_until(s, r["mcu"], b"done", 1.0))
        assert {ref: unit.messages() for ref, unit in s.units.items() if unit.messages()} == {}
        assert [volts(s, r["s17"], f"GPA{i}") > 1.6 for i in range(8)] == [bool(0x3C >> i & 1) for i in range(8)]
        assert volts(s, r["adc"], "AOUT") == pytest.approx(0, abs=1e-3)         # switched off by the last control byte

        nokia = glass(s, r["nokia"])
        dark = (nokia == nokia.min(axis=(0, 1))).all(axis=2)
        expected = np.zeros((48, 84), bool)
        for x, bits in ((10, 0x7E), (11, 0x81), (12, 0x7E)):
            expected[16:24, x] = [bits >> k & 1 for k in range(8)]
        assert (dark == expected).all()

        st = glass(s, r["st"])
        assert places(st, (255, 0, 0)) == (10, 20, 5, 7)
        assert places(st, (0, 255, 0)) == (124, 0, 4, 10)                       # landscape: its origin is the top right corner
        assert ((st == (0, 0, 132)).all(axis=2)).sum() == 128 * 160 - 35 - 40

        ili = glass(s, r["ili"])
        assert places(ili, (255, 0, 0)) == (0, 0, 20, 10)
        assert places(ili, (0, 0, 255)) == (235, 0, 5, 30)
        assert tuple(ili[200, 100]) == (255, 130, 0)
        assert (ili.any(axis=2)).sum() == 200 + 150 + 1


@live
def test_the_same_bytes_edge_by_edge():
    """Chips that answer: with all waveforms the firmware reads the same as with whole bytes."""
    b, r = bus_board()
    with b.session(only_connected=False) as s:
        text = run_until(s, r["mcu"], b"23lc", 0.1, 1e-3, wall_s=100)
        text += run_until(s, r["mcu"], b"mode", 0.1, 1e-3, wall_s=30)
        got = lines_of(text)
        assert got["s17"] == "FF 00" and got["s17port"] == "F7" and got["25lc"].split()[4:] == ["C2", "C3", "C0", "C1", "FF", "FF"]


def hand_board() -> tuple[Bench, dict[str, str]]:
    b, r = Bench(), {}
    b.supply(5)
    r["mcu"] = b.part(K.ATMEGA328P, {**POWER, **{f"PD{n}": f"D{n - 2}" for n in range(2, 8)}, "PB0": "D6", "PB1": "D7", "PB2": "CE", "PB3": "SCLK",
                                     "PB4": "IO", "PB5": "LEDS", "PC0": "RS", "PC1": "RW", "PC2": "E", "PC3": "CS1", "PC4": "CS2", "PC5": "RST"},
                      firmware="hand_board.hex")
    r["lcd"] = b.part(K.KS0108, {**POWER, **{pin: pin for pin in ("RS", "RW", "E", "CS1", "CS2", "RST", *(f"D{i}" for i in range(8)))}})
    r["rtc"] = b.part(K.DS1302, {**POWER, "CE": "CE", "SCLK": "SCLK", "IO": "IO"}, start="2026-12-31 13:45:07")
    r["first"] = b.part(K.WS2812, {**POWER, "DIN": "LEDS", "DOUT": "CHAIN"}, count="3")
    r["second"] = b.part(K.WS2812, {**POWER, "DIN": "CHAIN"}, count="2")
    r["knob"] = b.part(K.ROTARY_ENCODER, {**POWER, "CLK": "D0", "DT": "D1", "SW": "D2"}, position="5")
    b.resistor("D2", "VCC", "10k")
    r["pir"] = b.part(K.PIR_SENSOR, {**POWER, "OUT": "D3"}, hold_s="0.05")
    r["stick"] = b.part(K.JOYSTICK, {**POWER, "VRX": "RS", "VRY": "RW"}, x="50", y="-100")
    return b, r


@live
def test_led_strip_encoder_joystick_clock_and_motion():
    b, r = hand_board()
    b.circuit.components[r["lcd"]].simulated = False        # its lines are shared with the controls of this board
    with b.session(only_connected=True) as s:
        text = run_until(s, r["mcu"], b"stick", 0.1)
        text += run_until(s, r["mcu"], b"\n", 5e-3)
        got = lines_of(text)
        assert "ds1302 2026-12-31 13:45:07 day 5" in text and "ds1302 hour B1 ram 5A" in text
        assert s.devices[r["first"]].display()[1] == bytes.fromhex("FF1000 200080 FFFFFF")
        assert s.devices[r["second"]].display()[1] == bytes.fromhex("020103 000000")
        assert [int(x) for x in got["stick"].split()] == pytest.approx([0.75 * 255, 0], abs=2)

        def change(ref, name, value, duration):
            b.circuit.set_param(r[ref], name, value)
            s.update(b.circuit)
            s.advance(duration)
            sent = bytes(s.cores[r["mcu"]].uart_out).decode()
            s.cores[r["mcu"]].uart_out.clear()
            return [line for line in sent.splitlines() if line.startswith(("position", "press", "motion"))]
        s.cores[r["mcu"]].uart_out.clear()
        assert change("knob", "position", "8", 0.2) == ["position 1", "position 2", "position 3"]
        assert change("knob", "position", "6", 0.15) == ["position 2", "position 1"]
        assert change("knob", "pressed", True, 0.01) == ["press 1"] and change("knob", "pressed", False, 0.01) == []
        assert change("pir", "motion", True, 0.1) == ["motion 1"]
        assert change("pir", "motion", False, 0.04) == [] and change("pir", "hold_s", "0.05", 0.02) == ["motion 0"]
        assert {ref: unit.messages() for ref, unit in s.units.items() if unit.messages()} == {}


@live
def test_graphic_lcd_takes_and_returns_data():
    b, r = hand_board()
    for name in ("knob", "pir", "stick"):
        b.circuit.components[r[name]].simulated = False
    with b.session(only_connected=True) as s:
        assert "lcd 20 00 0F F0" in run_until(s, r["mcu"], b"leds", 0.1)
        picture = glass(s, r["lcd"])
        dark = (picture == picture.min(axis=(0, 1))).all(axis=2)
        expected = np.zeros((64, 128), bool)
        for x, page, bits in ((62, 2, 0x0F), (63, 2, 0xF0), (0, 2, 0x81), (64, 7, 0xFF)):
            expected[8 * page:8 * page + 8, x] = [bits >> k & 1 for k in range(8)]
        assert (dark == expected).all()


# ------------------------------------------------------------------- models on their own
def send(model, command: int, *data: int) -> None:
    for dc, byte in ((False, command), *((True, d) for d in data)):
        model.dc = dc
        model.byte_in(byte)


def awake(model):
    for command in (0x11, 0x29):
        send(model, command)
    return model


@pytest.mark.parametrize("model, turns", [(ST7735, (0xC0, 0xA0, 0x00, 0x60)), (ILI9341, (0x48, 0x28, 0x88, 0xE8))])
def test_four_orientations_show_the_same_picture_turned(model, turns):
    """The MADCTL values of the usual libraries: the letter L stands upright in each orientation, never mirrored."""
    pictures = []
    for turn, madctl in enumerate(turns):
        tft = awake(model())
        send(tft, 0x36, madctl)
        send(tft, 0x3A, 0x55)
        for x, y, w, h in ((2, 1, 1, 6), (2, 6, 4, 1)):
            send(tft, 0x2A, 0, x, 0, x + w - 1)
            send(tft, 0x2B, 0, y, 0, y + h - 1)
            send(tft, 0x2C, *([0xFF] * (2 * w * h)))
        width, height = tft.GLASS
        shown = np.frombuffer(tft.image(), np.uint8).reshape(height, width, 3)[..., 0] > 0
        pictures.append(np.rot90(shown, turn))              # back, against the clock
    upright = np.zeros_like(pictures[0])
    upright[1:7, 2] = upright[6, 2:6] = True
    for turn, seen in enumerate(pictures):
        assert (seen[:10, :10] == upright[:10, :10]).all() and seen.sum() == 9, turn


def test_scrolling_inversion_colour_order_and_window_limits():
    tft = awake(ILI9341())
    send(tft, 0x36, 0x48)
    send(tft, 0x3A, 0x55)
    send(tft, 0x2A, 0, 0, 0, 239)
    for line, colour in ((0, (0xF8, 0)), (10, (0x07, 0xE0)), (20, (0, 0x1F))):
        send(tft, 0x2B, 0, line, 0, line)
        send(tft, 0x2C, *(colour * 240))

    def line(n):
        return tuple(np.frombuffer(tft.image(), np.uint8).reshape(320, 240, 3)[n, 0])
    assert (line(0), line(10), line(20)) == ((255, 0, 0), (0, 255, 0), (0, 0, 255))
    send(tft, 0x33, 0, 5, 1, 0x3B, 0, 0)                    # 5 lines stay, 315 move
    send(tft, 0x37, 0, 15)
    assert (line(0), line(10), line(0), line(315)) == ((255, 0, 0), (0, 0, 255), (255, 0, 0), (0, 255, 0))
    send(tft, 0x13)
    send(tft, 0x36, 0x40)
    assert line(0) == (0, 0, 255)                           # red and blue change places
    send(tft, 0x21)
    assert line(0) == (255, 255, 0) and line(1) == (255, 255, 255)
    send(tft, 0x2A, 0, 50, 0, 40)                           # the end before the beginning is not accepted
    assert tft._window_x == (0, 239)
    send(tft, 0x28)
    assert line(1) == (0, 0, 0)


def test_twelve_bit_pixels_and_early_commands():
    tft = ST7735()
    tft.now = 1.0
    send(tft, 0x01)
    tft.now = 1.004
    send(tft, 0x11)
    assert tft.early == 0.12
    awake(tft)
    send(tft, 0x36, 0xC0)
    send(tft, 0x3A, 0x03)
    send(tft, 0x2C, 0xF0, 0x0F, 0x0F)                       # F00 and F0F
    assert tft.image()[:6] == bytes((255, 0, 0, 255, 0, 255))


def test_a_software_reset_keeps_orientation_and_colour_format():
    """ST7735R V0.2, 9.15 Reset Table; ILI9341 V1.11, 8.2.7 and 8.2.8."""
    for model in (ST7735, ILI9341):
        tft = awake(model())
        send(tft, 0x36, 0x60), send(tft, 0x3A, 0x55), send(tft, 0x01)
        assert (tft.madctl, tft.pixels, tft.asleep, tft.on) == (0x60, 0x55, True, False)
        assert (tft._window_x, tft._window_y) == ((0, tft.ROWS - 1), (0, tft.COLUMNS - 1))
        tft.reset()
        assert (tft.madctl, tft.pixels) == (0, tft.PIXELS)


def test_offset_modules_have_their_glass_in_the_middle_of_the_memory():
    tft = awake(ST7735((2, 1)))
    send(tft, 0x36, 0xC0)
    send(tft, 0x3A, 0x05)
    send(tft, 0x2A, 0, 2, 0, 2)
    send(tft, 0x2B, 0, 1, 0, 1)
    send(tft, 0x2C, 0xFF, 0xFF)
    assert tft.image()[:3] == b"\xFF\xFF\xFF" and not any(tft.image()[3:])


def test_nokia_modes_and_vertical_addressing():
    lcd = PCD8544()
    for command in (0x21, 0xC0, 0x22, 0x0C, 0x40, 0x80 | 83):
        send(lcd, command)
    for value in range(1, 8):
        lcd.dc = True
        lcd.byte_in(value)
    assert [lcd.ram[bank * 84 + 83] for bank in range(6)] == [1, 2, 3, 4, 5, 6] and lcd.ram[0] == 7
    normal = lcd.image()
    send(lcd, 0x0D)
    inverse = lcd.image()
    send(lcd, 0x09)
    full = lcd.image()
    send(lcd, 0x08)
    assert len({normal, inverse, full, lcd.image()}) == 4 and len(set(full)) <= 3 and len(set(lcd.image())) <= 3
    send(lcd, 0x24)
    assert lcd.image() == (send(lcd, 0x0C), lcd.image())[1]                     # power-down is blank in every mode


def test_led_chain_keeps_an_unfinished_led():
    strip = WS2812(2)
    for value in (0x11, 0x22, 0x33, 0x44):
        for k in range(7, -1, -1):
            strip.bit(value >> k & 1)
    strip.show()
    assert bytes(strip.leds) == bytes((0x22, 0x11, 0x33, 0, 0, 0)) and strip.bits == 0


@pytest.mark.parametrize("size, page, width, at", [(512, 16, 1, 0x1F5), (131072, 256, 3, 0x1FFF0), (128, 16, 1, 0x7E)])
def test_eeprom_address_forms(size, page, width, at):
    chip = SPIEEPROM(size, page, width)

    def transfer(*out):
        chip.spi_open()
        got = []
        for byte in out:
            answer = 0
            for k in range(7, -1, -1):
                answer = answer << 1 | chip.spi_bit_out()
                chip.spi_bit_in(byte >> k & 1)
            got.append(answer)
        chip.spi_close()
        return got
    high = (at >> 8 & 1) << 3 if size == 512 else 0
    address = (at & 0xFFFFFF).to_bytes(3, "big")[3 - width:]
    transfer(2 | high, *address, 0xAA)
    assert set(chip.mem) == {0xFF}                          # without write enable
    transfer(6)
    transfer(2 | high, *address, 0xAA, 0xBB)
    chip.now = 1.0
    assert transfer(5, 0)[1] == 0 and chip.mem[at:at + 2] == b"\xAA\xBB"
    assert transfer(3 | high, *address, 0, 0)[-2:] == [0xAA, 0xBB]


def test_ds1302_halt_year_end_and_burst_write():
    clock = DS1302()
    clock.now = 0.0
    clock.set_datetime(2027, 12, 31, 23, 59, 59)
    clock.now = 1.0
    clock.begin()
    clock.command(0xBF)
    assert [clock.read() for _ in range(8)] == [0, 0, 0, 1, 1, 7, 0x28, 0]
    clock.begin()
    clock.command(0xBE)
    for value in (0x80, 0x30, 0x12, 0x29, 0x02, 3, 0x28, 0):
        clock.write(value)
    clock.now = 50.0
    clock.update()
    assert bytes(clock.mem[:8]) == bytes((0x80, 0x30, 0x12, 0x29, 0x02, 3, 0x28, 0))


def test_tmp102_alert_and_one_shot():
    sensor = TMP102(79.9)
    assert not sensor.compare()
    sensor.temp_c = 80
    assert sensor.compare()
    sensor.temp_c = 76
    assert sensor.compare()
    sensor.temp_c = 74.9
    assert not sensor.compare()
    sensor.i2c_write(bytes((1, 0x61, 0xA0)))                # shut down
    sensor.temp_c = 20
    sensor.i2c_write(b"\0")
    assert int.from_bytes(sensor.reply(), "big") >> 4 == round(74.9 / 0.0625)
    sensor.i2c_write(bytes((1, 0xE1, 0xA0)))
    sensor.i2c_write(b"\0")
    assert int.from_bytes(sensor.reply(), "big") >> 4 == 320


def test_mpu6050_fifo_order_overflow_and_limits():
    imu = MPU6050()
    imu.accel, imu.gyro = [3.0, -3.0, 0.0], [300.0, 0.0, -1.0]
    imu.i2c_write(bytes((0x6B, 0)))
    imu.i2c_write(bytes((0x23, 0x78)))
    imu.i2c_write(bytes((0x6A, 0x40)))
    imu.sample()
    assert bytes(imu.fifo) == bytes.fromhex("7FFF 8000 0000 7FFF 0000 FF7D")     # beyond the range it stays at the limit
    for _ in range(90):
        imu.sample()
    assert len(imu.fifo) == 1024 and imu.regs[0x3A] & 0x10
    imu.i2c_write(bytes((0x72,)))
    assert imu.i2c_read(2) == b"\x04\x00"


def test_mcp23s17_counts_its_address_pins_only_with_haen():
    def transfer(chip, *data):
        chip.begin()
        for value in data:
            chip.byte_in(value)
        chip.end()
    chip = MCP23S17(3)
    transfer(chip, 0x46, 0x00, 0x11)                            # its own address, but HAEN is still off: not meant
    assert chip.regs[0] == 0xFF
    transfer(chip, 0x40, 0x00, 0x22)
    assert chip.regs[0] == 0x22
    transfer(chip, 0x40, 0x0A, 0x08)
    transfer(chip, 0x40, 0x00, 0x33)
    assert chip.regs[0] == 0x22
    transfer(chip, 0x46, 0x00, 0x44)
    assert chip.regs[0] == 0x44


@pytest.mark.parametrize("model", [ST7735, ILI9341])
def test_pixels_taken_together_land_where_single_ones_do(model):
    rng = np.random.default_rng(5)
    for form in (0x55, 0x66, 0x33):
        for control in range(0, 256, 32):
            one, many = awake(model()), awake(model())
            left, top = (int(v) for v in rng.integers(0, 100, 2))
            right, bottom = left + int(rng.integers(0, 60)), top + int(rng.integers(0, 90))
            pieces = [rng.integers(0, 256, int(n), np.uint8).tobytes() for n in (1, 40, 3001, 7, 20000, 2)]
            for screen in (one, many):
                send(screen, 0x3A, form), send(screen, 0x36, control)
                send(screen, 0x2A, 0, left, 0, right), send(screen, 0x2B, 0, top, 0, bottom), send(screen, 0x2C)
                screen.dc = True
            for piece in pieces:
                for value in piece:
                    one.byte_in(value)
                many.bytes_in(piece)
                assert one.ram == many.ram and (one.x, one.y, one._pixel) == (many.x, many.y, many._pixel)


def test_ds1302_burst_sets_the_clock_only_with_all_eight_bytes():
    chip, new = DS1302(), (0x12, 0x34, 0x05, 0x06, 0x07, 0x02, 0x27)
    before = bytes(chip.mem)
    for count in (7, 8):
        assert bytes(chip.mem) == before
        chip.begin()
        chip.command(0xBE)
        for value in (*new, 0)[:count]:
            chip.write(value)
    assert [chip.mem[k] for k in range(7)] == list(new)


def test_pcf8591_takes_the_highest_channel_for_one_that_does_not_exist():
    chip = PCF8591()
    chip.ain, chip.vref = [1.0, 2.0, 3.0, 1.5], 2.56
    for control, volts in ((0x32, 1.5), (0x33, 1.5), (0x31, 1.5), (0x30, -1.0), (0x13, 1.5), (0x23, 1.5), (0x22, 1.5)):
        chip.i2c_write(bytes([control]))
        chip.i2c_read(1)
        code = chip.i2c_read(1)[0]
        assert (code - 256 if code > 127 else code) == max(-128, min(127, round(100 * volts))), hex(control)
    chip.i2c_write(b"\x36")                                 # with auto-increment the next one is channel 0
    chip.i2c_read(1)
    assert chip.i2c_read(3)[1:] == bytes([156, 127])


def test_eeprom_forgets_the_write_enable_without_supply_but_not_its_status():
    chip = SPIEEPROM()
    chip.now = 0.0
    chip.spi_transfer(b"\x06")
    chip.spi_transfer(b"\x01\x84")
    chip.now = 1.0
    assert chip.spi_transfer(b"\x05\x00")[1] == 0x84       # WPEN is stored and read like the protection bits
    chip.spi_transfer(b"\x06")
    chip.power_up()
    chip.spi_transfer(b"\x02\x00\x00\x55")
    assert chip.mem[0] == 0xFF and chip.spi_transfer(b"\x05\x00")[1] == 0x84


def test_two_expanders_on_one_chip_select():
    """Only the one that is addressed drives SO."""
    chips = [MCP23S17(0), MCP23S17(1)]

    def transfer(*data):
        for chip in chips:
            chip.spi_open()
        answering = []
        for value in data:
            answering.append([chip.answering for chip in chips])
            for chip in chips:
                for bit in range(7, -1, -1):
                    chip.spi_bit_in(value >> bit & 1)
        return answering[-1]
    transfer(0x40, 0x0A, 0x08)
    assert transfer(0x41, 0x00, 0) == [True, False] and transfer(0x43, 0x00, 0) == [False, True]


def test_the_glass_of_a_tft_can_be_exchanged_during_a_run():
    screen = awake(ST7735())
    send(screen, 0x3A, 5), send(screen, 0x2C, 0x12, 0x34)
    screen.move_glass((2, 1))
    assert (screen.COLUMNS, screen.ROWS, screen.scroll, screen.ram[0], len(screen.ram)) == (132, 162, (0, 162, 0), 0x1234, 132 * 162)
    assert screen.on and len(screen.image()) == 3 * 128 * 160


def test_absurd_values_do_not_stop_the_run():
    chip = MPU6050()
    chip.accel, chip.gyro, chip.temp_c = [1e308, -1e308, 0.0], [1e300] * 3, 1e300
    chip.i2c_write(b"\x6B\x00")
    chip.sample()
    assert chip.regs[0x3B:0x3F] == b"\x7F\xFF\x80\x00"
