"""Waveforms that come from a file or from chance: audio (WAV), measured data (CSV) and noise, as points for SPICE. No Qt."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re
import wave

import numpy as np

from .units import parse_spice_value

SOURCES = ("NOISE", "WAV", "CSV")
MAX_POINTS = 200_000
_NOISE_VALUES = 4096            # then the same noise begins again


def interval(params: dict) -> float:
    """Time between two points, as far as it is known without reading the file."""
    return 1 / parse_spice_value(params["rate"])


def _audio(path: Path, rate: float, start: float, length: float) -> tuple[np.ndarray, np.ndarray]:
    """The mean of the channels between -1 and 1, at most `rate` values per second."""
    try:
        with wave.open(str(path), "rb") as audio:
            channels, width, own = audio.getnchannels(), audio.getsampwidth(), audio.getframerate()
            audio.setpos(min(audio.getnframes(), round(start * own)))
            raw = audio.readframes(max(2, round(min(length, MAX_POINTS / min(rate, own)) * own)))
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"{path.name} is not a plain WAV file: {exc}") from exc
    if width == 1:
        data = np.frombuffer(raw, np.uint8) / 128.0 - 1
    elif width == 3:
        parts = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        data = ((parts[:, 0] << 8 | parts[:, 1] << 16 | parts[:, 2] << 24) >> 8) / 2.0 ** 23
    else:
        data = np.frombuffer(raw, f"<i{width}") / 2.0 ** (8 * width - 1)
    data = data[:len(data) // channels * channels].reshape(-1, channels).mean(1)
    group = max(1, int(np.ceil(own / rate)))
    if group > 1:                                   # the mean of neighbours keeps high tones from turning into low ones
        data = data[:len(data) // group * group].reshape(-1, group).mean(1)
    if len(data) < 2:
        raise ValueError(f"{path.name} has no sound after {start:g} s")
    return np.arange(len(data)) * group / own, data


def _table(path: Path, start: float, length: float) -> tuple[np.ndarray, np.ndarray]:
    """The first two numbers of every line: time and value. Lines without them, such as a heading, are left out."""
    rows = []
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        parts = [part for part in re.split(r"[;\t]" if ";" in line or "\t" in line else r"[,\s]+", line.strip()) if part.strip()]
        try:
            rows.append((float(parts[0].replace(",", ".")), float(parts[1].replace(",", "."))))
        except (IndexError, ValueError):
            continue
    if len(rows) < 2:
        raise ValueError(f"{path.name} needs at least two lines with a time and a value")
    data = np.array(rows)
    if np.any(np.diff(data[:, 0]) <= 0):
        raise ValueError(f"{path.name}: the times in the first column must increase from line to line")
    times = data[:, 0] - data[0, 0]
    keep = (times >= start) & (times <= start + length)
    if keep.sum() < 2:
        raise ValueError(f"{path.name} has no data between {start:g} s and {start + length:g} s")
    if keep.sum() > MAX_POINTS:
        raise ValueError(f"{path.name} has more than {MAX_POINTS} lines in {length:g} s; choose a shorter length")
    return times[keep] - times[keep][0], data[keep, 1]


@lru_cache(8)
def _points(source: str, file: str, _changed: float, rate: float, start: float, length: float, seed: int) -> tuple[np.ndarray, np.ndarray]:
    if source == "NOISE":
        return np.arange(_NOISE_VALUES) / rate, np.random.default_rng(seed).normal(size=_NOISE_VALUES)
    return _audio(Path(file), rate, start, length) if source == "WAV" else _table(Path(file), start, length)


def points(params: dict, base_dir: str | Path = ".") -> tuple[np.ndarray, np.ndarray]:
    """Times from zero on and volts. Noise has the amplitude as its effective value, audio as its highest one."""
    source, file, changed = params["source"], "", 0.0
    if source != "NOISE":
        raw = str(params.get("file", "")).strip()
        if not raw:
            raise ValueError("no file is chosen (double-click the part to choose one)")
        path = Path(base_dir) / Path(raw).expanduser()
        if not path.is_file():
            raise ValueError(f"file not found: {raw}")
        file, changed = str(path), path.stat().st_mtime
    rate, start, length = (parse_spice_value(params[name]) for name in ("rate", "start", "length"))
    times, values = _points(source, file, changed, rate, start, length, int(parse_spice_value(params["seed"])))
    return times, values * parse_spice_value(params["amplitude"]) + parse_spice_value(params["offset"])


def spice_waveform(params: dict, base_dir: str | Path = ".") -> str:
    times, values = points(params, base_dir)
    if params["repeat"]:
        # The first value stands again at the end, one step later, so that the repetition has no gap.
        times = np.append(times, times[-1] + (times[-1] - times[-2]))
        values = np.append(values, values[0])
    # On one line: a live run moves the waveform of a line when it starts the analysis again.
    text = " ".join(f"{t:.9g} {v:.6g}" for t, v in zip(times, values))
    return f"PWL({text})" + (" r=0" if params["repeat"] else "")


__all__ = ["MAX_POINTS", "SOURCES", "interval", "points", "spice_waveform"]
