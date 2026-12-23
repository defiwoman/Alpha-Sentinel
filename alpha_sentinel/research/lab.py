"""Controlled research lab: bounded hypotheses about why strategies failed, tested once each.

Rules enforced here, not just documented:
* A hypothesis is registered with its full grid before any result exists, and is tested once.
* The locked holdout is never evaluated. Development data is cut before it, setups inside it are
  refused, and the database rejects any trial whose window touches it.
* Every test, good or bad, is stored in append-only tables.
* The number of tests raises the bar: p-values are multiplied by everything ever tried.
* The best possible outcome is OWNER_REVIEW. Nothing here can write a strategy status, and
  the paper-trading databases are only ever opened read-only.
"""
from __future__ import annotations

import hashlib
import json
import pickle
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np

from .. import config
from ..db import DB, j
from ..market.archive import Archive
from ..strategies.base import CONFIRMERS
from ..strategies.registry import STRATEGIES
from ..timeutil import DAY, HOUR, now_ms, utc_ms
from .diagnose import CAUSES, FOUND, UNKNOWN, diagnose_all, summary
from .run import PLAN, _member, _w, context, segments
from .sim import Costs, study
from .stats import block_bootstrap, summarize

DEV = (_w("train")[0], _w("validation")[1])
HOLDOUT = _w("holdout")
FOLDS = [utc_ms(y, m, 1) for y in range(2021, 2025) for m in (1, 7)] + [utc_ms(2025, 1, 1), DEV[1]]
FIRST_TEST = 3               # the first three half-years are only ever used for choosing
MIN_TRAIN = 30
PROSPECTIVE_DAYS = (180, 365)  # one look after 180 days; if there are under 30 trades, one last look after 365
PARENTS = [s for s, x in STRATEGIES.items() if not x.confirm]
OWN = {"smc": "smc", "vsa": "vsa", "flow": "orderflow", "q-trend": "quant", "q-relstr": "quant", "q-revert": "quant", "q-volbreak": "quant"}
FINAL = ("REJECTED", "INCONCLUSIVE", "PROSPECTIVE_FAILED", "OWNER_REVIEW")


class HoldoutViolation(Exception):
    pass


def refuse_holdout(cands) -> None:
    """Called immediately before every simulation. A setup may not start in or run into the holdout."""
    for c in cands:
        if c.known_at < HOLDOUT[1] and c.expires_at + c.hold_ms > HOLDOUT[0]:
            raise HoldoutViolation(f"{c.symbol} at {c.known_at} touches the locked holdout")


# -- hypotheses ---------------------------------------------------------------------------------

def book_of(sid: str) -> str:
    return sid.split("-intraday")[0].split("-swing")[0]


def menu(sid: str) -> list[dict]:
    """The complete, finite list of ideas that may ever be tested on one parent version."""
    s, own = STRATEGIES[sid], OWN.get(book_of(sid))
    conf = [c for c in CONFIRMERS if c != own]
    others = [p for p in PARENTS if STRATEGIES[p].horizon == s.horizon and STRATEGIES[p].family != s.family]
    out = [
        ("costs", "min_stop_pct", [0.01, 0.015, 0.025], "Costs are a smaller share of each risk unit when trades with tight stops are skipped."),
        ("entry_timing", "max_chase_atr", [0.1, 0.25], "Refusing to chase price far beyond the level improves entries."),
        ("entry_timing", "stop_room_atr", [0.5, 1.0], "Trades are stopped by noise; a wider initial stop, with size reduced to keep risk equal, helps."),
        ("risk_reward", "min_rr", [2.5, 3.0], "A more distant target pays for the losses better."),
        ("exit_timing", "hold_mult", [0.25, 0.5], "If a setup works it works quickly, so a shorter time limit helps."),
        ("regime", "vol_band", ["low", "mid", "high"], "The setup only works in one volatility regime."),
        ("regime", "require", ["weekly_above_ema20", "ema200_slope_up", "higher_low"], "The setup needs a stronger prevailing trend."),
        ("redundancy", "confirm", [[c] for c in conf], "One independent confirmation from another methodology adds value."),
        ("redundancy", "confirm_pair", [[a, b] for i, a in enumerate(conf) for b in conf[i + 1:]], "Two independent confirmations from other methodologies add value."),
    ]
    out += [("weak_evidence", "agree", others[i:i + 3], "The setup works when a different methodology signalled the same coin within the previous day.") for i in range(0, len(others), 3)]
    return [{"parent": sid, "cause": a, "change": b, "grid": c, "statement": d} for a, b, c, d in out]


