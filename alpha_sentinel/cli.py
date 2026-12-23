from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path

from . import __version__, config
from .timeutil import iso, now_ms


def _env_file() -> None:
    """Minimal .env reader. Existing environment variables win."""
    p = config.ROOT / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            k, eq, v = line.partition("=")
            if eq and not k.strip().startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def health(cfg) -> int:
    """Read every public source once and report exactly what answered."""
    from .adapters import ADAPTERS
    from .http_client import PublicHttp
    from .news import feeds
    from .db import DB
    http, ok = PublicHttp(timeout=12, retries=0), 0
    core = cfg.raw["universe"]["core"]
    for v, A in ADAPTERS.items():
        ad = A(http)
        try:
            skew, ins = ad.clock_skew(), {i.asset: i for i in ad.instruments().values()}
            print(f"{v:12} OK    {len(ins)} spot pairs, clock skew {skew} ms{'' if v in cfg.venues else ' (price check only)'}")
            ok += v in cfg.venues
            for a in core:
                if a not in ins:
                    print(f"{'':12}   {a}: UNSUPPORTED {getattr(ad, 'unsupported', {}).get(a, 'no verified spot pair')}")
                    continue
                q = ad.book(ins[a].symbol)
                p = q.problems(now_ms(), cfg.freshness[v])
                print(f"{'':12}   {a}: {ins[a].symbol} bid {q.bid} ask {q.ask} spread {float(q.spread_bps):.2f} bps {'; '.join(p) or 'fresh'} [{ins[a].mapping}]")
        except Exception as e:
            print(f"{v:12} FAIL  {type(e).__name__}: {e}")
    db = DB(":memory:", "market")
    feeds.collect(db, http, cfg)
    for r in db.all("SELECT * FROM feeds ORDER BY feed"):
        print(f"{r['feed']:20} {'OK  ' if not r['last_error'] else 'FAIL'}  {r['last_error'] or r['detail']}")
    print(f"{ok} of {len(cfg.venues)} execution venues reachable")
    return 0 if ok >= 2 else 1


def backup(cfg, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=False)
    for f in sorted(cfg.data_dir.glob("*.db")):
        src, dst = sqlite3.connect(f), sqlite3.connect(dest / f.name)
        with dst:
            src.backup(dst)
        res = dst.execute("PRAGMA integrity_check").fetchone()[0]
        dst.close(), src.close()
        print(f"{f.name}: {res}")


def restore(cfg, src: Path) -> None:
    """From a backup folder or one of the packed .tar.gz files."""
    from .db import WriterLock
    if src.is_file():
        import tarfile
        import tempfile
        with tempfile.TemporaryDirectory(dir=cfg.data_dir) as t:
            with tarfile.open(src) as a:
                a.extractall(t, filter="data")
            return restore(cfg, Path(t))
    if not list(src.glob("*.db")):
        raise SystemExit(f"no database found in {src}")
    lock = WriterLock(cfg.data_dir)
    try:
        for f in sorted(src.glob("*.db")):
            c = sqlite3.connect(f)
            if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise SystemExit(f"{f} is damaged; nothing further restored")
            c.close()
        for f in sorted(src.glob("*.db")):
            t = cfg.data_dir / f.name
            for x in (t, Path(f"{t}-wal"), Path(f"{t}-shm")):
                if x.exists():
                    x.rename(f"{x}.before-restore-{now_ms()}")
            shutil.copy2(f, t)
            print("restored", f.name)
    finally:
        lock.release()


def healthcheck(cfg, part: str) -> int:
    """Exit code for Docker. Quiet unless something is wrong."""
    from .ops import STALE, heartbeat
    if part == "dashboard":
        from .http_client import dashboard_answers
        ok = dashboard_answers(os.environ.get("ALPHA_DASHBOARD_PASSWORD", ""))
        if not ok:
            print("dashboard: no answer")
        return 0 if ok else 1
    if part == "ops":
        f = Path(os.environ.get("ALPHA_BACKUP_DIR", "/backups")) / "ops_state.json"
        ok = f.exists() and now_ms() - json.loads(f.read_text()).get("seen", 0) < 300_000
    else:
        hb = heartbeat(cfg, part)
        ok = hb is not None and now_ms() - hb < STALE[part]
    if not ok:
        print(f"{part}: no recent sign of life")
    return 0 if ok else 1


