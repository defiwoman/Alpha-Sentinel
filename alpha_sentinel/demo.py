"""Offline end-to-end demo on deterministic FIXTURE data, using the real engine."""
from __future__ import annotations

import json
from pathlib import Path

from . import reports
from .config import Config
from .db import DB
from .engine import Engine
from .fixture import BAR, FixtureAdapter, FixtureClock, fixture_config, path, satisfy_feeds
from .notify import enqueue, flush
from .timeutil import MIN, PKT, from_ms, pkt

SEED, T0, T1 = 6, 1715590800000, 1716114600000


def run(cfg: Config, out: Path | None = None, log=print, end: int = T1) -> DB:
    cfg = fixture_config(cfg)
    f = cfg.db("fixture")
    for x in (f, Path(f"{f}-wal"), Path(f"{f}-shm")):
        x.unlink(missing_ok=True)
    db = DB(f, "fixture")
    clock = FixtureClock(T0)
    e = Engine(cfg, http=None, adapters={"fixture": FixtureAdapter(clock, {"BTC-FIX": path(SEED)})}, clock=clock,
               dbs={"market": db, "primary": db, "experimental": db}, log=log)
    # The fixture pretends one version is validated so the A1 path can be exercised. The real database never does this.
    db.x("UPDATE strategies SET status='primary' WHERE version_id='base-intraday-v1'")
    e.refresh_venues()
    satisfy_feeds(db, cfg, clock())
    e.open_books()
    for bar in range(T0, end, BAR):
        clock.t = bar + 10_000
        db.x("INSERT OR IGNORE INTO heartbeats VALUES('worker',?)", (clock.t,))
        satisfy_feeds(db, cfg, clock.t)
        e.scan(bar)
        for m in range(1, 15):
            clock.t = bar + 10_000 + m * MIN
            db.x("INSERT OR IGNORE INTO heartbeats VALUES('worker',?)", (clock.t,))
            e.monitor()
        e.mark_all()
        for key in reports.run_due(db, db, db, cfg, clock()):
            log(f"report {key}")
    now = clock()
    if out:
        out.mkdir(parents=True, exist_ok=True)
        for r in db.all("SELECT kind, window_end, body FROM reports ORDER BY window_end"):
            body = r["body"]
            (out / f"FIXTURE_{r['kind']}_{from_ms(r['window_end'], PKT):%Y-%m-%d}.txt").write_text(body + "\n", encoding="utf-8")
        a = db.one("SELECT body FROM outbox WHERE kind='OPENED' ORDER BY created_at LIMIT 1")
        if a:
            (out / "FIXTURE_alert_opened.txt").write_text("FIXTURE DATA. NOT REAL RESULTS.\n" + a["body"] + "\n", encoding="utf-8")
    enqueue(db, "fixture-test", "TEST", "FIXTURE test notification", now)
    flush(db, None, now)
    for p in e.portfolios():
        p.reconcile()
    for r in db.all("SELECT payload FROM positions WHERE account_id='primary:2500' ORDER BY opened_at"):
        p = json.loads(r["payload"])
        log(f"FIXTURE primary:2500 {p['version_id']} opened {pkt(p['opened_at'])} entry {float(p['entry']):.2f} exit {p.get('exit_reason')} net {p.get('pnl_usd')} USD ({p.get('r')}R)")
    return db