def hyp_id(spec: dict) -> str:
    x = {"parent": spec["parent"], "parent_hash": STRATEGIES[spec["parent"]].spec_hash(), "change": spec["change"], "grid": spec["grid"], "plan": "lab-1"}
    return "H" + hashlib.sha256(j(x).encode()).hexdigest()[:12]


def propose(db: DB, results: dict, limits: dict, now: int) -> list[str]:
    """Register the next few untested ideas, within daily, weekly and lifetime budgets.

    Causes actually found for a parent come first, and methodologies take turns so none is neglected.
    """
    n = lambda since: db.val("SELECT COUNT(*) FROM lab_hypotheses WHERE registered_at>?", (since,))  # noqa: E731
    room = min(limits["per_day"] - n(now - 20 * HOUR), limits["per_week"] - n(now - 7 * DAY), limits["lifetime"] - n(0))
    if room <= 0:
        return []
    diag, have = diagnose_all(results), {r["hyp_id"] for r in db.all("SELECT hyp_id FROM lab_hypotheses")}
    used = Counter(r["family"] for r in db.all("SELECT family FROM lab_hypotheses"))
    pool = []
    for sid in PARENTS:
        s = results["studies"].get(sid)
        if not s or s["train"]["base"]["n"] + s["validation"]["base"]["n"] < 2 * MIN_TRAIN:
            continue  # too rare to test any filter on; it needs more forward data, not more variants
        for k, m in enumerate(menu(sid)):
            if hyp_id(m) not in have:
                pool.append((diag[sid][m["cause"]][0] != FOUND, -(s["validation"]["base"]["expectancy_r"] or -9), k, sid, m))
    out = []
    while pool and len(out) < room:
        pick = min(pool, key=lambda p: (used[STRATEGIES[p[3]].family], *p[:4]))
        pool.remove(pick)
        m, sid = pick[4], pick[3]
        st = STRATEGIES[sid]
        status, ev = diag[sid][m["cause"]]
        reason = f"{CAUSES[m['cause']]}: {'found' if status == FOUND else 'not clearly shown' if status != UNKNOWN else 'not measurable'} in {sid} ({ev})"
        with db.tx():
            db.x("INSERT INTO lab_hypotheses VALUES(?,?,?,?,?,?,?,?)", (hyp_id(m), sid, st.family, m["change"], m["statement"], reason, j(m), now))
            set_status(db, hyp_id(m), "REGISTERED", f"grid {m['grid']} fixed before testing", now)
        used[st.family] += 1
        out.append(hyp_id(m))
    return out


def set_status(db: DB, hid: str, status: str, note: str, now: int) -> None:
    db.x("INSERT INTO lab_status(ts,hyp_id,status,note) VALUES(?,?,?,?)", (now, hid, status, note))


def status_of(db: DB, hid: str) -> str | None:
    return db.val("SELECT status FROM lab_status WHERE hyp_id=? ORDER BY id DESC LIMIT 1", (hid,))


# -- applying one change -----------------------------------------------------------------------------

