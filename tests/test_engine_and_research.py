"""Simulation conventions, statistics, the full fixture pipeline and the dashboard."""
import json
import shutil

import numpy as np
import pytest
from fastapi.testclient import TestClient

from alpha_sentinel import demo, reports
from alpha_sentinel.db import DB
from alpha_sentinel.engine import Engine
from alpha_sentinel.fixture import BAR, FixtureAdapter, FixtureClock, fixture_config, path, satisfy_feeds
from alpha_sentinel.market.series import Series
from alpha_sentinel.research.run import segments
from alpha_sentinel.research.sim import Costs, simulate
from alpha_sentinel.research.stats import block_bootstrap, review_verdict, summarize, wilson
from alpha_sentinel.scoring import MAX, score
from alpha_sentinel.timeutil import DAY, HOUR, MIN, PKT, from_ms, utc_ms
from alpha_sentinel.web.app import create_app
from conftest import cand

M15 = 900_000


def bars(*rows, tf="15m"):
    ms = M15 if tf == "15m" else 300_000
    return Series.from_rows(np.array([[i * ms, *r, 1, 1, 1, 1] for i, r in enumerate(rows)], float), tf, "binance", "X")


FREE = Costs(0, 0, 0, 0)
C = cand(t=0, close=100.0, stop=98.0)


def test_entry_uses_next_open_not_the_confirming_close():
    r = simulate(bars((100.3, 100.4, 100.1, 100.2), (100.2, 110, 100, 109)), C, FREE)
    assert r["entry"] == 100.3 and r["exit_reason"] == "TARGET" and r["r"] == pytest.approx(2, abs=0.01)


def test_ambiguous_bar_assumes_stop_and_finer_data_can_resolve_it():
    b = bars((100, 105, 97, 104), (104, 104, 104, 104))
    r = simulate(b, C, FREE)
    assert r["exit_reason"] == "STOP" and r["ambiguous"]
    up = bars((100, 105, 99, 105), (105, 105, 97, 98), (98, 104, 98, 104), tf="5m")
    assert simulate(b, C, FREE, up)["exit_reason"] == "TARGET"
    both = bars((100, 105, 97, 105), (105, 105, 100, 104), (104, 104, 104, 104), tf="5m")
    assert simulate(b, C, FREE, both)["exit_reason"] == "STOP"


def test_gap_and_expiry_and_time_stop():
    assert simulate(bars((100, 100.5, 99, 100), (90, 91, 89, 90)), C, FREE)["r"] == pytest.approx(-5)
    assert simulate(bars((102, 103, 101, 102), (100, 100, 100, 100)), C, FREE)["outcome"] == "EXPIRED"
    flat = bars(*[(100, 100.5, 99.5, 100)] * 60)
    r = simulate(flat, C, FREE)
    assert r["exit_reason"] == "TIME" and r["closed_at"] - r["opened_at"] == 12 * HOUR


def test_costs_always_hurt():
    b = bars(*[(100, 101, 99.5, 100.1)] * 60)
    assert simulate(b, C, Costs())["r"] < simulate(b, C, FREE)["r"]


def test_relisted_ticker_is_a_new_instrument():
    a = np.array([[i * M15, 1, 1, 1, 1, 1, 1, 1, 1] for i in [*range(10), *range(2000, 2010)]], float)
    assert [x.symbol for x in segments(Series.from_rows(a, "15m", "binance", "LUNAUSDT"))] == ["LUNAUSDT#1", "LUNAUSDT#2"]


def test_wilson_and_undefined_statistics():
    lo, hi = wilson(90, 100)
    assert lo == pytest.approx(0.8256, abs=1e-3) and hi == pytest.approx(0.9448, abs=1e-3)
    s = summarize([])
    assert s["win_rate"] is None and s["profit_factor"] is None
    x = summarize([{"r": 1, "opened_at": 0, "closed_at": 1}, {"r": 0, "opened_at": 2, "closed_at": 3}])
    assert x["win_rate"] == 0.5 and x["profit_factor"] is None and x["breakevens"] == 1


