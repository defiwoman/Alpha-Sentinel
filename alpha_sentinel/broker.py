"""Simulated execution against observed (or explicitly modelled) order books.

Pure functions: nothing here performs I/O, and no exchange write path exists anywhere
in this package.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .money import D, ONE, ZERO, ceil_step, floor_step

BPS = Decimal("0.0001")


@dataclass(frozen=True)
class Instrument:
    venue: str
    symbol: str
    asset: str
    quote: str
    tick: Decimal
    lot: Decimal
    min_qty: Decimal
    min_notional: Decimal
    status: str = "TRADING"
    mapping: str = ""


@dataclass(frozen=True)
class Quote:
    venue: str
    symbol: str
    ts: int                 # exchange time, or receive time when the venue sends none
    recv_ts: int
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]
    seq: int | None = None
    modelled: bool = False  # True when derived from a candle instead of a real book

    @property
    def bid(self) -> Decimal:
        return self.bids[0][0]

    @property
    def ask(self) -> Decimal:
        return self.asks[0][0]

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> Decimal:
        return (self.ask - self.bid) / self.mid / BPS

    def problems(self, now: int, budget_ms: int) -> list[str]:
        if not self.bids or not self.asks:
            return ["EMPTY_BOOK"]
        out = []
        if self.bid >= self.ask or self.bid <= 0:
            out.append("CROSSED_BOOK")
        if now - min(self.ts, self.recv_ts) > budget_ms:
            out.append("STALE_QUOTE")
        if self.ts - now > 2000:
            out.append("CLOCK_SKEW")
        return out


@dataclass(frozen=True)
class Plan:
    entry: Decimal
    stop: Decimal
    target: Decimal
    loss_per_unit: Decimal
    reward_per_unit: Decimal

    @property
    def rr(self) -> Decimal:
        return self.reward_per_unit / self.loss_per_unit


def stop_price(raw_stop, tick: Decimal) -> Decimal:
    return floor_step(D(raw_stop), tick)


def make_plan(entry: Decimal, stop: Decimal, tick: Decimal, fee: Decimal, stop_slip_bps: Decimal, min_rr: Decimal) -> Plan | None:
    """Closest tick-rounded target whose net reward is at least min_rr times the net loss.

    Loss: entry plus fee, minus stop fill (stop less slippage) after its fee. Spread is not
    added again because entry is an ask and exits trigger on the bid.
    """
    if stop <= 0 or entry <= 0 or stop >= entry:
        return None
    stop_fill = stop * (ONE - stop_slip_bps * BPS)
    cost = entry * (ONE + fee)
    loss = cost - stop_fill * (ONE - fee)
    target = ceil_step((min_rr * loss + cost) / (ONE - fee), tick)
    return Plan(entry, stop, target, loss, target * (ONE - fee) - cost)


@dataclass
class Fill:
    qty: Decimal = ZERO
    price: Decimal = ZERO
    levels: list = field(default_factory=list)


def _walk(levels, qty: Decimal, ok, participation: Decimal, lot: Decimal) -> Fill:
    left, notional, used = qty, ZERO, []
    for p, q in levels:
        if left <= 0 or not ok(p):
            break
        take = min(left, q * participation)
        left -= take
        notional += take * p
        used.append([p, take])
    got = floor_step(qty - left, lot)
    if got <= 0:
        return Fill()
    return Fill(got, notional / (qty - left), used)


def buy(q: Quote, qty: Decimal, limit: Decimal, participation: Decimal, lot: Decimal) -> Fill:
    """Marketable limit buy. Only asks at or below the limit count, and only a share of each level."""
    return _walk(q.asks, qty, lambda p: p <= limit, participation, lot)


def sell(q: Quote, qty: Decimal, limit: Decimal | None, participation: Decimal, lot: Decimal, slip_bps: Decimal = ZERO) -> Fill:
    """Sell into bids. With a limit, bids below it are ignored; without one, slippage applies."""
    f = _walk(q.bids, qty, lambda p: limit is None or p >= limit, participation, lot)
    if f.qty > 0 and limit is None:
        f.price *= ONE - slip_bps * BPS
    return f


def depth_within(levels, ok) -> Decimal:
    return sum((q for p, q in levels if ok(p)), ZERO)
