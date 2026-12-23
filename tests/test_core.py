"""Indicators, look-ahead, structure, timezones, databases."""
import numpy as np
import pytest

from alpha_sentinel import indicators as ind
from alpha_sentinel.db import DB, NamespaceError, WriterLock
from alpha_sentinel.fixture import path
from alpha_sentinel.market.series import Series
from alpha_sentinel.strategies.base import SymbolContext, TF, regime, retest
from alpha_sentinel.strategies.registry import STRATEGIES, register
from alpha_sentinel.structure import PivotIndex, pivots, zigzag
from alpha_sentinel.timeutil import DAY, HOUR, PKT, from_ms, period_end, period_start, utc_ms
from alpha_sentinel.news.feeds import et_ms


def ctx(s):
    return SymbolContext("BTC", {"15m": s, **{k: s.resample(k) for k in ("1h", "4h", "1d")}})


def test_ema_needs_full_warmup():
    x = np.arange(500, dtype=float)
    e = ind.ema(x, 200)
    assert np.isnan(e[:399]).all() and not np.isnan(e[399:]).any()
    assert np.isnan(ind.ema(x[:399], 200)).all()


def test_wilder_atr_by_hand():
    h, l, c = np.array([10, 12, 13, 15.0]), np.array([8, 9, 11, 12.0]), np.array([9, 11, 12, 14.0])
    # true ranges from bar 1: 3, 2, 3. Seed is mean(3,2)=2.5; next is 2.5+(3-2.5)/2
    a = ind.atr(h, l, c, 2)
    assert np.isnan(a[:2]).all() and a[2] == 2.5 and a[3] == 2.75


def test_previous_high_and_volume_exclude_current_bar():
    x = np.array([1.0] * 20 + [50.0])
    assert ind.prev_high(x, 20)[20] == 1.0
    assert ind.rel_volume(x, 20)[20] == 50.0


def test_regime_reports_missing_history_as_unknown_not_pass():
    s = path(6).cut(0, 96 * 300)
    r = regime(ctx(s), ctx(s), int(s.ct[-1]))
    assert r["daily_above_ema200"] is None and r["btc_above_ema200"] is None


@pytest.mark.parametrize("hz", ["intraday", "swing"])
def test_no_strategy_changes_past_signals_when_the_future_is_removed(hz):
    """Truncate at several instants: signals known by then must be byte-identical."""
    full = path(6).cut(0, 96 * 620)
    whole = {k: v.detect(ctx(full), ctx(full)) for k, v in STRATEGIES.items() if v.horizon == hz}
    assert sum(map(len, whole.values())) > 100
    for cut in (96 * 500 + 7, 96 * 560 + 42, 96 * 610 + 90):
        part = full.cut(0, cut)
        now, c = int(part.ct[-1]), ctx(part)
        for k, sigs in whole.items():
            want = [x.to_dict() for x in sigs if x.known_at <= now]
            got = [x.to_dict() for x in STRATEGIES[k].detect(c, c)]
            assert got == want, k


def test_since_only_limits_output():
    c = ctx(path(6).cut(0, 96 * 600))
    since = int(c["15m"].s.ct[-1]) - 40 * DAY
    for k, s in STRATEGIES.items():
        assert [x.signal_id for x in s.detect(c, c, since)] == [x.signal_id for x in s.detect(c, c) if x.known_at > since], k


def test_pivot_is_unknown_until_confirmed():
    h = np.array([1, 2, 3, 9, 3, 2, 1, 1.0])
    p = [x for x in pivots(h, h - 0.5) if x.kind == "H"][0]
    assert (p.i, p.known) == (3, 6)
    ix = PivotIndex(h, h - 0.5, h)
    assert ix.highs(5) == [] and len(ix.highs(6)) == 1


def test_overhead_resistance_is_causal_and_clears_when_closed_through():
    h = np.array([1, 2, 3, 9, 3, 2, 1, 2, 3, 10, 9.5])
    c = np.array([1, 2, 3, 8, 3, 2, 1, 2, 3, 9.5, 9.4])
    ix = PivotIndex(h, h - 1, c)
    assert ix.overhead(5, 4) == [] and ix.overhead(8, 4) == [9.0] and ix.overhead(9, 4) == []


def test_zigzag_confirmation_never_precedes_the_extreme():
    s = path(6).resample("4h")
    z = zigzag(s.h, s.l, ind.atr(s.h, s.l, s.c))
    assert len(z) > 20 and all(p.known > p.i for p in z)
    assert all(a.kind != b.kind for a, b in zip(z, z[1:]))