def transform(cands: list, change: str, val, all_c: dict) -> list:
    """The parent's setups with one change applied. Uses only what was known at each decision."""
    if change == "min_stop_pct":
        return [c for c in cands if (c.close - c.stop) / c.close >= val]
    if change == "max_chase_atr":
        return [replace(c, max_entry=min(c.max_entry, c.level + val * c.atr)) for c in cands]
    if change == "stop_room_atr":
        return [replace(c, stop=c.stop - val * c.atr) for c in cands if c.stop - val * c.atr > 0]
    if change == "hold_mult":
        return [replace(c, hold_ms=int(c.hold_ms * val)) for c in cands]
    if change == "vol_band":
        lo, hi = {"low": (0, 0.33), "mid": (0.33, 0.67), "high": (0.67, 1.01)}[val]
        return [c for c in cands if (x := c.features.get("atr_percentile")) is not None and lo <= x < hi]
    if change == "require":
        return [c for c in cands if c.features.get(val) is True]
    if change in ("confirm", "confirm_pair"):
        return [c for c in cands if all(CONFIRMERS[k](c.features) for k in val)]
    if change == "agree":
        t = np.sort(np.array([c.known_at for c in all_c.get(val, [])], np.int64))
        return [c for c in cands if np.searchsorted(t, c.known_at, "right") > np.searchsorted(t, c.known_at - DAY, "left")]
    if change in ("min_rr", None):
        return cands
    raise ValueError(change)


def costs(cfg, change, val, mult=1.0) -> Costs:
    return Costs.of(cfg, mult=mult, min_rr=float(val) if change == "min_rr" else 2.0)


# -- data ------------------------------------------------------------------------------------------------

class Data:
    """Symbols one at a time, so memory stays small on a shared or free server."""

    def __init__(self, root: Path, cache: Path, stage: str, start: int = 0, end: int = 0):
        self.root, self.stage, self.start, self.end = root, stage, start, end
        self.uni = json.loads((root / "universe.json").read_text())
        self.arc = Archive(root, http=object())
        key = j([sorted(s.spec_hash() for s in STRATEGIES.values()), self.uni["membership"] if stage != "development" else
                 {k: v for k, v in self.uni["membership"].items() if k < "2025-04-01"}, stage, end])
        self.hash = hashlib.sha256(key.encode()).hexdigest()[:16]
        self.cache = cache / f"{stage}-{self.hash}"
        self.cache.mkdir(parents=True, exist_ok=True)
        self._btc = None

    def series(self, sym: str):
        s = self.arc.load(sym)
        # Development never sees a bar from the holdout. Later windows need earlier bars to warm up
        # indicators; setups inside the holdout are discarded below and refused again before simulation.
        return s.until(DEV[1]) if self.stage == "development" else s.until(self.end)

    def _keep(self, c) -> bool:
        if self.stage == "development":
            return DEV[0] <= c.known_at and c.expires_at + c.hold_ms < DEV[1]
        return self.start <= c.known_at and c.expires_at + c.hold_ms < self.end

    def symbols(self) -> list[str]:
        return [s for s in self.uni["members"] if self.arc.has(s, "15m")]

    def load(self, sym: str) -> tuple[dict, dict[str, list]]:
        """bars by segment and every parent's setups for one symbol (cached)."""
        whole = self.series(sym)
        if not len(whole):
            return {}, {}
        segs = [s for s in segments(whole) if not s.problems()]
        f = self.cache / f"{sym}.pkl"
        if f.exists():
            return {s.symbol: s for s in segs}, pickle.loads(f.read_bytes())
        if self._btc is None:
            self._btc = context(self.series("BTCUSDT"))
        out: dict[str, list] = {}
        for seg in segs:
            ctx = self._btc if sym == "BTCUSDT" else context(seg)
            for sid in PARENTS:
                out.setdefault(sid, []).extend(c for c in STRATEGIES[sid].detect(ctx, self._btc) if c.regime_ok and self._keep(c) and _member(self.uni, seg.symbol, c.known_at))
        f.write_bytes(pickle.dumps(out))
        return {s.symbol: s for s in segs}, out