def lab_loop(cfg, log) -> None:
    """The research service: keep history current, then one bounded session a day at low priority."""
    import signal
    import threading
    from .db import DB, WriterLock
    from .market.history import fetch
    from .research import lab
    from .timeutil import DAY, HOUR
    os.nice(15)
    lock, stop = WriterLock(cfg.data_dir / "lab"), threading.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: (stop.set(), sys.exit(0)))
    db = DB(cfg.db("research"), "research")
    beat = lambda *_: db.x("INSERT OR IGNORE INTO heartbeats VALUES('research',?)", (now_ms(),))  # noqa: E731
    root, last = cfg.data_dir / "archive", 0
    while not stop.is_set():
        beat()
        try:
            uni = root / "universe.json"
            # The archive publishes whole months, so a weekly look for new files is plenty.
            if not uni.exists() or now_ms() - uni.stat().st_mtime * 1000 > 7 * DAY:
                fetch(root, 8, lambda m: (beat(), log(m)))
            if now_ms() - last >= DAY:
                log(f"research session: {lab.step(cfg, log, beat)}")
                last = now_ms()
        except Exception as e:
            log(f"research: {type(e).__name__}: {e}; trying again in an hour")
        stop.wait(HOUR / 1000)
    lock.release()


def main(argv=None) -> int:
    _env_file()
    ap = argparse.ArgumentParser(prog="alpha-sentinel", description="Paper-only crypto spot research. No live mode exists.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="offline FIXTURE run of the whole pipeline").add_argument("--out", type=Path)
    sub.add_parser("health", help="check every live public feed once")
    sub.add_parser("worker", help="run the persistent paper worker")
    sub.add_parser("preflight", help="live check of every exchange and required feed; creates no account")
    sub.add_parser("verify", help="deployment checklist from stored records")
    sub.add_parser("ops", help="backups and the independent worker alarm")
    sub.add_parser("lab", help="controlled research: one session now, a report, or the daily service").add_argument("action", choices=["run", "report", "service"])
    sub.add_parser("healthcheck", help="exit code for Docker").add_argument("part", choices=["worker", "dashboard", "ops", "research"])
    sub.add_parser("telegram-chats", help="show the chat id of whoever messaged your bot")
    d = sub.add_parser("dashboard", help="serve the read-only dashboard")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--port", type=int, default=8787)
    d.add_argument("--fixture", action="store_true", help="show the demo database, clearly labelled")
    r = sub.add_parser("report", help="preview a report without sending it")
    r.add_argument("kind", choices=["morning", "daily", "weekly"])
    r.add_argument("--fixture", action="store_true")
    sub.add_parser("notify-test", help="send one test notification (local preview unless Telegram is configured)")
    p = sub.add_parser("pause", help="emergency pause: block entries, cancel pending orders, keep exits running")
    p.add_argument("--note", required=True)
    v = sub.add_parser("review", help="record an owner review of a latched halt")
    v.add_argument("account")
    v.add_argument("halt", choices=["DRAWDOWN_PAUSE", "EMERGENCY_HALT", "MANUAL_PAUSE"])
    v.add_argument("--note", required=True)
    n = sub.add_parser("clear-news", help="clear a news item after review")
    n.add_argument("news_id")
    n.add_argument("--note", required=True)
    sub.add_parser("research", help="run the preregistered historical study").add_argument("--open-holdout", action="store_true", help="one-time final test of versions that passed; cannot be repeated")
    b = sub.add_parser("backup")
    b.add_argument("dest", type=Path)
    b = sub.add_parser("restore")
    b.add_argument("src", type=Path)
    sub.add_parser("status", help="accounts, halts and feeds")
    a = ap.parse_args(argv)
    cfg = config.load()
    from .db import DB
    if a.cmd == "demo":
        from .demo import run
        run(cfg, a.out).close()
    elif a.cmd == "health":
        return health(cfg)
    elif a.cmd == "preflight":
        from . import preflight
        r = preflight.standalone(cfg)
        print("\n".join(preflight.lines(r)))
        return 0 if r["ok"] else 1
    elif a.cmd == "verify":
        from .verify import main as verify
        return verify(cfg, Path(os.environ.get("ALPHA_BACKUP_DIR", "backups")))
    elif a.cmd == "ops":
        from .ops import Ops
        Ops(cfg, Path(os.environ.get("ALPHA_BACKUP_DIR", "backups")), log=lambda m: print(iso(now_ms()), m, flush=True)).run()
    elif a.cmd == "healthcheck":
        return healthcheck(cfg, a.part)
    elif a.cmd == "telegram-chats":
        from .notify import Telegram
        if not os.environ.get("TELEGRAM_BOT_TOKEN"):
            raise SystemExit("TELEGRAM_BOT_TOKEN is empty in .env")
        c = Telegram(os.environ["TELEGRAM_BOT_TOKEN"], "").chats()
        print("\n".join(f"chat id {i} ({k})" for i, k in c) or "Nobody has messaged the bot yet. Send it any message in Telegram, then run this again.")
    elif a.cmd == "lab":
        from .research import lab
        log = lambda m: print(iso(now_ms()), m, flush=True)  # noqa: E731
        if a.action == "service":
            lab_loop(cfg, log)
        elif a.action == "run":
            log(lab.step(cfg, log))
        else:
            print("\n".join(lab.report_lines(DB(cfg.db("research"), "research"), 0, now_ms())))
    elif a.cmd == "worker":
        from .worker import Worker
        Worker(cfg, log=lambda m: print(iso(now_ms()), m, flush=True)).run()
    elif a.cmd == "dashboard":
        import uvicorn
        from .web.app import create_app
        if a.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("ALPHA_DASHBOARD_PASSWORD"):
            raise SystemExit("refusing to bind beyond localhost without ALPHA_DASHBOARD_PASSWORD; see docs/OPERATIONS.md")
        uvicorn.run(create_app(cfg, fixture=a.fixture), host=a.host, port=a.port, log_level="warning", server_header=False)
    elif a.cmd == "report":
        from . import reports
        dbs = [DB(cfg.db("fixture"), "fixture")] * 3 if a.fixture else [DB(cfg.db(x), x) for x in ("market", "primary", "experimental")]
        now = now_ms() if not a.fixture else dbs[0].val("SELECT MAX(ts) FROM heartbeats")
        w = next(x for x in reports.schedule(now) if x[0] == a.kind)
        lab = DB(cfg.db("research"), "research", read_only=True) if not a.fixture and cfg.db("research").exists() else None
        print(reports.build(a.kind, *dbs, cfg, w[1], w[2], now, fixture=a.fixture, lab=lab)[0])
    elif a.cmd == "notify-test":
        from .notify import Telegram, enqueue, flush
        db, k = DB(cfg.db("primary"), "primary"), f"test:{now_ms()}"
        enqueue(db, k, "TEST", "PAPER ONLY | Alpha Sentinel test notification")
        flush(db, Telegram.from_env())
        m = db.one("SELECT state, receipt, last_error FROM outbox WHERE key=?", (k,))
        print(json.dumps(m))
        return 0 if m["state"] in ("DELIVERED", "LOCAL_PREVIEW") else 1
    elif a.cmd in ("pause", "review", "clear-news"):
        cmd = {"pause": "pause", "review": f"review {getattr(a, 'account', '')} {getattr(a, 'halt', '')}", "clear-news": f"clear-news {getattr(a, 'news_id', '')}"}[a.cmd]
        DB(cfg.db("primary"), "primary").x("INSERT INTO control(ts,command,note) VALUES(?,?,?)", (now_ms(), cmd, a.note))
        print("queued; the worker applies it within a few seconds, or at its next start if stopped")
    elif a.cmd == "research":
        from .research.run import main as research
        print(research(open_holdout=a.open_holdout)["holdout_status"])
    elif a.cmd == "backup":
        backup(cfg, a.dest)
    elif a.cmd == "restore":
        restore(cfg, a.src)
    elif a.cmd == "status":
        m, pr = DB(cfg.db("market"), "market"), DB(cfg.db("primary"), "primary")
        print("last heartbeat", iso(m.val("SELECT MAX(ts) FROM heartbeats")))
        for r in pr.all("SELECT account_id FROM accounts"):
            print(pr.one("SELECT account_id, equity, drawdown, stale FROM equity WHERE account_id=? ORDER BY ts DESC LIMIT 1", (r["account_id"],)),
                  [h["kind"] for h in pr.all("SELECT kind FROM halts WHERE account_id=? AND cleared_at IS NULL", (r["account_id"],))])
        for f in m.all("SELECT feed, last_success, last_error FROM feeds ORDER BY feed"):
            print(f"{f['feed']:20} last ok {iso(f['last_success'])} {f['last_error'] or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
