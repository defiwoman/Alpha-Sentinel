"""Risk engine, sizing, execution, ledger and recovery."""
from dataclasses import replace
from decimal import Decimal as Dec

import pytest

from alpha_sentinel import config
from alpha_sentinel.broker import Quote, buy, make_plan, sell
from alpha_sentinel.money import D, ONE
from alpha_sentinel.portfolio import Portfolio, ReconcileError
from alpha_sentinel.timeutil import DAY, HOUR, MIN, period_end
from conftest import T, cand, env, fill, fx, instrument, quote


def test_peak_5500_then_4950_latches_emergency_halt(db, cfg):
    """10% from the peak, although equity is close to the 5,000 start. Moves come from real revaluation."""
    p = Portfolio.open(db, cfg, "e", Dec("5000"), {"binance": "USDT"}, fx, T - DAY)
    p.mark(T, lambda c: D("1.10"))
    assert p.risk["hwm"] == 5500
    v = p.mark(T + MIN, lambda c: D("0.99"))
    assert v["equity"] == 4950 and "EMERGENCY_HALT" in p.halts
    p.mark(T + DAY, fx)  # recovery does not unlatch it
    assert "EMERGENCY_HALT" in p.halts
    q = Portfolio.open(db, cfg, "e", Dec("5000"), {"binance": "USDT"}, fx, T + DAY)  # restart
    assert q.risk["hwm"] == 5500 and "EMERGENCY_HALT" in q.halts
    r = q.decide(cand(t=T + DAY), env(quote("100", t=T + DAY), now=T + DAY), primary=False)
    assert r["outcome"] == "NO_TRADE" and "HALT:EMERGENCY_HALT" in r["reasons"]


def test_halt_still_evaluated_during_an_earlier_pause(port):
    port.evaluate(T, Dec("4600"))
    assert "DRAWDOWN_PAUSE" in port.halts and "EMERGENCY_HALT" not in port.halts
    port.evaluate(T + 1, Dec("4500"))
    assert "EMERGENCY_HALT" in port.halts


def test_emergency_halt_cancels_orders_liquidates_and_reports_unfilled(port):
    p = fill(port)
    port.decide(cand("ETH", "ETHUSDT"), env(quote("100", sym="ETHUSDT"), instrument("ETHUSDT", "ETH")), primary=False)
    assert port.orders
    port.evaluate(T + 3000, Dec("4400"))
    assert not port.orders and p["exiting"] == "EMERGENCY_HALT"
    port.on_quote(quote("99", t=T + 4000, depth="1"), T + 4000, fx)
    assert 0 < p["open_qty"] < p["qty"]  # only what the bids allow
    port.on_quote(quote("90", t=T + 5000), T + 5000, fx)
    assert not port.positions
    port.reconcile()


def test_review_needs_note_and_never_moves_the_high_water_mark(port):
    port.evaluate(T, Dec("4600"))
    with pytest.raises(ValueError):
        port.review("DRAWDOWN_PAUSE", T, " ")
    port.review("DRAWDOWN_PAUSE", T, "checked fills")
    port.evaluate(T + 1, Dec("4590"))
    assert "DRAWDOWN_PAUSE" not in port.halts and port.risk["hwm"] == 5000


@pytest.mark.parametrize("size,risk", [("1000", "2.50"), ("2500", "6.25"), ("5000", "12.50")])
def test_planned_risk_per_account(db, cfg, size, risk):
    p = Portfolio.open(db, cfg, "r", Dec(size), {"binance": "USDT"}, fx, T - DAY)
    pos = fill(p, cand(stop=90.0))
    assert Dec(risk) * Dec("0.95") < pos["planned_loss_usd"] <= Dec(risk)


def test_risk_halves_at_five_percent_drawdown(port):
    assert port.risk_fraction(Dec("4751")) == Dec("0.0025")
    assert port.risk_fraction(Dec("4750")) == Dec("0.00125")


def test_net_reward_risk_after_all_costs():
    for fee in ("0.001", "0.004"):
        f = D(fee)
        p = make_plan(D("100"), D("98"), D("0.01"), f, D("5"), D("2"))
        loss = D("100") * (1 + f) - D("98") * (1 - D("0.0005")) * (1 - f)
        gain = lambda t: t * (1 - f) - D("100") * (1 + f)  # noqa: E731
        assert gain(p.target) >= 2 * loss > gain(p.target - D("0.01"))  # closest qualifying tick
    assert make_plan(D("100"), D("100"), D("0.01"), D("0.001"), D("5"), D("2")) is None


