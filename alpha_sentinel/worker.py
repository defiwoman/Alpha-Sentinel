"""The persistent paper worker. Runs without any Claude session."""
from __future__ import annotations

import os
import signal
import threading
import time

from . import preflight, reports
from .config import Config
from .db import DB, WriterLock
from .engine import Engine
from .http_client import PublicHttp
from .market import store
from .news import feeds
from .notify import Deadman, Telegram, enqueue, flush
from .research.review import run_daily
from .timeutil import DAY, HOUR, MIN, now_ms, pkt

BAR = 15 * MIN
HANG = 20 * 60  # seconds without progress before the process ends itself so Docker can restart it
SETTLE = 8_000  # wait for venues to publish the finished candle


class Collector(threading.Thread):
    """News, rankings and ticks on their own thread and connections, so a slow or hung
    source can never delay protective exits."""

    def __init__(self, cfg: Config, engine: Engine, stop: threading.Event, log):
        super().__init__(daemon=True, name="collector")
        self.cfg, self.e, self.stop, self.log = cfg, engine, stop, log
        self.last: dict[str, int] = {}

    def run(self) -> None:
        self.mkt, self.prim, self.http = DB(self.cfg.db("market"), "market"), DB(self.cfg.db("primary"), "primary"), PublicHttp()
        jobs = (("news", 10 * MIN, self.news), ("side", 5 * MIN, lambda: self.e.side_data(self.mkt, self.http)),
                ("universe", HOUR, lambda: self.e.refresh_universe(self.mkt, self.http)))
        while not self.stop.is_set():
            for name, ms, fn in jobs:
                now = now_ms()
                if now - self.last.get(name, 0) < ms or (name != "news" and not self.e.instruments):
                    continue
                self.last[name] = now
                try:
                    fn()
                except Exception as x:
                    self.log(f"[{name}] {type(x).__name__}: {x}")
                    self.mkt.x("INSERT INTO feed_events(feed,ts,status,detail) VALUES(?,?,?,?)", (f"job_{name}", now, "error", str(x)[:500]))
            self.stop.wait(2)

    def news(self) -> None:
        for a in feeds.collect(self.mkt, self.http, self.cfg):
            enqueue(self.prim, "news:" + a["url"], "NEWS", f"PAPER ONLY | CRITICAL NEWS | {a['confirmation']}\n{a['title']}\n{a['source']}: {a['url']}\n"
                    f"Entries are blocked for: {'all assets' if a['assets'] == ['*'] else ', '.join(a['assets']) or 'no mapped asset'}. Exits continue.")


