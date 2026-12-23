"""Causal indicators. Values are NaN until fully warmed up; nothing looks ahead."""
from __future__ import annotations

import numpy as np

EMA_WARMUP = 2  # an EMA is usable only after this many times its period


def ema(x: np.ndarray, n: int) -> np.ndarray:
    """SMA-seeded EMA, NaN until 2n bars exist so the seed weight has decayed below ~14%."""
    out = np.full(len(x), np.nan)
    if len(x) < n * EMA_WARMUP:
        return out
    k, e = 2 / (n + 1), float(np.mean(x[:n]))
    vals = x.tolist()
    res = [np.nan] * len(x)
    for i in range(n, len(x)):
        e += k * (vals[i] - e)
        res[i] = e
    out[:] = res
    out[: n * EMA_WARMUP - 1] = np.nan
    return out


def _wilder(x: np.ndarray, n: int, first: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < first + n:
        return out
    a = float(np.mean(x[first:first + n]))
    res, vals = out.tolist(), x.tolist()
    res[first + n - 1] = a
    for i in range(first + n, len(x)):
        a += (vals[i] - a) / n
        res[i] = a
    return np.array(res)


def true_range(h, l, c) -> np.ndarray:
    pc = np.r_[np.nan, c[:-1]]
    return np.fmax(h - l, np.fmax(np.abs(h - pc), np.abs(l - pc)))


def atr(h, l, c, n: int = 14) -> np.ndarray:
    """Wilder ATR; the first true range needs a previous close, so it starts at bar 1."""
    return _wilder(true_range(h, l, c), n, 1)


def rsi(c: np.ndarray, n: int = 14) -> np.ndarray:
    d = np.r_[0.0, np.diff(c)]
    up, dn = _wilder(np.maximum(d, 0), n, 1), _wilder(np.maximum(-d, 0), n, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(dn == 0, np.where(up == 0, 50.0, 100.0), 100 - 100 / (1 + up / dn)) * np.where(np.isnan(up), np.nan, 1)


def _roll(x: np.ndarray, n: int, f) -> np.ndarray:
    """f over the n bars ending at each index, inclusive."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = f(np.lib.stride_tricks.sliding_window_view(x, n), axis=1)
    return out


def shift(x: np.ndarray, k: int = 1) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) > k:
        out[k:] = x[:-k]
    return out


def prev_high(h, n: int) -> np.ndarray:
    """Highest high of the n bars immediately before each bar."""
    return shift(_roll(h, n, np.max))


def prev_low(l, n: int) -> np.ndarray:
    return shift(_roll(l, n, np.min))


def rel_volume(v, n: int = 20) -> np.ndarray:
    """Volume against the median of the preceding n bars."""
    m = shift(_roll(v, n, np.median))
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(m > 0, v / m, np.nan)


def roll_sum(x, n: int) -> np.ndarray:
    return _roll(x, n, np.sum)


def pct_change(c, n: int) -> np.ndarray:
    return c / shift(c, n) - 1
