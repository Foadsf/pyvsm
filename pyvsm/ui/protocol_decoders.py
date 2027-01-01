"""Clean-room waveform protocol decoders: UART (8N1), SPI (CPOL/CPHA), and I2C."""

from __future__ import annotations

import numpy as np


def decode_uart(t: np.ndarray, rx_v: np.ndarray, baud: float = 9600.0,
                threshold: float = 2.5) -> list[dict]:
    """Decode 8N1 UART frames from a sampled analog/digital voltage trace."""
    t_arr = np.asarray(t, dtype=float)
    v_arr = np.asarray(rx_v, dtype=float)
    if len(t_arr) < 4 or baud <= 0:
        return []
    bit_t = 1.0 / float(baud)
    bits = (v_arr >= threshold).astype(np.uint8)
    frames: list[dict] = []
    n, resume = len(bits), 0
    for i in np.flatnonzero((bits[:-1] == 1) & (bits[1:] == 0)) + 1:       # falling edges: a start bit unless within a frame
        if i >= resume:
            t_start = float(t_arr[i])
            if t_start + 9.5 * bit_t > float(t_arr[-1]) + 1e-12:
                break
            byte_val = 0
            for b in range(8):
                sample_t = t_start + (1.5 + b) * bit_t
                idx = int(np.clip(np.searchsorted(t_arr, sample_t, side="left"), 0, n - 1))
                if bits[idx]:
                    byte_val |= (1 << b)
            stop_t = t_start + 9.5 * bit_t
            stop_idx = int(np.clip(np.searchsorted(t_arr, stop_t, side="left"), 0, n - 1))
            framing_ok = bool(bits[stop_idx] == 1)
            ch = chr(byte_val) if 32 <= byte_val <= 126 else (
                "\n" if byte_val == 10 else ("\r" if byte_val == 13 else ".")
            )
            frames.append({"time_s": t_start, "byte": byte_val, "char": ch, "framing_ok": framing_ok})
            resume = int(np.searchsorted(t_arr, t_start + 9.5 * bit_t, side="right"))
    return frames


def decode_spi(t: np.ndarray, sck_v: np.ndarray, mosi_v: np.ndarray,
               miso_v: np.ndarray | None = None, cs_v: np.ndarray | None = None,
               threshold: float = 2.5, cpol: int = 0, cpha: int = 0) -> list[dict]:
    """Decode 8-bit MSB-first SPI frames from sampled SCK, MOSI, optional MISO and CS."""
    t_arr = np.asarray(t, dtype=float)
    sck = (np.asarray(sck_v, dtype=float) >= threshold).astype(np.int8)
    mosi = (np.asarray(mosi_v, dtype=float) >= threshold).astype(np.uint8)
    miso = (np.asarray(miso_v, dtype=float) >= threshold).astype(np.uint8) if miso_v is not None else None
    cs = (np.asarray(cs_v, dtype=float) >= threshold).astype(np.uint8) if cs_v is not None else None
    if len(t_arr) < 2:
        return []
    # Sample on rising edge if (cpol == cpha) else falling edge
    want_diff = 1 if (cpol == cpha) else -1
    diff = np.diff(sck)
    edges = np.flatnonzero(diff == want_diff) + 1
    frames: list[dict] = []
    cur_mosi = 0
    cur_miso = 0
    bit_count = 0
    frame_t = 0.0
    for idx in edges:
        if cs is not None and cs[idx] == 1:
            bit_count = 0
            cur_mosi = 0
            cur_miso = 0
            continue
        if bit_count == 0:
            frame_t = float(t_arr[idx])
        cur_mosi = (cur_mosi << 1) | int(mosi[idx])
        if miso is not None:
            cur_miso = (cur_miso << 1) | int(miso[idx])
        bit_count += 1
        if bit_count == 8:
            frames.append({
                "time_s": frame_t,
                "mosi": cur_mosi,
                "miso": cur_miso if miso is not None else None,
            })
            cur_mosi = 0
            cur_miso = 0
            bit_count = 0
    return frames


def decode_i2c(t: np.ndarray, scl_v: np.ndarray, sda_v: np.ndarray,
               threshold: float = 2.5) -> list[dict]:
    """Decode I2C START, 7-bit address + R/W, data bytes, ACK/NACK, and STOP events."""
    t_arr = np.asarray(t, dtype=float)
    scl = (np.asarray(scl_v, dtype=float) >= threshold).astype(np.uint8)
    sda = (np.asarray(sda_v, dtype=float) >= threshold).astype(np.uint8)
    if len(t_arr) < 2:
        return []
    events: list[dict] = []
    in_frame = False
    expect_addr = True
    bits: list[int] = []
    byte_t = 0.0
    for i in np.flatnonzero((scl[:-1] != scl[1:]) | (sda[:-1] != sda[1:])) + 1:
        prev_scl, cur_scl = int(scl[i - 1]), int(scl[i])
        prev_sda, cur_sda = int(sda[i - 1]), int(sda[i])
        if prev_scl == 1 and cur_scl == 1:
            if prev_sda == 1 and cur_sda == 0:
                events.append({"time_s": float(t_arr[i]), "event": "START"})
                in_frame = True
                expect_addr = True
                bits.clear()
                continue
            if prev_sda == 0 and cur_sda == 1:
                events.append({"time_s": float(t_arr[i]), "event": "STOP"})
                in_frame = False
                bits.clear()
                continue
        if in_frame and prev_scl == 0 and cur_scl == 1:
            if not bits:
                byte_t = float(t_arr[i])
            if len(bits) < 8:
                bits.append(cur_sda)
            else:
                val = 0
                for b in bits:
                    val = (val << 1) | b
                ack = (cur_sda == 0)
                if expect_addr:
                    events.append({
                        "time_s": byte_t,
                        "event": "ADDR",
                        "addr": val >> 1,
                        "rw": "R" if (val & 1) else "W",
                        "ack": ack,
                    })
                    expect_addr = False
                else:
                    events.append({
                        "time_s": byte_t,
                        "event": "DATA",
                        "data": val,
                        "ack": ack,
                    })
                bits.clear()
    return events


__all__ = ["decode_uart", "decode_spi", "decode_i2c"]