def run_variants(data: Data, specs: list[dict], cfg, progress=None) -> dict:
    """(parent, change, value index, cost multiple) -> trades. Index -1 is the unchanged parent."""
    out: dict[tuple, list] = {}
    for sym in data.symbols():
        bars, all_c = data.load(sym)
        for m in specs:
            base = all_c.get(m["parent"], [])
            for i, val in [(-1, None), *enumerate(m["grid"])]:
                ch = None if i < 0 else m["change"]
                cs = transform(base, ch, val, all_c)
                refuse_holdout(cs)
                for mult in (1.0, 2.0):
                    k = (m["parent"], None if i < 0 else m["change"], j(val), mult)
                    if (k, sym) in out:
                        continue
                    out[(k, sym)] = study(bars, cs, costs(cfg, ch, val, mult))[0]
        if progress:
            progress()
    merged: dict[tuple, list] = {}
    for (k, _), tr in out.items():
        merged.setdefault(k, []).extend(tr)
    return merged


# -- evaluation -----------------------------------------------------------------------------------------------

def _between(tr, a, b):
    return [t for t in tr if a <= t["opened_at"] and t["closed_at"] < b]  # purge trades that straddle a boundary


def _mean(tr):
    return float(np.mean([t["r"] for t in tr])) if tr else None


def walk_forward(trades: dict, m: dict) -> dict:
    """Choose the grid value on all earlier half-years, then score it on the next one only."""
    get = lambda i, mult=1.0: trades.get((m["parent"], None if i < 0 else m["change"], j(None if i < 0 else m["grid"][i]), mult), [])  # noqa: E731
    oos, oos2, base, picks = [], [], [], []
    for f in range(FIRST_TEST, len(FOLDS) - 1):
        a, b = FOLDS[f], FOLDS[f + 1]
        score = {i: _mean(x) for i in range(len(m["grid"])) if len(x := _between(get(i), FOLDS[0], a)) >= MIN_TRAIN}
        base += _between(get(-1), a, b)
        if not score:
            picks.append(None)
            continue
        i = max(score, key=score.get)
        picks.append({"value": m["grid"][i], "train_r": score[i]})
        oos += _between(get(i), a, b)
        oos2 += _between(get(i, 2.0), a, b)
    return {"oos": oos, "oos_double": oos2, "parent": base, "picks": picks}


def judge(tr: list, tr2: list, parent: list, tests: int, train_r: float | None) -> tuple[str, dict, list[str]]:
    """The study's own qualification gates, plus a multiple-testing penalty and a comparison with the parent."""
    q, s, p = PLAN["qualify"], summarize(tr), summarize(parent, False)
    boot = block_bootstrap([t["r"] for t in tr], [t["opened_at"] for t in tr], reps=20_000) if tr else {"ci": None}
    p1 = None if not boot.get("ci") else min(1.0, boot["p_le_zero"] + 1 / 20_000)
    adj = None if p1 is None else min(1.0, p1 * tests)
    fail = []
    if s["n"] < q["min_trades"] or not boot.get("ci"):
        fail.append(f"only {s['n']} out-of-sample trades, or too few separate weeks")
    else:
        if (s["profit_factor"] or 0) < q["profit_factor"]:
            fail.append(f"profit factor {s['profit_factor'] or 0:.2f} below {q['profit_factor']}")
        if boot["ci"][0] <= 0:
            fail.append(f"95% interval {boot['ci'][0]:+.2f}R to {boot['ci'][1]:+.2f}R is not above zero")
        if (_mean(tr2) or -1) <= 0:
            fail.append("not positive at doubled costs")
        if train_r is not None and train_r <= 0:
            fail.append("training expectancy not positive")
        if p["n"] and s["expectancy_r"] <= p["expectancy_r"]:
            fail.append("no better than its unchanged parent")
        if adj > 0.05:
            fail.append(f"p-value {adj:.2f} after allowing for {tests} tests")
    keep = ("n", "win_rate", "wilson95", "expectancy_r", "profit_factor", "avg_win_r", "avg_loss_r", "max_losing_streak", "median_hold_h")
    metrics = {"variant": {k: s.get(k) for k in keep} | {"ci95": boot.get("ci"), "double_cost_r": _mean(tr2)}, "parent": {k: p.get(k) for k in keep},
               "tests_counted": tests, "p_raw": p1, "p_adjusted": adj, "failures": fail}
    status = "PASSED" if not fail else "INCONCLUSIVE" if fail[0].startswith("only") else "REJECTED"
    return status, metrics, fail


