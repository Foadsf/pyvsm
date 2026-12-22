"""gpsim reads only complete, aligned words of a HEX image; PyVSM gives it such a copy."""
import os
from pathlib import Path

import pytest

import pyvsm
from pyvsm.backends import BackendError
from pyvsm.backends.gpsim_hex import _read, gpsim_image, normalise_hex
from pyvsm.backends.pic18 import run_pic18
from pyvsm.mcu.common import MCUError
from pyvsm.mcu.pic18_session import Pic16F84Session, Pic18Session

integration = pytest.mark.skipif(os.environ.get("RUN_MCU_INTEGRATION") != "1",
    reason="Set RUN_MCU_INTEGRATION=1 to exercise actual WSL gpsim")

PACKAGE = Path(pyvsm.__file__).parent
PIC18_EXAMPLE = PACKAGE / "mcu/examples/PIC18F452/inverted/pic18_feedback.hex"
PIC16_EXAMPLE = PACKAGE / "examples/pdf_mwes/pic16f84a_led/LED.hex"
EOF = ":00000001FF\n"


def record(address: int, *data: int, kind: int = 0) -> str:
    body = bytes([len(data), address >> 8, address & 255, kind, *data])
    return ":" + (body + bytes([-sum(body) & 255])).hex().upper() + "\n"


def replaced(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1
    return text.replace(old, new)


def pic18_image(wdt: bool) -> str:
    text = PIC18_EXAMPLE.read_text(encoding="ascii")
    # CONFIG1H, CONFIG2L and CONFIG2H; bit 0 of CONFIG2H enables the watchdog.
    return replaced(text, record(1, 0x22, 0x0F, 0x0E), record(1, 0x22, 0x0F, 0x0E | wdt))


def test_odd_configuration_records_become_words():
    result = normalise_hex(record(0, 0x30, 0x00, kind=4).replace("3000", "0030")
                           + record(1, 0x21, 0x0C, 0x0E) + record(5, 1, 0x81) + EOF)
    assert result == (":020000040030CA\n" + record(0, 0xFF, 0x21, 0x0C, 0x0E, 0xFF, 1, 0x81, 0xFF) + EOF)


@pytest.mark.parametrize("image", [PIC18_EXAMPLE, PIC16_EXAMPLE], ids=lambda path: path.stem)
def test_example_keeps_its_content_in_aligned_records(image):
    text = image.read_text(encoding="ascii")
    before, result = _read(text), normalise_hex(text)
    after = _read(result)
    assert {address: after[address] for address in before} == before
    assert all(after[address] == 0xFF for address in after.keys() - before.keys())
    for line in result.splitlines():
        raw = bytes.fromhex(line[1:])
        assert sum(raw) & 255 == 0 and raw[0] % 2 == 0 and raw[2] % 2 == 0
    assert normalise_hex(result) == result


def test_neighbouring_records_share_a_word_and_segments_are_kept():
    high = ":020000040001F9\n"
    text = record(0xFFFE, 1) + record(0xFFFF, 2) + high + record(0, 3, 4, 5) + EOF
    assert normalise_hex(text) == record(0xFFFE, 1, 2) + high + record(0, 3, 4, 5, 0xFF) + EOF


@pytest.mark.parametrize("text,match", [
    (":0100000000FE\n" + EOF, "line 1"), (record(0, 1, 2), "end-of-file"),
    ("no hex\n" + EOF, "line 1"), (record(0, kind=9) + EOF, "unsupported")])
def test_invalid_images_are_rejected(text, match):
    with pytest.raises(BackendError, match=match):
        normalise_hex(text)


def test_firmware_of_the_user_is_not_changed(tmp_path):
    image = tmp_path / "user.hex"
    image.write_bytes(PIC18_EXAMPLE.read_bytes())
    with gpsim_image(image) as copy:
        assert copy != image and copy.read_text() == normalise_hex(image.read_text())
    assert not copy.exists() and image.read_bytes() == PIC18_EXAMPLE.read_bytes()
    assert list(tmp_path.iterdir()) == [image]
    cod = tmp_path / "user.cod"
    with gpsim_image(cod) as same:
        assert same == cod


@integration
def test_pic18_with_disabled_watchdog_runs_past_its_period(tmp_path):
    with Pic18Session(PIC18_EXAMPLE, 4_000_000, tmp_path) as session:
        for _ in range(5):
            result = session.advance(500_000, {"PB0": 5.0})
        assert result.cycles > 2_400_000
        # The configuration byte before the watchdog byte arrives too: HS instead of RC oscillator.
        assert "FOSC=2" in session._exchange(["p18f452.CONFIG1H"])
        assert "WDT is disabled" in session._exchange(["p18f452.CONFIG2H"])


@integration
def test_pic18_with_enabled_watchdog_is_still_reset(tmp_path):
    image = tmp_path / "watchdog.hex"
    image.write_text(pic18_image(wdt=True), encoding="ascii")
    with Pic18Session(image, 4_000_000, tmp_path / "session") as session:
        assert session.advance(2_000_000, {"PB0": 5.0}).cycles >= 2_000_000
        with pytest.raises(MCUError, match="WDT expired reset"):
            session.advance(500_000, {"PB0": 5.0})


@integration
def test_pic18_batch_run_reads_the_configuration():
    # At the default clock of gpsim the watchdog period exceeds the largest cycle budget.
    assert "Disabling WDT" in run_pic18(PIC18_EXAMPLE, breakpoint=0x0E).raw_log


@integration
@pytest.mark.parametrize("wdt", [False, True])
def test_pic16f84_configuration_in_single_bytes(tmp_path, wdt):
    # gputils writes this configuration as one word, other tools may not.
    low = 0xF2 | wdt << 2
    text = replaced(PIC16_EXAMPLE.read_text(encoding="ascii"), record(0x400E, 0xF2, 0x3F),
                    record(0x400E, low) + record(0x400F, 0x3F))
    image = tmp_path / "led.hex"
    image.write_text(text, encoding="ascii")
    with Pic16F84Session(image, 4_000_000, tmp_path / "session") as session:
        if wdt:
            with pytest.raises(MCUError, match="WDT expired reset"):
                session.advance(2_500_000, {})
        else:
            assert session.advance(2_500_000, {}).cycles >= 2_500_000
