"""Detectors: one explicit, testable hypothesis (or more) per methodology family.

Each yields dicts with known_at, level, close, max_entry, stop, atr. `S` is the
structure timeframe and `T` the trigger timeframe.
"""
from __future__ import annotations

import numpy as np

from .base import retest


def _from(S, since, back):
    """First structure bar worth examining; output for later bars is unaffected."""
    return max(0, int(np.searchsorted(S.s.ct, since)) - back)


def _emit(S, k, t, level, close, stop, p, **feat):
    a = float(S.atr[k])
    return {"known_at": int(t), "level": float(level), "close": float(close), "stop": float(stop), "atr": a,
            "max_entry": float(level + p["max_entry_atr"] * a), "features": feat}


def breakout_retest(S, T, p, ctx, btc, since):
    s = S.s
    with np.errstate(invalid="ignore"):
        hit = np.flatnonzero((s.c > S.hi20) & (S.rv > p["rel_volume"]) & ~np.isnan(S.atr))
    for k in hit[hit >= _from(S, since, 6)]:
        R, a = float(S.hi20[k]), float(S.atr[k])
        got = retest(T, int(s.ct[k]), R - p["zone_atr"] * a, R + p["zone_atr"] * a, R, p["retest_bars"])
        if got:
            j, low = got
            yield _emit(S, k, T.s.ct[j], R, T.s.c[j], low - p["stop_atr"] * a, p, breakout_bar_close=int(s.ct[k]),
                        breakout_rel_volume=float(S.rv[k]), retest_low=low, resistance=R)


def ict_sweep_fvg(S, T, p, ctx, btc, since):
    """Sell-side liquidity sweep, bullish displacement leaving a fair value gap, then a retrace into the gap."""
    s = S.s
    for k in range(max(2, _from(S, since, 6)), len(s)):
        a = S.atr[k]
        if not a == a or s.l[k] <= s.h[k - 2]:
            continue  # needs an open gap between bar k-2 and bar k
        if s.c[k - 1] - s.o[k - 1] < p["displacement_atr"] * a:
            continue
        sweep = None
        for q in range(k - 1, max(1, k - 1 - p["sweep_window"]), -1):
            lows = [x for x in S.piv.lows(q - 1, 3)]
            if any(s.l[q] < x.price < s.c[q] for x in lows):
                sweep = q
                break
        if sweep is None:
            continue
        lo, hi = float(s.h[k - 2]), float(s.l[k])
        swept = float(np.min(s.l[sweep:k + 1]))
        got = retest(T, int(s.ct[k]), lo - p["zone_atr"] * a, hi, (lo + hi) / 2, p["retest_bars"])
        if got:
            j, low = got
            yield _emit(S, k, T.s.ct[j], hi, T.s.c[j], swept - p["stop_atr"] * a, p, fvg=[lo, hi], sweep_low=swept)


def smc_order_block(S, T, p, ctx, btc, since):
    """Close through the last confirmed swing high, then a retest of the last bearish candle before the break."""
    s = S.s
    for k in range(max(1, _from(S, since, 14)), len(s)):
        a = S.atr[k]
        hs = S.piv.highs(k - 1, 1)
        if not a == a or not hs or not (s.c[k] > hs[-1].price >= s.c[k - 1]):
            continue
        ob = next((q for q in range(k - 1, max(-1, k - 1 - p["ob_window"]), -1) if s.c[q] < s.o[q]), None)
        if ob is None:
            continue
        lo, hi = float(s.l[ob]), float(s.h[ob])
        got = retest(T, int(s.ct[k]), lo, hi, hi, p["retest_bars"])
        if got:
            j, _ = got
            yield _emit(S, k, T.s.ct[j], hi, T.s.c[j], lo - p["stop_atr"] * a, p, order_block=[lo, hi], broken_high=hs[-1].price)


