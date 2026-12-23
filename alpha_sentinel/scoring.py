"""Frozen 100-point research rubric (rubric-v1). Missing evidence scores zero and is
never rescaled. The score is an ordering aid, not a probability."""
from __future__ import annotations

RUBRIC = "rubric-v1"


def score(f: dict, regime: dict, *, entry: float, level: float, atr: float, loss: float | None, overhead: list[float],
          spread_bps: float | None, depth_ratio: float | None, news_clear: bool) -> tuple[int, dict]:
    """depth_ratio: ask depth inside the entry limit divided by the reference order size."""
    def yes(x):
        return x is True

    def between(x, a, b):
        return x is not None and a <= x <= b
    d: dict[str, int] = {}
    d["trend"] = 5 * yes(regime.get("daily_above_ema200")) + 5 * yes(regime.get("h4_ema20_above_ema50")) + 5 * yes(f.get("ema200_slope_up"))
    d["structure"] = 5 * yes(f.get("higher_high")) + 5 * yes(f.get("higher_low")) + 5 * (f.get("close_location") is not None and f["close_location"] >= 2 / 3)
    dist = (entry - level) / atr if atr > 0 else 9
    d["entry_quality"] = 10 if dist <= 0.25 else 5 if dist <= 0.5 else 0
    v = f.get("breakout_rel_volume", f.get("rel_volume"))
    d["volume"] = 0 if v is None else 10 if v >= 2.5 else 6 if v >= 1.5 else 0
    d["momentum"] = 5 * between(f.get("rsi14"), 55, 75) + 5 * (f.get("ret30d") is not None and f["ret30d"] > 0)
    d["market_regime"] = 5 * yes(regime.get("btc_above_ema200")) + 5 * between(f.get("atr_percentile"), 0.10, 0.80)
    d["news_clearance"] = 10 if news_clear else 0
    nxt = min((x for x in overhead if x > entry), default=None)
    room = None if not loss else 99.0 if nxt is None else (nxt - entry) / loss
    d["net_reward_risk"] = 0 if room is None else 10 if room >= 3 else 6 if room >= 2 else 0
    d["execution_quality"] = 0 if spread_bps is None or depth_ratio is None else 5 if spread_bps <= 5 and depth_ratio >= 50 else 3 if spread_bps <= 10 and depth_ratio >= 20 else 0
    d["supplementary"] = 3 * yes(f.get("weekly_above_ema20")) + 2 * (f.get("excess30d_vs_btc") is not None and f["excess30d_vs_btc"] > 0)
    return sum(d.values()), d


MAX = {"trend": 15, "structure": 15, "entry_quality": 10, "volume": 10, "momentum": 10, "market_regime": 10, "news_clearance": 10,
       "net_reward_risk": 10, "execution_quality": 5, "supplementary": 5}
assert sum(MAX.values()) == 100