def test_lot_rounding_is_down_and_small_orders_are_skipped(port):
    r = port.decide(cand(), env(quote("100"), instrument(lot="0.5", minq="0.5")), primary=False)
    assert r["qty"] % D("0.5") == 0 and r["qty"] * D("100.5") <= Dec("750")
    r = port.decide(cand("ETH", "ETHUSDT"), env(quote("100", sym="ETHUSDT"), instrument("ETHUSDT", "ETH", lot="50", minq="50")), primary=False)
    assert r["outcome"] == "NO_TRADE" and any(x.startswith("BELOW_MIN_SIZE") for x in r["reasons"])


def test_venue_cash_is_isolated(port):
    assert port.free_cash("binance", "USDT") == 2500 == port.free_cash("kraken", "USD")
    port.cash[("binance", "USDT")] = D("10")
    r = port.decide(cand(), env(quote("100")), primary=False)
    assert r["qty"] * D("100.5") <= 10  # kraken's 2,500 is never borrowed


def test_exposure_position_and_duplicate_limits(port):
    fill(port)
    assert "DUPLICATE_ASSET" in port.decide(cand(version="smc-swing-v1"), env(quote("100")), primary=False)["reasons"]
    fill(port, cand("ETH", "ETHUSDT"))
    fill(port, cand("SOL", "SOLUSDT"))
    r = port.decide(cand("XRP", "XRPUSDT"), env(quote("100", sym="XRPUSDT"), instrument("XRPUSDT", "XRP")), primary=False)
    assert "MAX_POSITIONS" in r["reasons"]
    v = port.valuation(T, fx)
    assert v["deployed"] <= v["equity"] / 2 and all(x["cost_usd"] <= Dec("750.01") for x in port.positions.values())


def test_pending_reservations_count_and_unknown_correlation_is_conservative(port):
    c = lambda a, s: port.decide(cand(a, s, stop=90.0), env(quote("100", sym=s), instrument(s, a), corr=lambda x, y: None), primary=False)  # noqa: E731
    assert c("BTC", "BTCUSDT")["outcome"] == "OPEN_ORDER"
    assert c("ETH", "ETHUSDT")["outcome"] == "OPEN_ORDER"
    assert "CLUSTER_RISK_LIMIT" in c("SOL", "SOLUSDT")["reasons"]


def test_period_loss_pauses_persist_and_expire(port, db, cfg):
    port.mark(T, fx)
    port.evaluate(T + 1, Dec("4950"))
    assert port.halts["DAILY_LOSS"]["until"] == period_end(T, "day")
    port._save_risk(T)
    again = Portfolio.open(db, cfg, "t", Dec("5000"), {}, fx, T)
    assert "DAILY_LOSS" in again.halts
    again.evaluate(period_end(T, "day"), Dec("4950"))
    assert "DAILY_LOSS" not in again.halts
    again.evaluate(period_end(T, "day") + 1, Dec("4850"))
    assert {"DAILY_LOSS", "WEEKLY_LOSS"} <= set(again.halts)


def test_three_losses_pause_for_24h_but_exits_continue(port):
    for i, a in enumerate(("AAA", "BBB", "CCC")):
        t = T + i * HOUR
        fill(port, cand(a, a + "USDT", t=t), now=t)
        port.on_quote(quote("97", t=t + 5000, sym=a + "USDT"), t + 5000, fx)
    assert port.halts["LOSS_STREAK"]["until"] - (T + 2 * HOUR + 5000) == DAY


def test_gap_through_stop_fills_at_the_worse_price(port):
    p = fill(port)
    port.on_quote(quote("90", t=T + 5000), T + 5000, fx)
    assert not port.positions and D(p["exit"]) < 90 and p["exit_reason"] == "STOP" and float(p["r"]) < -3


def test_protective_exit_runs_while_paused(port):
    fill(port)
    port.pause(T + 3000, "test")
    port.on_quote(quote("97", t=T + 5000), T + 5000, fx)
    assert not port.positions


