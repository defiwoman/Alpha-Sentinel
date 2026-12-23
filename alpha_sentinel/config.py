from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .money import D

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Risk:
    risk_per_trade: Decimal
    reduced_risk_per_trade: Decimal
    reduce_at_drawdown: Decimal
    pause_at_drawdown: Decimal
    halt_at_drawdown: Decimal
    max_positions: int
    max_asset_exposure: Decimal
    max_deployed: Decimal
    max_open_risk: Decimal
    max_cluster_risk: Decimal
    cluster_correlation: float
    correlation_days: int
    daily_loss: Decimal
    weekly_loss: Decimal
    monthly_loss: Decimal
    consecutive_losses: int
    loss_streak_pause_hours: int
    max_depth_participation: Decimal
    min_reward_risk: Decimal


@dataclass(frozen=True)
class Config:
    version: str
    data_dir: Path
    sizes: tuple[Decimal, ...]
    reference: Decimal
    venues: tuple[str, ...]
    risk: Risk
    fees: dict[str, Decimal]
    freshness: dict[str, int]
    raw: dict = field(repr=False)

    def fee(self, venue: str) -> Decimal:
        return self.fees[venue]

    def ex(self, key: str) -> Decimal:
        return D(self.raw["execution"][key])

    def db(self, namespace: str) -> Path:
        return self.data_dir / f"{namespace}.db"


# Hard ceilings: a config file may tighten these controls but never loosen them.
_CEIL = {"risk_per_trade": "0.0025", "reduced_risk_per_trade": "0.00125", "reduce_at_drawdown": "0.05",
         "pause_at_drawdown": "0.08", "halt_at_drawdown": "0.10", "max_positions": "3", "max_asset_exposure": "0.15",
         "max_deployed": "0.50", "max_open_risk": "0.01", "max_cluster_risk": "0.005", "daily_loss": "0.01",
         "weekly_loss": "0.03", "monthly_loss": "0.05", "consecutive_losses": "3"}


def load(path: Path | None = None, data_dir: Path | None = None) -> Config:
    path = path or Path(os.environ.get("ALPHA_CONFIG", ROOT / "config" / "default.toml"))
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    r = raw["risk"]
    for k, lim in _CEIL.items():
        if D(r[k]) > D(lim):
            raise ValueError(f"risk.{k}={r[k]} loosens the approved limit {lim}")
    if D(r["min_reward_risk"]) < 2 or raw["a1"]["min_score"] < 90:
        raise ValueError("A1 minimums cannot be lowered")
    typed = {k: (D(v) if isinstance(v, str) else v) for k, v in r.items()}
    a = raw["accounts"]
    venues = tuple(a["execution_venues"])
    only = {v.strip() for v in os.environ.get("ALPHA_EXECUTION_VENUES", "").split(",") if v.strip()}
    if only:  # the owner may leave out a venue that this server cannot reach; never add one
        if not only <= set(venues) or len(only) < 2:
            raise ValueError(f"ALPHA_EXECUTION_VENUES must name at least two of {', '.join(venues)}")
        venues = tuple(v for v in venues if v in only)
    dd = data_dir or Path(os.environ.get("ALPHA_DATA_DIR", ROOT / "data"))
    return Config(raw["version"], Path(dd), tuple(map(D, a["sizes_usd"])), D(a["reference_usd"]), venues,
                  Risk(**typed), {k: D(v) for k, v in raw["fees"].items()}, dict(raw["freshness_ms"]), raw)
