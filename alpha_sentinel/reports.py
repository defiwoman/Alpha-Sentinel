"""Scheduled reports in Asia/Karachi. One report per kind and window, whatever restarts happen."""
from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta

from .db import DB, j
from .money import D
from .news import feeds
from .notify import enqueue
from .research.stats import review_verdict, summarize
from .timeutil import DAY, HOUR, MIN, PKT, from_ms, now_ms, pkt, to_ms

BANNER = "PAPER ONLY. Simulated research record. Not advice and not an instruction to trade."
METHOD = {"base": "Baseline breakout (reference)", "ict": "1 ICT", "smc": "2 Smart Money Concepts", "wyckoff": "3 Wyckoff", "elliott": "4 Elliott Wave", "vsa": "5 Volume Spread Analysis",
          "fib": "6 Fibonacci", "flow": "7 Order flow", "q-trend": "8 Quant: trend", "q-revert": "8 Quant: mean reversion", "q-volbreak": "8 Quant: volatility breakout", "q-relstr": "8 Quant: relative strength"}


def schedule(now: int) -> list[tuple[str, int, int]]:
    """Most recent (kind, window_start, window_end) of each report due at or before now."""
    d = from_ms(now, PKT).replace(second=0, microsecond=0, minute=0)

    def last(hour, weekday=None):
        x = d.replace(hour=hour)
        while to_ms(x) > now or (weekday is not None and x.weekday() != weekday):
            x -= timedelta(days=1)
        return x
    m, e, w = last(9), last(23), last(19, 6)
    return [("morning", to_ms(m - timedelta(hours=10)), to_ms(m)), ("daily", to_ms(e - timedelta(days=1)), to_ms(e)), ("weekly", to_ms(w - timedelta(days=7)), to_ms(w))]


