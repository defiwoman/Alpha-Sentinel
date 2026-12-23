"""Preflight, allocation safety, alerts, backups, checklist and optional intelligence."""
import json
import re
import tarfile
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from alpha_sentinel import cli, config, demo, notify, ops, preflight, verify, worker
from alpha_sentinel.adapters.base import Adapter
from alpha_sentinel.db import DB
from alpha_sentinel.engine import Engine
from alpha_sentinel.fixture import FixtureAdapter, FixtureClock, fixture_config, path, satisfy_feeds
from alpha_sentinel.http_client import PublicHttp
from alpha_sentinel.news import feeds
from alpha_sentinel.timeutil import DAY, HOUR, MIN, now_ms

ROOT = Path(__file__).parent.parent


class Second(FixtureAdapter):
    venue = "binance"


@pytest.fixture
def two(tmp_path, cfg):
    """An engine funded across two venues, so one of them can fail."""
    c = replace(fixture_config(cfg, tmp_path), venues=("fixture", "binance"))
    db, clock = DB(tmp_path / "f.db", "fixture"), FixtureClock(demo.T0)
    ad = {"fixture": FixtureAdapter(clock, {"BTC-FIX": path(demo.SEED)}), "binance": Second(clock, {"BTC-FIX": path(demo.SEED)})}
    e = Engine(c, http=object(), adapters=ad, clock=clock, dbs=dict.fromkeys(("market", "primary", "experimental"), db))
    satisfy_feeds(db, c, clock())
    return e, ad, db, c, clock


def test_unreachable_exchange_never_receives_capital(two):
    e, ad, db, _, _ = two
    ad["binance"].down = True
    with pytest.raises(preflight.PreflightError, match="binance"):
        e.open_books()
    assert db.val("SELECT COUNT(*) FROM accounts") == 0 and db.val("SELECT COUNT(*) FROM ledger") == 0 and not e.books
    assert preflight.last(db)["failed"] == ["binance"]
    ad["binance"].down = False
    e.open_books()
    assert db.val("SELECT COUNT(*) FROM accounts WHERE book='primary'") == 3
    assert {r["venue"] for r in db.all("SELECT venue FROM ledger WHERE kind='FUNDING'")} == {"fixture", "binance"}


@pytest.mark.parametrize("problem", ["skew", "halted", "empty"])
def test_reachable_but_unusable_exchange_also_fails(two, problem, monkeypatch):
    e, ad, db, _, _ = two
    if problem == "skew":
        monkeypatch.setattr(ad["binance"], "clock_skew", lambda: 9000)
    elif problem == "halted":
        monkeypatch.setattr(ad["binance"], "instruments", lambda: {k: replace(i, status="BREAK") for k, i in FixtureAdapter.instruments(ad["fixture"]).items()})
    else:
        monkeypatch.setattr(ad["binance"], "instruments", dict)
    with pytest.raises(preflight.PreflightError):
        e.open_books()
    assert db.val("SELECT COUNT(*) FROM ledger") == 0


def test_missing_news_feed_blocks_opening(two):
    e, _, db, _, _ = two
    db.x("UPDATE feeds SET last_success=NULL WHERE feed='sec_press'")
    with pytest.raises(preflight.PreflightError, match="sec_press"):
        e.open_books()
    assert db.val("SELECT COUNT(*) FROM accounts") == 0


def test_funded_exchange_cannot_be_dropped_later(two):
    e, ad, db, c, clock = two
    e.open_books()
    e2 = Engine(replace(c, venues=("fixture",)), http=object(), adapters=ad, clock=clock, dbs=dict.fromkeys(("market", "primary", "experimental"), db))
    with pytest.raises(RuntimeError, match="fixed at inception"):
        e2.open_books()


def test_owner_can_leave_out_a_venue_but_not_add_one(monkeypatch):
    monkeypatch.setenv("ALPHA_EXECUTION_VENUES", "kraken, hyperliquid")
    assert config.load().venues == ("kraken", "hyperliquid")
    for bad in ("kraken", "kraken,bybit"):
        monkeypatch.setenv("ALPHA_EXECUTION_VENUES", bad)
        with pytest.raises(ValueError):
            config.load()


def test_idle_quotes_are_not_a_feed_failure(two):
    e, _, db, _, _ = two
    e.open_books()
    db.feed_ok("quotes_fixture", "market", 2 * MIN, "BTC", e.clock() - HOUR)
    e.monitor()
    assert db.one("SELECT * FROM feeds WHERE feed='quotes_fixture'") is None


# -- notifications ---------------------------------------------------------------------------------------

def test_long_reports_are_split_without_loss(db):
    text = "\n".join(f"line {i} " + "x" * 90 for i in range(200)) + "\n" + "y" * 9000
    assert "".join(notify.split(text)).replace("\n", "") == text.replace("\n", "") and max(map(len, notify.split(text))) <= notify.PART
    assert notify.enqueue(db, "k", "REPORT", text) and not notify.enqueue(db, "k", "REPORT", text)
    rows = db.all("SELECT key, body FROM outbox ORDER BY created_at")
    assert rows[0]["key"] == "k" and rows[0]["body"].startswith("(1/") and all(len(r["body"]) < 4000 for r in rows)


