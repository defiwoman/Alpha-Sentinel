"""Deterministic synthetic market for tests and the offline demo. Always namespaced as FIXTURE."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

import numpy as np

from .adapters.base import Adapter, TradePrint
from .broker import Instrument, Quote
from .config import Config
from .db import DB
from .market.series import Series
from .money import D, ONE
from .timeutil import DAY, MIN, utc_ms

START = utc_ms(2023, 1, 2)
BAR = 15 * MIN


@lru_cache(maxsize=8)
def path(seed: int = 11, days: int = 760, start_price: float = 20000.0) -> Series:
    """A seeded random walk with mild drift, hour-of-day volume and occasional volume bursts."""
    rng = np.random.default_rng(seed)
    n = days * 96
    vol = 0.0016 * np.exp(0.35 * np.sin(np.arange(n) / 900) + 0.25 * np.sin(np.arange(n) / 173))
    ret = rng.normal(0.000018, 1, n) * vol + 0.00001
    c = np.round(start_price * np.exp(np.cumsum(ret)), 2)
    o = np.r_[start_price, c[:-1]]
    w = np.abs(rng.normal(0, 0.6, (2, n))) * vol * c
    h, l = np.round(np.maximum(o, c) + w[0], 2), np.round(np.minimum(o, c) - w[1], 2)
    v = np.round(rng.lognormal(3.2, 0.5, n) * (1 + 60 * np.abs(ret)) ** 4, 4)
    tb = np.round(v * np.clip(0.5 + ret / vol * 0.12, 0.05, 0.95), 4)
    t = START + np.arange(n, dtype=np.int64) * BAR
    return Series("15m", "fixture", "BTC-FIX", t, o, h, l, c, v, v * c, np.full(n, 100.0), tb)


class FixtureClock:
    def __init__(self, t: int):
        self.t = t

    def __call__(self) -> int:
        return self.t


class FixtureAdapter(Adapter):
    venue, quote = "fixture", "USD"
    native_tfs = ("5m", "15m", "1h", "4h", "1d", "1w")

    def __init__(self, clock: FixtureClock, assets: dict[str, Series] | None = None):
        self.clock = clock
        self.assets = assets or {"BTC-FIX": path()}
        self.down = False
        self.depth = D("40")
        self.shift = ONE  # scenario multiplier for shocks

    def server_time(self) -> int:
        return self.clock()

    def clock_skew(self) -> int:
        return 0

    def instruments(self):
        return {s: Instrument("fixture", s, s.split("-")[0], "USD", D("0.01"), D("0.00001"), D("0.00001"), D("5"), "TRADING", "FIXTURE") for s in self.assets}

    def candles(self, symbol, tf, start, end):
        self._up()
        x = self.assets[symbol]
        x = x if tf == "15m" else _resampled(id(x), tf, x)
        k = (x.t >= start) & (x.t < end) & (x.ct <= self.clock())
        return np.column_stack([x.t, x.o, x.h, x.l, x.c, x.v, x.qv, x.n, x.tb])[k]

    def _up(self):
        if self.down:
            raise ConnectionError("fixture outage")

    def price(self, symbol) -> float:
        """Open, low, high, close at successive quarters of the bar in progress."""
        x, now = self.assets[symbol], self.clock()
        i = int(np.searchsorted(x.t, now, side="right")) - 1
        return float((x.o, x.l, x.h, x.c)[min(3, int((now - x.t[i]) * 4 // BAR))][i])

    def book(self, symbol) -> Quote:
        self._up()
        p, now = D(self.price(symbol)) * self.shift, self.clock()
        cents = D("0.01")
        lv = lambda sgn: tuple(((p * (ONE + sgn * D(k) * D("0.0001"))).quantize(cents), self.depth) for k in range(1, 6))  # noqa: E731
        return Quote("fixture", symbol, now, now, lv(-1), lv(1))

    def trades(self, symbol):
        return [TradePrint(f"{self.clock()}", self.clock(), str(self.price(symbol)), "0.1", "buy")]


@lru_cache(maxsize=64)
def _resampled(_key, tf, x_ref=None):
    return x_ref.resample(tf)


Series.__hash__ = object.__hash__  # identity hashing, for the cache above


def fixture_config(cfg: Config, data_dir=None) -> Config:
    raw = {**cfg.raw, "universe": {**cfg.raw["universe"], "core": ["BTC"]}}
    return replace(cfg, venues=("fixture",), data_dir=data_dir or cfg.data_dir, raw=raw)


def satisfy_feeds(db: DB, cfg: Config, now: int) -> None:
    """Fixture-only: mark news sources healthy and stablecoins at par for the demo clock."""
    for f in cfg.raw["news"]["required_feeds"]:
        db.feed_ok(f, "news", DAY, "FIXTURE", now)
    for ccy in ("USDT", "USDC"):
        db.x("INSERT OR REPLACE INTO fx VALUES(?,?,?,?)", (ccy, now, "1", "FIXTURE"))
