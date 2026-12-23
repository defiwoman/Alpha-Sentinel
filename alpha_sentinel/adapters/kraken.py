"""Kraken Spot public market data. Docs: https://docs.kraken.com/api/"""
from __future__ import annotations

import numpy as np

from ..broker import Instrument, Quote
from ..http_client import FeedError
from ..money import D, ONE
from ..timeutil import MIN, TF_MS, now_ms
from .base import NAN, Adapter, TradePrint

ALIAS = {"XBT": "BTC", "XDG": "DOGE"}


class Kraken(Adapter):
    venue, quote = "kraken", "USD"
    native_tfs = ("5m", "15m", "1h", "4h", "1d", "1w")
    max_bars = 719
    B = "https://api.kraken.com/0/public/"

    def _get(self, name, params=None):
        r = self.http.get_json(self.B + name, params)
        if r.get("error"):
            raise FeedError(f"kraken {name}: {r['error']}")
        return r["result"]

    @staticmethod
    def _only(r: dict):
        return next(v for k, v in r.items() if k != "last")

    def server_time(self) -> int:
        return int(self._get("Time")["unixtime"]) * 1000 + 500

    def system_status(self) -> str:
        return self._get("SystemStatus")["status"]

    def instruments(self) -> dict[str, Instrument]:
        out = {}
        for name, p in self._get("AssetPairs").items():
            ws = p.get("wsname", "")
            if not ws.endswith("/USD") or ".d" in name:
                continue
            base = ALIAS.get(ws[:-4], ws[:-4])
            lot = ONE.scaleb(-int(p["lot_decimals"]))
            tick = D(p["tick_size"]) if p.get("tick_size") else ONE.scaleb(-int(p["pair_decimals"]))
            out[p["altname"]] = Instrument(self.venue, p["altname"], base, "USD", tick, lot, D(p.get("ordermin", lot)), D(p.get("costmin", "0.5")),
                                           "TRADING" if p.get("status") == "online" else str(p.get("status")).upper(), f"AssetPairs wsname {ws}")
        return out

    def candles(self, symbol, tf, start, end) -> np.ndarray:
        r = self._get("OHLC", {"pair": symbol, "interval": TF_MS[tf] // MIN, "since": max(0, start // 1000 - 1)})
        rows = [(int(k[0]) * 1000, *map(float, k[1:5]), float(k[6]), float(k[6]) * float(k[5] if float(k[5]) > 0 else k[4]), float(k[7]), NAN)
                for k in self._only(r)]
        return np.array([x for x in rows if start <= x[0] < end], float).reshape(-1, 9)

    def book(self, symbol) -> Quote:
        t0 = now_ms()
        b = self._only(self._get("Depth", {"pair": symbol, "count": 100}))
        return Quote(self.venue, symbol, t0, now_ms(), self.levels(b["bids"], True), self.levels(b["asks"], False))

    def trades(self, symbol):
        return [TradePrint(str(t[6]) if len(t) > 6 else f"{t[2]}-{t[0]}-{t[1]}", int(float(t[2]) * 1000), t[0], t[1], "buy" if t[3] == "b" else "sell")
                for t in self._only(self._get("Trades", {"pair": symbol, "count": 1000}))]
