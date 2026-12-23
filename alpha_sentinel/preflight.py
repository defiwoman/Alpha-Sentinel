"""Checks every execution venue and required feed before any virtual capital is allocated.

All or nothing on purpose. Funding is split once, at inception, so opening accounts during a
brief outage would lock a venue out for good, and funding a dead venue would strand its share.
"""
from __future__ import annotations

import json

from .config import Config
from .db import DB, j
from .news import feeds
from .timeutil import HOUR, MIN


class PreflightError(Exception):
    """At least one required source is not usable yet. No account was created."""


def check_venue(cfg: Config, ad, clock) -> str:
    """Raises with the reason unless the venue can actually be traded on paper right now."""
    skew, limit = ad.clock_skew(), cfg.raw["limits"]["max_clock_skew_ms"]
    if abs(skew) > limit:
        raise RuntimeError(f"clock differs by {skew} ms (limit {limit})")
    if hasattr(ad, "system_status") and (st := ad.system_status()) != "online":
        raise RuntimeError(f"system status {st}")
    ins = {i.asset: i for i in ad.instruments().values()}
    good, bad = [], []
    for a in cfg.raw["universe"]["core"]:
        if a not in ins:
            continue
        i = ins[a]
        if i.status != "TRADING":
            bad.append(f"{a} {i.status}")
            continue
        q = ad.book(i.symbol)
        now = clock()
        bad += [f"{a} {p}" for p in q.problems(now, cfg.freshness[ad.venue])]
        if not len(ad.candles(i.symbol, "1h", now - 6 * HOUR, now)):
            bad.append(f"{a} no recent candles")
        good.append(a)
    if bad or not good:
        raise RuntimeError("; ".join(bad) or "no core asset is listed")
    return f"{', '.join(good)} live, clock skew {skew} ms"


def check(cfg: Config, adapters: dict, mkt: DB, clock, fx) -> dict:
    rows = []

    def add(name, kind, fn):
        try:
            rows.append({"name": name, "kind": kind, "ok": True, "detail": fn()})
        except Exception as e:
            rows.append({"name": name, "kind": kind, "ok": False, "detail": f"{type(e).__name__}: {e}"[:300]})

    def rate(ccy):
        r = fx(ccy)
        if r is None or r <= 0:
            raise RuntimeError("no current USD rate")
        return f"{r} USD"

    for v in cfg.venues:
        add(v, "exchange", lambda v=v: check_venue(cfg, adapters[v], clock))
    for ccy in sorted({adapters[v].quote for v in cfg.venues} - {"USD"}):
        add(f"{ccy} rate", "conversion rate", lambda ccy=ccy: rate(ccy))
    gaps = feeds.coverage_gaps(mkt, cfg, clock())
    for f in cfg.raw["news"]["required_feeds"]:
        r = mkt.one("SELECT last_error, detail FROM feeds WHERE feed=?", (f,)) or {}
        rows.append({"name": f, "kind": "news feed", "ok": f not in gaps, "detail": (r.get("last_error") or "no recent success") if f in gaps else r.get("detail") or "ok"})
    failed = [r["name"] for r in rows if not r["ok"]]
    return {"ts": clock(), "ok": not failed, "failed": failed, "checks": rows}


def save(mkt: DB, r: dict) -> None:
    mkt.set_meta("preflight", j(r))


def last(mkt: DB) -> dict | None:
    v = mkt.meta("preflight")
    return json.loads(v) if v else None


def lines(r: dict) -> list[str]:
    L = [f"{'PASS' if x['ok'] else 'FAIL'}  {x['kind']:16} {x['name']:18} {x['detail']}" for x in r["checks"]]
    return L + [f"PREFLIGHT {'PASSED. Virtual accounts may be opened.' if r['ok'] else 'FAILED. No virtual account will be opened until these work: ' + ', '.join(r['failed'])}"]


def standalone(cfg: Config) -> dict:
    """Live check using a throwaway in-memory database. Creates no account and no file."""
    from .adapters import ADAPTERS
    from .http_client import PublicHttp
    from .market import store
    from .timeutil import now_ms
    http, db = PublicHttp(timeout=15, retries=1), DB(":memory:", "market")
    ad = {v: ADAPTERS[v](http) for v in dict.fromkeys((*cfg.venues, "kraken"))}
    try:
        store.update_fx(db, ad["kraken"], now_ms())
    except Exception:
        pass  # shows up below as a missing conversion rate
    feeds.collect(db, http, cfg)
    return check(cfg, ad, db, now_ms, lambda c: store.fx_rate(db, c, now_ms(), 30 * MIN))
