"""Preregistered historical research run on the real Binance archive.

The plan below is fixed in code before results exist. Strategies have no fitted
parameters, so walk-forward folds measure stability, not tuning. The holdout is opened
only for strategies that pass validation, and every opening is logged.
"""
from __future__ import annotations

import gc
import hashlib
import json
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .. import config
from ..db import DB, j
from ..indicators import ema
from ..market.archive import Archive
from ..market.series import Series
from ..money import D, ONE
from ..portfolio import Portfolio
from ..strategies.base import CONFIRMERS, SymbolContext
from ..strategies.registry import BOOKS, STRATEGIES, register
from ..timeutil import DAY, from_ms, now_ms, utc_ms
from .sim import Costs, closed_trades, replay, study
from .stats import max_drawdown, summarize

PLAN = {
    "id": "plan-2026-12-23",
    "windows": {"train": ["2021-01-01", "2023-07-01"], "validation": ["2023-07-01", "2025-04-01"], "holdout": ["2025-04-01", "2026-12-01"]},
    "folds_months": 6,
    "execution": "15m bars, Binance USDT spot; taker fee both sides; modelled spread, slippage and depth",
    "qualify": {"min_trades": 30, "profit_factor": 1.3, "bootstrap_mean_r_lower_above": 0.0, "double_cost_expectancy_above": 0.0,
                "train_expectancy_above": 0.0},
    "multiple_testing": "All registered versions are reported. Holdout p-values are Holm-adjusted across all strategies tested, not only those opened.",
    "scenarios": ["base", "double_costs", "delay_1_bar", "missed_30pct", "weekly_outage"],
    "news": "price-only: point-in-time news cannot be reconstructed",
}
_G: dict = {}


def _w(name):
    a, b = PLAN["windows"][name]
    f = lambda x: utc_ms(*map(int, x.split("-")))  # noqa: E731
    return f(a), f(b)


def segments(s: Series, max_gap: int = 3 * DAY) -> list[Series]:
    """A multi-day gap ends an instrument. Relistings may be a different token under the same ticker."""
    cut = np.flatnonzero(np.diff(s.t) > max_gap) + 1
    e = [0, *cut.tolist(), len(s)]
    out = []
    for i in range(len(e) - 1):
        x = s.cut(e[i], e[i + 1])
        x.symbol = s.symbol if i == len(e) - 2 and i == 0 else f"{s.symbol}#{i + 1}"
        out.append(x)
    return out


def context(s: Series) -> SymbolContext:
    base = s.symbol.split("#")[0].removesuffix("USDT")
    suffix = "#" + s.symbol.split("#")[1] if "#" in s.symbol else ""
    return SymbolContext(base + suffix, {"15m": s, **{k: s.resample(k) for k in ("1h", "4h", "1d")}})


def _member(universe: dict, sym: str, t: int) -> bool:
    root = sym.split("#")[0]
    if root in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "HYPEUSDT"):
        return True
    d = from_ms(t)
    return root in universe["membership"].get(f"{d.year}-{(d.month - 1) // 3 * 3 + 1:02d}-01", ())


def _detect(args):
    root, sym = args
    arc = Archive(Path(root))
    uni = json.loads((Path(root) / "universe.json").read_text())
    btc = _G.get("btc") or _G.setdefault("btc", context(arc.load("BTCUSDT")))
    out = {}
    for seg in segments(arc.load(sym)):
        probs = seg.problems()
        if probs:
            out.setdefault("_problems", []).append([seg.symbol, probs])
            continue
        ctx = btc if sym == "BTCUSDT" else context(seg)
        for sid, st in STRATEGIES.items():
            if st.confirm:
                continue  # derived from the anchor below
            out.setdefault(sid, []).extend(c for c in st.detect(ctx, btc) if _member(uni, seg.symbol, c.known_at))
    for sid, st in STRATEGIES.items():
        if st.confirm:
            anchor = f"{sid.split('-')[1]}-{st.horizon}-v1"
            keep = [c for c in out.get(anchor, []) if all(CONFIRMERS[n](c.features) for n in st.confirm)]
            out[sid] = [type(c)(**(c.__dict__ | {"version_id": sid, "family": st.family})) for c in keep]
    return sym, out


