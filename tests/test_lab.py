"""The research lab's guard rails: holdout, budgets, permanence, penalties and no promotion."""
import json
import re
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from alpha_sentinel import config, reports
from alpha_sentinel.db import DB
from alpha_sentinel.research import diagnose, lab, review
from alpha_sentinel.research.sim import Costs
from alpha_sentinel.strategies.registry import STRATEGIES
from alpha_sentinel.timeutil import DAY, HOUR
from conftest import T, cand, fill, fx, quote

RES = json.loads((Path(__file__).parent.parent / "docs" / "research_results.json").read_text())
LIM = {"per_day": 3, "per_week": 5, "lifetime": 7}


@pytest.fixture
def rdb():
    d = DB(":memory:", "research")
    yield d
    d.close()


def test_every_version_gets_a_verdict_on_every_cause():
    d = diagnose.diagnose_all(RES)
    assert len(d) == 40 and all(set(x) == set(diagnose.CAUSES) and all(ev for _, ev in x.values()) for x in d.values())
    assert d["fib-swing-v1"]["sample_size"][0] == diagnose.FOUND and d["fib-swing-v1"]["costs"][0] == diagnose.UNKNOWN  # two trades prove nothing


def test_budgets_order_and_no_repeats(rdb):
    a = lab.propose(rdb, RES, LIM, T)
    assert len(a) == 3 and lab.propose(rdb, RES, LIM, T + HOUR) == []
    b = lab.propose(rdb, RES, LIM, T + DAY)
    assert len(b) == 2 and not set(a) & set(b)              # weekly limit
    assert len(lab.propose(rdb, RES, LIM, T + 9 * DAY)) == 2   # lifetime limit
    assert lab.propose(rdb, RES, LIM, T + 90 * DAY) == []
    assert rdb.val("SELECT COUNT(DISTINCT family) FROM lab_hypotheses") >= 5  # methodologies take turns


def test_menu_is_finite_and_never_weakens_a_rule():
    for s in lab.PARENTS:
        for m in lab.menu(s):
            assert 1 <= len(m["grid"]) <= 6
            assert m["change"] != "min_rr" or min(m["grid"]) >= 2
            assert m["change"] != "hold_mult" or max(m["grid"]) <= 1


def test_holdout_is_refused_in_code_and_in_the_database(rdb):
    a, b = lab.HOLDOUT
    lab.refuse_holdout([cand(t=a - 30 * DAY), cand(t=b)])
    for t in (a, b - 1, a - HOUR):
        with pytest.raises(lab.HoldoutViolation):
            lab.refuse_holdout([cand(t=t)])
    h = lab.propose(rdb, RES, LIM, T)[0]
    for w in ((a, b), (a - DAY, a + 1), (b - 1, b + DAY), (0, b + DAY)):
        with pytest.raises(sqlite3.IntegrityError):
            lab.record(rdb, h, "x", w, "", {}, "REJECTED", "", T)
    lab.record(rdb, h, "walk-forward", lab.DEV, "", {}, "REJECTED", "", T)
    with pytest.raises(sqlite3.IntegrityError):  # one look only
        lab.record(rdb, h, "walk-forward", lab.DEV, "", {}, "PASSED", "", T)


def test_failed_experiments_cannot_be_erased(rdb):
    h = lab.propose(rdb, RES, LIM, T)[0]
    lab.record(rdb, h, "walk-forward", lab.DEV, "", {"x": 1}, "REJECTED", "bad", T)
    for q in ("DELETE FROM lab_trials", "UPDATE lab_trials SET metrics='{}'", "DELETE FROM lab_status", "UPDATE lab_hypotheses SET statement=''", "DELETE FROM lab_hypotheses"):
        with pytest.raises(sqlite3.IntegrityError):
            rdb.x(q)


def _trades(mean, n=400, start=lab.FOLDS[3], seed=1):
    r = np.random.default_rng(seed).normal(mean, 1.0, n)
    t = np.linspace(start, lab.DEV[1] - 2 * DAY, n).astype(int)
    return [{"r": float(x), "opened_at": int(a), "closed_at": int(a) + HOUR} for x, a in zip(r, t)]