def test_bootstrap_respects_clusters():
    v = np.r_[np.ones(100), -np.ones(100)]
    assert block_bootstrap(v, np.r_[np.zeros(100), np.full(100, 8 * DAY)])["status"] == "inconclusive"
    t = np.repeat(np.arange(20) * 7 * DAY, 10)
    wide = block_bootstrap(np.repeat(np.tile([1.0, -1.0], 10), 10), t)["ci"]
    narrow = block_bootstrap(np.tile([1.0, -1.0], 100), t)["ci"]
    assert wide[1] - wide[0] > 5 * (narrow[1] - narrow[0])


def test_review_needs_every_minimum():
    tr = [{"r": 2.0 if i % 20 else -1.0, "opened_at": i * DAY // 2, "closed_at": i * DAY // 2 + 1} for i in range(220)]
    ok = dict(days=120, max_dd=0.05, regimes=2, violations=0, defects=0)
    assert review_verdict(tr, tr, **ok)["eligible_for_manual_review"]
    for k, v in dict(days=89, max_dd=0.081, regimes=1, violations=1, defects=1).items():
        assert not review_verdict(tr, tr, **ok | {k: v})["eligible_for_manual_review"], k
    assert not review_verdict(tr[:199], tr[:199], **ok)["eligible_for_manual_review"]
    assert not review_verdict([], [], 200, 0, 0, 0, 0)["eligible_for_manual_review"]


def test_missing_features_score_zero():
    n, d = score({}, {}, entry=1, level=0, atr=0, loss=None, overhead=[], spread_bps=None, depth_ratio=None, news_clear=False)
    assert n == 0 and set(d) == set(MAX)


def test_report_schedule_in_karachi():
    now = utc_ms(2026, 6, 14, 15)  # Sunday 20:00 PKT
    s = {k: (a, b) for k, a, b in reports.schedule(now)}
    f = lambda t: from_ms(t, PKT).strftime("%a %H:%M")  # noqa: E731
    assert [tuple(map(f, s[k])) for k in ("morning", "daily", "weekly")] == [("Sat 23:00", "Sun 09:00"), ("Fri 23:00", "Sat 23:00"), ("Sun 19:00", "Sun 19:00")]


@pytest.fixture(scope="module")
def demo_dir(tmp_path_factory):
    from alpha_sentinel import config
    d = tmp_path_factory.mktemp("demo")
    demo.run(config.load(data_dir=d), log=lambda *_: None, end=demo.T0 + 14 * HOUR).close()
    return d


def test_pipeline_places_and_closes_a_paper_trade(demo_dir):
    db = DB(demo_dir / "fixture.db", "fixture")
    p = [json.loads(r["payload"]) for r in db.all("SELECT payload FROM positions WHERE account_id LIKE 'primary:%'")]
    assert len(p) == 3 and len({x["signal_id"] for x in p}) == 1 and all(x["state"] == "CLOSED" and x["label"] == "PRIMARY_A1" for x in p)
    q = {x["planned_loss_usd"] for x in p}
    assert len(q) == 3  # each account sized on its own
    assert db.val("SELECT COUNT(*) FROM outbox WHERE kind='OPENED'") == 1  # three sizes grouped in one alert
    assert "PAPER ONLY" in db.val("SELECT body FROM outbox WHERE kind='OPENED'")
    assert db.val("SELECT body FROM reports").startswith("FIXTURE DATA")
    db.close()


def _engine(tmp_path, cfg, t=demo.T0):
    c = fixture_config(cfg, tmp_path)
    db, clock = DB(tmp_path / "f.db", "fixture"), FixtureClock(t)
    ad = FixtureAdapter(clock, {"BTC-FIX": path(demo.SEED)})
    e = Engine(c, http=object(), adapters={"fixture": ad}, clock=clock, dbs=dict.fromkeys(("market", "primary", "experimental"), db))
    e.refresh_venues()
    satisfy_feeds(db, c, clock())
    return e, ad, clock, db, c


SIGNAL = 1715592600000


def test_unvalidated_strategy_never_opens_primary(tmp_path, cfg):
    e, _, clock, db, c = _engine(tmp_path, cfg, SIGNAL + 10_000)
    e.open_books()
    e.scan(SIGNAL)
    assert db.val("SELECT COUNT(*) FROM decisions WHERE account_id LIKE 'primary:%'") == 0
    d = db.one("SELECT * FROM decisions WHERE account_id='base:2500'")
    assert d["outcome"] == "OPEN_ORDER" and d["label"] == "EXPERIMENTAL_PRICE_ONLY"
    clock.t += 5000
    e.monitor()
    assert db.val("SELECT COUNT(*) FROM positions WHERE account_id LIKE 'base:%'") == 3


def test_outage_is_recorded_as_downtime_and_fills_nothing(tmp_path, cfg):
    e, ad, clock, db, c = _engine(tmp_path, cfg, SIGNAL + 10_000)
    e.open_books()
    e.scan(SIGNAL)
    ad.down = True
    clock.t += 5000
    e.monitor()
    r = e.scan(SIGNAL + BAR)
    assert r["scanned"] == 0 and "BTC@fixture" in r["unscanned"] and db.val("SELECT COUNT(*) FROM fills") == 0
    assert db.val("SELECT last_error FROM feeds WHERE feed='quotes_fixture'")
    s = db.one("SELECT * FROM scans WHERE bar_close=? AND book='primary'", (SIGNAL + BAR,))
    assert json.loads(s["coverage"])["complete"] is False


def test_restart_resumes_without_duplicating(tmp_path, cfg):
    e, ad, clock, db, c = _engine(tmp_path, cfg, SIGNAL + 10_000)
    e.open_books()
    e.scan(SIGNAL)
    clock.t += 5000
    e.monitor()
    n = db.val("SELECT COUNT(*) FROM fills")
    e2 = Engine(c, http=object(), adapters={"fixture": ad}, clock=clock, dbs=dict.fromkeys(("market", "primary", "experimental"), db))
    e2.open_books()
    e2.scan(SIGNAL)
    e2.monitor()
    assert db.val("SELECT COUNT(*) FROM fills") == n and db.val("SELECT COUNT(*) FROM scans WHERE bar_close=?", (SIGNAL,)) == len(e.books)
    assert {x["position_id"] for p in e2.portfolios() for x in p.positions.values()} == {x["position_id"] for p in e.portfolios() for x in p.positions.values()}


def test_reports_are_not_duplicated_after_restart(tmp_path, cfg):
    e, _, clock, db, c = _engine(tmp_path, cfg)
    e.open_books()
    db.x("INSERT INTO heartbeats VALUES('worker',?)", (clock() - DAY,))
    a = reports.run_due(db, db, db, c, clock())
    assert a and reports.run_due(db, db, db, c, clock() + MIN) == []
    assert db.val("SELECT COUNT(*) FROM outbox WHERE kind='REPORT'") == len(a)


def test_emergency_pause_command_blocks_entries(tmp_path, cfg):
    e, _, clock, db, c = _engine(tmp_path, cfg, SIGNAL + 10_000)
    e.open_books()
    db.x("INSERT INTO control(ts,command,note) VALUES(1,'pause','drill')")
    e.apply_control()
    e.scan(SIGNAL)
    assert "HALT:MANUAL_PAUSE" in db.val("SELECT reasons FROM decisions WHERE account_id='base:2500'")


def test_backup_and_restore(demo_dir, tmp_path):
    from alpha_sentinel import cli, config
    src = tmp_path / "live"
    src.mkdir()
    shutil.copy2(demo_dir / "fixture.db", src)
    c = config.load(data_dir=src)
    cli.backup(c, tmp_path / "bk")
    (src / "fixture.db").write_bytes(b"broken")
    cli.restore(c, tmp_path / "bk")
    d = DB(src / "fixture.db", "fixture")
    assert d.val("SELECT COUNT(*) FROM fills") > 0
    d.close()


def test_dashboard_is_read_only_and_host_checked(demo_dir, monkeypatch):
    from alpha_sentinel import config
    c = config.load(data_dir=demo_dir)
    w = TestClient(create_app(c, fixture=True))
    o = w.get("/api/overview").json()
    assert o["fixture"] and len([a for a in o["accounts"] if a["book"] == "primary"]) == 3
    assert w.post("/api/overview").status_code == 405 and w.get("/healthz", headers={"host": "evil.test"}).status_code == 421
    assert "script-src" not in w.get("/").headers["content-security-policy"] and "default-src 'self'" in w.get("/").headers["content-security-policy"]
    s = w.get("/api/decisions?outcome=OPEN_ORDER").json()[0]["signal_id"]
    d = w.get(f"/api/decision/{s}").json()
    assert len(d["accounts"]) == 3 and d["fills"] and d["candles"]
    r = w.get("/api/export/fills.csv")
    assert r.status_code == 200 and r.text.startswith("namespace,") and "fixture" in r.text
    assert w.get("/api/export/sqlite_master.csv").status_code == 404
    assert TestClient(create_app(c)).get("/api/overview").status_code == 503  # fixture data never fills in for missing live data
    monkeypatch.setenv("ALPHA_DASHBOARD_PASSWORD", "pw")
    p = TestClient(create_app(c, fixture=True))
    assert p.get("/api/overview").status_code == 401 and p.get("/api/overview", auth=("x", "pw")).status_code == 200


def test_young_asset_is_watched_but_never_traded(tmp_path, cfg):
    e, _, clock, db, c = _engine(tmp_path, cfg, SIGNAL + 10_000)
    e.open_books()
    asset = next(iter(e.instruments["fixture"]))
    sym = e.instruments["fixture"][asset].symbol
    db.x("INSERT INTO universe VALUES('2024-05-13','x',?,'X',1,'test',1,1,'candidate','[]',?,?)", (asset, json.dumps({"fixture": sym}), clock()))
    raw = c.raw | {"universe": c.raw["universe"] | {"core": [], "min_history_days": 100_000}}
    object.__setattr__(e.cfg, "raw", raw)
    r = e.scan(SIGNAL)
    assert r["scanned"] == 1 and r["setups"] == 0 and db.val("SELECT COUNT(*) FROM decisions") == 0
    assert db.val("SELECT status FROM universe") == "watchlist"


def test_stream_health_needs_a_synchronised_book(tmp_path, cfg):
    from types import SimpleNamespace
    e, _, _, db, _ = _engine(tmp_path, cfg)
    object.__setattr__(e.cfg, "freshness", dict(e.cfg.freshness) | {"binance": 2000})
    live = {"A"}
    e.ws, e.ws_events = SimpleNamespace(books={"A": 1, "B": 1}, get=lambda s, b: s in live), [("error", "lost", e.clock())]
    e.drain_ws()
    assert db.val("SELECT detail FROM feeds WHERE feed='ws_binance'") == "1/2 books synchronised"
    live.clear()
    e.ws_events.append(("error", "lost again", e.clock()))
    e.drain_ws()
    assert db.val("SELECT last_error FROM feeds WHERE feed='ws_binance'") == "lost again"


def test_weekly_review_lists_losers_and_rejections(demo_dir, cfg):
    db = DB(demo_dir / "fixture.db", "fixture")
    end = demo.T0 + 2 * 24 * HOUR
    L = reports.review_lines(db, db, db, 0, end, fixture_config(cfg, demo_dir))
    n = db.val("SELECT COUNT(*) FROM positions WHERE state='CLOSED' AND account_id LIKE '%:2500'")
    rows = [x for x in L if ", exit " in x]
    assert n > 0 and len(rows) == n and any(x.startswith("  primary ") for x in rows)
    assert [float(x.split(": ")[1].split("R")[0]) for x in rows] == sorted(float(x.split(": ")[1].split("R")[0]) for x in rows)
    body, _ = reports.build("weekly", db, db, db, fixture_config(cfg, demo_dir), 0, end, end, fixture=True)
    assert "Trade review" in body and body.startswith("FIXTURE DATA")
    db.close()


def test_weekly_review_counts_real_expiries(tmp_path, cfg):
    e, ad, clock, db, c = _engine(tmp_path, cfg, SIGNAL + 10_000)
    e.open_books()
    e.scan(SIGNAL)
    clock.t += HOUR
    ad.down = True
    e.monitor()
    assert db.val("SELECT COUNT(*) FROM order_events WHERE event='ENTRY_EXPIRED'") >= 3
    assert any(x.startswith("  Expired entries: base 1") for x in reports.review_lines(db, db, db, SIGNAL, clock.t + 1, c))
