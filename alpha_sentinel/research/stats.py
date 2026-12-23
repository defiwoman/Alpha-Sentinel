"""Performance statistics. Undefined values are None, never zero."""
from __future__ import annotations

import math

import numpy as np

from ..timeutil import DAY


def wilson(wins: int, n: int, z: float = 1.959964) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = wins / n
    d = 1 + z * z / n
    c, h = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def clusters(times: np.ndarray, block_ms: int = 7 * DAY) -> np.ndarray:
    """Trades opened in the same calendar block share a cluster: signals fire together in crypto."""
    return np.asarray(times, dtype=np.int64) // block_ms


def block_bootstrap(values, times, stat=np.mean, reps: int = 2000, seed: int = 7, min_clusters: int = 10) -> dict:
    """Resample whole time clusters. Reports inconclusive when there are too few of them."""
    v = np.asarray(values, float)
    cl = clusters(np.asarray(times)) if len(v) else np.array([])
    u = np.unique(cl)
    if len(u) < min_clusters:
        return {"status": "inconclusive", "clusters": int(len(u)), "ci": None, "reason": f"fewer than {min_clusters} independent weekly clusters"}
    groups = [v[cl == k] for k in u]
    rng = np.random.default_rng(seed)
    if stat is np.mean:
        sm, ct = np.array([g.sum() for g in groups]), np.array([len(g) for g in groups])
        ix = rng.integers(0, len(u), (reps, len(u)))
        res = sm[ix].sum(1) / ct[ix].sum(1)
    else:
        res = np.array([stat(np.concatenate([groups[i] for i in rng.integers(0, len(u), len(u))])) for _ in range(reps)])
    return {"status": "ok", "clusters": int(len(u)), "ci": [float(x) for x in np.percentile(res, [2.5, 97.5])],
            "p_le_zero": float(np.mean(res <= 0))}


def max_drawdown(curve) -> tuple[float, int | None]:
    """Largest peak-to-trough fraction and the longest time under water (in points)."""
    x = np.asarray(curve, float)
    if len(x) == 0:
        return 0.0, None
    peak = np.maximum.accumulate(x)
    under = x < peak
    longest = run = 0
    for f in under:
        run = run + 1 if f else 0
        longest = max(longest, run)
    return float(np.max((peak - x) / peak)), longest


def streak(wins) -> int:
    m = r = 0
    for w in wins:
        r = 0 if w else r + 1
        m = max(m, r)
    return m


def summarize(trades: list[dict], bootstrap: bool = True) -> dict:
    """trades: dicts with r, opened_at, closed_at and optionally pnl_usd, fees_usd, slip_usd."""
    n = len(trades)
    out: dict = {"n": n}
    if n == 0:
        return out | {k: None for k in ("win_rate", "wilson95", "expectancy_r", "profit_factor", "avg_win_r", "avg_loss_r",
                                       "max_losing_streak", "bootstrap", "win_bootstrap", "median_hold_h", "worst_r")}
    trades = sorted(trades, key=lambda t: t["opened_at"])
    r = np.array([float(t["r"]) for t in trades])
    t0 = np.array([t["opened_at"] for t in trades])
    w, lo = r > 0, r < 0
    gl = -r[lo].sum()
    out |= {"wins": int(w.sum()), "breakevens": int(np.sum(r == 0)), "win_rate": float(w.mean()), "wilson95": wilson(int(w.sum()), n),
            "expectancy_r": float(r.mean()), "total_r": float(r.sum()), "profit_factor": float(r[w].sum() / gl) if gl > 0 else None,
            "avg_win_r": float(r[w].mean()) if w.any() else None, "avg_loss_r": float(r[lo].mean()) if lo.any() else None,
            "worst_r": float(r.min()), "max_losing_streak": streak(w),
            "downside_dev_r": float(np.sqrt(np.mean(np.minimum(r, 0) ** 2))),
            "median_hold_h": float(np.median([(t["closed_at"] - t["opened_at"]) / 3_600_000 for t in trades]))}
    if bootstrap:
        out["bootstrap"] = block_bootstrap(r, t0)
        out["win_bootstrap"] = block_bootstrap(w.astype(float), t0)
    if "pnl_usd" in trades[0]:
        p = np.array([float(t["pnl_usd"]) for t in trades])
        out |= {"net_pnl_usd": float(p.sum()), "expectancy_usd": float(p.mean()),
                "fees_usd": float(sum(float(t["fees_usd"]) for t in trades)), "slippage_usd": float(sum(float(t["slip_usd"]) for t in trades))}
    return out


def review_verdict(primary: list[dict], stressed: list[dict], days: float, max_dd: float, regimes: int, violations: int, defects: int) -> dict:
    """Section 8 minimums. Passing only makes a manual review possible; nothing activates."""
    m, x = summarize(primary), summarize(stressed, False)
    checks = {
        "forward_days_90": days >= 90, "closed_a1_200": m["n"] >= 200,
        "win_rate_above_90pct": m["win_rate"] is not None and m["win_rate"] > 0.90,
        "positive_expectancy_after_cost_stress": x["expectancy_r"] is not None and x["expectancy_r"] > 0,
        "profit_factor_1_8": m["n"] > 0 and (m["profit_factor"] is None and m["wins"] > 0 or (m["profit_factor"] or 0) >= 1.8),
        "max_drawdown_8pct": max_dd <= 0.08, "regime_coverage": regimes >= 2, "no_risk_violations": violations == 0, "no_critical_defects": defects == 0,
    }
    w = m["wilson95"]
    return {"checks": checks, "eligible_for_manual_review": all(checks.values()), "metrics": m,
            "underlying_rate_above_90pct": "unavailable" if w is None else ("supported" if w[0] > 0.90 else "not established"),
            "note": "A pass only creates a review report. It cannot enable trading."}