class Worker:
    def __init__(self, cfg: Config, engine: Engine | None = None, log=print):
        self.cfg, self.log = cfg, log
        self.lock = WriterLock(cfg.data_dir)
        self.e = engine or Engine(cfg, use_ws=True, log=log)
        self.tg = Telegram.from_env()
        self.stop = threading.Event()
        self.last: dict[str, int] = {}
        self.err: dict[str, str] = {}
        self.deadman, self.lab = Deadman.from_env(), None
        self.progress = time.monotonic()
        self.e.beat = self.beat
        self.last_bar = self.e.primary.val("SELECT MAX(bar_close) FROM scans WHERE book='primary'") or 0

    def beat(self) -> None:
        """Proof of life, also recorded in the middle of a long scan."""
        self.progress = time.monotonic()
        now = now_ms()
        if now - self.last.get("beat", 0) >= MIN:
            self.last["beat"] = now
            self.e.mkt.x("INSERT OR IGNORE INTO heartbeats VALUES('worker',?)", (now,))

    def watchdog(self) -> None:
        while not self.stop.wait(30):
            if time.monotonic() - self.progress > HANG:
                self.log(f"no progress for {HANG // 60} minutes; exiting so the service manager restarts the worker")
                os._exit(70)

    def announce(self) -> None:
        """Report the outage that just ended. The server itself cannot send anything while it is down."""
        now, prev = now_ms(), self.e.mkt.val("SELECT MAX(ts) FROM heartbeats WHERE component='worker'")
        self.e.mkt.x("INSERT OR IGNORE INTO heartbeats VALUES('start',?)", (now,))
        if prev and now - prev > 5 * MIN:
            enqueue(self.e.primary, f"downtime:{prev}", "SYSTEM", f"PAPER ONLY | WORKER WAS OFFLINE\nFrom about {pkt(prev)} to {pkt(now)} ({(now - prev) / MIN:.0f} minutes). It is running again.\n"
                    "Nothing was scanned and no exit was monitored in that time. No fills were invented for it.")

    def open_books(self) -> None:
        e, before = self.e, bool(self.e.books)
        fresh = not e.primary.val("SELECT COUNT(*) FROM accounts")
        try:
            e.open_books()
        except preflight.PreflightError:
            r = preflight.last(e.mkt)
            enqueue(e.primary, f"preflight:{now_ms() // DAY}:{','.join(r['failed'])}", "SYSTEM", "PAPER ONLY | WAITING TO OPEN ACCOUNTS\n" + "\n".join(x for x in preflight.lines(r) if not x.startswith("PASS")))
            raise
        if fresh and not before and e.books:
            enqueue(e.primary, "accounts-opened", "SYSTEM", "PAPER ONLY | VIRTUAL ACCOUNTS OPENED\nEvery exchange and required feed passed its check first.\n" + "\n".join(preflight.lines(preflight.last(e.mkt))))

    def research_db(self) -> DB | None:
        """Read-only view of the lab's records, which the separate research service writes."""
        if self.lab is None and self.cfg.db("research").exists():
            self.lab = DB(self.cfg.db("research"), "research", read_only=True)
        return self.lab

    def qualification(self) -> None:
        """Tell the owner about research milestones and any change of a strategy's standing."""
        e, lab = self.e, self.research_db()
        if lab:
            for r in lab.all("SELECT s.*, h.parent, h.statement FROM lab_status s JOIN lab_hypotheses h USING(hyp_id) WHERE s.id>? AND s.status IN ('SURVIVED_DEVELOPMENT','PROSPECTIVE_FAILED','OWNER_REVIEW') ORDER BY s.id",
                             (int(e.mkt.meta("lab_seen") or 0),)):
                enqueue(e.primary, f"lab:{r['id']}", "QUALIFICATION", f"PAPER ONLY | RESEARCH UPDATE | {r['status'].replace('_', ' ')}\n{r['hyp_id']} on {r['parent']}: {r['statement']}\n{r['note']}\nNo strategy was promoted.")
                e.mkt.set_meta("lab_seen", str(r["id"]))
        for r in e.primary.all("SELECT * FROM strategy_status_log WHERE status<>'experimental'"):
            enqueue(e.primary, f"strategy:{r['id']}", "QUALIFICATION", f"PAPER ONLY | STRATEGY STATUS | {r['version_id']} is now {r['status']}\n{r['note']}")

    def every(self, name: str, ms: int, fn, now: int) -> None:
        """Run a job on its own cadence. One failing job never stops protective monitoring."""
        if now - self.last.get(name, 0) < ms:
            return
        self.last[name] = now
        try:
            fn()
            self.err.pop(name, None)
        except Exception as x:
            msg = f"{type(x).__name__}: {x}"
            if self.err.get(name) != msg:
                self.log(f"[{name}] {msg}")
            self.err[name] = msg
            self.e.mkt.x("INSERT INTO feed_events(feed,ts,status,detail) VALUES(?,?,?,?)", (f"job_{name}", now, "error", msg[:500]))

    def tick(self) -> None:
        e, now = self.e, now_ms()
        self.beat()
        self.every("venues", 30 * MIN, lambda: self.log(f"venues: {e.refresh_venues()}"), now)
        self.every("fx", 5 * MIN, e.refresh_fx, now)
        self.every("books", MIN if e.books else 3 * MIN, self.open_books, now)
        self.every("control", 2_000, e.apply_control, now)
        self.every("monitor", 5_000, e.monitor, now)
        self.every("ws", 10_000, lambda: (e.start_ws(), e.drain_ws()), now)
        self.every("mark", MIN, e.mark_all, now)
        bar = now // BAR * BAR
        if e.books and bar > self.last_bar and now >= bar + SETTLE:
            self.last_bar = bar
            self.every("scan", 0, lambda: self.log(f"scan {bar}: {e.scan(bar)}"), now)
        self.every("feeds", MIN, self.feed_alarms, now)
        self.every("reports", MIN, lambda: reports.run_due(e.mkt, e.primary, e.exp, self.cfg, out_dir=self.cfg.data_dir / "reports", lab=self.research_db()), now)
        self.every("outbox", 15_000, lambda: flush(e.primary, self.tg), now)
        self.every("rejected", DAY, e.evaluate_rejected, now)
        self.every("prune", DAY, lambda: (store.prune(e.mkt, now), store.thin_equity(e.exp, now)), now)
        self.every("review", HOUR, lambda: run_daily(e.exp, self.cfg, now, e.mkt.val("SELECT MIN(ts) FROM heartbeats WHERE component='worker'")), now)
        self.every("qualification", 5 * MIN, self.qualification, now)
        if self.deadman:
            self.every("deadman", 5 * MIN, self.deadman.ping, now)

    def feed_alarms(self) -> None:
        """One alert when a feed goes late and one when it recovers."""
        db, now = self.e.mkt, now_ms()
        for r in db.all("SELECT * FROM feeds"):
            if r["last_success"] is None and r["feed"] in feeds.OPTIONAL:
                continue  # never worked from this server; the coverage section says so, without an alarm
            late = r["last_success"] is None or now - r["last_success"] > r["budget_ms"]
            key, was = f"alarm:{r['feed']}", db.meta(f"alarm:{r['feed']}")
            if late and was != "late":
                db.set_meta(key, "late")
                enqueue(self.e.primary, f"feed:{r['feed']}:{now // MIN}", "FEED", f"PAPER ONLY | FEED DOWN | {r['feed']}\n{(r['last_error'] or 'no recent success')[:200]}\n{'This source is extra context; entries do not depend on it.' if r['feed'] in feeds.OPTIONAL or r['kind'] == 'context' else 'Entries that need it are blocked.'} Exit monitoring continues.")
            elif not late and was == "late":
                db.set_meta(key, "ok")
                enqueue(self.e.primary, f"feed-ok:{r['feed']}:{now // MIN}", "FEED", f"PAPER ONLY | FEED RESTORED | {r['feed']}")

    def run(self) -> None:
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: self.stop.set())
        self.log("paper worker started; no order submission exists in this software")
        self.announce()
        threading.Thread(target=self.watchdog, daemon=True, name="watchdog").start()
        Collector(self.cfg, self.e, self.stop, self.log).start()
        while not self.stop.is_set():
            self.tick()
            self.stop.wait(1)
        if self.e.ws:
            self.e.ws.stop_flag.set()
        self.e.mark_all()
        self.lock.release()
        self.log("paper worker stopped cleanly")