def wyckoff_spring(S, T, p, ctx, btc, since):
    """Tight range, a spring below it that closes back inside, then a lower-volume test holding above the spring."""
    s, n = S.s, p["range_bars"]
    for k in range(max(n, _from(S, since, p["test_window"] + 6)), len(s)):
        a = S.atr[k - 1]
        if not a == a:
            continue
        lo, hi = float(np.min(s.l[k - n:k])), float(np.max(s.h[k - n:k]))
        if hi - lo > p["range_atr"] * a or not (s.l[k] < lo < s.c[k]):
            continue
        for q in range(k + 1, min(k + 1 + p["test_window"], len(s))):
            if s.l[q] <= s.l[k]:
                break
            if s.l[q] < lo + 0.25 * (hi - lo) and s.v[q] < s.v[k] and s.c[q] > lo:
                got = retest(T, int(s.ct[q]), float(s.l[k]), float("inf"), float(s.h[q]), p["retest_bars"])
                if got:
                    j, _ = got
                    yield _emit(S, q, T.s.ct[j], s.h[q], T.s.c[j], s.l[k] - p["stop_atr"] * S.atr[q], p,
                                range=[lo, hi], spring_low=float(s.l[k]))
                break


def elliott_wave3(S, T, p, ctx, btc, since):
    """ATR zigzag 0-1-2 count; a close above wave 1 hypothesises wave 3. Invalid below wave 2."""
    s, z = S.s, S.zz
    start = _from(S, since, 0)
    for i in range(2, len(z)):
        w0, w1, w2 = z[i - 2], z[i - 1], z[i]
        if w2.kind != "L" or w2.price <= w0.price:
            continue
        r = (w1.price - w2.price) / (w1.price - w0.price)
        if not p["retrace_min"] <= r <= p["retrace_max"]:
            continue
        end = min(w2.known + p["window"], len(s))
        if end < start:
            continue
        for k in range(w2.known, end):
            if s.l[k] < w2.price:
                break
            if s.c[k] > w1.price:
                prior = z[i - 3].price - w0.price if i >= 3 else None
                alt = bool(prior and (w1.price - w0.price) < 0.618 * prior)
                yield _emit(S, k, s.ct[k], w1.price, s.c[k], w2.price - p["stop_atr"] * S.atr[k], p, wave0=w0.price, wave1=w1.price,
                            wave2=w2.price, retrace=r, alternative_count="ABC correction" if alt else "none flagged",
                            abc_target=w2.price + w1.price - w0.price, pivot_known=int(s.ct[w2.known]))
                break


def vsa_absorption(S, T, p, ctx, btc, since):
    """High-volume wide bar down closing off its low, then a narrow low-volume test, then strength."""
    s = S.s
    spread = s.h - s.l
    with np.errstate(invalid="ignore"):
        climax = np.flatnonzero((S.rv >= p["climax_volume"]) & (spread >= p["climax_atr"] * S.atr) & (s.c < s.o)
                                & (s.c - s.l >= 0.4 * spread))
    for k in climax[climax >= _from(S, since, p["test_window"] + 6)]:
        for q in range(k + 1, min(k + 1 + p["test_window"], len(s))):
            if s.l[q] < s.l[k]:
                break
            if q >= 2 and s.v[q] < min(s.v[q - 1], s.v[q - 2]) and spread[q] < S.atr[q] and s.c[q] >= (s.h[q] + s.l[q]) / 2:
                got = retest(T, int(s.ct[q]), float(s.l[k]), float("inf"), float(s.h[q]), p["retest_bars"])
                if got:
                    j, _ = got
                    yield _emit(S, q, T.s.ct[j], s.h[q], T.s.c[j], min(s.l[k:q + 1]) - p["stop_atr"] * S.atr[q], p, climax_low=float(s.l[k]))
                break


def fib_retracement(S, T, p, ctx, btc, since):
    """Confirmed up-swing of at least N ATR; retrace into the 50-61.8% zone and reclaim of the 50% level."""
    s, z = S.s, S.zz
    for i in range(1, len(z)):
        a0, b = z[i - 1], z[i]
        if b.kind != "H" or s.ct[b.known] + p["retest_bars"] * T.s.ms * 8 < since:
            continue
        leg, a = b.price - a0.price, float(S.atr[b.known])
        if leg < p["leg_atr"] * a:
            continue
        f50, f618, f786 = (b.price - x * leg for x in (0.5, 0.618, 0.786))
        if np.min(s.l[b.i + 1:b.known + 1]) < f618:
            continue  # zone already lost before the swing was knowable
        got = retest(T, int(s.ct[b.known]), f618, f50, f50, p["retest_bars"] * 8)
        if got:
            j, _ = got
            k = int(S.s.idx_at(T.s.ct[j]))
            yield _emit(S, k, T.s.ct[j], f50, T.s.c[j], f786 - p["stop_atr"] * S.atr[k], p, swing_low=a0.price, swing_high=b.price,
                        pivot_known=int(s.ct[b.known]), extension_1272=b.price + 0.272 * leg)


