"""Incremental candle, quote, trade and conversion-rate storage with quality checks."""
from __future__ import annotations

import numpy as np

from ..adapters.base import Adapter
from ..broker import Instrument, Quote
from ..db import DB, j
from ..http_client import FeedError
from ..money import D, ONE, s
from ..timeutil import DAY, TF_MS, now_ms
from .series import Series

LOOKBACK = {"15m": 1000, "1h": 1000, "4h": 1000, "1d": 1000, "5m": 300}
# Bars that must be gap-free before a decision may use the series.
CLEAN = {"15m": 96, "1h": 300, "4h": 120, "1d": 401}


def save(db: DB, s: Series, source: str) -> int:
    now = now_ms()
    rows = [(s.venue, s.symbol, s.tf, int(s.t[i]), *(None if x != x else float(x) for x in
             (s.o[i], s.h[i], s.l[i], s.c[i], s.v[i], s.qv[i], s.n[i], s.tb[i])), source, now) for i in range(len(s))]
    db.many("INSERT OR IGNORE INTO candles VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def load(db: DB, venue: str, symbol: str, tf: str, limit: int = 2000, until: int | None = None) -> Series:
    r = db.all("SELECT t,o,h,l,c,v,qv,n,tb FROM candles WHERE venue=? AND symbol=? AND tf=? AND t<? ORDER BY t DESC LIMIT ?",
               (venue, symbol, tf, until if until is not None else 1 << 60, limit))
    a = np.array([[np.nan if x is None else x for x in row.values()] for row in reversed(r)], float).reshape(-1, 9)
    return Series.from_rows(a, tf, venue, symbol)


def sync(db: DB, ad: Adapter, symbol: str, tf: str, now: int) -> None:
    """Fetch completed candles since the last stored one. Unfinished bars are never stored."""
    ms = TF_MS[tf]
    done = now // ms * ms  # open time of the bar in progress
    last = db.val("SELECT MAX(t) FROM candles WHERE venue=? AND symbol=? AND tf=?", (ad.venue, symbol, tf))
    start = done - min(LOOKBACK[tf], ad.max_bars) * ms if last is None else last + ms
    if start >= done:
        return
    if tf not in ad.native_tfs:
        if tf != "4h":
            raise FeedError(f"{ad.venue} has no {tf} candles")
        x = load(db, ad.venue, symbol, "1h", 5000).resample("4h")
        save(db, x.cut(int(np.searchsorted(x.t, start)), None), "aggregated-1h")
        return
    a = ad.candles(symbol, tf, start, done)
    x = Series.from_rows(a[a[:, 0] + ms <= now], tf, ad.venue, symbol)
    p = x.problems()
    if p:
        raise FeedError(f"{ad.venue} {symbol} {tf}: {', '.join(p)}")
    save(db, x, "rest")


def series_problems(s: Series, now: int) -> list[str]:
    """Reason codes that must block an entry decision."""
    out = []
    if len(s) == 0:
        return [f"NO_CANDLES:{s.tf}"]
    if s.t[-1] != now // s.ms * s.ms - s.ms:
        out.append(f"CANDLES_NOT_CURRENT:{s.tf}")
    if s.recent_gap(CLEAN[s.tf]):
        out.append(f"CANDLE_GAP:{s.tf}")
    return out


def save_instruments(db: DB, items, now: int) -> None:
    db.many("INSERT OR REPLACE INTO instruments VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(i.venue, i.symbol, i.asset, i.quote, s(i.tick), s(i.lot), s(i.min_qty), s(i.min_notional), i.status, i.mapping, now) for i in items])


def instrument(db: DB, venue: str, symbol: str) -> Instrument | None:
    r = db.one("SELECT * FROM instruments WHERE venue=? AND symbol=?", (venue, symbol))
    return r and Instrument(venue, symbol, r["asset"], r["quote"], D(r["tick"]), D(r["lot"]), D(r["min_qty"]), D(r["min_notional"]), r["status"], r["mapping"])


def save_quote(db: DB, q: Quote) -> None:
    db.x("INSERT OR IGNORE INTO quotes VALUES(?,?,?,?,?,?,?,?,?)", (q.venue, q.symbol, q.ts, q.recv_ts, s(q.bid), s(q.ask),
         j([[s(p), s(z)] for p, z in q.bids[:20]]), j([[s(p), s(z)] for p, z in q.asks[:20]]), q.seq))


def save_trades(db: DB, venue: str, symbol: str, rows) -> None:
    db.many("INSERT OR IGNORE INTO public_trades VALUES(?,?,?,?,?,?,?)", [(venue, symbol, t.trade_id, t.ts, t.price, t.qty, t.taker_side) for t in rows])


FX_MAX_AGE = 15 * 60_000


def update_fx(db: DB, kraken: Adapter, now: int) -> dict[str, str]:
    """USD value of quote stablecoins from the executable Kraken bid. No par assumption."""
    out = {}
    for ccy, sym in (("USDT", "USDTZUSD"), ("USDC", "USDCUSD")):
        q = kraken.book(sym)
        if q.problems(now_ms(), 30_000):
            raise FeedError(f"{sym} book unusable")
        db.x("INSERT OR REPLACE INTO fx VALUES(?,?,?,?)", (ccy, now, s(q.bid), f"kraken {sym} bid"))
        out[ccy] = s(q.bid)
    return out


def fx_rate(db: DB, ccy: str, now: int, max_age: int = FX_MAX_AGE):
    if ccy == "USD":
        return ONE
    r = db.one("SELECT ts, usd FROM fx WHERE ccy=? AND ts<=? ORDER BY ts DESC LIMIT 1", (ccy, now))
    return D(r["usd"]) if r and now - r["ts"] <= max_age else None


def correlation(db: DB, a: tuple[str, str] | None, b: tuple[str, str] | None, days: int, now: int) -> float | None:
    """Daily log-return correlation; None (treated as fully correlated) unless every day is present."""
    if not a or not b:
        return None
    x, y = (load(db, v, sym, "1d", days + 1, until=now // DAY * DAY) for v, sym in (a, b))
    if len(x) != days + 1 or len(y) != days + 1 or not np.array_equal(x.t, y.t) or x.gap_count():
        return None
    c = float(np.corrcoef(np.diff(np.log(x.c)), np.diff(np.log(y.c)))[0, 1])
    return None if c != c else c


def thin_equity(db: DB, now: int) -> None:
    """Experimental books only: after 30 days keep each hour's first mark and its worst drawdown."""
    db.x("DELETE FROM equity WHERE ts<? AND account_id NOT LIKE 'primary:%' AND (account_id, ts) NOT IN (SELECT account_id, MIN(ts) FROM equity GROUP BY account_id, ts/3600000) "
         "AND (account_id, ts) NOT IN (SELECT account_id, ts FROM (SELECT account_id, ts, MAX(CAST(drawdown AS REAL)) FROM equity GROUP BY account_id, ts/3600000))", (now - 30 * DAY,))


def prune(db: DB, now: int) -> None:
    """Raw ticks are bulky and nothing older than a day is read; keep 3 days. Decisions store their own snapshots."""
    db.x("DELETE FROM quotes WHERE recv_ts<?", (now - 3 * DAY,))
    db.x("DELETE FROM public_trades WHERE ts<?", (now - 3 * DAY,))
    db.x("DELETE FROM heartbeats WHERE ts<?", (now - 120 * DAY,))


