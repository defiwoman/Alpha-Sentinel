"""Binance depth stream with sequence-gap detection and REST reconciliation.

The stream is an optimisation. A book is served only while in sequence and fresh;
otherwise callers fall back to REST. Subscribing is the only message ever sent.
"""
from __future__ import annotations

import asyncio
import json
import threading
from decimal import Decimal

from ..broker import Quote
from ..money import D
from ..timeutil import now_ms

URL = "wss://data-stream.binance.vision/stream?streams="


class SequenceGap(Exception):
    pass


class DepthBook:
    """Local book per Binance's documented snapshot-plus-diff procedure."""

    def __init__(self, symbol: str):
        self.symbol, self.last_id, self.ts, self.recv = symbol, None, 0, 0
        self.bids: dict[Decimal, Decimal] = {}
        self.asks: dict[Decimal, Decimal] = {}
        self.buffer: list[dict] = []
        self._first = True

    def reset(self) -> None:
        self.__init__(self.symbol)

    def snapshot(self, q: Quote) -> None:
        self.last_id = q.seq
        self.bids, self.asks, self._first = dict(q.bids), dict(q.asks), True
        buf, self.buffer = self.buffer, []
        for e in buf:
            self.apply(e)

    def apply(self, e: dict, recv: int | None = None) -> None:
        if self.last_id is None:
            self.buffer = (self.buffer + [e])[-2000:]
            return
        if e["u"] <= self.last_id:
            return
        if e["U"] > self.last_id + 1 or (not self._first and e["U"] != self.last_id + 1):
            want = self.last_id + 1
            self.reset()
            raise SequenceGap(f"{self.symbol}: expected {want}, got {e['U']}")
        for side, rows in ((self.bids, e["b"]), (self.asks, e["a"])):
            for p, q in rows:
                p, q = D(p), D(q)
                if q == 0:
                    side.pop(p, None)
                else:
                    side[p] = q
        self.last_id, self._first = e["u"], False
        self.ts, self.recv = int(e["E"]), recv or now_ms()

    def quote(self, depth: int = 100) -> Quote | None:
        if self.last_id is None or not self.ts or not self.bids or not self.asks:
            return None
        return Quote("binance", self.symbol, self.ts, self.recv, tuple(sorted(self.bids.items(), reverse=True)[:depth]),
                     tuple(sorted(self.asks.items())[:depth]), self.last_id)


class BinanceStream(threading.Thread):
    def __init__(self, symbols, rest_book, on_event):
        super().__init__(daemon=True, name="binance-ws")
        self.books = {s: DepthBook(s) for s in symbols}
        self.rest_book, self.on_event = rest_book, on_event
        self.stop_flag = threading.Event()
        self.lock = threading.Lock()

    def run(self) -> None:
        asyncio.run(self._loop())

    def get(self, symbol: str, budget_ms: int) -> Quote | None:
        with self.lock:
            b = self.books.get(symbol)
            q = b.quote() if b else None
        return q if q and not q.problems(now_ms(), budget_ms) else None

    async def _loop(self) -> None:
        import websockets
        wait = 1
        while not self.stop_flag.is_set():
            try:
                url = URL + "/".join(f"{s.lower()}@depth" for s in self.books)
                async with websockets.connect(url, open_timeout=15, ping_interval=20, max_size=8_000_000) as ws:
                    with self.lock:
                        for b in self.books.values():
                            b.reset()
                    self.on_event("ok", "connected")
                    snaps = asyncio.create_task(self._snapshots())
                    try:
                        while not self.stop_flag.is_set():
                            m = json.loads(await asyncio.wait_for(ws.recv(), 30))["data"]
                            try:
                                with self.lock:
                                    self.books[m["s"]].apply(m)
                            except SequenceGap as g:
                                self.on_event("gap", str(g))
                    finally:
                        snaps.cancel()
                wait = 1
            except Exception as e:
                with self.lock:
                    for b in self.books.values():
                        b.reset()
                self.on_event("error", f"{type(e).__name__}: {e}")
                await asyncio.sleep(wait)
                wait = min(60, wait * 2)

    async def _snapshots(self) -> None:
        """Snapshot any unsynchronised book; every five minutes compare the local top with REST."""
        n = 0
        while True:
            await asyncio.sleep(1)
            n += 1
            for s, b in self.books.items():
                if b.last_id is not None and n % 300:
                    continue
                try:
                    q = await asyncio.to_thread(self.rest_book, s)
                except Exception as e:
                    self.on_event("error", f"snapshot {s}: {e}")
                    continue
                with self.lock:
                    if b.last_id is None:
                        try:
                            b.snapshot(q)
                        except SequenceGap as g:
                            self.on_event("gap", str(g))
                    else:
                        cur = b.quote()
                        if cur and abs(cur.mid - q.mid) / q.mid > D("0.002"):
                            b.reset()
                            self.on_event("gap", f"{s}: stream diverged from REST; resynchronising")
