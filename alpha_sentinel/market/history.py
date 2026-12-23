"""Fetch real Binance archive history and build a point-in-time liquidity universe.

Market-cap history is not freely available, so research membership is the top N by
trailing 30-day median quote turnover, recomputed each quarter from data known on that
date, across every USDT pair the archive ever carried (including delisted ones).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np

from ..http_client import FeedError, PublicHttp
from ..timeutil import DAY, from_ms, utc_ms
from .archive import Archive

START, TOP_N, MIN_HISTORY, MIN_TURNOVER = "2020-06", 20, 180, 20e6
STABLE = {"USDC", "BUSD", "TUSD", "USDP", "PAX", "DAI", "FDUSD", "UST", "USTC", "SUSD", "USDS", "USDSB", "EUR", "GBP", "AUD",
          "AEUR", "EURI", "USD1", "XUSD", "USDE", "BFUSD", "RLUSD", "PYUSD", "TRY", "BRL", "PAXG", "XAUT", "WBTC", "WBETH", "BETH", "BNSOL", "U"}
LEVERAGED = re.compile(r".+(UP|DOWN|BULL|BEAR)$")
KEEP = {"JUP", "SYRUP"}


def eligible_name(sym: str) -> bool:
    b = sym[:-4]
    return b not in STABLE and (b in KEEP or not LEVERAGED.match(b))


def fetch(root: Path, workers: int = 32, progress=lambda m: print(m, flush=True)) -> dict:
    """Resumable: only missing monthly files are downloaded. The universe file appears once everything is in place."""
    arc = Archive(root, PublicHttp(timeout=60), workers)
    syms = [s for s in arc.symbols() if eligible_name(s)]
    progress(f"{len(syms)} candidate pairs")
    err = arc.update_many(syms + ["USDCUSDT"], "1d", START, progress)
    daily = {s: arc.load(s, "1d") for s in syms if arc.has(s, "1d")}
    last = max(int(x.ct[-1]) for x in daily.values())
    quarters = [utc_ms(y, m, 1) for y in range(2021, from_ms(last).year + 1) for m in (1, 4, 7, 10) if utc_ms(y, m, 1) <= last]
    membership = {}
    for q in quarters:
        rank = []
        for s, x in daily.items():
            k = int(np.searchsorted(x.ct, q, side="right"))
            if k < MIN_HISTORY or q - x.ct[k - 1] > 2 * DAY:
                continue
            tv = float(np.median(x.qv[k - 30:k]))
            if tv >= MIN_TURNOVER:
                rank.append((tv, s))
        membership[from_ms(q).date().isoformat()] = [s for _, s in sorted(rank, reverse=True)[:TOP_N]]
    members = sorted({s for v in membership.values() for s in v} | {"BTCUSDT", "ETHUSDT", "SOLUSDT", "HYPEUSDT"})
    ended = [s for s in members if last - int(daily[s].ct[-1]) > 40 * DAY]
    out = {"rule": f"top {TOP_N} USDT spot pairs by trailing 30d median quote turnover, >= {MIN_HISTORY}d history, >= {MIN_TURNOVER:.0f} USDT/day",
           "membership": membership, "members": members, "ended_before_archive_end": ended, "pairs_considered": len(daily),
           "daily_errors": err}
    progress(f"{len(members)} members; {len(ended)} delisted or renamed among them")
    err15 = arc.update_many(members, "15m", START, progress)
    out["m15_errors"] = err15
    if len(err) > 0.02 * len(syms) or err15:
        raise FeedError(f"history incomplete: {len(err)} daily and {len(err15)} 15m errors; the next run resumes")
    tmp = root / "universe.tmp"
    tmp.write_text(json.dumps(out, indent=1))
    tmp.replace(root / "universe.json")
    progress("history complete")
    return out

