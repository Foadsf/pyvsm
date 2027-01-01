"""Logic analyser: trigger conditions, a held picture in a live run, decoder settings and files."""
from __future__ import annotations

import math
import os
import random

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtWidgets import QApplication

from pyvsm.ui.logic_analyser import CHANNELS, LogicAnalyserDock
from pyvsm.ui.logic_trigger import Pattern, estimate_baud
from pyvsm.ui.protocol_decoders import decode_i2c, decode_uart


@pytest.fixture
def dock():
    QApplication.instance() or QApplication([])
    made = LogicAnalyserDock()
    yield made
    made.close()


def bus_of(*steps):
    """Samples just before and at every change, as a solver delivers them, from (time, value)."""
    t, values = [], []
    for k, (at, value) in enumerate(steps):
        if k:
            t.append(at - 1e-9)
            values.append(steps[k - 1][1])
        t.append(at)
        values.append(value)
    return np.array(t), np.array(values, dtype=np.uint8)


def channels_of(values):
    return {c: np.where(values >> k & 1, 5.0, 0.0) for k, c in enumerate(CHANNELS)}


def serial(data: bytes, baud: float, begin: float = 1e-3):
    steps, at = [(0.0, 1)], begin
    for byte in data:
        for bit in (0, *(byte >> k & 1 for k in range(8)), 1):
            steps.append((at, bit))
            at += 1 / baud
    return [*steps, (at + 1e-3, 1)]


# ------------------------------------------------------------------ conditions
@pytest.mark.parametrize("text", ["", "XXXX", "012", "111111111", "=0x1FF", "=0xZZ", "=", "1Y"])
def test_bad_patterns_are_refused(text):
    with pytest.raises(ValueError):
        Pattern.parse(text)


def test_patterns_against_a_plain_search():
    """Every kind of condition on random buses, compared with a loop over the samples."""
    rng = random.Random(4)
    hits = 0
    for _ in range(300):
        count = rng.randint(2, 40)
        t = np.cumsum([rng.uniform(1e-6, 9e-6) for _ in range(count)])
        bus = np.array([rng.getrandbits(3) for _ in range(count)], dtype=np.uint8)
        text = "".join(rng.choice("01XX/\\*" if rng.random() < 0.5 else "01X") for _ in range(3))
        if set(text) == {"X"}:
            continue
        edges = bool(set(text) & set("/\\*"))
        longer = 0.0 if edges or rng.random() < 0.4 else rng.uniform(0, 2e-5)
        shorter = math.inf if edges or rng.random() < 0.4 else longer + rng.uniform(1e-6, 2e-5)

        def level(k):
            return all(c not in "01" or int(bus[k]) >> (2 - n) & 1 == int(c) for n, c in enumerate(text))

        def edge(k):
            pairs = [((int(bus[k - 1]) >> (2 - n) & 1, int(bus[k]) >> (2 - n) & 1), c) for n, c in enumerate(text)]
            return all({"/": p == (0, 1), "\\": p == (1, 0), "*": p[0] != p[1]}.get(c, True) for p, c in pairs)

        expected = []
        for k in range(1, count):
            if edges:
                if level(k) and edge(k):
                    expected.append(t[k])
            elif level(k) and not level(k - 1):
                end = next((m for m in range(k + 1, count) if not level(m)), None)
                length = (t[end] if end else t[-1]) - t[k]
                if shorter < math.inf:
                    if end and longer <= length < shorter:
                        expected.append(t[end])
                elif length >= longer:
                    expected.append(t[k] + longer)
        found = Pattern.parse(text).find(t, bus, longer, shorter)
        assert found == pytest.approx(expected), (text, longer, shorter)
        hits += len(expected)
    assert hits > 300


def test_a_value_and_a_pattern_are_told_apart():
    assert Pattern.parse("=0x1") == Pattern.parse("00000001") and Pattern.parse("=63") == Pattern.parse("00111111")
    assert Pattern.parse("0x1") == Pattern(0b101, 0b001, 0, 0, 0)


def test_lengths_need_levels():
    with pytest.raises(ValueError):
        Pattern.parse("/").find(np.arange(3.0), np.array([0, 1, 0]), longer=1e-6)


@pytest.mark.parametrize("baud", [1200, 9600, 31250, 115200, 1000000])
def test_baud_rate_is_found_from_the_data(baud):
    t, bits = bus_of(*serial(b"Hello", baud))
    assert estimate_baud(t, bits) == baud
    assert estimate_baud(t * 1.3, bits) != baud
    assert bytes(f["byte"] for f in decode_uart(t, bits * 5.0, baud)) == b"Hello"


