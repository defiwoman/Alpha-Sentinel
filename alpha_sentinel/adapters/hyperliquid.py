"""Hyperliquid public info endpoint, spot markets only.
Docs: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/spot

Only the native HYPE token is mapped. BTC, ETH and SOL exposure on this venue uses bridged
tokens (UBTC, UETH, USOL), which are different assets and are reported as unsupported.
Perpetual markets share names with assets ("HYPE"); spot pairs are addressed as "@index",
so a perpetual can never be read by mistake.
"""
from __future__ import annotations

import math

import numpy as np

from ..broker import Instrument, Quote
from ..http_client import FeedError
from ..money import D, ONE
from ..timeutil import TF_MS, now_ms
from .base import NAN, Adapter, TradePrint

# Token id read from the live spotMeta response on 2026-12-23. A different id means a different token.
NATIVE = {"HYPE": "0x0d01dc56dcaaca66ad901c959b4011ec"}


class Hyperliquid(Adapter):
    venue, quote = "hyperliquid", "USDC"
    native_tfs = ("5m", "15m", "1h", "4h", "1d", "1w")
    max_bars = 1500
    unsupported = {"BTC": "only bridged UBTC spot", "ETH": "only bridged UETH spot", "SOL": "only bridged USOL spot"}

    def server_time(self) -> int:
        return int(self.http.hl_info({"type": "l2Book", "coin": self._first()})["time"])

    def _first(self) -> str:
        if not getattr(self, "_syms", None):
            self.instruments()
        return next(iter(self._syms))

    def instruments(self) -> dict[str, Instrument]:
        meta, ctxs = self.http.hl_info({"type": "spotMetaAndAssetCtxs"})
        tok = {t["index"]: t for t in meta["tokens"]}
        marks = {c["coin"]: c.get("midPx") or c.get("markPx") for c in ctxs}
        out = {}
        for n, tid in NATIVE.items():
            hits = [t for t in meta["tokens"] if t["name"] == n and t.get("tokenId") == tid]
            if len(hits) != 1:
                raise FeedError(f"hyperliquid: token {n} is ambiguous ({len(hits)} matches); refusing to map")
            pairs = [u for u in meta["universe"] if u["tokens"][0] == hits[0]["index"] and tok[u["tokens"][1]]["name"] == "USDC"]
            if len(pairs) != 1:
                raise FeedError(f"hyperliquid: {n}/USDC spot pair not unique")
            u, sz = pairs[0], int(hits[0]["szDecimals"])
            sym = u["name"]
            if not (sym.startswith("@") or "/" in sym):
                raise FeedError(f"hyperliquid: {sym} is not a spot identifier")
            px = float(self.need(marks.get(sym), "mid price"))
            # Spot prices allow 5 significant figures and at most 8-szDecimals decimals.
            tick = max(ONE.scaleb(math.floor(math.log10(px)) - 4), ONE.scaleb(-(8 - sz)))
            lot = ONE.scaleb(-sz)
            out[sym] = Instrument(self.venue, sym, n, "USDC", min(tick, ONE), lot, lot, D(10), "TRADING",
                                  f"spotMeta token {hits[0]['index']} id {hits[0].get('tokenId')} pair {u['index']}")
        self._syms = out
        return out

    def candles(self, symbol, tf, start, end) -> np.ndarray:
        rows, at = [], start
        while at < end:
            r = self.http.hl_info({"type": "candleSnapshot", "req": {"coin": symbol, "interval": tf, "startTime": at, "endTime": end - 1}})
            rows += [(k["t"], float(k["o"]), float(k["h"]), float(k["l"]), float(k["c"]), float(k["v"]), float(k["v"]) * float(k["c"]), float(k["n"]), NAN) for k in r]
            if len(r) < 500 or r[-1]["t"] + TF_MS[tf] >= end:
                break
            at = r[-1]["t"] + 1
        a = np.array(sorted(set(rows)), float).reshape(-1, 9)
        return a[(a[:, 0] >= start) & (a[:, 0] < end)]

    def book(self, symbol) -> Quote:
        b = self.http.hl_info({"type": "l2Book", "coin": symbol})
        lv = [[(x["px"], x["sz"]) for x in side] for side in b["levels"]]
        return Quote(self.venue, symbol, int(b["time"]), now_ms(), self.levels(lv[0], True), self.levels(lv[1], False))

    def trades(self, symbol):
        return [TradePrint(str(t["tid"]), int(t["time"]), t["px"], t["sz"], "buy" if t["side"] == "B" else "sell")
                for t in self.http.hl_info({"type": "recentTrades", "coin": symbol})]