def _bars(rows):
    a = np.array([[i * 900_000, *r, 1, 1, 1, 1] for i, r in enumerate(rows)], float)
    return TF(Series.from_rows(a, "15m", "fixture", "X"))


def test_retest_state_machine():
    ok = _bars([(102, 103, 101, 102), (102, 102, 100.1, 100.0), (100, 101, 99.9, 100.8)])
    assert retest(ok, 0, 99.75, 100.25, 100, 12) == (2, 99.9)
    breach = _bars([(102, 103, 100.1, 99.9), (99.9, 101, 99.5, 100.9)])
    assert retest(breach, 0, 99.75, 100.25, 100, 12) is None
    late = _bars([(102, 103, 101, 102)] * 12 + [(102, 102, 100, 101)])
    assert retest(late, 0, 99.75, 100.25, 100, 12) is None


def test_resample_drops_the_unfinished_bucket_and_detects_gaps():
    s = path(6)
    x = s.cut(0, 96 + 3).resample("1h")
    assert len(x) == 24 and x.t[-1] == s.t[92]
    y = Series(*[getattr(s, k) for k in ("tf", "venue", "symbol")], *(np.delete(getattr(s, k)[:200], 50) for k in ("t", "o", "h", "l", "c", "v", "qv", "n", "tb")))
    assert y.gap_count() == 1 and y.recent_gap(180)


def test_karachi_periods():
    t = utc_ms(2026, 6, 30, 19, 30)  # 00:30 on 1 July in Karachi
    assert from_ms(period_start(t, "day"), PKT).strftime("%d %H") == "01 00"
    assert from_ms(period_start(t, "month"), PKT).month == 7
    assert from_ms(period_start(t, "week"), PKT).weekday() == 0
    assert period_end(t, "week") - period_start(t, "week") == 7 * DAY


def test_us_release_times_follow_daylight_saving():
    assert et_ms(2027, 1, 13, "08:30") == utc_ms(2027, 1, 13, 13, 30)
    assert et_ms(2027, 6, 9, "14:00") == utc_ms(2027, 6, 9, 18, 0)
    assert HOUR == 3_600_000


def test_namespaces_cannot_mix(tmp_path):
    DB(tmp_path / "a.db", "fixture").close()
    with pytest.raises(NamespaceError):
        DB(tmp_path / "a.db", "primary")


def test_frozen_strategy_and_append_only_tables(db):
    register(db)
    with pytest.raises(Exception, match="frozen"):
        db.x("UPDATE strategies SET spec='{}'")
    db.x("INSERT INTO trials(ts, metrics) VALUES(1,'{}')")
    for sql in ("UPDATE trials SET ts=2", "DELETE FROM trials"):
        with pytest.raises(Exception, match="append-only"):
            db.x(sql)


def test_changed_strategy_needs_new_version(db, monkeypatch):
    register(db)
    s = STRATEGIES["base-intraday-v1"]
    monkeypatch.setitem(s.params, "rel_volume", 1.2)
    with pytest.raises(RuntimeError, match="new version"):
        register(db)


def test_single_writer(tmp_path):
    a = WriterLock(tmp_path)
    with pytest.raises(RuntimeError):
        WriterLock(tmp_path)
    a.release()
    WriterLock(tmp_path).release()


def test_threads_sharing_a_database_never_see_each_others_rows(tmp_path):
    import threading
    d, bad = DB(tmp_path / "t.db", "market"), []
    d.many("INSERT INTO heartbeats VALUES('c',?)", [(i,) for i in range(500)])

    def read(k):
        for i in range(1500):
            want = (i * 7 + k) % 500
            try:
                a, b = d.all("SELECT ts FROM heartbeats WHERE ts=?", (want,)), d.val("SELECT ts FROM heartbeats WHERE ts=?", (want,))
                if [r["ts"] for r in a] != [want] or b != want:
                    bad.append((want, a, b))
            except Exception as e:
                bad.append(repr(e))

    def write():
        for i in range(300):
            d.x("INSERT INTO heartbeats VALUES('w',?)", (10**6 + i,))

    ts = [threading.Thread(target=read, args=(k,)) for k in range(4)] + [threading.Thread(target=write)]
    [t.start() for t in ts], [t.join() for t in ts]
    d.close()
    assert bad == []