# ------------------------------------------------------------------ the panel
def test_glitch_trigger_and_stepping(dock):
    t, bus = bus_of((0, 0), (1e-3, 1), (2e-3, 0), (3e-3, 1), (3.0002e-3, 0), (4e-3, 1), (5e-3, 0), (6e-3, 3), (6.0003e-3, 0), (7e-3, 0))
    dock.set_capture("LA1", t, channels_of(bus))
    dock.trigger_channel.setCurrentText("Pattern")
    dock.pattern.setText("1")
    dock.shorter.setText("1u")
    dock.pattern.editingFinished.emit()
    assert dock.trigger_time() == pytest.approx(3.0002e-3) and "2 found" in dock.readout.text()
    dock.step_trigger(1)
    assert dock.trigger_time() == pytest.approx(6.0003e-3)
    dock.step_trigger(1)
    assert dock.trigger_time() == pytest.approx(6.0003e-3)
    dock.step_trigger(-1)
    assert dock.trigger_time() == pytest.approx(3.0002e-3)
    dock.shorter.setText("")
    dock.longer.setText("0.5m")
    dock.longer.editingFinished.emit()
    assert dock.trigger_time() == pytest.approx(1.5e-3)
    dock.pattern.setText("nonsense")
    dock.pattern.editingFinished.emit()
    assert dock.trigger_time() is None and "pattern" in dock.readout.text()


def test_window_puts_the_trigger_at_a_fifth(dock):
    t, bus = bus_of((0, 0), (5e-3, 1), (20e-3, 0))
    dock.set_capture("LA1", t, channels_of(bus))
    dock.trigger_channel.setCurrentText("D0")
    dock.window_box.setCurrentText("1m")
    low, high = dock.plot.getPlotItem().vb.viewRange()[0]
    assert (low, high) == pytest.approx((4.8e-3, 5.8e-3))


def test_byte_trigger_on_any_line_and_rate(dock):
    t, bits = bus_of(*serial(b"PyVSM", 115200))
    dock.set_capture("LA1", t, {"D5": bits * 3.3}, threshold_v=1.5)
    dock.protocol_box.setCurrentText("UART")
    dock.lines["RX"].setCurrentText("D5")
    assert "115200 baud" in dock.readout.text() and "PyVSM" in dock.readout.text()
    dock.trigger_channel.setCurrentText("Byte")
    dock.byte.setText("'V'")
    dock.byte.editingFinished.emit()
    assert dock.trigger_time() == pytest.approx(1e-3 + 20 / 115200, abs=2e-9)
    dock.byte.setText("0x7F")
    dock.byte.editingFinished.emit()
    assert dock.trigger_time() is None
    shown = [label.toPlainText() for label in dock._labels if label.isVisible()]
    assert shown == ["'P'", "'y'", "'V'", "'S'", "'M'"]


def test_i2c_address_trigger(dock):
    steps, at = [(0.0, 3)], 1e-5

    def put(scl, sda):
        nonlocal at
        at += 2.5e-6
        steps.append((at, scl | sda << 1))

    def byte(value, ack):
        for bit in (*(value >> k & 1 for k in range(7, -1, -1)), 0 if ack else 1):
            put(0, bit), put(1, bit), put(0, bit)
    for address in (0x50, 0x48):
        put(1, 0)
        byte(address << 1, address == 0x48)
        byte(0x50, True)
        put(0, 0), put(1, 0), put(1, 1)
    t, bus = bus_of(*steps)
    dock.set_capture("LA1", t, channels_of(bus))
    dock.protocol_box.setCurrentText("I2C")
    frames = decode_i2c(t, channels_of(bus)["D0"], channels_of(bus)["D1"])
    assert [(f["event"], f.get("ack")) for f in frames if f["event"] in ("ADDR", "DATA")] == [
        ("ADDR", False), ("DATA", True), ("ADDR", True), ("DATA", True)]
    dock.trigger_channel.setCurrentText("Byte")
    for text, count, first in (("@0x48", 1, frames[5]), ("0x50", 2, frames[2]), ("@0x50", 1, frames[1])):
        dock.byte.setText(text)
        dock.byte.editingFinished.emit()
        assert len(dock.trigger_events()) == count and dock.trigger_time() == first["time_s"], text


def live(dock, t, bus, piece):
    """Feed a run as the window does, in growing pieces; yields after each."""
    for end in np.arange(piece, t[-1] + piece, piece):
        upto = np.searchsorted(t, end, side="right")
        if upto < 2:
            continue
        begin = max(0, np.searchsorted(t, dock.needed_from(float(t[upto - 1]))))
        dock.set_capture("LA1", t[begin:upto], {c: v[begin:upto] for c, v in channels_of(bus).items()}, live=True)
        yield float(t[upto - 1])