def test_latency_blocks_early_fill_and_order_expires(port):
    port.decide(cand(), env(quote("100")), primary=False)
    port.on_quote(quote("100", t=T + 1000), T + 1000, fx)
    assert port.orders and not port.positions
    port.on_quote(quote("101", t=T + 2000), T + 2000, fx)  # above the entry limit
    assert not port.positions
    port.expire(T + 15 * MIN + 1)
    assert not port.orders and port.free_cash("binance", "USDT") == 2500


def test_partial_fills_form_one_trade(port):
    port.decide(cand(), env(quote("100")), primary=False)
    port.on_quote(quote("100", t=T + 2000, depth="20"), T + 2000, fx)
    p = next(iter(port.positions.values()))
    assert p["qty"] == 2 and port.orders
    port.on_quote(quote("100", t=T + 3000), T + 3000, fx)
    assert not port.orders and p["qty"] > 2 and p["planned_loss_usd"] <= Dec("12.5")
    port.on_quote(quote(p["target"], t=T + 9000, depth="20"), T + 9000, fx)
    assert p["state"] == "OPEN"
    port.on_quote(quote(p["target"], t=T + 9500), T + 9500, fx)
    assert p["state"] == "CLOSED" and port.db.val("SELECT COUNT(*) FROM positions") == 1
    assert 1.9 < float(p["r"]) < 2.1


def test_touching_a_target_from_the_ask_side_does_not_fill(port):
    p = fill(port)
    port.on_quote(quote(p["target"] - D("0.01"), p["target"], t=T + 5000), T + 5000, fx)
    assert port.positions


def test_bad_books_never_fill(port):
    port.decide(cand(), env(quote("100")), primary=False)
    n = T + 3000
    for q in (quote("100", "99", t=n), replace(quote("100", t=n), ts=n - 60_000), Quote("binance", "BTCUSDT", n, n, (), ()), replace(quote("100", t=n), ts=n + 9000)):
        port.on_quote(q, n, fx)
        assert not port.positions


@pytest.mark.parametrize("q,code", [(quote("100", "99"), "CROSSED_BOOK"), (quote("100", t=T - 9000), "STALE_QUOTE"), (quote("99", "100"), "SPREAD_TOO_WIDE"), (quote("101"), "PRICE_ABOVE_MAX_ENTRY"),
                                    (quote("100", depth="0.0001"), "BELOW_MIN_SIZE:depth")])
def test_entry_gates(port, q, code):
    r = port.decide(cand(), env(q), primary=False)
    assert r["outcome"] == "NO_TRADE" and code in r["reasons"]


def test_overhead_resistance_before_target_rejects(port):
    assert "OVERHEAD_RESISTANCE" in port.decide(cand(overhead=[101.0]), env(quote("100")), primary=False)["reasons"]


def test_score_99_with_one_failed_gate_is_no_trade(port):
    ok = env(quote("100"), primary=True, score=99)
    r = port.decide(cand(), replace(ok, coverage_gaps=["bls_calendar"]), primary=True)
    assert r["score"] == 99 and r["outcome"] == "NO_TRADE" and r["reasons"] == ["COVERAGE:bls_calendar"]
    r = port.decide(cand(t=T - 1), ok, primary=True)
    assert r["outcome"] == "OPEN_ORDER"


def test_primary_requires_validation_and_90_points(port):
    r = port.decide(cand(), env(quote("100"), primary=False, score=99), primary=True)
    assert r["reasons"] == ["STRATEGY_NOT_VALIDATED"]
    r = port.decide(cand(t=T - 1), env(quote("100"), primary=True, score=89), primary=True)
    assert r["reasons"] == ["SCORE_BELOW_90"]


def test_known_event_blocks_experimental_too(port):
    r = port.decide(cand(), env(quote("100"), event_blocks=["EVENT:FOMC"]), primary=False)
    assert r["reasons"] == ["EVENT:FOMC"]


def test_duplicate_signal_is_idempotent(port):
    fill(port)
    assert port.decide(cand(), env(quote("100")), primary=False)["outcome"] == "DUPLICATE_SIGNAL"
    assert port.db.val("SELECT COUNT(*) FROM decisions") == 1