def flow_absorption(S, T, p, ctx, btc, since):
    """Price makes a lower low against a confirmed pivot while cumulative taker delta makes a higher low,
    followed by a trigger bar with positive taker imbalance."""
    s, tr = S.s, T.s
    for k in range(max(1, _from(S, since, 6)), len(s)):
        a = S.atr[k]
        ls = S.piv.lows(k, 1)
        if not a == a or not ls or k - ls[-1].i > p["max_age"] or not s.l[k] < ls[-1].price < s.c[k]:
            continue
        if not S.cvd[k] > S.cvd[ls[-1].i]:
            continue
        j0 = int(np.searchsorted(tr.t, s.ct[k]))
        for j in range(j0, min(j0 + p["retest_bars"], len(tr))):
            if tr.l[j] < s.l[k]:
                break
            if tr.v[j] > 0 and T.delta[j] / tr.v[j] >= p["imbalance"] and tr.c[j] > s.c[k]:
                yield _emit(S, k, tr.ct[j], s.c[k], tr.c[j], s.l[k] - p["stop_atr"] * a, p, pivot_low=ls[-1].price,
                            taker_imbalance=float(T.delta[j] / tr.v[j]))
                break


def quant_trend(S, T, p, ctx, btc, since):
    """Time-series momentum: in an aligned trend, RSI14 recovering through 50 resumes the move."""
    s = S.s
    r1 = np.r_[np.nan, S.rsi[:-1]]
    with np.errstate(invalid="ignore"):
        hit = np.flatnonzero((S.ema20 > S.ema50) & (s.c > S.ema20) & (r1 <= 50) & (S.rsi > 50))
    for k in hit[hit >= _from(S, since, 1)]:
        yield _emit(S, k, s.ct[k], s.c[k], s.c[k], min(s.l[max(0, k - 5):k + 1]) - p["stop_atr"] * S.atr[k], p)


def quant_reversion(S, T, p, ctx, btc, since):
    """Short-term oversold (RSI2 < 10) inside the long-term uptrend reverts."""
    s = S.s
    with np.errstate(invalid="ignore"):
        hit = np.flatnonzero((S.rsi2 < p["rsi2_max"]) & ~np.isnan(S.atr))
    for k in hit[hit >= _from(S, since, 1)]:
        yield _emit(S, k, s.ct[k], s.c[k], s.c[k], s.c[k] - p["stop_mult_atr"] * S.atr[k], p)


def quant_volatility(S, T, p, ctx, btc, since):
    """Range expansion of at least 2 prior ATR closing in its top quarter at a new 20-bar high continues."""
    s = S.s
    pa = np.r_[np.nan, S.atr[:-1]]
    with np.errstate(invalid="ignore"):
        hit = np.flatnonzero((s.h - s.l >= p["expansion"] * pa) & (s.c >= s.l + 0.75 * (s.h - s.l)) & (s.c > S.hi20))
    for k in hit[hit >= _from(S, since, 1)]:
        yield _emit(S, k, s.ct[k], s.c[k], s.c[k], (s.h[k] + s.l[k]) / 2 - p["stop_atr"] * S.atr[k], p)


def quant_relative(S, T, p, ctx, btc, since):
    """Assets outperforming BTC over 30 days by a margin continue after a new 20-bar high."""
    if btc is None or ctx.asset == "BTC":
        return
    s, d, b = S.s, ctx["1d"], btc["1d"]
    hit = np.flatnonzero((s.c > S.hi20) & ~np.isnan(S.atr))
    for k in hit[hit >= _from(S, since, 1)]:
        i, m = ctx.at("1d", int(s.ct[k])), btc.at("1d", int(s.ct[k]))
        if i < 0 or m < 0 or not d.ret30[i] - b.ret30[m] > p["excess"]:
            continue
        yield _emit(S, k, s.ct[k], s.c[k], s.c[k], s.c[k] - p["stop_mult_atr"] * S.atr[k], p)