def uptime(db: DB, a: int, b: int) -> float | None:
    """Share of minutes with a worker heartbeat, counted from the first heartbeat ever seen."""
    first = db.val("SELECT MIN(ts) FROM heartbeats WHERE component='worker'")
    if first is None or first >= b:
        return None
    a = max(a, first)
    n = db.val("SELECT COUNT(DISTINCT ts/60000) FROM heartbeats WHERE component='worker' AND ts>=? AND ts<?", (a, b))
    return min(1.0, n / max(1, (b - a) // MIN))


def scan_stats(db: DB, book: str, a: int, b: int) -> dict:
    rows = db.all("SELECT * FROM scans WHERE book=? AND bar_close>=? AND bar_close<?", (book, a, b))
    gates, regime, unsc, gaps, sysb = Counter(), Counter(), Counter(), Counter(), Counter()
    for r in rows:
        gates.update(json.loads(r["gate_failures"]))
        c = json.loads(r["coverage"])
        regime.update(c["regime"])
        unsc.update(c["unscanned"].keys())
        gaps.update(c["news_gaps"])
        sysb.update(c["systemic"])
    return {"scans": len(rows), "expected": (b - a) // (15 * MIN), "assets": max((r["assets"] for r in rows), default=0), "min_scanned": min((r["scanned"] for r in rows), default=0),
            "setups": sum(r["setups"] for r in rows), "gates": dict(gates.most_common()), "regime": dict(regime.most_common()), "unscanned": dict(unsc.most_common(12)),
            "news_gaps": dict(gaps), "systemic": dict(sysb)}


def closed(db: DB, account: str, a: int = 0, b: int = 1 << 60) -> list[dict]:
    out = [json.loads(r["payload"]) for r in db.all("SELECT payload FROM positions WHERE account_id=? AND state='CLOSED' AND closed_at>=? AND closed_at<? ORDER BY closed_at", (account, a, b))]
    return [t | {"r": float(t["r"]), "pnl_usd": float(t["pnl_usd"])} for t in out]


def open_at(db: DB, account: str, t: int) -> int:
    return db.val("SELECT COUNT(*) FROM positions WHERE account_id=? AND opened_at<=? AND (closed_at IS NULL OR closed_at>?)", (account, t, t))


def account_lines(db: DB, book: str, a: int, b: int) -> list[str]:
    L = []
    for r in db.all("SELECT account_id, size FROM accounts WHERE book=? ORDER BY CAST(size AS REAL)", (book,)):
        e1 = db.one("SELECT * FROM equity WHERE account_id=? AND ts<=? ORDER BY ts DESC LIMIT 1", (r["account_id"], b))
        e0 = db.one("SELECT * FROM equity WHERE account_id=? AND ts<=? ORDER BY ts DESC LIMIT 1", (r["account_id"], a)) or \
            db.one("SELECT * FROM equity WHERE account_id=? ORDER BY ts LIMIT 1", (r["account_id"],))
        if not e1:
            continue
        t = summarize(closed(db, r["account_id"], a, b), False)
        h = [x["kind"] for x in db.all("SELECT kind FROM halts WHERE account_id=? AND cleared_at IS NULL", (r["account_id"],))]
        n = open_at(db, r["account_id"], b)
        L.append(f"USD {r['size']}: equity {D(e1['equity']):.2f} (change {D(e1['equity']) - D(e0['equity']):+.2f}), cash {D(e1['cash']):.2f}, drawdown {float(e1['drawdown']):.2%}, "
                 f"open {n}, closed {t['n']}" + (f", net {t['net_pnl_usd']:+.2f}, fees {t['fees_usd']:.2f}" if t["n"] else "") + (f", halts {', '.join(h)}" if h else "") + (" [stale marks]" if e1["stale"] else ""))
    return L or ["No accounts yet. They open once every enabled venue has a real USD conversion rate."]


def expected_scans(a: int, b: int, first: int | None) -> int:
    """Bar closes in [a, b) from the bar in which the worker first ran."""
    q = 15 * MIN
    a = max(a, first // q * q) if first is not None else b
    return max(0, -(-b // q) + a // -q)


def scan_lines(mkt: DB, db: DB, book: str, a: int, b: int, eligible: int) -> list[str]:
    s, up = scan_stats(db, book, a, b), uptime(mkt, a, b)
    first = mkt.val("SELECT MIN(ts) FROM heartbeats WHERE component='worker'")
    exp = expected_scans(a, b, first)
    L = [f"Scans {s['scans']} of {exp} expected since the worker first ran; worker uptime {'unavailable' if up is None else f'{up:.1%}'}."]
    if s["scans"] == 0 and exp == 0:
        return ["The worker was not running yet in this window, so nothing was scanned."]
    if s["scans"] == 0:
        return L + ["No completed scans. This is scanner downtime, not an absence of opportunities."]
    L.append(f"Assets tracked {s['assets']}; fewest scanned in one pass {s['min_scanned']}; setups {s['setups']}.")
    if s["gates"]:
        L.append("Gate failures (reference account): " + ", ".join(f"{k} {v}" for k, v in s["gates"].items()))
    if s["regime"]:
        L.append("Regime checks failed (asset-scans): " + ", ".join(f"{k} {v}" for k, v in s["regime"].items()))
    opened = db.val("SELECT COUNT(DISTINCT signal_id) FROM positions WHERE account_id LIKE ? AND opened_at>=? AND opened_at<?", (book + ":%", a, b))
    if opened:
        L.append(f"Paper entries opened: {opened}.")
    why = "no strategy version has passed historical validation, so primary entries are not permitted" if not eligible else \
        "no setup was confirmed" if not s["setups"] else "every setup failed at least one hard gate; most common: " + next(iter(s["gates"]), "none")
    if not opened:
        L.append(f"Main reason for staying in cash: {why}.")
    comp = not s["unscanned"] and not s["news_gaps"] and s["scans"] >= exp
    L.append("Data coverage: complete." if comp else "Data coverage: INCOMPLETE. " + "; ".join(filter(None, [
        "not scanned: " + ", ".join(s["unscanned"]) if s["unscanned"] else "", "news feeds missing: " + ", ".join(s["news_gaps"]) if s["news_gaps"] else "",
        f"{exp - s['scans']} scans missed" if s["scans"] < exp else ""])))
    return L


def experimental_lines(exp: DB, a: int, b: int, cfg) -> list[str]:
    L = [f"EXPERIMENTAL PAPER TRADING, USD {cfg.reference} account per methodology (forward, price-only, not validated, never counted toward review):"]
    for r in exp.all("SELECT account_id, book FROM accounts WHERE size=? AND book<>'primary' ORDER BY book", (str(cfg.reference),)):
        w, al = summarize(closed(exp, r["account_id"], a, b), False), summarize(closed(exp, r["account_id"], 0, b), False)
        n = open_at(exp, r["account_id"], b)
        rate = "unavailable" if al["win_rate"] is None else f"{al['win_rate']:.0%}"
        L.append(f"  {METHOD.get(r['book'], r['book'])}: window {w['n']} closed" + (f" {w['total_r']:+.2f}R" if w["n"] else "") + f"; all {al['n']} closed" + (f" {al['total_r']:+.2f}R" if al["n"] else "") + f", win rate {rate}, open {n}")
    return L


def review_lines(mkt: DB, prim: DB, exp: DB, a: int, b: int, cfg, limit: int = 40) -> list[str]:
    """Every closed trade, expired entry and rejection reason in the window, winners and losers alike."""
    L, trades, expired, rejects = [], [], Counter(), Counter()
    for db in dict.fromkeys((prim, exp)):
        for r in db.all("SELECT account_id, book FROM accounts WHERE size=?", (str(cfg.reference),)):
            trades += [t | {"book": r["book"]} for t in closed(db, r["account_id"], a, b)]
            expired[r["book"]] += db.val("SELECT COUNT(*) FROM order_events e JOIN orders o USING(order_id) WHERE o.account_id=? AND e.event='ENTRY_EXPIRED' AND e.ts>=? AND e.ts<?", (r["account_id"], a, b))
            for d in db.all("SELECT reasons FROM decisions WHERE account_id=? AND outcome<>'OPEN_ORDER' AND ts>=? AND ts<?", (r["account_id"], a, b)):
                rejects.update(x.split(":")[0] for x in json.loads(d["reasons"]))
    trades.sort(key=lambda t: t["r"])
    shown = trades if len(trades) <= limit else trades[:limit // 2] + trades[-(limit // 2):]
    for t in shown:
        unit, entry = float(t["loss_per_unit"]), float(t["entry"])
        ev = mkt.val("SELECT COUNT(*) FROM calendar WHERE cancelled_at IS NULL AND event_time BETWEEN ? AND ?", (t["opened_at"], t["closed_at"]))
        L.append(f"  {t['book']} {t['asset']} {t['version_id']}: {t['r']:+.2f}R, exit {t['exit_reason']}, best {(float(t['mfe']) - entry) / unit:+.2f}R, worst {(float(t['mae']) - entry) / unit:+.2f}R, "
                 f"held {(t['closed_at'] - t['opened_at']) / HOUR:.1f}h, slippage USD {float(t['slip_usd']):.2f}, scheduled events while open {ev}")
    if len(shown) < len(trades):
        L.append(f"  Showing the {len(shown) // 2} worst and best of {len(trades)}. The CSV export has all of them.")
    L = L or ["  No trades closed."]
    n = +expired
    L.append("  Expired entries: " + (", ".join(f"{k} {v}" for k, v in n.items()) or "none"))
    return L + ["  Rejections by reason: " + (", ".join(f"{k} {v}" for k, v in rejects.most_common(12)) or "none")]


def context_lines(mkt: DB, now: int) -> list[str]:
    from .strategies.base import SymbolContext, regime
    from .market.store import load
    L, btc = [], None
    for asset in ("BTC", "ETH", "SOL", "HYPE"):
        got = None
        for r in mkt.all("SELECT venue, symbol FROM instruments WHERE asset=? ORDER BY venue", (asset,)):
            fr = {tf: load(mkt, r["venue"], r["symbol"], tf, 1500) for tf in ("1d", "4h", "1h", "15m")}
            if len(fr["15m"]) and len(fr["1d"]):
                got = (r, SymbolContext(asset, fr))
                break
        if not got:
            L.append(f"{asset}: no candle data")
            continue
        r, c = got
        btc = btc or (c if asset == "BTC" else None)
        s = c["15m"].s
        t = int(s.ct[-1])
        g = regime(c, btc, t)
        chg = f", {s.c[-1] / s.c[-97] - 1:+.1%} over 24h" if len(s) > 97 else ""
        L.append(f"{asset}: {s.c[-1]:.8g} on {r['venue']} at {pkt(t)}{chg}; " + ", ".join(f"{k}={'unknown' if v is None else 'yes' if v else 'no'}" for k, v in g.items()) + (" [STALE]" if now - t > 30 * MIN else ""))
    return L


def feed_lines(mkt: DB, now: int) -> list[str]:
    bad = [r for r in mkt.all("SELECT * FROM feeds ORDER BY feed") if r["last_success"] is None or r["last_error"] or now - r["last_success"] > r["budget_ms"]]
    return ["Feeds: all reporting within budget." if not bad else "Feeds failing or late: " + "; ".join(f"{r['feed']} (last ok {pkt(r['last_success'])})" for r in bad)]


def upcoming(mkt: DB, a: int, b: int) -> list[str]:
    return [f"{pkt(e['event_time'])} {e['title']} [{e['reliability']}]" for e in mkt.all("SELECT * FROM calendar WHERE cancelled_at IS NULL AND event_time BETWEEN ? AND ? ORDER BY event_time", (a, b))]


def build(kind: str, mkt: DB, prim: DB, exp: DB, cfg, a: int, b: int, now: int, fixture: bool = False, lab: DB | None = None) -> tuple[str, dict]:
    elig = prim.val("SELECT COUNT(*) FROM strategies WHERE status='primary'")
    head = {"morning": "Overnight summary", "daily": "Daily ledger summary", "weekly": "Weekly research comparison"}[kind]
    L = [("FIXTURE DATA. NOT REAL RESULTS.\n" if fixture else "") + f"Alpha Sentinel | {head}", BANNER, f"Window {pkt(a)} to {pkt(b)}", ""]
    L += ["VALIDATED PAPER TRADING (primary A1 accounts)", *account_lines(prim, "primary", a, b), "", "Scanner", *scan_lines(mkt, prim, "primary", a, b, elig), *feed_lines(mkt, now), ""]
    if kind == "morning":
        L += ["Derivatives and flows (context only, never a trade trigger)", *feeds.intel_context(mkt, now), ""]
        L += ["Market context", *context_lines(mkt, now), "", "Events in the next 48 hours", *(upcoming(mkt, now, now + 2 * DAY) or ["None listed in the stored calendar."])]
        dev = exp.all("SELECT s.asset, s.version_id, s.venue, s.known_at, d.outcome, d.reasons FROM signals s JOIN decisions d USING(signal_id) WHERE d.account_id LIKE ? AND d.account_id NOT LIKE 'primary:%' AND s.known_at>=? ORDER BY s.known_at DESC LIMIT 10", (f"%:{cfg.reference}", a))
        L += ["", "Recent experimental setups", *([f"{pkt(r['known_at'])} {r['asset']} {r['version_id']} on {r['venue']}: {r['outcome']} {', '.join(json.loads(r['reasons'])[:3])}" for r in dev] or ["None."])]
    news = mkt.all("SELECT * FROM news WHERE severity='high' AND first_observed>=? AND first_observed<? ORDER BY first_observed DESC LIMIT 8", (a, b))
    L += ["", "High-severity news", *([f"[{n['confirmation']}] {n['title']} {n['url']}" for n in news] or ["None stored. " + ("" if mkt.val("SELECT COUNT(*) FROM feeds WHERE kind='news' AND last_success IS NOT NULL") else "No news feed has succeeded yet, so this is not evidence of a quiet market.")])]
    L += ["", *experimental_lines(exp, a, b, cfg)]
    if kind != "daily":
        L += ["", "Market intelligence coverage", *feeds.intel_lines(mkt, now)]
    if kind == "weekly":
        from .research import review
        from .research.lab import report_lines
        L += ["", "HISTORICAL RESEARCH LAB", *(report_lines(lab, a, b) if lab else ["The research service has not produced any records yet."])]
        L += ["", "Daily review notes on experimental paper trades", *review.note_lines(exp, a, b)]
        L += ["", f"Trade review, USD {cfg.reference} accounts, worst first (R before exit costs for best and worst)", *review_lines(mkt, prim, exp, a, b, cfg)]
        L += ["", "Rejected setups, hypothetical outcomes (kept apart from results)"]
        for r in exp.all("SELECT s.version_id v, COUNT(*) n, SUM(h.outcome='TRADE') t, AVG(h.r) r FROM hypothetical h JOIN signals s USING(signal_id) GROUP BY v ORDER BY v"):
            L.append(f"  {r['v']}: {r['n']} evaluated, {r['t']} would have filled, mean {'unavailable' if r['r'] is None else format(r['r'], '+.2f') + 'R'}")
        v = progress(prim, cfg, now)
        L += ["", f"Review progress: {v['days']:.0f} of 90 forward days, {v['verdict']['metrics']['n']} of 200 closed A1 trades. Not eligible for review." if not v["verdict"]["eligible_for_manual_review"]
              else "Minimums met: a manual review report may be prepared. Nothing is activated."]
    return "\n".join(L), {"scan": scan_stats(prim, "primary", a, b), "uptime": uptime(mkt, a, b)}


def progress(prim: DB, cfg, now: int) -> dict:
    acc = f"primary:{cfg.reference}"
    tr = [t for t in closed(prim, acc) if t["label"] == "PRIMARY_A1"]
    start = prim.val("SELECT MIN(ts) FROM strategy_status_log WHERE status='primary'")
    stressed = [t | {"r": t["r"] - (float(t["fees_usd"]) + float(t["slip_usd"])) / float(t["planned_loss_usd"])} for t in tr]
    dd = max((float(r["drawdown"]) for r in prim.all("SELECT drawdown FROM equity WHERE account_id=?", (acc,))), default=0.0)
    bands, violations = set(), 0
    for t in tr:
        x = json.loads(prim.val("SELECT payload FROM signals WHERE signal_id=?", (t["signal_id"],)))["features"].get("atr_percentile")
        if x is not None:
            bands.add("low" if x < 0.33 else "high" if x > 0.67 else "mid")
        eq = D(json.loads(prim.val("SELECT snapshot FROM decisions WHERE signal_id=? AND account_id=?", (t["signal_id"], acc)))["equity"])
        violations += D(t["planned_loss_usd"]) > eq * cfg.risk.risk_per_trade * D("1.001")
    defects = int(prim.meta("open_critical_defects") or 0)  # maintained by hand from PROJECT_STATUS.md
    days = (now - start) / DAY if start else 0.0
    return {"days": days, "evidence_clock_started": start, "verdict": review_verdict(tr, stressed, days, dd, len(bands), violations, defects)}


def run_due(mkt: DB, prim: DB, exp: DB, cfg, now: int | None = None, out_dir=None, lab: DB | None = None) -> list[str]:
    now = now or now_ms()
    first = mkt.val("SELECT MIN(ts) FROM heartbeats WHERE component='worker'")
    made = []
    for kind, a, b in schedule(now):
        key = f"{kind}:{b}"
        if first is None or first > b or now - b > DAY or prim.one("SELECT 1 FROM reports WHERE key=?", (key,)):
            continue
        body, data = build(kind, mkt, prim, exp, cfg, a, b, now, fixture=prim.namespace == "fixture", lab=lab)
        if now - b > HOUR:
            body = f"LATE: generated {pkt(now)} after downtime\n" + body
        with prim.tx():
            prim.x("INSERT INTO reports VALUES(?,?,?,?,?,?,?)", (key, kind, a, b, now, body, j(data)))
            enqueue(prim, "report:" + key, "REPORT", body, now)
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / f"{from_ms(b, PKT):%Y-%m-%d_%H%M}_{kind}.txt").write_text(body, encoding="utf-8")
        made.append(key)
    return made
