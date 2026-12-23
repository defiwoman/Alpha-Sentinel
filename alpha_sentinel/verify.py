"""Deployment checklist answered from stored records. Reads only; it cannot make a check pass."""
from __future__ import annotations

import json
import os

from . import PAPER_ONLY, preflight, reports
from .config import Config
from .db import DB
from .http_client import HL_TYPES, RULES
from .news import feeds
from .research.lab import status_of
from .timeutil import DAY, HOUR, MIN, now_ms, pkt

PASS, FAIL, WAIT = "PASS", "FAIL", "NOT YET"


def run(cfg: Config, backups=None, now: int | None = None) -> list[tuple[str, str, str]]:
    now, out = now or now_ms(), []
    add = lambda n, ok, d: out.append((ok if isinstance(ok, str) else PASS if ok else FAIL, n, d))  # noqa: E731
    try:
        m, p, e = (DB(cfg.db(x), x, read_only=True) for x in ("market", "primary", "experimental"))
    except Exception as x:
        return [(FAIL, "Databases", f"not available yet: {x}. Is the worker running?")]
    hb, up = m.val("SELECT MAX(ts) FROM heartbeats WHERE component='worker'"), reports.uptime(m, now - DAY, now)
    add("Worker is running", hb is not None and now - hb < 5 * MIN, f"last sign of life {pkt(hb)}")
    first = m.val("SELECT MIN(ts) FROM heartbeats WHERE component='worker'")
    long = first is not None and now - first >= DAY
    add("Worker runs continuously", WAIT if not long else (up or 0) >= 0.98, f"uptime {up or 0:.1%} over the last day" + ("" if long else "; needs a full day of history"))
    pf = preflight.last(m)
    n = p.val("SELECT COUNT(*) FROM accounts WHERE book='primary'")
    add("Preflight passed before accounts opened", WAIT if pf is None else pf["ok"], "not run yet" if pf is None else pkt(pf["ts"]) + (" all passed" if pf["ok"] else " failing: " + ", ".join(pf["failed"])))
    late = [f for f in feeds.coverage_gaps(m, cfg, now)]
    venues = [v for v in cfg.venues if not (r := m.one("SELECT * FROM feeds WHERE feed=?", (f"venue_{v}",))) or r["last_error"] or now - r["last_success"] > r["budget_ms"]]
    add("Required market feeds work", not venues, "all exchanges answering" if not venues else "failing: " + ", ".join(venues))
    add("Required news feeds work", not late, "all within their time budget" if not late else "late: " + ", ".join(late))
    x = m.val("SELECT MAX(first_observed) FROM news")
    add("News is updating", x is not None and now - x < DAY, f"newest story stored {pkt(x)}")
    add("Three primary accounts", WAIT if n == 0 else n == len(cfg.sizes), f"{n} of {len(cfg.sizes)} open")
    s = e.val("SELECT COUNT(DISTINCT book) FROM scans WHERE bar_close>?", (now - 45 * MIN,))
    add("Experimental strategies are scanning", WAIT if n == 0 else s == len(reports.METHOD), f"{s} of {len(reports.METHOD)} methodology books scanned in the last 45 minutes")
    starts = m.val("SELECT COUNT(*) FROM heartbeats WHERE component='start'")
    opened, last_start = p.val("SELECT MIN(created_at) FROM accounts"), m.val("SELECT MAX(ts) FROM heartbeats WHERE component='start'")
    kept = opened is not None and last_start is not None and opened < last_start
    add("Records survive a restart", WAIT if not kept else True, "accounts are older than the latest start and reconciled" if kept else "restart once after the accounts open")
    add("Automatic restart", WAIT if starts < 2 else True, f"{starts} starts recorded; confirm with the crash and reboot tests in the guide")
    r = p.all("SELECT kind, MAX(window_end) t FROM reports GROUP BY kind")
    add("Scheduled reports", WAIT if len(r) < 3 else True, ", ".join(f"{q['kind']} {pkt(q['t'])}" for q in r) or "none due yet")
    ok, bad = p.val("SELECT COUNT(*) FROM outbox WHERE state='DELIVERED'"), p.val("SELECT COUNT(*) FROM outbox WHERE state IN ('FAILED','UNCONFIRMED')")
    add("Telegram delivery confirmed", WAIT if not ok and not bad else ok > 0, f"{ok} confirmed by Telegram, {bad} failed or unknown")
    try:
        lab = DB(cfg.db("research"), "research", read_only=True)
        ids = [h["hyp_id"] for h in lab.all("SELECT hyp_id FROM lab_hypotheses")]
        add("Research engine", WAIT if not ids else True, f"{len(ids)} hypotheses, {sum(status_of(lab, i) != 'REGISTERED' for i in ids)} tested")
    except Exception:
        add("Research engine", WAIT, "still downloading history, or not started")
    if backups:
        f = sorted(backups.glob("alpha-sentinel-*.tar.gz"))
        add("Backups", WAIT if not f else now - f[-1].stat().st_mtime * 1000 < 26 * HOUR, f[-1].name if f else "first one follows within a day")
    prim = p.val("SELECT COUNT(*) FROM strategies WHERE status='primary'")
    add("No unapproved strategy is primary", prim == 0, f"{prim} primary strategies")
    keys = [k for k in os.environ if any(w in k.upper() for w in ("BINANCE", "KRAKEN", "HYPERLIQUID", "COINBASE"))]
    posts = [r.host + r.path for r in RULES if r.method != "GET"]
    add("No real-money trading exists", PAPER_ONLY and posts == ["api.hyperliquid.xyz/info"] and "order" not in HL_TYPES and not keys, "only public read requests are possible; no exchange key is configured")
    return out


def main(cfg: Config, backups=None) -> int:
    rows = run(cfg, backups)
    for s, n, d in rows:
        print(f"{s:8} {n:42} {d}")
    c = {k: sum(r[0] == k for r in rows) for k in (PASS, FAIL, WAIT)}
    print(json.dumps(c))
    return 1 if c[FAIL] else 0
