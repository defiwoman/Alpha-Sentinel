"""Read-only dashboard API. Databases are opened read-only and only GET is routed."""
from __future__ import annotations

import base64
import contextlib
import csv
import io
import json
import os
import secrets
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import reports
from ..config import Config
from ..db import DB, NamespaceError
from ..market import store
from ..news import feeds as intel
from ..research.lab import report_lines
from ..research.stats import summarize
from ..strategies.registry import UNEVALUATED
from ..timeutil import DAY, now_ms

HERE = Path(__file__).parent / "static"
EXPORTS = {"decisions": "exp", "fills": "exp", "positions": "exp", "ledger": "exp", "equity": "exp", "scans": "prim", "signals": "exp", "hypothetical": "exp",
           "strategies": "exp", "trials": "bt", "news": "mkt", "calendar": "mkt", "feeds": "mkt", "universe": "mkt", "outbox": "prim", "halts": "exp"}
CSP = "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"


def create_app(cfg: Config, fixture: bool = False) -> FastAPI:
    app = FastAPI(title="Alpha Sentinel", docs_url=None, redoc_url=None, openapi_url=None)
    allowed = {"localhost", "127.0.0.1", "[::1]", "testserver", *filter(None, os.environ.get("ALPHA_ALLOWED_HOSTS", "").split(","))}
    password = os.environ.get("ALPHA_DASHBOARD_PASSWORD", "")

    def open_ro(ns: str) -> DB:
        ns = "fixture" if fixture else ns
        try:
            return DB(cfg.db(ns), ns, read_only=True)
        except (NamespaceError, Exception) as e:
            raise HTTPException(503, f"{ns} database is not available yet. Start the worker{' or run the demo' if fixture else ''}.") from e

    class Dbs:
        def __enter__(self):
            self.mkt = open_ro("market")
            self.prim = self.mkt if fixture else open_ro("primary")
            self.exp = self.mkt if fixture else open_ro("experimental")
            return self

        def __exit__(self, *_):
            for d in {id(x): x for x in (self.mkt, self.prim, self.exp)}.values():
                d.close()

        def book(self, b: str) -> DB:
            return self.prim if b == "primary" else self.exp

    def clock(d) -> int:
        return (d.mkt.val("SELECT MAX(ts) FROM heartbeats") or now_ms()) if fixture else now_ms()

    @app.middleware("http")
    async def guard(req: Request, nxt):
        host = req.headers.get("host", "")
        name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
        if name not in allowed:
            return JSONResponse({"detail": "host not allowed"}, 421)
        if req.method not in ("GET", "HEAD"):
            return JSONResponse({"detail": "read-only dashboard"}, 405)
        if password:
            try:
                given = base64.b64decode(req.headers.get("authorization", "").removeprefix("Basic ")).decode().partition(":")[2]
            except ValueError:
                given = ""
            if not secrets.compare_digest(given.encode(), password.encode()):
                return JSONResponse({"detail": "authentication required"}, 401, {"WWW-Authenticate": 'Basic realm="Alpha Sentinel"'})
        r = await nxt(req)
        r.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return r

    @app.get("/api/overview")
    def overview():
        with Dbs() as d:
            now = clock(d)
            acc = []
            for db in {id(x): x for x in (d.prim, d.exp)}.values():
                for a in db.all("SELECT * FROM accounts ORDER BY book, CAST(size AS REAL)"):
                    aid = a["account_id"]
                    e = db.one("SELECT * FROM equity WHERE account_id=? ORDER BY ts DESC LIMIT 1", (aid,))
                    s = summarize(reports.closed(db, aid), False)
                    acc.append({"account": aid, "book": a["book"], "size": a["size"], "equity": e, "stats": s, "open": db.val("SELECT COUNT(*) FROM positions WHERE account_id=? AND state='OPEN'", (aid,)),
                                "halts": [h["kind"] for h in db.all("SELECT kind FROM halts WHERE account_id=? AND cleared_at IS NULL", (aid,))], "funding": json.loads(a["funding"])})
            feeds = [f | {"ok": f["last_success"] is not None and not f["last_error"] and now - f["last_success"] <= f["budget_ms"]} for f in d.mkt.all("SELECT * FROM feeds ORDER BY kind, feed")]
            hb = d.mkt.val("SELECT MAX(ts) FROM heartbeats")
            elig = d.prim.val("SELECT COUNT(*) FROM strategies WHERE status='primary'")
            return {"fixture": fixture, "now": now, "heartbeat": hb, "worker_alive": hb is not None and now - hb < 180_000, "uptime_24h": reports.uptime(d.mkt, now - DAY, now),
                    "uptime_7d": reports.uptime(d.mkt, now - 7 * DAY, now), "last_scan": d.prim.val("SELECT MAX(bar_close) FROM scans"), "last_candle": d.mkt.val("SELECT MAX(ingested_at) FROM candles"),
                    "accounts": acc, "feeds": feeds, "eligible": elig, "reference": str(cfg.reference), "scan_lines": reports.scan_lines(d.mkt, d.prim, "primary", now - DAY, now, elig),
                    "calendar": d.mkt.all("SELECT kind,title,event_time,reliability FROM calendar WHERE cancelled_at IS NULL AND event_time>? ORDER BY event_time LIMIT 12", (now,)),
                    "intel": intel.coverage(d.mkt, now), "methods": reports.METHOD, "incidents": d.mkt.all("SELECT * FROM incidents WHERE resolved_at IS NULL"), "config": cfg.version, "progress": reports.progress(d.prim, cfg, now)}

    @app.get("/api/equity")
    def equity(book: str = "primary"):
        with Dbs() as d:
            db, out = d.book(book), {}
            for a in db.all("SELECT account_id, size FROM accounts WHERE book=? ORDER BY CAST(size AS REAL)", (book,)):
                n = db.val("SELECT COUNT(*) FROM equity WHERE account_id=?", (a["account_id"],))
                step = max(1, n // 1500)
                out[a["size"]] = db.all("SELECT ts, equity, drawdown, stale FROM (SELECT *, ROW_NUMBER() OVER (ORDER BY ts) k FROM equity WHERE account_id=?) WHERE k%?=0 OR k=? ORDER BY ts",
                                        (a["account_id"], step, n))
            return out

    @app.get("/api/positions")
    def positions(book: str = "primary", state: str = "OPEN"):
        with Dbs() as d:
            db = d.book(book)
            rows = db.all("SELECT account_id, payload FROM positions WHERE state=? AND account_id LIKE ? ORDER BY opened_at DESC LIMIT 300", (state, book + ":%"))
            return [json.loads(r["payload"]) | {"account": r["account_id"]} for r in rows]

    @app.get("/api/decisions")
    def decisions(book: str = "primary", outcome: str = "", limit: int = 100):
        with Dbs() as d:
            rows = d.book(book).all("SELECT d.signal_id, d.account_id, d.ts, d.outcome, d.label, d.score, d.reasons, s.asset, s.symbol, s.venue, s.version_id, s.horizon FROM decisions d JOIN signals s USING(signal_id) "
                                    "WHERE d.account_id=? AND (?='' OR d.outcome=?) ORDER BY d.ts DESC LIMIT ?", (f"{book}:{cfg.reference}", outcome, outcome, min(limit, 500)))
            return [r | {"reasons": json.loads(r["reasons"])} for r in rows]

    @app.get("/api/decision/{signal_id}")
    def decision(signal_id: str, book: str = "primary"):
        with Dbs() as d:
            db = d.book(book)
            sig = db.one("SELECT * FROM signals WHERE signal_id=?", (signal_id,))
            if not sig:
                raise HTTPException(404, "signal not found")
            c = json.loads(sig["payload"])
            tr = c["trigger_ms"]
            tf = "1h" if tr > 900_000 else "15m"
            s = store.load(d.mkt, sig["venue"], sig["symbol"], tf, 160, until=c["known_at"] + 60 * tr)
            return {"signal": sig | {"payload": c}, "accounts": [r | {k: json.loads(r[k]) for k in ("score_detail", "gates", "reasons", "snapshot")} for r in
                    db.all("SELECT * FROM decisions WHERE signal_id=? AND account_id LIKE ? ORDER BY account_id", (signal_id, book + ":%"))],
                    "fills": db.all("SELECT f.* FROM fills f JOIN positions p USING(position_id) WHERE p.signal_id=? AND f.account_id LIKE ? ORDER BY f.ts", (signal_id, book + ":%")),
                    "orders": db.all("SELECT e.* FROM order_events e JOIN orders o USING(order_id) WHERE o.signal_id=? AND o.account_id LIKE ? ORDER BY e.id", (signal_id, book + ":%")),
                    "hypothetical": db.one("SELECT * FROM hypothetical WHERE signal_id=?", (signal_id,)), "tf": tf,
                    "candles": [[int(s.t[i]), float(s.o[i]), float(s.h[i]), float(s.l[i]), float(s.c[i])] for i in range(len(s))]}

    @app.get("/api/instruments")
    def instruments():
        with Dbs() as d:
            return d.mkt.all("SELECT c.venue, c.symbol, i.asset, i.mapping, MAX(c.t) last FROM candles c JOIN instruments i USING(venue, symbol) WHERE c.tf='1d' GROUP BY c.venue, c.symbol ORDER BY i.asset, c.venue")

    @app.get("/api/candles")
    def candles(venue: str, symbol: str, tf: str = "1h", limit: int = 400):
        with Dbs() as d:
            s = store.load(d.mkt, venue, symbol, tf, min(limit, 1500))
            return [[int(s.t[i]), float(s.o[i]), float(s.h[i]), float(s.l[i]), float(s.c[i]), float(s.v[i])] for i in range(len(s))]

    @app.get("/api/universe")
    def universe():
        with Dbs() as d:
            day = d.mkt.val("SELECT MAX(day) FROM universe")
            return {"day": day, "rows": d.mkt.all("SELECT * FROM universe WHERE day=? ORDER BY rank", (day,))}

    @app.get("/api/news")
    def news():
        with Dbs() as d:
            return d.mkt.all("SELECT * FROM news ORDER BY first_observed DESC, published_at DESC LIMIT 100")

    @app.get("/api/reports")
    def report_list():
        with Dbs() as d:
            return d.prim.all("SELECT r.key, r.kind, r.window_end, r.body, o.state, o.receipt, o.last_error, o.attempts FROM reports r LEFT JOIN outbox o ON o.key='report:'||r.key ORDER BY r.window_end DESC LIMIT 60")

    @app.get("/api/outbox")
    def outbox():
        with Dbs() as d:
            return d.prim.all("SELECT * FROM outbox ORDER BY created_at DESC LIMIT 100")

    @app.get("/api/research")
    def research():
        p = cfg.data_dir / "backtest" / "results.json"
        if not p.exists():
            p = Path(__file__).resolve().parents[2] / "docs" / "research_results.json"
        res = json.loads(p.read_text()) if p.exists() else None
        lines = ["The research service has not produced any records yet."]
        if not fixture and cfg.db("research").exists():
            with contextlib.closing(DB(cfg.db("research"), "research", read_only=True)) as lab:
                lines = report_lines(lab, 0, now_ms())
        return {"results": res, "unevaluated": UNEVALUATED, "lab": lines}

    @app.get("/api/export/{table}.csv")
    def export(table: str, book: str = "primary"):
        if table not in EXPORTS:
            raise HTTPException(404, "unknown export")
        with Dbs() as d:
            where = EXPORTS[table]
            if where == "bt":
                db = open_ro("backtest")
            else:
                db = d.mkt if where == "mkt" else d.prim if where == "prim" or book == "primary" else d.exp
            cols = [r["name"] for r in db.all(f"PRAGMA table_info({table})")]
            sql, args = f"SELECT * FROM {table}", ()
            if "account_id" in cols:
                sql, args = sql + " WHERE account_id LIKE ?", (book + ":%",)
            elif "book" in cols:
                sql, args = sql + " WHERE book=?", (book,)
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["namespace", *cols])
            for r in db.x(sql, args):
                w.writerow([db.namespace, *("'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and not _num(v) else v for v in r)])
            if where == "bt":
                db.close()
            return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{db.namespace}_{table}.csv"'})

    @app.get("/healthz")
    def healthz():
        with Dbs() as d:
            hb = d.mkt.val("SELECT MAX(ts) FROM heartbeats")
            ok = hb is not None and (fixture or now_ms() - hb < 180_000)
            return JSONResponse({"worker_alive": ok, "heartbeat": hb}, 200 if ok else 503)

    @app.get("/")
    def index():
        return FileResponse(HERE / "index.html")

    app.mount("/static", StaticFiles(directory=HERE), name="static")
    return app


def _num(v: str) -> bool:
    try:
        float(v)
        return True
    except ValueError:
        return False