@pytest.mark.parametrize("r,sent", [("2.0", 1), ("-1.0", 1), ("0.2", 0), ("-0.3", 0)])
def test_experimental_alerts_treat_wins_and_losses_alike(two, r, sent):
    e, _, db, _, clock = two
    e.open_books()
    db.x("DELETE FROM outbox")
    pos = {"signal_id": "s", "qty": "1", "entry": 1.0, "stop": "1", "target": "2", "planned_loss_usd": 1.0, "deadline": 1, "exit_reason": "X", "pnl_usd": "1", "r": r}
    for p in e.books["ict"][2]:
        p.alerts.append({"type": "CLOSED", "position": pos, "ts": clock()})
    e.dispatch_alerts()
    rows = db.all("SELECT * FROM outbox")
    assert len(rows) == sent and all(x["body"].startswith("EXPERIMENTAL PAPER, NOT VALIDATED") for x in rows)


def test_deadman_only_accepts_an_id_and_hides_it():
    with pytest.raises(ValueError):
        notify.Deadman("https://evil.test/x")
    i, seen = "0" * 8 + "-0000-0000-0000-" + "0" * 12, []
    notify.Deadman(i, httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200))).ping()
    assert seen == [f"https://hc-ping.com/{i}"]

    def boom(r):
        raise httpx.ConnectError(f"no route to {r.url}")
    with pytest.raises(ConnectionError) as x:
        notify.Deadman(i, httpx.MockTransport(boom)).ping()
    assert i not in str(x.value)


def test_worker_reports_the_outage_that_just_ended(two, tmp_path):
    e, _, db, c, _ = two
    w = worker.Worker(c, engine=e, log=lambda *_: None)
    try:
        w.announce()
        assert db.val("SELECT COUNT(*) FROM outbox") == 0  # a first start is not an outage
        db.x("INSERT INTO heartbeats VALUES('worker',?)", (now_ms() - HOUR,))
        w.announce()
        assert "WORKER WAS OFFLINE" in db.val("SELECT body FROM outbox WHERE kind='SYSTEM'")
    finally:
        w.lock.release()


# -- backups and the independent alarm ---------------------------------------------------------------------------

def _data(tmp_path):
    c = config.load(data_dir=tmp_path / "data")
    dbs = {n: DB(c.db(n), n) for n in ("market", "primary", "experimental")}
    dbs["market"].x("INSERT INTO public_trades VALUES('v','s','1',1,'1','1','buy')")
    dbs["primary"].x("INSERT INTO accounts VALUES('primary:2500','primary','2500',1,'{}')")
    return c, dbs


def test_packed_backup_restores(tmp_path):
    c, dbs = _data(tmp_path)
    f = ops.backup_archive(c, tmp_path / "bk")
    with tarfile.open(f) as t:
        assert sorted(t.getnames()) == ["experimental.db", "market.db", "primary.db"]
    assert [x.name for x in (tmp_path / "bk").iterdir()] == [f.name]  # no leftovers
    for d in dbs.values():
        d.close()
    c.db("primary").write_bytes(b"broken")
    cli.restore(c, f)
    d = DB(c.db("primary"), "primary")
    assert d.val("SELECT account_id FROM accounts") == "primary:2500"
    m = DB(c.db("market"), "market")
    assert m.val("SELECT COUNT(*) FROM public_trades") == 0
    d.close(), m.close()


def test_rotation_keeps_seven_days_and_four_weeks(tmp_path):
    for d in range(1, 31):
        (tmp_path / f"alpha-sentinel-2026-11-{d:02d}_0300.tar.gz").touch()
    ops.rotate(tmp_path)
    left = sorted(int(f.name[23:25]) for f in tmp_path.iterdir())
    assert left == [15, 22, *range(24, 31)]  # the last seven, plus the newest of each of the last four weeks


def test_stopped_worker_is_reported_once_and_recovery_too(tmp_path):
    c, dbs = _data(tmp_path)
    sent = []
    o = ops.Ops(c, tmp_path / "bk", sender=type("T", (), {"send": lambda self, t: sent.append(t)})(), log=lambda *_: None)
    o.dest.mkdir()
    now = now_ms()
    dbs["market"].x("INSERT INTO heartbeats VALUES('worker',?)", (now - HOUR,))
    o.tick(now)
    o.tick(now + MIN)
    assert len(sent) == 1 and "WORKER STOPPED RESPONDING" in sent[0]
    dbs["market"].x("INSERT INTO heartbeats VALUES('worker',?)", (now + 2 * MIN,))
    o.tick(now + 2 * MIN)
    assert len(sent) == 2 and "RUNNING AGAIN" in sent[1]
    assert json.loads(o.file.read_text())["last_file"].endswith(".tar.gz")


