from dataclasses import replace
from decimal import Decimal as Dec

import pytest

from alpha_sentinel import config
from alpha_sentinel.broker import Instrument, Quote
from alpha_sentinel.db import DB
from alpha_sentinel.money import D, ONE
from alpha_sentinel.portfolio import Env, Portfolio
from alpha_sentinel.strategies.base import Candidate
from alpha_sentinel.timeutil import DAY, utc_ms

T = utc_ms(2026, 6, 10, 12)


@pytest.fixture
def cfg(tmp_path):
    return replace(config.load(data_dir=tmp_path), venues=("binance", "kraken"))


@pytest.fixture
def db():
    d = DB(":memory:", "fixture")
    yield d
    d.close()


def fx(ccy):
    return {"USD": ONE, "USDT": ONE, "USDC": ONE}.get(ccy)


def instrument(sym="BTCUSDT", asset="BTC", tick="0.01", lot="0.0001", minq="0.0001", notional="5", venue="binance", quote="USDT"):
    return Instrument(venue, sym, asset, quote, D(tick), D(lot), D(minq), D(notional))


def quote(bid, ask=None, t=T, sym="BTCUSDT", depth="1000", venue="binance"):
    bid = D(bid)
    ask = D(ask) if ask is not None else bid + D("0.01")
    return Quote(venue, sym, t, t, ((bid, D(depth)),), ((ask, D(depth)),))


def cand(asset="BTC", sym="BTCUSDT", t=T, close=100.0, stop=98.0, venue="binance", version="base-intraday-v1", overhead=(), **kw):
    d = dict(version_id=version, family="Baseline", horizon="intraday", venue=venue, symbol=sym, asset=asset, known_at=t, trigger_ms=900_000, level=99.8, close=close,
             max_entry=close + 0.5, stop=stop, atr=1.0, hold_ms=DAY // 2, overhead=list(overhead), regime={"daily_above_ema200": True, "h4_ema20_above_ema50": True, "btc_above_ema200": True}, features={})
    return Candidate(**(d | kw))


def env(q, ins=None, now=T, corr=lambda a, b: 0.0, primary=False, score=95, **kw):
    return Env(now, q, ins or instrument(q.symbol, q.symbol[:3]), fx, corr, 5000, strategy_primary=primary, score=score, latency_ms=1500, **kw)


@pytest.fixture
def port(db, cfg):
    return Portfolio.open(db, cfg, "t", Dec("5000"), {"binance": "USDT", "kraken": "USD"}, fx, T - DAY)


def fill(p, c=None, q=None, now=T, **kw):
    """Decide and fill one order. Returns the open position."""
    c = c or cand(t=now)
    q = q or quote("100", t=now, sym=c.symbol)
    r = p.decide(c, env(q, instrument(c.symbol, c.asset), now=now, **kw), primary=False)
    assert r["outcome"] == "OPEN_ORDER", r["reasons"]
    p.on_quote(replace(q, ts=now + 2000, recv_ts=now + 2000), now + 2000, fx)
    return next(x for x in p.positions.values() if x["signal_id"] == c.signal_id)
