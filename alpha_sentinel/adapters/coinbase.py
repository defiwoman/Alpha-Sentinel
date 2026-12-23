"""Coinbase Exchange public market data. Docs: https://docs.cdp.coinbase.com/exchange/"""
from __future__ import annotations

from datetime import datetime

import numpy as np

from ..broker import Instrument, Quote
from ..money import D
from ..timeutil import TF_MS, iso, now_ms, to_ms
from .base import NAN, Adapter, TradePrint


def _ts(x: str) -> int:
    return to_ms(datetime.fromisoformat(x.replace("Z", "+00:00")))


class Coinbase(Adapter):
    venue, quote = "coinbase", "USD"
    native_tfs = ("5m", "15m", "1h", "1d")  # 4h is aggregated from 1h; the venue does not publish it
    max_bars = 1200
    B = "https://api.exchange.coinbase.com"

    def server_time(self) -> int:
        return int(float(self.http.get_json(self.B + "/time")["epoch"]) * 1000)

    def instruments(self) -> dict[str, Instrument]:
        out = {}
        for p in self.http.get_json(self.B + "/products"):
            if p["quote_currency"] != "USD":
                continue
            ok = p["status"] == "online" and not p.get("trading_disabled") and not p.get("cancel_only") and not p.get("post_only")
            lot = D(p["base_increment"])
            out[p["id"]] = Instrument(self.venue, p["id"], p["base_currency"], "USD", D(p["quote_increment"]), lot, lot, D(p.get("min_market_funds") or "1"),
                                      "TRADING" if ok else "RESTRICTED", f"products {p['id']}")
        return out

    def candles(self, symbol, tf, start, end) -> np.ndarray:
        ms, rows, at = TF_MS[tf], [], start
        while at < end:
            to = min(end, at + 300 * ms)
            r = self.http.get_json(f"{self.B}/products/{symbol}/candles", {"granularity": ms // 1000, "start": iso(at), "end": iso(to - 1000)})
            rows += [(k[0] * 1000, float(k[3]), float(k[2]), float(k[1]), float(k[4]), float(k[5]), float(k[5]) * float(k[4]), NAN, NAN) for k in r]
            at = to
        a = np.array(sorted(set(rows)), float).reshape(-1, 9)
        return a[(a[:, 0] >= start) & (a[:, 0] < end)]

    def book(self, symbol) -> Quote:
        b = self.http.get_json(f"{self.B}/products/{symbol}/book", {"level": 2})
        r = now_ms()
        cut = lambda x: x[:200]  # noqa: E731
        return Quote(self.venue, symbol, _ts(b["time"]) if b.get("time") else r, r, self.levels(cut(b["bids"]), True), self.levels(cut(b["asks"]), False), b.get("sequence"))

    def trades(self, symbol):
        # `side` is the maker side on this endpoint, so the taker is the opposite.
        return [TradePrint(str(t["trade_id"]), _ts(t["time"]), t["price"], t["size"], "buy" if t["side"] == "sell" else "sell")
                for t in self.http.get_json(f"{self.B}/products/{symbol}/trades")]
