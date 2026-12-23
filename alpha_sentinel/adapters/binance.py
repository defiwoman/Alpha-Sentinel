"""Binance Spot public market data. Docs: https://developers.binance.com/docs/binance-spot-api-docs"""
from __future__ import annotations

import numpy as np

from ..broker import Instrument, Quote
from ..http_client import FeedError
from ..money import D
from ..timeutil import now_ms
from .base import Adapter, TradePrint


class Binance(Adapter):
    venue, quote = "binance", "USDT"
    native_tfs = ("5m", "15m", "1h", "4h", "1d", "1w")
    HOSTS = ("https://data-api.binance.vision", "https://api.binance.com")

    def _get(self, path, params=None):
        """The market-data-only host first, then the main API host."""
        err = None
        for h in self.HOSTS:
            try:
                return self.http.get_json(h + path, params)
            except FeedError as e:
                err = e
        raise err

    def server_time(self) -> int:
        return int(self._get("/api/v3/time")["serverTime"])

    def instruments(self) -> dict[str, Instrument]:
        out = {}
        for s in self._get("/api/v3/exchangeInfo", {"permissions": "SPOT"})["symbols"]:
            if s["quoteAsset"] != self.quote or not s.get("isSpotTradingAllowed"):
                continue
            f = {x["filterType"]: x for x in s["filters"]}
            n = f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}
            out[s["symbol"]] = Instrument(self.venue, s["symbol"], s["baseAsset"], s["quoteAsset"], D(f["PRICE_FILTER"]["tickSize"]).normalize(),
                                          D(f["LOT_SIZE"]["stepSize"]).normalize(), D(f["LOT_SIZE"]["minQty"]), D(self.need(n.get("minNotional"), "minNotional")),
                                          s["status"], f"exchangeInfo spot {s['baseAsset']}/{s['quoteAsset']}")
        return out

    def candles(self, symbol, tf, start, end) -> np.ndarray:
        rows, at = [], start
        while at < end:
            r = self._get("/api/v3/klines", {"symbol": symbol, "interval": tf, "startTime": at, "endTime": end - 1, "limit": 1000})
            rows += [(k[0], *map(float, (k[1], k[2], k[3], k[4], k[5], k[7], k[8], k[9]))) for k in r]
            if len(r) < 1000:
                break
            at = r[-1][0] + 1
        return np.array(rows, float).reshape(-1, 9)

    def book(self, symbol) -> Quote:
        t0 = now_ms()
        b = self._get("/api/v3/depth", {"symbol": symbol, "limit": 100})
        # REST depth carries no exchange timestamp: use the request start, the oldest it can be.
        return Quote(self.venue, symbol, t0, now_ms(), self.levels(b["bids"], True), self.levels(b["asks"], False), int(b["lastUpdateId"]))

    def trades(self, symbol):
        return [TradePrint(str(t["id"]), int(t["time"]), t["price"], t["qty"], "sell" if t["isBuyerMaker"] else "buy")
                for t in self._get("/api/v3/trades", {"symbol": symbol, "limit": 1000})]
