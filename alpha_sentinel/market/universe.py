"""Daily top-100 universe with verified listings and recorded exclusions."""
from __future__ import annotations

import json
import re
import time

from ..db import DB, j
from ..http_client import FeedError, PublicHttp
from ..timeutil import from_ms

CG = "https://api.coingecko.com/api/v3"
CG_EXCHANGE = {"binance": "binance", "kraken": "kraken", "coinbase": "gdax"}
LEGACY_CODE = {("kraken", "XBT"): "BTC", ("kraken", "XDG"): "DOGE"}  # Kraken's old codes, as the ranking source reports them
LEVERAGED = re.compile(r"(\d[LS]|UP|DOWN|BULL|BEAR)$")
DUPLICATE = {"wrapped-bitcoin", "weth", "coinbase-wrapped-btc", "staked-ether", "wrapped-steth", "wrapped-eeth", "bridged-usdc", "binance-staked-sol",
             "jito-staked-sol", "wrapped-beacon-eth", "rocket-pool-eth", "lombard-staked-btc", "binance-bitcoin", "tbtc", "kelp-dao-restaked-eth"}


def _cg(http: PublicHttp, url: str, params: dict):
    """The keyless tier allows only a few calls a minute. Wait out rate limits; this runs off the main loop."""
    for attempt in range(6):
        try:
            return http.get_json(url, params)
        except FeedError as e:
            if attempt == 5 or not ("429" in str(e) or "backing off" in str(e)):
                raise
            time.sleep(65)


def fetch(http: PublicHttp, top_n: int) -> list[dict]:
    p = {"vs_currency": "usd", "order": "market_cap_desc", "per_page": 250, "page": 1}
    coins = _cg(http, f"{CG}/coins/markets", p)
    tags = {}
    for cat in ("stablecoins", "wrapped-tokens", "liquid-staking-tokens"):
        for c in _cg(http, f"{CG}/coins/markets", p | {"category": cat}):
            tags.setdefault(c["id"], cat)
    keep = [c | {"excluded": tags.get(c["id"]) or ("duplicate representation" if c["id"] in DUPLICATE else None)
                 or ("leveraged product" if LEVERAGED.search(c["symbol"].upper()) and len(c["symbol"]) > 4 else None)} for c in coins]
    targets = [c for c in keep if not c["excluded"]][:top_n]
    ids = {c["id"] for c in targets}
    return [c for c in keep if c["id"] in ids or c["excluded"]]


def verified_listings(http: PublicHttp, ids: list[str], quotes: dict[str, str]) -> dict[str, dict[str, dict]]:
    """coin id -> venue -> {base, target}. Uses the exchange ticker's coin id, not ticker-name matching."""
    out: dict[str, dict[str, dict]] = {}
    for venue, ex in CG_EXCHANGE.items():
        for i in range(0, len(ids), 50):
            page = 1
            while True:
                r = _cg(http, f"{CG}/exchanges/{ex}/tickers", {"coin_ids": ",".join(ids[i:i + 50]), "page": page})["tickers"]
                for t in r:
                    if t["target"] == quotes[venue] and not t.get("is_stale") and not t.get("is_anomaly"):
                        out.setdefault(t["coin_id"], {})[venue] = {"base": t["base"], "target": t["target"], "usd_volume": (t.get("converted_volume") or {}).get("usd")}
                if len(r) < 100 or page >= 10:
                    break
                page += 1
    return out


def build(db: DB, http: PublicHttp, cfg, now: int, instruments: dict[str, dict]) -> dict:
    """Record today's membership once. instruments: venue -> asset symbol -> Instrument."""
    U = cfg.raw["universe"]
    day = from_ms(now).date().isoformat()
    coins = fetch(http, U["top_n"])
    targets = [c["id"] for c in coins if not c["excluded"]]
    from ..adapters import ADAPTERS
    lst = verified_listings(http, targets, {v: ADAPTERS[v].quote for v in CG_EXCHANGE})
    if not lst:
        raise FeedError("no verified listings returned")
    rows, counts = [], {}
    for c in coins:
        reasons, listings = ([c["excluded"]] if c["excluded"] else []), {}
        if not c["excluded"]:
            for venue, t in lst.get(c["id"], {}).items():
                ins = instruments.get(venue, {}).get(LEGACY_CODE.get((venue, t["base"]), t["base"]))
                if ins is None:
                    reasons.append(f"{venue} lists {t['base']} but no matching instrument was found")
                    continue
                if ins.status != "TRADING":
                    reasons.append(f"{venue} {ins.status}")
                    continue
                if (t["usd_volume"] or 0) < U["min_turnover_usd"]:
                    reasons.append(f"{venue} turnover below minimum")
                    continue
                listings[venue] = ins.symbol
            if c["id"] == "hyperliquid" and "HYPE" in instruments.get("hyperliquid", {}):
                listings["hyperliquid"] = instruments["hyperliquid"]["HYPE"].symbol
            if not listings:
                reasons.append("no eligible verified listing")
        status = "excluded" if c["excluded"] else "candidate" if listings else "ineligible"
        counts[status] = counts.get(status, 0) + 1
        rows.append((day, c["id"], c["symbol"].upper(), c["name"], c.get("market_cap_rank"), "coingecko", c.get("market_cap"), int(bool(listings)),
                     status, j(reasons), j(listings), now))
    db.many("INSERT OR IGNORE INTO universe VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return counts


def set_watchlist(db: DB, day: str, symbol: str, days: int, minimum: int) -> None:
    """New listings stay on the research watchlist until they have enough history."""
    db.x("UPDATE universe SET status='watchlist', reasons=? WHERE day=? AND symbol=? AND eligible=1", (j([f"{days} days of history, {minimum} needed"]), day, symbol))


def current(db: DB, core: list[str], instruments: dict[str, dict]) -> tuple[list[tuple[str, str, str]], str]:
    """(asset, venue, symbol) targets: core assets always, plus the most recent eligible membership."""
    out = {(a, v, m[a].symbol) for v, m in instruments.items() for a in core if a in m}
    day = db.val("SELECT MAX(day) FROM universe")
    if day:
        for r in db.all("SELECT symbol, listings FROM universe WHERE day=? AND eligible=1", (day,)):
            out |= {(r["symbol"], v, s) for v, s in json.loads(r["listings"]).items() if v in instruments}
    return sorted(out), day or "core only (ranking unavailable)"
