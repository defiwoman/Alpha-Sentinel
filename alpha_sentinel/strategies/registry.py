"""Frozen strategy versions. Changing anything here requires a new version suffix;
registration refuses to overwrite an existing version with a different hash."""
from __future__ import annotations

from ..db import DB, j
from ..timeutil import now_ms
from . import families as f
from .base import FRAMES, HOLD, Strategy

_C = {"max_entry_atr": 0.5, "stop_atr": 0.25, "retest_bars": 12}

_DEFS = [
    ("base", "Baseline", "Breakout and retest", f.breakout_retest, {"rel_volume": 1.5, "zone_atr": 0.25},
     "A close above the prior 20-bar high on >1.5x median volume that retests and holds the level continues higher."),
    ("ict", "ICT", "Liquidity sweep, displacement and fair value gap", f.ict_sweep_fvg,
     {"displacement_atr": 1.0, "sweep_window": 6, "zone_atr": 0.25}, "A swept swing low followed by displacement holds on a retrace into the gap."),
    ("smc", "Smart Money Concepts", "Structure break and order block retest", f.smc_order_block, {"ob_window": 10},
     "After a confirmed break of structure, the last bearish candle acts as support."),
    ("wyckoff", "Wyckoff", "Accumulation range, spring and test", f.wyckoff_spring, {"range_bars": 40, "range_atr": 8.0, "test_window": 10},
     "A failed break below a tight range with a lower-volume test precedes markup."),
    ("elliott", "Elliott Wave", "Wave 3 above a 0-1-2 count", f.elliott_wave3, {"retrace_min": 0.382, "retrace_max": 0.786, "window": 60},
     "A mechanical 0-1-2 count followed by a close above wave 1 extends."),
    ("vsa", "Volume Spread Analysis", "Stopping volume and low-volume test", f.vsa_absorption,
     {"climax_volume": 2.0, "climax_atr": 1.5, "test_window": 6}, "Heavy selling that closes off its low, then a quiet test, precedes strength."),
    ("fib", "Fibonacci", "50-61.8% retracement reclaim", f.fib_retracement, {"leg_atr": 4.0},
     "Confirmed up-swings resume from the 50-61.8% zone more profitably than baseline entries."),
    ("flow", "Institutional order flow", "Taker-delta absorption divergence", f.flow_absorption, {"max_age": 60, "imbalance": 0.1},
     "A lower price low with a higher cumulative taker delta shows selling being absorbed. No trader identity is inferred."),
    ("q-trend", "Quantitative", "Momentum resumption", f.quant_trend, {}, "RSI14 recovering through 50 in an aligned trend continues."),
    ("q-revert", "Quantitative", "Mean reversion", f.quant_reversion, {"rsi2_max": 10, "stop_mult_atr": 2.0}, "RSI2 below 10 in an uptrend reverts."),
    ("q-volbreak", "Quantitative", "Volatility breakout", f.quant_volatility, {"expansion": 2.0}, "Range expansion to a new high continues."),
    ("q-relstr", "Quantitative", "Relative strength", f.quant_relative, {"excess": 0.10, "stop_mult_atr": 2.0},
     "Assets 10 points ahead of BTC over 30 days continue after a new high."),
]

# Preregistered combinations: one full set per anchor and leave-one-out ablations. No others are searched.
# (fib+smc was replaced by fib+vsa before any returns were computed: the two conditions are mutually exclusive.)
_COMBOS = {"base": ("orderflow", "smc", "vsa"), "fib": ("orderflow", "quant", "vsa")}


def _build() -> dict[str, Strategy]:
    out = {}
    for key, fam, name, fn, extra, hyp in _DEFS:
        for hz in ("intraday", "swing"):
            st, tr = FRAMES[hz]
            sid = f"{key}-{hz}-v1"
            out[sid] = Strategy(sid, fam, name, hz, st, tr, hyp, _C | extra, fn, HOLD[hz], needs_taker_volume=key == "flow")
    for anchor, conf in _COMBOS.items():
        for hz in ("intraday", "swing"):
            a = out[f"{anchor}-{hz}-v1"]
            for drop in (None, *conf):
                cs = tuple(c for c in conf if c != drop)
                sid = f"combo-{anchor}-{'full' if drop is None else 'no_' + drop}-{hz}-v1"
                out[sid] = Strategy(sid, "Combination", f"{a.name} + {', '.join(cs)}", hz, a.st, a.tr,
                                    f"Confirmations add value to {a.version_id}." if drop is None else f"Ablation: value of {drop}.",
                                    a.params, a.detect_fn, a.hold_ms, needs_taker_volume="orderflow" in cs, confirm=cs)
    return out


STRATEGIES: dict[str, Strategy] = _build()

# Books are separate portfolios. Intraday and swing variants of a family share one risk engine.
BOOKS: dict[str, tuple[str, ...]] = {}
for _key, _fam, *_ in _DEFS:
    BOOKS[_key] = (f"{_key}-intraday-v1", f"{_key}-swing-v1")

UNEVALUATED = {
    "Order-book depth and absorption (historical)": "Free archives carry no spot order-book history. Depth is collected forward only; taker volume is used historically.",
    "Funding, open interest, liquidations": "Recorded as context only. No verified point-in-time join has been built, so no strategy may depend on them.",
    "On-chain flows": "No free, verifiable, point-in-time source was found. Not evaluated.",
    "News-conditioned history": "Point-in-time news cannot be reconstructed, so all historical results are price-only.",
}


def register(db: DB, ts: int | None = None) -> None:
    ts = ts or now_ms()
    with db.tx():
        for s in STRATEGIES.values():
            h = s.spec_hash()
            old = db.one("SELECT spec_hash FROM strategies WHERE version_id=?", (s.version_id,))
            if old is None:
                db.x("INSERT INTO strategies VALUES(?,?,?,?,?,?,?,?)",
                     (s.version_id, s.family, s.name, s.horizon, j(s.spec()), h, "experimental", ts))
                db.x("INSERT INTO strategy_status_log(version_id,ts,status,note) VALUES(?,?,?,?)",
                     (s.version_id, ts, "experimental", "registered before testing"))
            elif old["spec_hash"] != h:
                raise RuntimeError(f"{s.version_id} changed after it was frozen. Register a new version instead.")