def dense(*steps, step=1e-5):
    """The same bus with samples in between."""
    t, bus = bus_of(*steps)
    more = np.arange(0, t[-1], step)
    at = np.unique(np.concatenate([t, more]))
    return at, bus[np.searchsorted(t, at, side="right") - 1]


def test_single_stops_at_the_first_trigger_and_arm_waits_for_the_next(dock):
    t, bus = dense((0, 0), (10.5e-3, 1), (11e-3, 0), (30.7e-3, 3), (31e-3, 0), (50e-3, 1), (51e-3, 0), (90e-3, 1), (100e-3, 0))
    dock.trigger_channel.setCurrentText("D0")
    dock.window_box.setCurrentText("5m")
    dock.sweep.setCurrentText("Single")
    held = []
    for now in live(dock, t, bus, 4e-3):
        held.append((now, dock.trigger_time() if dock.holding else None))
        if now > 60e-3 and dock.trigger_time() == pytest.approx(10.5e-3):
            picture = dock._t.copy()
            dock.arm()
            assert not dock.holding
    assert next(now for now, at in held if at) == pytest.approx(16e-3, abs=1.1e-5)     # the window has to be complete
    assert picture[0] <= 9.5e-3 and picture[-1] >= 14.5e-3
    assert held[-1][1] == pytest.approx(90e-3)                                        # not one of those before Arm


def test_normal_keeps_the_last_trigger_and_misses_none_between_two_looks(dock):
    t, bus = dense((0, 0), (10.5e-3, 1), (11e-3, 0), (30.7e-3, 1), (31e-3, 0), (100e-3, 0))
    dock.trigger_channel.setCurrentText("D0")
    dock.window_box.setCurrentText("5m")
    dock.sweep.setCurrentText("Normal")
    seen = [dock.trigger_time() if dock.holding else None for _ in live(dock, t, bus, 7e-3)]
    assert [at and round(at, 5) for at in seen] == [None, None, *[0.0105] * 2, *[0.0307] * (len(seen) - 4)]
    dock.sweep.setCurrentText("Auto")
    for _ in live(dock, t, bus, 50e-3):
        assert not dock.holding
    dock.clear()
    assert dock.seen == -math.inf


def test_vcd_file_has_every_change(dock, tmp_path):
    steps = ((0, 1), (1e-6, 3), (2e-6, 0), (2.5e-6, 2), (4e-6, 2))
    t, bus = bus_of(*steps)
    dock.set_capture("LA1", t, {c: v for c, v in channels_of(bus).items() if c in ("D0", "D1")}, nets={"D0": "net 1", "D1": None})
    dock.export_vcd(tmp_path / "out.vcd")
    text = (tmp_path / "out.vcd").read_text(encoding="utf-8")
    assert "$var wire 1 ! D0_net_1 $end" in text and '$var wire 1 " D1 $end' in text
    at, levels, found = 0, {}, {}
    for line in text.split("$enddefinitions $end")[1].split():
        if line[0] == "#":
            at = int(line[1:])
        elif line[0] in "01":
            levels[line[1]] = int(line[0])
            found[at] = levels["!"] | levels.get('"', 0) << 1
    assert found == {round(a * 1e12): v for a, v in steps[:-1]}
    assert text.rstrip().endswith("#4000000")


@pytest.mark.parametrize("window, longer, shorter, wanted", [("1m", "2", "", 3.0), ("All", "2", "", 3.0), ("1m", "500m", "", 1.5),
                                                             ("1m", "2", "4", 4.0), ("1m", "3.5", "", None), ("1m", "", "2", None)])
def test_lengths_beyond_the_data_of_one_look(dock, window, longer, shorter, wanted):
    """D0 is high from 1 s to 4 s. The window passes on only a part of that, as `needed_from` and its limits say."""
    t = np.arange(0, 6.0, 50e-6)
    d0 = np.where((t >= 1.0) & (t < 4.0), 5.0, 0.0)
    for most in (200_000, 5_000):                           # the second one is less than the pulse
        dock.clear()
        dock.trigger_channel.setCurrentText("Pattern")
        for field, text in ((dock.pattern, "1"), (dock.longer, longer), (dock.shorter, shorter)):
            field.setText(text)
        dock.sweep.setCurrentText("Normal")
        dock.window_box.setCurrentText(window)
        dock._trigger_changed()
        found = set()
        for end in range(4000, len(t) + 1, 4000):
            first = max(0, int(np.searchsorted(t[:end], dock.needed_from(float(t[end - 1])))), end - most)
            dock.set_capture("LA1", t[first:end], {c: d0[first:end] if c == "D0" else None for c in CHANNELS}, {}, threshold_v=2.5, live=True)
            if dock.holding:
                found.add(round(dock.trigger_time(), 6))
        assert found == ({wanted} if wanted else set()), most
