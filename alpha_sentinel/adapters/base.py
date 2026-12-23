from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from ..broker import Instrument, Quote
from ..http_client import FeedError, PublicHttp
from ..money import D
from ..timeutil import now_ms

NAN = float("nan")


@dataclass
class TradePrint:
    trade_id: str
    ts: int
    price: str
    qty: str
    taker_side: str


class Adapter:
    """Public market data only. Subclasses have no order, account or transfer methods."""
    venue = ""
    quote = "USD"
    native_tfs: tuple[str, ...] = ()
    max_bars = 1000

    def __init__(self, http: PublicHttp):
        self.http = http

    def server_time(self) -> int: raise NotImplementedError
    def instruments(self) -> dict[str, Instrument]: raise NotImplementedError
    def candles(self, symbol: str, tf: str, start: int, end: int) -> np.ndarray: raise NotImplementedError
    def book(self, symbol: str) -> Quote: raise NotImplementedError
    def trades(self, symbol: str) -> list[TradePrint]: raise NotImplementedError

    def clock_skew(self) -> int:
        a = now_ms()
        s = self.server_time()
        b = now_ms()
        return s - (a + b) // 2

    @staticmethod
    def levels(rows, reverse: bool) -> tuple[tuple[Decimal, Decimal], ...]:
        """Sorted, positive-size levels. Prices are parsed as decimals from the wire text."""
        out = [(D(r[0]), D(r[1])) for r in rows]
        return tuple(sorted(((p, q) for p, q in out if q > 0), reverse=reverse))

    @staticmethod
    def need(x, what: str):
        if x is None:
            raise FeedError(f"missing field: {what}")
        return x
