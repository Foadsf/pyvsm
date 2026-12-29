"""Numbers from waveforms: measurements, decimation, compaction and tolerance bands. NumPy only.

A waveform is piecewise linear between its samples; ngspice chooses the sample times itself."""

from __future__ import annotations

import math

import numpy as np


def _clip(t: np.ndarray, y: np.ndarray, start, stop) -> tuple[np.ndarray, np.ndarray]:
    """The part between `start` and `stop`, with interpolated samples at both ends."""
    a = t[0] if start is None else max(float(start), t[0])
    b = t[-1] if stop is None else min(float(stop), t[-1])
    if b < a:
        raise ValueError(f"the window {a:g}..{b:g} s holds no samples (data: {t[0]:g}..{t[-1]:g} s)")
    inside = (t > a) & (t < b)
    tt = np.concatenate(([a], t[inside], [b]))
    return tt, np.concatenate(([np.interp(a, t, y)], y[inside], [np.interp(b, t, y)]))


def _crossings(t: np.ndarray, y: np.ndarray, level: float, band: float) -> tuple[list[float], list[float]]:
    """Times where the signal crosses `level` upwards and downwards. It must leave +-band around the level."""
    rising, falling = [], []
    high = None
    for k in range(len(y)):
        if y[k] > level + band:
            now = True
        elif y[k] < level - band:
            now = False
        else:
            continue
        if high is not None and now != high:
            j = k - 1
            while j > 0 and (y[j] > level) == now:
                j -= 1
            share = (level - y[j]) / (y[j + 1] - y[j]) if y[j + 1] != y[j] else 0.0
            (rising if now else falling).append(float(t[j] + share * (t[j + 1] - t[j])))
        high = now
    return rising, falling


def _transition(t: np.ndarray, y: np.ndarray, first: float, second: float) -> float | None:
    """Time of the first complete move from the level `first` to the level `second`."""
    up = second > first
    begin = None
    for k in range(1, len(y)):
        a, b = y[k - 1], y[k]
        if a == b:
            continue
        if (a <= first < b) if up else (a >= first > b):
            begin = t[k - 1] + (first - a) / (b - a) * (t[k] - t[k - 1])
        if begin is not None and ((a < second <= b) if up else (a > second >= b)):
            return float(t[k - 1] + (second - a) / (b - a) * (t[k] - t[k - 1]) - begin)
    return None


def measure(t, y, at=(), start=None, stop=None) -> dict:
    """Minimum, maximum, time weighted mean and RMS, frequency, duty cycle, edge times and values at given times.

    Frequency and duty use the middle between minimum and maximum; edges go from 10 % to 90 % of that span."""
    t, y = np.asarray(t, float), np.asarray(y, float)
    if not len(t):
        raise ValueError("no samples")
    tw, yw = _clip(t, y, start, stop)
    low, high = float(yw.min()), float(yw.max())
    span = float(tw[-1] - tw[0])
    dt = np.diff(tw)
    out = {"min": low, "max": high, "peak_to_peak": high - low, "first": float(yw[0]), "final": float(yw[-1])}
    if span > 0:
        a, b = yw[:-1], yw[1:]
        out["mean"] = float(np.sum(dt * (a + b)) / 2 / span)
        out["rms"] = math.sqrt(max(float(np.sum(dt * (a * a + a * b + b * b)) / 3 / span), 0.0))
    else:
        out["mean"], out["rms"] = float(yw[-1]), abs(float(yw[-1]))
    out.update(frequency_hz=None, duty=None, rise_time_s=None, fall_time_s=None)
    swing = high - low
    if swing > max(1e-9, 1e-6 * max(abs(low), abs(high))):
        middle = (high + low) / 2
        rising, falling = _crossings(tw, yw, middle, 0.1 * swing)
        if len(rising) > 1:
            period = (rising[-1] - rising[0]) / (len(rising) - 1)
            on = 0.0
            for edge in rising[:-1]:
                end = next((f for f in falling if f > edge), None)
                on += 0.0 if end is None else end - edge
            out["frequency_hz"], out["duty"] = 1 / period, on / (rising[-1] - rising[0])
        out["rise_time_s"] = _transition(tw, yw, low + 0.1 * swing, low + 0.9 * swing)
        out["fall_time_s"] = _transition(tw, yw, low + 0.9 * swing, low + 0.1 * swing)
    if at:
        out["at"] = [{"time_s": float(x), "value": float(np.interp(x, t, y)) if t[0] <= x <= t[-1] else None}
                     for x in at]
    return out


def decimate(x, y, points: int) -> tuple[list[float], list[float]]:
    """At most about `points` samples that keep the peaks: minimum and maximum of every bucket."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(x) <= points:
        return x.tolist(), y.tolist()
    edges = np.linspace(x[0], x[-1], max(points // 2, 1) + 1)
    index = np.searchsorted(x, edges)
    keep = {0, len(x) - 1}
    for a, b in zip(index, index[1:]):
        if b > a:
            keep |= {a + int(np.argmin(y[a:b])), a + int(np.argmax(y[a:b]))}
    chosen = sorted(keep)
    return x[chosen].tolist(), y[chosen].tolist()


def compact(x: np.ndarray, y: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    """Indices of a subset of the samples; straight lines through it miss no sample by more than `allowed`."""
    keep = np.zeros(len(x), bool)
    keep[[0, -1]] = True
    todo = [(0, len(x) - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        line = np.interp(x[a + 1:b], (x[a], x[b]), (y[a], y[b]))
        excess = np.abs(y[a + 1:b] - line) - allowed[a + 1:b]
        worst = int(np.argmax(excess))
        if excess[worst] > 0:
            k = a + 1 + worst
            keep[k] = True
            todo += [(a, k), (k, b)]
    return np.flatnonzero(keep)


def envelope(x: np.ndarray, y: np.ndarray, at: np.ndarray, width: float) -> tuple[np.ndarray, np.ndarray]:
    """Lowest and highest value of the waveform within +-width of each time in `at`."""
    left, right = np.interp(at - width, x, y), np.interp(at + width, x, y)
    low, high = np.minimum(left, right), np.maximum(left, right)
    first, last = np.searchsorted(x, at - width, "left"), np.searchsorted(x, at + width, "right")
    pairs = np.column_stack((first, last)).ravel()
    some = last > first
    padded = np.append(y, y[-1])
    for target, reduce in ((low, np.minimum), (high, np.maximum)):
        inner = reduce.reduceat(padded, pairs)[::2]
        target[some] = reduce(target[some], inner[some])
    return low, high


__all__ = ["compact", "decimate", "envelope", "measure"]