def detect_all(root: Path, cache: Path, workers: int = 4) -> tuple[dict, list]:
    key = hashlib.sha256(("".join(s.spec_hash() for s in STRATEGIES.values()) + (root / "universe.json").read_text()).encode()).hexdigest()[:16]
    p = cache / f"candidates-{key}.pkl"
    if p.exists():
        return pickle.loads(p.read_bytes())
    syms = json.loads((root / "universe.json").read_text())["members"]
    allc, problems = {sid: [] for sid in STRATEGIES}, []
    with ProcessPoolExecutor(workers) as ex:
        for sym, res in ex.map(_detect, [(str(root), s) for s in syms]):
            problems += res.pop("_problems", [])
            for sid, cs in res.items():
                allc[sid] += cs
    cache.mkdir(parents=True, exist_ok=True)
    p.write_bytes(pickle.dumps((allc, problems)))
    return allc, problems


def in_window(cs, name):
    a, b = _w(name)
    return [c for c in cs if a <= c.known_at and c.expires_at + c.hold_ms < b]  # purge labels crossing the boundary


def load_bars(root: Path, symbols) -> dict[str, Series]:
    out = {}
    arc = Archive(root)
    for r in sorted({s.split("#")[0] for s in symbols}):
        for seg in segments(arc.load(r)):
            out[seg.symbol] = seg
    return out


def scenario(name: str, bars, cs, cfg):
    k = Costs.of(cfg)
    if name == "double_costs":
        k = Costs.of(cfg, mult=2.0)
    elif name == "delay_1_bar":
        k = Costs.of(cfg, delay_bars=1)
    elif name == "weekly_outage":
        k = Costs.of(cfg, outage=True)
    elif name == "missed_30pct":
        cs = [c for c in cs if int(c.signal_id[:8], 16) % 10 >= 3]
    return study(bars, cs, k)


def _study_one(args):
    root, sid, cs_by_window = args
    cfg = config.load()
    bars = _G.get("bars") or _G.setdefault("bars", load_bars(Path(root), json.loads((Path(root) / "universe.json").read_text())["members"]))
    out = {}
    for w, cs in cs_by_window.items():
        res = {}
        for sc in PLAN["scenarios"]:
            tr, rej = scenario(sc, bars, cs, cfg)
            m = summarize(tr, bootstrap=sc == "base")
            if sc == "base":
                m["rejected"] = rej
                m["ambiguous_bars"] = sum(t["ambiguous"] for t in tr)
                m["exits"] = {k: sum(t["exit_reason"] == k for t in tr) for k in ("STOP", "TARGET", "TIME", "DELISTED")}
                m["by_asset"] = _group(tr, lambda t: t["asset"])
                m["by_year"] = _group(tr, lambda t: str(from_ms(t["opened_at"]).year))
                m["by_volatility"] = _group(tr, lambda t: "unknown" if t["atr_pct_rank"] is None else ("high" if t["atr_pct_rank"] > 0.67 else "low" if t["atr_pct_rank"] < 0.33 else "mid"))
                m["folds"] = _group(tr, lambda t: f"{from_ms(t['opened_at']).year}H{1 + (from_ms(t['opened_at']).month > 6)}")
                m["mae_r_median_winners"] = float(np.median([t["mae_r"] for t in tr if t["r"] > 0])) if any(t["r"] > 0 for t in tr) else None
                m["mfe_r_median_losers"] = float(np.median([t["mfe_r"] for t in tr if t["r"] <= 0])) if any(t["r"] <= 0 for t in tr) else None
            res[sc] = m
        out[w] = res
    return sid, out


def _group(tr, key):
    g: dict[str, list] = {}
    for t in tr:
        g.setdefault(key(t), []).append(t["r"])
    return {k: {"n": len(v), "mean_r": float(np.mean(v)), "win_rate": float(np.mean(np.array(v) > 0))} for k, v in sorted(g.items())}


def qualifies(res: dict) -> tuple[bool, list[str]]:
    q, v, t = PLAN["qualify"], res["validation"]["base"], res["train"]["base"]
    fail = []
    if v["n"] < q["min_trades"]:
        fail.append(f"validation n={v['n']} < {q['min_trades']}")
    if v["n"]:
        if not (v["profit_factor"] or 0) >= q["profit_factor"]:
            fail.append("validation profit factor below 1.3")
        ci = (v["bootstrap"] or {}).get("ci")
        if not ci or ci[0] <= 0:
            fail.append("validation bootstrap lower bound not above zero")
        if not (res["validation"]["double_costs"]["expectancy_r"] or -1) > 0:
            fail.append("not positive at doubled costs")
    if not (t["expectancy_r"] or -1) > 0:
        fail.append("training expectancy not positive")
    return not fail, fail


