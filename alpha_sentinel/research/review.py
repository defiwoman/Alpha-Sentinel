"""Daily review of paper trading, one permanent record per methodology book. Plain arithmetic, no AI service."""
from __future__ import annotations

import json
from collections import Counter

from ..db import DB, j
from ..reports import closed
from ..strategies.registry import STRATEGIES
from ..timeutil import DAY, PKT, from_ms, period_start
from .stats import summarize


def _shape(t: dict) -> dict:
    u, e = float(t["loss_per_unit"]), float(t["entry"])
    return {"asset": t["asset"], "version": t["version_id"], "r": round(t["r"], 3), "exit": t["exit_reason"], "best_r": round((float(t["mfe"]) - e) / u, 2),
            "worst_r": round((float(t["mae"]) - e) / u, 2), "hours": round((t["closed_at"] - t["opened_at"]) / 3_600_000, 1)}


def review_book(db: DB, book: str, ref: str, a: int, b: int) -> dict:
    acc = f"{book}:{ref}"
    tr = [_shape(t) for t in closed(db, acc, a, b)]
    al = summarize(closed(db, acc, 0, b), False)
    reasons, near = Counter(), []
    for d in db.all("SELECT d.reasons, d.gates, d.snapshot, s.asset, s.version_id FROM decisions d JOIN signals s USING(signal_id) WHERE d.account_id=? AND d.outcome<>'OPEN_ORDER' AND d.ts>=? AND d.ts<?", (acc, a, b)):
        rs = json.loads(d["reasons"])
        reasons.update(r.split(":")[0] for r in rs)
        if len(rs) == 1:
            near.append({"asset": d["asset"], "version": d["version_id"], "only_failure": rs[0]})
    unfilled = db.val("SELECT COUNT(*) FROM orders WHERE account_id=? AND state='CANCELLED' AND updated_at>=? AND updated_at<?", (acc, a, b))
    vs = tuple(v for v in STRATEGIES if v.split("-intraday")[0].split("-swing")[0] == book)
    hyp = db.one(f"SELECT COUNT(*) n, SUM(h.outcome='TRADE') filled, AVG(h.r) mean_r FROM hypothetical h JOIN signals s USING(signal_id) WHERE s.version_id IN ({','.join('?' * len(vs))}) AND h.evaluated_at>=? AND h.evaluated_at<?",
                 (*vs, a, b)) if vs else None
    notes = []
    lose = [t for t in tr if t["r"] <= 0]
    if x := sum(t["best_r"] >= 1 for t in lose):
        notes.append(f"{x} of {len(lose)} losing trades had been at least 1R ahead: look at exit timing")
    if x := sum(t["worst_r"] <= -0.9 and t["hours"] <= 1 for t in lose):
        notes.append(f"{x} of {len(lose)} losing trades failed within an hour: look at entry timing")
    if near:
        notes.append(f"{len(near)} setups failed only one gate: " + ", ".join(f"{k} {v}" for k, v in Counter(n["only_failure"].split(":")[0] for n in near).most_common(3)))
    if hyp and hyp["mean_r"] is not None:
        notes.append(f"{hyp['filled']} rejected or missed setups would have averaged {hyp['mean_r']:+.2f}R (hypothetical)")
    return {"closed": tr, "all_time": {k: al.get(k) for k in ("n", "win_rate", "expectancy_r", "total_r", "profit_factor")}, "rejections": dict(reasons), "near_misses": near[:20],
            "unfilled_entries": unfilled, "hypothetical": hyp, "notes": notes}


def run_daily(db: DB, cfg, now: int, first: int | None) -> int:
    """Review every finished Karachi day since the worker first ran, once each (at most the last seven)."""
    if first is None:
        return 0
    n, today = 0, period_start(now, "day")
    for k in range(7, 0, -1):
        a = today - k * DAY
        if a + DAY <= first:
            continue
        day = from_ms(a, PKT).date().isoformat()
        for r in db.all("SELECT DISTINCT book FROM accounts WHERE book<>'primary' ORDER BY book"):
            if db.one("SELECT 1 FROM reviews WHERE day=? AND book=?", (day, r["book"])):
                continue
            db.x("INSERT INTO reviews VALUES(?,?,?,?)", (day, r["book"], j(review_book(db, r["book"], str(cfg.reference), a, a + DAY)), now))
            n += 1
    return n


def note_lines(db: DB, a: int, b: int) -> list[str]:
    L = []
    for r in db.all("SELECT * FROM reviews WHERE created_at>=? AND created_at<? ORDER BY day, book", (a, b)):
        L += [f"  {r['day']} {r['book']}: {x}" for x in json.loads(r["payload"])["notes"]]
    return L or ["  Nothing notable was recorded."]