def tests_so_far(db: DB) -> int:
    return len(STRATEGIES) + db.val("SELECT COUNT(*) FROM lab_hypotheses")


def record(db: DB, hid: str, stage: str, window, data_hash: str, metrics: dict, status: str, note: str, now: int) -> None:
    with db.tx():
        db.x("INSERT INTO lab_trials(ts,hyp_id,stage,window_start,window_end,data_hash,metrics) VALUES(?,?,?,?,?,?,?)", (now, hid, stage, *window, data_hash, j(metrics)))
        set_status(db, hid, status, note, now)


def pending(db: DB, status: str) -> list[dict]:
    return [r | {"m": json.loads(r["spec"])} for r in db.all("SELECT * FROM lab_hypotheses ORDER BY registered_at, hyp_id") if status_of(db, r["hyp_id"]) == status]


def test_development(db: DB, cfg, root: Path, log=print, now=now_ms, progress=None) -> int:
    todo = pending(db, "REGISTERED")
    if not todo:
        return 0
    data = Data(root, cfg.data_dir / "lab", "development")
    trades = run_variants(data, [h["m"] for h in todo], cfg, progress)
    n = tests_so_far(db)
    for h in todo:
        w = walk_forward(trades, h["m"])
        tr = [x["train_r"] for x in w["picks"] if x]
        st, metrics, fail = judge(w["oos"], w["oos_double"], w["parent"], n, tr[-1] if tr else None)
        metrics["picks"] = w["picks"]
        status = "SURVIVED_DEVELOPMENT" if st == "PASSED" else st
        note = "; ".join(fail) or "passed every development gate on data already seen; now waits for fresh data"
        record(db, h["hyp_id"], "walk-forward", DEV, data.hash, metrics, status, note, now())
        log(f"{h['hyp_id']} {h['parent']} {h['kind']}: {status} ({note})")
    return len(todo)


def test_prospective(db: DB, cfg, root: Path, log=print, now=now_ms) -> int:
    """Fresh data only: after registration and after the holdout. At most two looks, fixed in advance."""
    done = 0
    for h in pending(db, "SURVIVED_DEVELOPMENT"):
        start = max(h["registered_at"], HOLDOUT[1])
        end = Archive(root, http=object()).load("BTCUSDT")
        end = int(end.ct[-1])
        looks = db.val("SELECT COUNT(*) FROM lab_trials WHERE hyp_id=? AND stage LIKE 'prospective%'", (h["hyp_id"],))
        if looks >= len(PROSPECTIVE_DAYS) or end - start < PROSPECTIVE_DAYS[looks] * DAY:
            continue
        end = start + PROSPECTIVE_DAYS[looks] * DAY
        first = json.loads(db.val("SELECT metrics FROM lab_trials WHERE hyp_id=? AND stage='walk-forward'", (h["hyp_id"],)))
        val = [p["value"] for p in first["picks"] if p][-1]
        m = h["m"] | {"grid": [val]}
        data = Data(root, cfg.data_dir / "lab", "prospective", start, end)
        t = run_variants(data, [m], cfg)
        g = lambda ch, v, mult: t.get((m["parent"], ch, j(v), mult), [])  # noqa: E731
        st, metrics, fail = judge(g(m["change"], val, 1.0), g(m["change"], val, 2.0), g(None, None, 1.0), max(1, db.val("SELECT COUNT(DISTINCT hyp_id) FROM lab_status WHERE status='SURVIVED_DEVELOPMENT'")), None)
        last = looks + 1 == len(PROSPECTIVE_DAYS)
        status = "OWNER_REVIEW" if st == "PASSED" else "SURVIVED_DEVELOPMENT" if st == "INCONCLUSIVE" and not last else "PROSPECTIVE_FAILED"
        note = "; ".join(fail) or "passed on fresh data. Only you can decide whether to register it as a new version; nothing was activated"
        record(db, h["hyp_id"], f"prospective-{looks + 1}", (start, end), data.hash, metrics | {"value": val}, status, note, now())
        log(f"{h['hyp_id']} {h['parent']}: {status} ({note})")
        done += 1
    return done


