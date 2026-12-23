"""Historical simulation on real candles.

`study` replays each setup independently (floats, fast) to measure a hypothesis.
`replay` pushes the same setups through the real Portfolio risk engine and ledger by
turning each bar into conservative modelled quotes. A test keeps the two consistent.

Bar conventions: decisions use completed bars only; entry is the next bar's open plus half
spread and slippage; a gap through the stop fills at the open; if stop and target are both
inside one bar and no finer data exists, the stop is assumed to come first.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..broker import Instrument, Quote
from ..config import Config
from ..market.series import Series
from ..money import D
from ..portfolio import Env, Portfolio
from ..strategies.base import Candidate
from ..timeutil import DAY

DELIST_HAIRCUT = 0.10


@dataclass(frozen=True)
class Costs:
    fee: float = 0.001
    half_spread: float = 0.0002
    slip: float = 0.0003
    stop_slip: float = 0.0005
    delay_bars: int = 0
    outage: bool = False      # weekly four-hour blackout: no fills of any kind
    min_rr: float = 2.0

    @classmethod
    def of(cls, cfg: Config, venue: str = "binance", mult: float = 1.0, **kw) -> "Costs":
        e = {k: float(cfg.ex(k)) * 1e-4 * mult for k in ("model_half_spread_bps", "model_slippage_bps", "stop_slippage_bps")}
        return cls(float(cfg.fee(venue)) * mult, e["model_half_spread_bps"], e["model_slippage_bps"], e["stop_slippage_bps"], **kw)


def tick_for(price: float) -> float:
    """Historical tick sizes are not archived; assume roughly one basis point, rounded to a power of ten."""
    return 10.0 ** np.floor(np.log10(price * 1e-4))


def _blackout(t: int) -> bool:
    return t // DAY % 7 == 5 and 12 <= t % DAY // 3_600_000 < 16


def simulate(b: Series, c: Candidate, k: Costs, finer: Series | None = None) -> dict:
    """One setup in isolation. b must be 15m bars. Returns outcome, r and exit details."""
    tick = tick_for(c.close)
    limit, stop = np.floor(c.max_entry / tick + 1e-9) * tick, np.floor(c.stop / tick + 1e-9) * tick
    buy, sell = 1 + k.half_spread + k.slip, 1 - k.half_spread
    i = int(np.searchsorted(b.t, c.known_at)) + k.delay_bars
    end = c.expires_at + k.delay_bars * b.ms
    entry = mid_bar = None
    while i < len(b) and b.t[i] < end:
        if not (k.outage and _blackout(int(b.t[i]))):
            if b.o[i] * sell <= stop:
                return {"outcome": "STOP_BREACHED_BEFORE_ENTRY"}
            if b.o[i] * buy <= limit:
                entry, mid_bar = b.o[i] * buy, False
                break
            if b.l[i] * buy < limit:
                entry, mid_bar = limit, True
                break
        i += 1
    if entry is None or i >= len(b):
        return {"outcome": "EXPIRED"}
    cost = entry * (1 + k.fee)
    loss = cost - stop * (1 - k.stop_slip) * (1 - k.fee)
    target = np.ceil((k.min_rr * loss + cost) / (1 - k.fee) / tick - 1e-9) * tick
    if any(entry < x < target for x in c.overhead):
        return {"outcome": "OVERHEAD_RESISTANCE"}
    t0 = int(b.t[i])
    lo, hi, ambiguous = entry, entry, False

    def done(px, why, j):
        return {"outcome": "TRADE", "r": float((px * (1 - k.fee) - cost) / loss), "exit_reason": why, "opened_at": t0, "closed_at": int(b.t[j]),
                "entry": float(entry), "stop": float(stop), "target": float(target), "exit": float(px), "mae_r": float((lo - entry) / loss),
                "mfe_r": float((hi - entry) / loss), "ambiguous": ambiguous, "bar_mid_entry": mid_bar}

    for j in range(i, len(b)):
        if k.outage and _blackout(int(b.t[j])):
            continue
        o, h, l = b.o[j] * sell, b.h[j] * sell, b.l[j] * sell
        first = j == i
        if not first:
            if o <= stop:
                lo = min(lo, o)
                return done(o * (1 - k.stop_slip), "STOP", j)
            if o >= target:
                hi = max(hi, o)
                return done(o, "TARGET", j)
            if b.t[j] >= t0 + c.hold_ms:
                return done(o * (1 - k.stop_slip), "TIME", j)
        hit_s, hit_t = l <= stop, h > target and not (first and mid_bar)
        lo = min(lo, max(l, stop))
        if hit_s and hit_t:
            ambiguous = True
            if finer is not None and _target_first(finer, int(b.t[j]), b.ms, stop, target, sell):
                hit_s = False
        if hit_s:
            return done(stop * (1 - k.stop_slip), "STOP", j)
        hi = max(hi, min(h, target))
        if hit_t:
            return done(target, "TARGET", j)
    return done(b.c[-1] * (1 - DELIST_HAIRCUT), "DELISTED" if len(b) else "END", len(b) - 1)


def _target_first(f: Series, t: int, ms: int, stop: float, target: float, sell: float) -> bool:
    """Resolve an ambiguous bar with finer candles; if still ambiguous the stop stays first."""
    a, z = np.searchsorted(f.t, [t, t + ms])
    if (z - a) * f.ms != ms:
        return False
    for i in range(a, z):
        if f.l[i] * sell <= stop:
            return False
        if f.h[i] * sell > target:
            return True
    return False


def study(bars: dict[str, Series], cands: list[Candidate], k: Costs) -> tuple[list[dict], dict[str, int]]:
    """Replay setups in time order, never holding the same symbol twice within one strategy."""
    busy: dict[str, int] = {}
    out, rejected = [], {}
    for c in sorted(cands, key=lambda c: c.known_at):
        why = None
        if not c.regime_ok:
            why = "REGIME"
        elif busy.get(c.symbol, 0) > c.known_at:
            why = "ALREADY_OPEN"
        else:
            r = simulate(bars[c.symbol], c, k)
            if r["outcome"] == "TRADE":
                busy[c.symbol] = r["closed_at"] + 1
                out.append(r | {"symbol": c.symbol, "asset": c.asset, "signal_id": c.signal_id, "known_at": c.known_at,
                                "atr_pct_rank": c.features.get("atr_percentile")})
            else:
                why = r["outcome"]
        if why:
            rejected[why] = rejected.get(why, 0) + 1
    return out, rejected


# -- full portfolio replay ---------------------------------------------------------------------

def _quote(sym, ts, bid, ask, depth) -> Quote:
    b, a = D(round(bid, 12)), D(round(ask, 12))
    q = D(round(depth, 8))
    return Quote("binance", sym, ts, ts, ((b, q),), ((a, q),), modelled=True)


def modelled_instrument(c: Candidate) -> Instrument:
    tick = D(float(tick_for(c.close)))
    lot = D(10.0 ** np.floor(np.log10(max(1e-8, 0.10 / c.close))))
    return Instrument(c.venue, c.symbol, c.asset, "USDT", tick, lot, lot, D(5), mapping="modelled filters; historical filters are not archived")


def replay(ports: list[Portfolio], bars: dict[str, Series], cands: list[Candidate], cfg: Config, fx_at, corr_at, end: int, mult: float = 1.0) -> None:
    """Drive real Portfolio objects bar by bar. Marks daily and whenever anything is open."""
    hs, sl = float(cfg.ex("model_half_spread_bps")) * 1e-4 * mult, float(cfg.ex("model_slippage_bps")) * 1e-4 * mult
    share = float(cfg.ex("model_bar_volume_share")) / float(cfg.risk.max_depth_participation)
    cands = sorted((c for c in cands if c.regime_ok), key=lambda c: (c.known_at, c.signal_id))
    if not cands:
        return
    by_t: dict[int, list[Candidate]] = {}
    for c in cands:
        by_t.setdefault(c.known_at, []).append(c)
    times, ti = sorted(by_t), 0
    ms = 900_000
    t = times[0]
    lat = int(cfg.raw["execution"]["latency_ms"])
    while t < end:
        active = {(x["symbol"]) for p in ports for x in (*p.positions.values(), *p.orders.values())}
        if not active:
            while ti < len(times) and times[ti] < t:
                ti += 1
            if ti >= len(times):
                break
            nxt = times[ti]
            for d in range((t // DAY + 1) * DAY, nxt, DAY):  # keep daily marks and period openings while flat
                for p in ports:
                    p.mark(d, lambda ccy: fx_at(ccy, d))
            t = nxt
        fx = lambda ccy, t=t: fx_at(ccy, t)  # noqa: E731
        for c in by_t.get(t, ()):
            b = bars[c.symbol]
            i = int(np.searchsorted(b.t, t))
            if i >= len(b) or b.t[i] != t:
                continue
            q = _quote(c.symbol, t, b.o[i] * (1 - hs), b.o[i] * (1 + hs + sl), b.qv[i] * share / b.o[i])
            for p in ports:
                p.decide(c, Env(t, q, modelled_instrument(c), fx, lambda a, z, t=t: corr_at(a, z, t), 10 ** 12, latency_ms=lat), primary=False)
        n = t + lat
        for sym in {x["symbol"] for p in ports for x in (*p.positions.values(), *p.orders.values())}:
            b = bars[sym]
            i = int(np.searchsorted(b.t, t))
            if i >= len(b):
                bid = b.c[-1] * (1 - DELIST_HAIRCUT)
                for p in ports:
                    for x in p.positions.values():
                        if x["symbol"] == sym and not x["exiting"]:
                            x["exiting"] = "DELISTED"
                    p.on_quote(_quote(sym, n, bid, bid * 1.01, 1e12), n, fx)
                continue
            if b.t[i] != t:
                continue
            dep = b.qv[i] * share / b.o[i]
            O, H, L, C = b.o[i] * (1 - hs), b.h[i] * (1 - hs), b.l[i] * (1 - hs), b.c[i] * (1 - hs)
            up = (1 + hs + sl) / (1 - hs)
            for p in ports:
                before = {x["position_id"] for x in p.positions.values()}
                p.on_quote(_quote(sym, n, O, O * up, dep), n, fx)
                for o in [o for o in p.orders.values() if o["symbol"] == sym and o["filled"] == 0]:
                    lim = float(o["limit"])
                    if b.l[i] * (1 + hs + sl) < lim < O * up:  # traded through the limit inside the bar
                        p.on_quote(_quote(sym, n + 1, lim / up, lim, dep), n + 1, fx)
                        before.add("mid")
                for x in [x for x in p.positions.values() if x["symbol"] == sym]:
                    st, tg = float(x["stop"]), float(x["target"])
                    mid_entry = x["position_id"] not in before and "mid" in before
                    if x["exiting"]:
                        continue
                    if L <= st:
                        p.on_quote(_quote(sym, n + 2, st, st * up, dep), n + 2, fx)
                    elif H > tg and not mid_entry:
                        p.on_quote(_quote(sym, n + 2, tg, tg * up, dep), n + 2, fx)
                    else:
                        p.on_quote(_quote(sym, n + 3, C, C * up, dep), n + 3, fx) if C > st and C < tg and n + 3 < x["deadline"] else None
        t += ms
        for p in ports:
            p.expire(t)
            p.mark(t, fx, record=t % DAY == 0 or bool(p.alerts))
            p.take_alerts()
    for p in ports:
        p.mark(min(t, end), lambda ccy: fx_at(ccy, min(t, end)))


def closed_trades(p: Portfolio) -> list[dict]:
    import json
    rows = [json.loads(r["payload"]) for r in p.db.all("SELECT payload FROM positions WHERE account_id=? AND state='CLOSED' ORDER BY closed_at", (p.id,))]
    return [r | {"r": float(r["r"]), "pnl_usd": float(r["pnl_usd"])} for r in rows]