def fx_table(root: Path):
    """USD per USDT from USDCUSDT, capped at par so a USDC depeg never inflates equity."""
    d = Archive(root).load("USDCUSDT", "1d")

    def fx(ccy, t):
        if ccy != "USDT":
            return ONE if ccy == "USD" else None
        i = int(d.idx_at(t))
        return D(round(min(1.0, 1 / d.c[i]), 6)) if i >= 0 else None
    return fx


def corr_table(root: Path, symbols):
    daily = {}
    for sym, s in load_bars(root, symbols).items():
        x = s.resample("1d")
        daily[sym.replace("USDT", "")] = (x.ct, np.r_[np.nan, np.diff(np.log(x.c))])
    memo = {}

    def corr(a, b, t):
        k = (*sorted((a, b)), t // DAY)
        if k not in memo:
            va, vb = [], []
            for n, out in ((a, va), (b, vb)):
                ct, r = daily.get(n, (np.array([]), np.array([])))
                e = int(np.searchsorted(ct, t, side="right"))
                out.extend(r[max(0, e - 60):e])
            memo[k] = float(np.corrcoef(va, vb)[0, 1]) if len(va) == len(vb) == 60 and not np.isnan(va + vb).any() else None
        return memo[k]
    return corr


def _replay_one(args):
    root, out_dir, book, cs, a, b = args
    cfg = config.load()
    path = Path(out_dir) / f"{book}.db"
    for x in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        x.unlink(missing_ok=True)
    db = DB(path, "backtest")
    db.x("PRAGMA synchronous=OFF")
    register(db)
    root = Path(root)
    bars = load_bars(root, {c.symbol for c in cs} | {"BTCUSDT"})
    fx = fx_table(root)
    ports = [Portfolio.open(db, cfg, book, z, {"binance": "USDT"}, lambda c: fx(c, a), a) for z in cfg.sizes]
    db.many("INSERT OR IGNORE INTO signals VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [(c.signal_id, book, c.version_id, c.family, c.horizon, c.venue, c.symbol, c.asset, c.known_at, j(c.to_dict()), a) for c in cs if c.regime_ok])
    replay(ports, bars, cs, cfg, fx, corr_table(root, {c.symbol for c in cs}), b)
    out = {}
    for p in ports:
        p.reconcile()
        tr = closed_trades(p)
        eq = db.all("SELECT ts, equity FROM equity WHERE account_id=? ORDER BY ts", (p.id,))
        curve = [float(e["equity"]) for e in eq]
        by_h = {h: summarize([t for t in tr if t["horizon"] == h], False) for h in ("intraday", "swing")}
        out[str(p.size)] = summarize(tr) | {
            "final_equity": curve[-1], "net_return": curve[-1] / float(p.size) - 1, "max_drawdown": max_drawdown(curve)[0],
            "active_halts": sorted(p.halts), "last_trade_at": max((t["opened_at"] for t in tr), default=None),
            "halt_counts": {r["kind"]: r["n"] for r in db.all("SELECT kind, COUNT(*) n FROM halts WHERE account_id=? GROUP BY kind", (p.id,))},
            "by_horizon": by_h, "exposure_time": _exposure(tr, a, b)}
    db.x("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    gc.collect()
    return book, out


def _exposure(tr, a, b) -> float:
    ev = sorted([(t["opened_at"], 1) for t in tr] + [(t["closed_at"], -1) for t in tr])
    tot = n = 0
    last = a
    for t, d in ev:
        tot += (t - last) * (n > 0)
        n, last = n + d, t
    return tot / (b - a)


def benchmarks(root: Path, a: int, b: int, cfg) -> dict:
    fee = float(cfg.fee("binance")) + float(cfg.ex("model_half_spread_bps") + cfg.ex("model_slippage_bps")) * 1e-4
    out = {"cash": {"net_return": 0.0, "max_drawdown": 0.0}}
    arc = Archive(root)
    for name, sym in (("BTC buy and hold", "BTCUSDT"), ("ETH buy and hold", "ETHUSDT")):
        d = arc.load(sym, "15m").resample("1d")
        e = ema(d.c, 200)
        i0, i1 = np.searchsorted(d.t, a), np.searchsorted(d.t, b)
        c = d.c[i0:i1]
        out[name] = {"net_return": float(c[-1] / d.o[i0] * (1 - fee) ** 2 - 1), "max_drawdown": max_drawdown(c)[0]}
        if sym == "BTCUSDT":
            eq, pos, curve = 1.0, False, []
            for i in range(i0, i1):
                if pos:
                    eq *= d.c[i] / d.c[i - 1]
                curve.append(eq)
                want = bool(d.c[i] > e[i])  # decided at the close, held from the next bar
                if want != pos:
                    eq *= 1 - fee
                    pos = want
            out["BTC trend (daily close > EMA200)"] = {"net_return": eq - 1, "max_drawdown": max_drawdown(curve)[0]}
    return out


def main(out_dir: Path | None = None, open_holdout: bool = False, log=print) -> dict:
    cfg = config.load()
    root = cfg.data_dir / "archive"
    out_dir = out_dir or cfg.data_dir / "backtest"
    out_dir.mkdir(parents=True, exist_ok=True)
    uni_hash = hashlib.sha256((root / "universe.json").read_bytes()).hexdigest()[:16]
    db = DB(cfg.db("backtest"), "backtest")
    register(db)
    db.set_meta("plan", j(PLAN))
    t0 = time.time()
    cands, problems = detect_all(root, out_dir)
    log(f"{sum(map(len, cands.values()))} setups across {len(cands)} versions ({time.time() - t0:.0f}s); unusable series: {problems}")
    results = {}
    jobs = [(str(root), sid, {w: in_window(cs, w) for w in ("train", "validation")}) for sid, cs in cands.items()]
    with ProcessPoolExecutor(4) as ex:
        for sid, r in ex.map(_study_one, jobs):
            r["qualified"], r["failures"] = qualifies(r)
            results[sid] = r
            for w in ("train", "validation"):
                for sc, m in r[w].items():
                    db.x("INSERT INTO trials(ts,version_id,spec_hash,kind,window,scenario,universe_hash,metrics,note) VALUES(?,?,?,?,?,?,?,?,?)",
                         (now_ms(), sid, STRATEGIES[sid].spec_hash(), "study", w, sc, uni_hash, j(m), PLAN["id"]))
    log(f"studies done ({time.time() - t0:.0f}s)")
    passed = [s for s, r in results.items() if r["qualified"]]
    if open_holdout:
        # One opening per frozen specification, recorded before the result is known.
        seen = {r["spec_hash"] for r in db.all("SELECT spec_hash FROM holdout_openings")}
        again = [s for s in passed if STRATEGIES[s].spec_hash() in seen]
        if again:
            raise RuntimeError(f"the holdout was already used for {again}; it cannot be tested twice")
        for s in passed:
            db.x("INSERT INTO holdout_openings VALUES(?,?,?)", (STRATEGIES[s].spec_hash(), s, now_ms()))
    if passed and open_holdout:
        jobs = [(str(root), sid, {"holdout": in_window(cands[sid], "holdout")}) for sid in passed]
        with ProcessPoolExecutor(4) as ex:
            for sid, r in ex.map(_study_one, jobs):
                results[sid]["holdout"] = r["holdout"]
                for sc, m in r["holdout"].items():
                    db.x("INSERT INTO trials(ts,version_id,spec_hash,kind,window,scenario,universe_hash,metrics,note) VALUES(?,?,?,?,?,?,?,?,?)",
                         (now_ms(), sid, STRATEGIES[sid].spec_hash(), "study", "holdout", sc, uni_hash, j(m), "HOLDOUT OPENED"))
    a, b = _w("train")[0], _w("validation")[1]
    jobs = [(str(root), str(out_dir), bk, [c for v in vs for w in ("train", "validation") for c in in_window(cands[v], w)], a, b) for bk, vs in BOOKS.items()]
    with ProcessPoolExecutor(4) as ex:
        ports = dict(ex.map(_replay_one, jobs))
    log(f"portfolio replays done ({time.time() - t0:.0f}s)")
    res = {"plan": PLAN, "generated_at": now_ms(), "universe_hash": uni_hash, "studies": results, "portfolios": ports, "qualified": passed,
           "holdout_status": f"opened for {passed}" if passed and open_holdout else "locked: no strategy passed validation" if not passed else "locked",
           "benchmarks": {w: benchmarks(root, *_w(w), cfg) for w in ("train", "validation")}, "series_problems": problems}
    (out_dir / "results.json").write_text(json.dumps(res, default=str, indent=1))
    db.set_meta("latest_results", str(res["generated_at"]))
    db.close()
    return res