def test_checklist_never_passes_on_missing_evidence(tmp_path):
    c, dbs = _data(tmp_path)
    rows = {n: s for s, n, _ in verify.run(c, tmp_path)}
    assert rows["Worker is running"] == "FAIL" and rows["Required news feeds work"] == "FAIL" and rows["Telegram delivery confirmed"] == "NOT YET"
    assert rows["Scheduled reports"] == "NOT YET" and rows["No real-money trading exists"] == "PASS"
    dbs["primary"].x("INSERT INTO strategies VALUES('x','f','n','h','{}','h','primary',1)")
    assert {n: s for s, n, _ in verify.run(c, tmp_path)}["No unapproved strategy is primary"] == "FAIL"


# -- optional intelligence ------------------------------------------------------------------------------------------

def test_optional_sources_never_affect_required_coverage(db, cfg):
    satisfy_feeds(db, cfg, now_ms())
    h = PublicHttp(retries=0, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    h._pace = lambda rule: None
    feeds.collect_optional(db, h, now_ms(), lambda f, k, b, fn: _run(db, f, k, b, fn), [])
    assert db.val("SELECT COUNT(*) FROM feeds WHERE kind='intel' AND last_error IS NOT NULL") == len(feeds.OPTIONAL)
    assert feeds.coverage_gaps(db, cfg, now_ms()) == []
    cov = {c["category"]: c for c in feeds.coverage(db, now_ms())}
    assert cov["Token unlocks"]["working"] == [] and "NOT COVERED" in cov["Token unlocks"]["limit"] and cov["Liquidations"]["down"] == ["liquidations_okx"]


def _run(db, feed, kind, budget, fn):
    try:
        db.feed_ok(feed, kind, budget, str(fn()))
    except Exception as e:
        db.feed_fail(feed, kind, budget, str(e))


def test_forum_talk_cannot_freeze_trading_but_a_large_hack_alerts(db, cfg):
    now = now_ms()
    a = feeds.ingest(db, "gov_aave", "community", [{"title": "Aave forum: was the pool hacked?", "url": "https://x/1", "published_at": now}], now, ("AAVE",), "medium")
    assert a == [] and feeds.event_blocks(db, cfg, "AAVE", "binance", now, True) == []
    items = feeds.parse_hacks([{"date": (now - HOUR) // 1000, "name": "Solana Bridge", "amount": 5e7}, {"date": (now - HOUR) // 1000, "name": "Tiny", "amount": 1e5}, {"date": 1, "name": "Old", "amount": 1e9}], now)
    assert [i["severity"] for i in items] == ["high", "medium"]
    assert [x["title"].split()[0] for x in feeds.ingest(db, "hacks_defillama", "press", items, now)] == ["Solana"]
    assert feeds.event_blocks(db, cfg, "SOL", "binance", now, True) == ["NEWS_REVIEW_PENDING"]


def test_liquidations_are_converted_to_dollars(db):
    now = now_ms()

    def answer(r):
        if "instruments" in r.url.path:
            return httpx.Response(200, json={"code": "0", "data": [{"ctVal": "0.01"}]})
        return httpx.Response(200, json={"code": "0", "data": [{"details": [{"posSide": "long", "side": "sell", "sz": "10", "bkPx": "50000", "ts": str(now - MIN)},
                                                                            {"posSide": "short", "side": "buy", "sz": "10", "bkPx": "50000", "ts": str(now - 2 * HOUR)}]}]})
    h = PublicHttp(retries=0, transport=httpx.MockTransport(answer))
    h._pace = lambda rule: None
    feeds.liquidations(db, h, now)
    assert db.val("SELECT value FROM context WHERE name='BTC:liq_long_usd_1h'") == 5000 and db.val("SELECT value FROM context WHERE name='BTC:liq_short_usd_1h'") == 0
    assert "5,000 long" in "\n".join(feeds.intel_context(db, now))


# -- packaging ------------------------------------------------------------------------------------------------------------

def test_compose_is_private_limited_and_restarts():
    t = (ROOT / "docker-compose.yml").read_text()
    assert re.findall(r'ports: \[(.*)\]', t) == ['"127.0.0.1:${ALPHA_DASHBOARD_PORT:-8787}:8787"']
    assert t.count("mem_limit:") == 4 and t.count("healthcheck:") == 4 and "restart: unless-stopped" in t and "privileged" not in t.replace("no-new-privileges", "")


def test_server_scripts_hold_no_secret_and_open_no_port():
    for f in ("install_oracle.sh", "vps_check.sh"):
        t = (ROOT / "scripts" / f).read_text()
        assert not re.search(r"\bufw\b|iptables|firewall-cmd|cat .*\.env|printenv|^\s*env\b", t, re.M), f
    check = (ROOT / "scripts" / "vps_check.sh").read_text()
    assert not re.search(r"\b(apt|apt-get|rm|mv|tee|systemctl (start|stop|restart)|docker (run|stop|rm))\b", check)
