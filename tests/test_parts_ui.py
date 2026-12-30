"""The peripheral parts in the window: symbols, displays, live changes, project files and the parts list."""
import time

import numpy as np
import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pyvsm.engine.ngspice_lib import LibNgspiceEngine
from pyvsm.live.session import LiveSession
from pyvsm.model import DEVICE_KINDS, CircuitGraph, ComponentKind as K
from pyvsm.model.peripheral_demos import PERIPHERAL_DEMOS
from pyvsm.netlist import NetlistCompiler
from pyvsm.ui.canvas_scene import CircuitScene
from pyvsm.ui.device_symbols import character
from pyvsm.ui.main_window import MainWindow

live = pytest.mark.skipif(not LibNgspiceEngine().is_available(), reason="needs the ngspice shared library")
WEATHER, GENERATOR, THERMOMETER, *_ = PERIPHERAL_DEMOS


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app):
    w = MainWindow()
    w.suppress_dialogs = True
    w.resize(1366, 768)
    w.show()
    app.processEvents()
    yield w
    w.stop()
    w.close()
    app.processEvents()


def wait(condition, timeout_s=40.0):
    end = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < end, "timeout"
        QTest.qWait(10)


def picture(item, margin: int = 200) -> tuple[np.ndarray, QRectF]:
    """The painted item on white, with the room around its bounding rectangle."""
    area = item.boundingRect().adjusted(-margin, -margin, margin, margin)
    image = QImage(int(area.width()), int(area.height()), QImage.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.translate(-area.topLeft())
    item.paint(painter, None)
    painter.end()
    return np.frombuffer(image.constBits(), np.uint32).reshape(image.height(), image.width()).copy(), area


SHOWN = {K.OLED_128X64: ("oled", bytes(range(256)) * 4), K.TM1637: ("digits", b"\x06\x5B\xCF\x66", 0.5),
         K.MAX7219: ("digits", bytes(range(8)), 1.0), K.DMX512: ("bars", bytes(range(0, 256, 32)), 1),
         K.HD44780: ("text", [bytes(range(0x30, 0x40)), bytes(range(16))], bytes(range(64)), 3)}


@pytest.mark.parametrize("kind", sorted(DEVICE_KINDS))
def test_symbols_stay_in_their_rectangle_and_change_with_the_state(app, kind):
    circuit = CircuitGraph()
    ref = circuit.add_component(kind, (0, 0))
    scene = CircuitScene(circuit)
    item = scene._items[ref]
    idle, _ = picture(item)
    scene.show_devices({ref: {"status": "42 units", "display": SHOWN.get(kind), "messages": []}})
    running, _ = picture(item)
    scene.show_devices({ref: {"status": "", "display": SHOWN.get(kind), "messages": ["the supply is 9 V; the part takes 5.5 V at most"]}})
    warning, _ = picture(item)
    for image in (idle, running, warning):
        inked = np.argwhere((image & 0xFFFFFF) != 0xFFFFFF)
        assert inked.min() >= 199 and inked[:, 0].max() < image.shape[0] - 199 and inked[:, 1].max() < image.shape[1] - 199
    assert (idle != running).any() and (running != warning).any()
    scene.clear_results()
    assert (picture(item)[0] == idle).all()


def test_matrix_and_character_set(app):
    circuit = CircuitGraph()
    ref = circuit.add_component(K.MAX7219, (0, 0), params={"display": "matrix"})
    scene = CircuitScene(circuit)
    red = []
    for rows in (bytes(8), bytes([0x80] + [0] * 7), b"\xFF" * 8):
        scene.show_devices({ref: {"status": "", "display": ("matrix", rows, 1.0), "messages": []}})
        image, _ = picture(scene._items[ref])
        red.append(int(((image >> 16 & 255) > 200).sum() - ((image & 255) > 200).sum()))
    assert red[0] < red[1] < red[2] and (red[2] - red[0]) / (red[1] - red[0]) == pytest.approx(64, rel=0.1)
    assert [character(c) for c in (0x41, 0x5C, 0x7E, 0xB1, 0xDF, 0xFF, 0x90)] == ["A", "\u00a5", "\u2192", "\uff71", "\u00b0", "\u2588", " "]


def test_the_parts_list_is_grouped_and_searched_by_category(win):
    items = [win.palette.list.item(i) for i in range(win.palette.list.count())]
    headings = [item.text() for item in items if item in win.palette.headings]
    assert "SENSORS" in headings and len(set(headings)) == len(headings) == 13
    at = next(i for i, item in enumerate(items) if item.data(Qt.UserRole) == K.BME280)
    assert next(item.text() for item in reversed(items[:at]) if item in win.palette.headings) == "SENSORS"
    win.palette.search.setText("sensors")
    shown = [item.data(Qt.UserRole) for item in items if not item.isHidden()]
    assert {K.BME280, K.TMP36, K.HC_SR04} <= set(shown) and None not in shown and K.RESISTOR not in shown
    picked = []
    win.palette.kind_selected.connect(picked.append)
    win.palette.search.setText("bme280")
    QTest.keyClick(win.palette.search, Qt.Key_Return)
    assert picked == [K.BME280]


@pytest.mark.parametrize("name", PERIPHERAL_DEMOS)
def test_demo_circuits_are_complete(name):
    circuit = PERIPHERAL_DEMOS[name]()
    problems = [d.message for d in NetlistCompiler().extract(circuit).diagnostics if not d.message.startswith("U1.P")]
    assert problems == []


@live
def test_weather_station_in_the_window(win):
    win.load_demo(WEATHER)
    win.circuit.set_param("U3", "start", "2027-03-04 05:06:07")
    ref = next(r for r, c in win.circuit.components.items() if c.kind == K.OLED_128X64)
    device = lambda name: win.scene._items[name].device          # noqa: E731  an edit draws the items anew
    assert device(ref) is None
    win.act_play.trigger()
    wait(lambda: device(ref) and device(ref)["display"] and sum(map(bool, device(ref)["display"][1])) > 200)
    wait(lambda: win.live.store.time > 0.4)
    before = device(ref)["display"][1]
    win.circuit.set_param("U2", "temp_c", "-3.4")
    win._on_circuit_changed()
    assert device(ref)["display"]                               # no flicker
    wait(lambda: device("U2")["status"].startswith("-3.4 C"))
    wait(lambda: device(ref)["display"][1][256:512] != before[256:512])          # the second line shows the temperature
    assert win.sim_state == "running" and device("U3")["status"].startswith("2027-03-04 05:06:0")
    win.stop()
    assert device(ref) is None


@live
def test_the_generator_follows_the_potentiometer():
    circuit = PERIPHERAL_DEMOS[GENERATOR]()
    circuit.set_param("POT1", "alpha", 0.25)
    with LiveSession(circuit, ".", only_connected=True) as s:
        s.advance(60e-3)
        first = s.devices["DISP1"].display()[1]
        circuit.set_param("POT1", "alpha", 0.75)
        s.update(circuit)
        s.advance(60e-3)
        second = s.devices["DISP1"].display()[1]
        s.samples()
        s.advance(20e-3)
        t, v, _ = s.samples()
        wave = v[s.ext.pin_to_node["U3.VOUT"]]
        middle = (wave.min() + wave.max()) / 2
        rising = [t0 + (middle - x) / (y - x) * (t1 - t0) for t0, t1, x, y in zip(t, t[1:], wave, wave[1:]) if x < middle <= y]
    digits = {0x7E: 0, 0x30: 1, 0x6D: 2, 0x79: 3, 0x33: 4, 0x5B: 5, 0x5F: 6, 0x70: 7, 0x7F: 8, 0x7B: 9}
    seven = {sum((code >> 6 - k & 1) << k for k in range(7)): n for code, n in digits.items()}
    shown = [int("".join(str(seven[c]) for c in line if c)) for line in (first, second)]
    assert shown in ([612, 1636], [610, 1634], [612, 1634], [610, 1636], [614, 1636])
    assert 1 / np.diff(rising).mean() == pytest.approx(shown[1], rel=1e-3)


@live
def test_the_thermometer_shows_both_sensors():
    with LiveSession(PERIPHERAL_DEMOS[THERMOMETER](), ".", only_connected=True) as s:
        s.advance(0.5)
        _, rows, patterns, _ = s.devices["LCD1"].display()
        assert rows == [b"\x00  36.5\xdfC       ", b"\x7e   41.9 cm     "] and patterns[:8] == bytes([4, 10, 10, 10, 14, 31, 31, 14])


def test_the_image_of_a_memory_moves_with_the_project(win, tmp_path):
    (tmp_path / "a").mkdir()
    image = tmp_path / "a" / "disk.bin"
    image.write_bytes(b"PyVSM")
    win.load_demo("Voltage Divider")
    ref = win.circuit.add_component(K.EEPROM_24C256, (30, 30), params={"image": str(image)})
    win.save_project(tmp_path / "a" / "p.json")
    assert '"image": "disk.bin"' in (tmp_path / "a" / "p.json").read_text(encoding="utf-8")
    (tmp_path / "a").rename(tmp_path / "b")
    win.open_project(tmp_path / "b" / "p.json")
    assert win.circuit.components[ref].params["image"] == str((tmp_path / "b" / "disk.bin").resolve())