def test_crash_recovery_rebuilds_from_the_ledger(port, db, cfg):
    fill(port)
    port.decide(cand("ETH", "ETHUSDT"), env(quote("100", sym="ETHUSDT"), instrument("ETHUSDT", "ETH")), primary=False)
    before = port.mark(T + 3000, fx)
    again = Portfolio.open(db, cfg, "t", Dec("5000"), {}, fx, T + 3000)
    assert again.cash == port.cash and again.positions == port.positions and set(again.orders) == set(port.orders)
    assert again.valuation(T + 3000, fx) == before
    again.on_quote(quote("97", t=T + 9000), T + 9000, fx)
    again.reconcile()


def test_failed_transaction_leaves_nothing_behind(port, db, monkeypatch):
    port.decide(cand(), env(quote("100")), primary=False)
    n = db.val("SELECT COUNT(*) FROM ledger")
    monkeypatch.setattr(port, "_save_pos", lambda *a: (_ for _ in ()).throw(RuntimeError("crash")))
    with pytest.raises(RuntimeError):
        port.on_quote(quote("100", t=T + 2000), T + 2000, fx)
    assert db.val("SELECT COUNT(*) FROM ledger") == n and db.val("SELECT COUNT(*) FROM fills") == 0


def test_reconcile_detects_tampering(port, db, cfg):
    fill(port)
    db.x("INSERT INTO ledger(account_id,ts,venue,asset,amount,kind,idem) VALUES('t:5000',1,'binance','INV:BTCUSDT','1','X','x')")
    with pytest.raises(ReconcileError):
        Portfolio.open(db, cfg, "t", Dec("5000"), {}, fx, T)


def test_ledger_is_append_only_and_conserves_cash(port, db):
    p = fill(port)
    port.on_quote(quote("103", t=T + 5000), T + 5000, fx)
    port.on_quote(quote("120", t=T + 6000), T + 6000, fx)
    assert p["state"] == "CLOSED"
    total = sum(D(r["amount"]) for r in db.all("SELECT amount FROM ledger WHERE asset NOT LIKE 'INV:%'"))
    assert abs(total - 5000 - D(p["pnl_usd"])) < D("0.000001")
    with pytest.raises(Exception, match="append-only"):
        db.x("UPDATE ledger SET amount='1'")


def test_depeg_revalues_equity_and_blocks_entries(port):
    v = port.valuation(T, lambda c: ONE if c == "USD" else D("0.90"))
    assert v["equity"] == 4750
    r = port.decide(cand(), replace(env(quote("100")), fx=lambda c: ONE if c == "USD" else D("0.90")), primary=False)
    assert "QUOTE_CURRENCY_DEPEG" in r["reasons"]


def test_no_conversion_rate_means_no_account(db, cfg):
    with pytest.raises(ReconcileError):
        Portfolio.open(db, cfg, "n", Dec("1000"), {"binance": "USDT"}, lambda c: None, T)


def test_correlated_crash_losses_are_bounded_by_deployment(port):
    for a in ("BTC", "ETH", "SOL"):
        fill(port, cand(a, a + "USDT"))
    for a in ("BTC", "ETH", "SOL"):
        port.on_quote(quote("60", t=T + 5000, sym=a + "USDT"), T + 5000, fx)
    v = port.mark(T + 6000, fx)
    assert not port.positions and Dec("0.80") * 5000 < v["equity"] < Dec("0.90") * 5000 and "EMERGENCY_HALT" in port.halts


def test_market_walk_and_participation():
    q = Quote("b", "X", 0, 0, ((D("99"), D("10")), (D("98"), D("10"))), ((D("100"), D("10")), (D("101"), D("10")), (D("105"), D("10"))))
    f = buy(q, D("15"), D("101"), ONE, D("1"))
    assert f.qty == 15 and f.price == (D(1000) + D(505)) / 15
    assert buy(q, D("50"), D("101"), D("0.1"), D("1")).qty == 2
    assert sell(q, D("5"), D("99.5"), ONE, D("1")).qty == 0


def test_config_cannot_loosen_limits(tmp_path):
    t = (config.ROOT / "config" / "default.toml").read_text()
    for a, b in (('risk_per_trade = "0.0025"', 'risk_per_trade = "0.01"'), ("max_positions = 3", "max_positions = 5"), ("min_score = 90", "min_score = 80")):
        f = tmp_path / "c.toml"
        f.write_text(t.replace(a, b, 1))
        with pytest.raises(ValueError):
            config.load(f)