def test_more_tests_raise_the_bar():
    tr, parent = _trades(0.3), _trades(-0.2, seed=2)
    few, m1, _ = lab.judge(tr, tr, parent, 1, 0.1)
    many, m2, fail = lab.judge(tr, tr, parent, 5000, 0.1)
    assert few == "PASSED" and many == "REJECTED" and "after allowing for 5000 tests" in fail[-1] and m2["p_adjusted"] > m1["p_adjusted"]
    assert lab.judge(tr[:10], tr[:10], parent, 1, 0.1)[0] == "INCONCLUSIVE"
    assert "no better than its unchanged parent" in lab.judge(tr, tr, _trades(0.6), 1, 0.1)[2]


def test_walk_forward_chooses_only_on_the_past():
    m = {"parent": "p", "change": "min_rr", "grid": [2.5, 3.0]}
    cut = lab.FOLDS[5]
    # Value 3.0 looks bad until the cut and brilliant afterwards. It may only be picked once that is history.
    early = _trades(0.5, start=lab.FOLDS[0])
    late = [t | {"r": -1.0 if t["opened_at"] < cut else 9.0} for t in early]
    w = lab.walk_forward({("p", "min_rr", "2.5", 1.0): early, ("p", "min_rr", "3.0", 1.0): late, ("p", None, "null", 1.0): early}, m)
    assert [p["value"] for p in w["picks"]][:3] == [2.5, 2.5, 2.5] and w["picks"][-1]["value"] == 3.0


def test_changes_do_what_they_say():
    c = cand(close=100.0, stop=98.0, features={"atr_percentile": 0.9, "higher_low": True, "delta_ratio20": 0.1, "rel_volume": 0.5, "close_location": 0.5})
    f = lambda k, v, a=None: lab.transform([c], k, v, a or {})  # noqa: E731
    assert f("min_stop_pct", 0.01) and not f("min_stop_pct", 0.025)
    assert f("max_chase_atr", 0.1)[0].max_entry == pytest.approx(99.9) and f("stop_room_atr", 1.0)[0].stop == 97.0
    assert f("vol_band", "high") and not f("vol_band", "low") and f("confirm", ["orderflow"]) and not f("confirm_pair", ["orderflow", "vsa"])
    assert f("agree", "x", {"x": [cand(t=c.known_at - HOUR)]}) and not f("agree", "x", {"x": [cand(t=c.known_at + HOUR)]})  # never looks ahead
    assert lab.costs(config.load(), "min_rr", 3.0).min_rr == 3.0 and isinstance(lab.costs(config.load(), "agree", "x"), Costs)


def test_lab_cannot_promote_anything():
    src = "".join((Path(lab.__file__).parent / n).read_text() for n in ("lab.py", "diagnose.py", "review.py"))
    assert not re.search(r"UPDATE\s+strategies|INTO\s+strategies|strategy_status_log|status='primary'", src)
    assert "PASSED" not in lab.FINAL and "OWNER_REVIEW" in lab.FINAL and set(lab.PARENTS) < set(STRATEGIES)


def test_report_shows_failures(rdb):
    lab.store_diagnosis(rdb, RES, T)
    h = lab.propose(rdb, RES, LIM, T)[0]
    st, m, fail = lab.judge(_trades(-0.3), _trades(-0.5), _trades(-0.2), 41, -0.1)
    lab.record(rdb, h, "walk-forward", lab.DEV, "", m, st, "; ".join(fail), T)
    text = "\n".join(lab.report_lines(rdb, 0, T + 1))
    assert "FAILED:" in text and h in text and "Excessive trading costs" in text and "never promoted automatically" in text


def test_daily_review_is_written_once_per_methodology(port, cfg):
    port.db.x("UPDATE accounts SET book='ict'")
    p = fill(port, cand(t=T))
    port.on_quote(quote("90", t=T + HOUR), T + HOUR, fx)
    assert p["state"] == "CLOSED"
    port.db.x("UPDATE positions SET account_id='ict:2500'")
    n = review.run_daily(port.db, cfg, T + DAY, T - HOUR)
    assert n >= 1 and review.run_daily(port.db, cfg, T + DAY + HOUR, T - HOUR) == 0
    rows = [json.loads(r["payload"]) for r in port.db.all("SELECT payload FROM reviews")]
    assert sum(len(r["closed"]) for r in rows) == 1
    assert set(reports.METHOD) == set(__import__("alpha_sentinel.strategies.registry", fromlist=["BOOKS"]).BOOKS)
