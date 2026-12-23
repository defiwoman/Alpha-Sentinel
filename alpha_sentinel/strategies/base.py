"""Shared types for strategy detectors.

A detector is a pure function of completed candles. It returns every setup with the
instant it became knowable, so live scanning and backtesting share one code path and
truncating the future cannot change any earlier output (tested).
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import asdict, dataclass, field
from functools import cached_property
from typing import Callable

import numpy as np

from .. import indicators as ind
from ..market.series import Series
from ..structure import PivotIndex, zigzag
from ..timeutil import DAY, HOUR, TF_MS


@dataclass
class Candidate:
    version_id: str
    family: str
    horizon: str
    venue: str
    symbol: str
    asset: str
    known_at: int          # confirmation close; nothing after this was used
    trigger_ms: int
    level: float           # resistance or the family's equivalent reference level
    close: float
    max_entry: float
    stop: float
    atr: float
    hold_ms: int
    overhead: list[float]  # confirmed unbroken resistance known at known_at
    regime: dict           # name -> True / False / None (None = insufficient history)
    features: dict = field(default_factory=dict)

    @property
    def signal_id(self) -> str:
        k = f"{self.version_id}|{self.venue}|{self.symbol}|{self.known_at}"
        return hashlib.sha256(k.encode()).hexdigest()[:20]

    @property
    def expires_at(self) -> int:
        return self.known_at + self.trigger_ms

    @property
    def regime_ok(self) -> bool:
        return all(v is True for v in self.regime.values())

    def to_dict(self) -> dict:
        return asdict(self) | {"signal_id": self.signal_id, "expires_at": self.expires_at}

    @classmethod
    def from_dict(cls, d: dict) -> "Candidate":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__})


class TF:
    """One timeframe with lazily cached indicators."""

    def __init__(self, s: Series):
        self.s = s

    @cached_property
    def atr(self): return ind.atr(self.s.h, self.s.l, self.s.c)
    @cached_property
    def rv(self): return ind.rel_volume(self.s.v)
    @cached_property
    def rsi(self): return ind.rsi(self.s.c)
    @cached_property
    def rsi2(self): return ind.rsi(self.s.c, 2)
    @cached_property
    def hi20(self): return ind.prev_high(self.s.h, 20)
    @cached_property
    def ema20(self): return ind.ema(self.s.c, 20)
    @cached_property
    def ema50(self): return ind.ema(self.s.c, 50)
    @cached_property
    def ema200(self): return ind.ema(self.s.c, 200)
    @cached_property
    def piv(self): return PivotIndex(self.s.h, self.s.l, self.s.c)
    @cached_property
    def zz(self): return zigzag(self.s.h, self.s.l, self.atr)
    @cached_property
    def delta(self): return 2 * self.s.tb - self.s.v  # taker buys minus taker sells
    @cached_property
    def cvd(self): return np.cumsum(np.nan_to_num(self.delta))
    @cached_property
    def delta_ratio20(self):
        with np.errstate(divide="ignore", invalid="ignore"):
            return ind.roll_sum(self.delta, 20) / ind.roll_sum(self.s.v, 20)
    @cached_property
    def ret30(self): return ind.pct_change(self.s.c, 30)
    @cached_property
    def atr_pct(self): return self.atr / self.s.c


class SymbolContext:
    def __init__(self, asset: str, frames: dict[str, Series]):
        self.asset = asset
        self.f = {k: TF(s) for k, s in frames.items()}
        if "1w" not in self.f and "1d" in self.f:
            self.f["1w"] = TF(self.f["1d"].s.resample("1w"))
        s = next(iter(frames.values()))
        self.venue, self.symbol = s.venue, s.symbol

    def __getitem__(self, tf: str) -> TF:
        return self.f[tf]

    def at(self, tf: str, known_at: int) -> int:
        """Last completed bar at known_at, or -1 if it is missing or older than one bar."""
        f = self.f[tf].s
        k = int(f.idx_at(known_at))
        return k if k >= 0 and known_at - int(f.ct[k]) < f.ms else -1


def _gt(a, b):
    return None if a != a or b != b else bool(a > b)


def regime(ctx: SymbolContext, btc: SymbolContext | None, t: int) -> dict:
    out = {"daily_above_ema200": None, "h4_ema20_above_ema50": None, "btc_above_ema200": None}
    k = ctx.at("1d", t)
    if k >= 0:
        out["daily_above_ema200"] = _gt(ctx["1d"].s.c[k], ctx["1d"].ema200[k])
    k = ctx.at("4h", t)
    if k >= 0:
        out["h4_ema20_above_ema50"] = _gt(ctx["4h"].ema20[k], ctx["4h"].ema50[k])
    if btc is not None:
        k = btc.at("1d", t)
        if k >= 0:
            out["btc_above_ema200"] = _gt(btc["1d"].s.c[k], btc["1d"].ema200[k])
    return out


def _f(x):
    x = float(x)
    return None if x != x else x


def features(ctx: SymbolContext, btc: SymbolContext | None, st: str, k: int, t: int) -> dict:
    """Decision-time features for scoring, combinations and the decision record."""
    S = ctx[st]
    s = S.s
    rng = s.h[k] - s.l[k]
    hs, ls = S.piv.highs(k, 2), S.piv.lows(k, 2)
    out = {
        "structure_tf": st, "structure_bar_close": int(s.ct[k]), "rel_volume": _f(S.rv[k]), "rsi14": _f(S.rsi[k]),
        "close_location": _f((s.c[k] - s.l[k]) / rng) if rng > 0 else 0.5,
        "higher_high": hs[1].price > hs[0].price if len(hs) == 2 else None,
        "higher_low": ls[1].price > ls[0].price if len(ls) == 2 else None,
        "delta_ratio20": _f(S.delta_ratio20[k]),
        "above_last_pivot_high": bool(s.c[k] > hs[-1].price) if hs else None,
        "ret30d": None, "ema200_slope_up": None, "atr_percentile": None, "weekly_above_ema20": None, "excess30d_vs_btc": None,
        "fib_retrace": None, "taker_volume_source": "exchange-reported taker buy volume" if s.tb[k] == s.tb[k] else "unavailable",
    }
    if hs and ls and hs[-1].price > ls[-1].price:
        out["fib_retrace"] = _f((hs[-1].price - s.c[k]) / (hs[-1].price - ls[-1].price))
    d = ctx.at("1d", t)
    if d >= 0:
        DD = ctx["1d"]
        out["ret30d"] = _f(DD.ret30[d])
        if d >= 20:
            out["ema200_slope_up"] = _gt(DD.ema200[d], DD.ema200[d - 20])
        if d >= 180 and DD.atr_pct[d] == DD.atr_pct[d]:
            w = DD.atr_pct[d - 179:d + 1]
            out["atr_percentile"] = _f(np.mean(w <= DD.atr_pct[d])) if not np.any(np.isnan(w)) else None
        if btc is not None and ctx.asset != "BTC":
            b = btc.at("1d", t)
            if b >= 0 and out["ret30d"] is not None and btc["1d"].ret30[b] == btc["1d"].ret30[b]:
                out["excess30d_vs_btc"] = out["ret30d"] - float(btc["1d"].ret30[b])
    w = ctx["1w"].s.idx_at(t)
    if w >= 0:
        out["weekly_above_ema20"] = _gt(ctx["1w"].s.c[w], ctx["1w"].ema20[w])
    return out


@dataclass(frozen=True)
class Strategy:
    version_id: str
    family: str
    name: str
    horizon: str            # intraday / swing
    st: str                 # structure timeframe
    tr: str                 # trigger timeframe
    hypothesis: str
    params: dict
    detect_fn: Callable
    hold_ms: int
    needs_taker_volume: bool = False
    confirm: tuple[str, ...] = ()

    def spec(self) -> dict:
        src = inspect.getsource(self.detect_fn)
        return {"version_id": self.version_id, "family": self.family, "name": self.name, "horizon": self.horizon,
                "structure_tf": self.st, "trigger_tf": self.tr, "hypothesis": self.hypothesis, "params": self.params,
                "hold_ms": self.hold_ms, "confirm": list(self.confirm), "regime": "daily>EMA200, 4h EMA20>EMA50, BTC daily>EMA200",
                "exit": "stop, closest target with >=2 net reward/risk, or time limit; no stop widening",
                "detector_sha256": hashlib.sha256(src.encode()).hexdigest()}

    def spec_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.spec(), sort_keys=True).encode()).hexdigest()

    def detect(self, ctx: SymbolContext, btc: SymbolContext | None, since: int = 0) -> list[Candidate]:
        """All setups known after `since`. `since` only limits output; it never changes a setup."""
        if self.needs_taker_volume and (len(ctx[self.st].s) == 0 or np.isnan(ctx[self.st].s.tb[-1])):
            return []
        out = []
        S, T = ctx[self.st], ctx[self.tr]
        for raw in self.detect_fn(S, T, self.params, ctx, btc, since):
            t = raw["known_at"]
            if t <= since or not (raw["stop"] < raw["close"]):
                continue
            k = int(S.s.idx_at(t))
            c = Candidate(self.version_id, self.family, self.horizon, ctx.venue, ctx.symbol, ctx.asset, t, T.s.ms,
                          raw["level"], raw["close"], raw["max_entry"], raw["stop"], raw["atr"], self.hold_ms,
                          S.piv.overhead(k, raw["close"]), regime(ctx, btc, t), features(ctx, btc, self.st, k, t) | raw.get("features", {}))
            if all(CONFIRMERS[n](c.features) for n in self.confirm):
                out.append(c)
        # one signal per confirmation instant: keep the tightest invalidation
        best: dict[int, Candidate] = {}
        for c in out:
            if c.known_at not in best or c.stop > best[c.known_at].stop:
                best[c.known_at] = c
        return [best[t] for t in sorted(best)]


# State confirmations used by the preregistered combinations. Missing data never confirms.
CONFIRMERS: dict[str, Callable[[dict], bool]] = {
    "orderflow": lambda f: f["delta_ratio20"] is not None and f["delta_ratio20"] > 0,
    "vsa": lambda f: f["rel_volume"] is not None and f["rel_volume"] > 1.0 and f["close_location"] >= 2 / 3,
    "smc": lambda f: f["higher_low"] is True and f["above_last_pivot_high"] is True,
    "quant": lambda f: f["ret30d"] is not None and f["ret30d"] > 0,
}


def retest(T: TF, start_ct: int, zone_lo: float, zone_hi: float, level: float, bars: int):
    """Shared retest state machine on completed trigger bars after start_ct.

    Touch: a low inside the zone. Confirm: a completed close above level at or after the
    touch. Cancel: any low below the zone before confirmation, or `bars` bars elapse.
    Returns (trigger index, retest low) or None.
    """
    s = T.s
    j0 = int(np.searchsorted(s.t, start_ct, side="left"))
    low = None
    for j in range(j0, min(j0 + bars, len(s))):
        if s.t[j] >= start_ct + bars * s.ms or s.l[j] < zone_lo:
            return None
        if s.l[j] <= zone_hi:
            low = s.l[j] if low is None else min(low, s.l[j])
        if low is not None and s.c[j] > level:
            return j, float(low)
    return None


HOLD = {"intraday": 12 * HOUR, "swing": 7 * DAY}
FRAMES = {"intraday": ("1h", "15m"), "swing": ("4h", "1h")}
assert TF_MS["1h"] == HOUR