def store_diagnosis(db: DB, results: dict, now: int) -> None:
    src = str(results["generated_at"])
    with db.tx():
        for sid, d in diagnose_all(results).items():
            for c, (st, ev) in d.items():
                db.x("INSERT OR IGNORE INTO lab_diagnosis VALUES(?,?,?,?,?,?)", (sid, c, st, ev, src, now))


def results_file(cfg) -> dict:
    p = cfg.data_dir / "backtest" / "results.json"
    return json.loads((p if p.exists() else config.ROOT / "docs" / "research_results.json").read_text())


def step(cfg, log=print, progress=None) -> dict:
    """One bounded research session."""
    db, t0 = DB(cfg.db("research"), "research"), time.time()
    try:
        res, root = results_file(cfg), cfg.data_dir / "archive"
        store_diagnosis(db, res, now_ms())
        if not (root / "universe.json").exists():
            return {"status": "waiting for the history download"}
        new = propose(db, res, cfg.raw["lab"], now_ms())
        n = test_development(db, cfg, root, log, progress=progress)
        p = test_prospective(db, cfg, root, log)
        return {"registered": len(new), "tested": n, "prospective": p, "seconds": round(time.time() - t0)}
    finally:
        db.close()


# -- reporting --------------------------------------------------------------------------------------------------

def report_lines(db: DB, a: int, b: int) -> list[str]:
    """Weekly section. Failures are listed with the same prominence as successes."""
    tot = Counter(status_of(db, r["hyp_id"]) for r in db.all("SELECT hyp_id FROM lab_hypotheses"))
    L = [f"Hypotheses registered so far {sum(tot.values())}: " + (", ".join(f"{k.lower().replace('_', ' ')} {v}" for k, v in sorted(tot.items())) or "none") + ".",
         "Historical backtests on data already seen. Not forward results, never counted toward review, and never promoted automatically."]
    rows = db.all("SELECT t.*, h.parent, h.kind, h.statement, h.reason FROM lab_trials t JOIN lab_hypotheses h USING(hyp_id) WHERE t.ts>=? AND t.ts<? ORDER BY t.id", (a, b))
    f = lambda x, s="+.2f": "n/a" if x is None else format(x, s)  # noqa: E731
    for r in rows:
        m = json.loads(r["metrics"])
        v, p = m["variant"], m["parent"]
        L.append(f"  {r['hyp_id']} on {r['parent']} ({r['kind']}, {r['stage']}): {r['statement']} Out of sample {v['n']} trades, {f(v['expectancy_r'])}R each, win rate {f(v['win_rate'], '.0%')}; "
                 f"unchanged parent {p['n']} trades, {f(p['expectancy_r'])}R. " + ("FAILED: " + "; ".join(m["failures"]) if m["failures"] else "Passed this stage") + ".")
    if not rows:
        L.append("  No experiment finished in this window.")
    d: dict = {}
    for r in db.all("SELECT * FROM lab_diagnosis WHERE source=(SELECT source FROM lab_diagnosis ORDER BY ts DESC LIMIT 1)"):
        d.setdefault(r["version_id"], {})[r["cause"]] = (r["status"], r["evidence"])
    return L + (["Why the registered versions failed:", *("  " + x for x in summary(d))] if d else [])
