"""Why did each version fail? Fixed rules over the stored study, one verdict per possible cause.

FOUND means the stored numbers show the problem. NOT_FOUND means they do not. NOT_MEASURABLE
means the study holds too little data to say, which is itself reported. These are diagnoses
of one mechanical reading on data already seen, so they only suggest what to test next.
"""
from __future__ import annotations

FOUND, CLEAR, UNKNOWN = "FOUND", "NOT_FOUND", "NOT_MEASURABLE"
CAUSES = {
    "sample_size": "Insufficient sample size", "entry_timing": "Poor entry timing", "costs": "Excessive trading costs", "risk_reward": "Poor risk-to-reward",
    "regime": "Inappropriate market regime", "drawdown": "Excessive drawdown", "redundancy": "Indicator redundancy", "exit_timing": "Incorrect exit timing",
    "overfitting": "Overfitting", "weak_evidence": "Weak statistical evidence", "intelligence": "Missing market intelligence"}
MIN_N = 30


def _yes(cond, text):
    return (FOUND if cond else CLEAR), text


def _book_of(sid: str) -> str:
    return sid.removeprefix("combo-").split("-intraday")[0].split("-swing")[0].split("-full")[0].split("-no_")[0]


def diagnose(sid: str, res: dict) -> dict[str, tuple[str, str]]:
    s = res["studies"][sid]
    v, t = s["validation"]["base"], s["train"]["base"]
    out: dict[str, tuple[str, str]] = {}
    n = v["n"]
    out["sample_size"] = _yes(n < MIN_N or t["n"] < MIN_N, f"{t['n']} training and {n} validation trades; {MIN_N} needed in each")
    out["intelligence"] = (UNKNOWN, "price-only history: news, unlocks, liquidations and on-chain flows cannot be rebuilt for the past, so their effect was not tested")
    if n < MIN_N:
        out |= {k: (UNKNOWN, f"only {n} validation trades") for k in CAUSES if k not in out}
        return out
    net, dbl = v["expectancy_r"], s["validation"]["double_costs"]["expectancy_r"]
    drag = net - dbl  # doubling costs removes about one more cost unit
    out["costs"] = _yes(net <= 0 and drag >= 0.05 and drag >= 0.33 * abs(net), f"costs take about {drag:.2f}R per trade; {net:+.2f}R after costs, about {net + drag:+.2f}R before")
    late, mae = s["validation"]["delay_1_bar"]["expectancy_r"], v["mae_r_median_winners"]
    quick = v["median_hold_h"] is not None and v["median_hold_h"] <= (1 if "intraday" in sid else 6) and v["exits"]["STOP"] / n > 0.5
    better = late is not None and late - net > 0.05
    out["entry_timing"] = _yes(better or quick, f"waiting one bar changes expectancy by {late - net:+.2f}R; {v['exits']['STOP'] / n:.0%} stopped out, median holding time {v['median_hold_h']:.1f}h"
                               + (f"; winners first went {mae:+.2f}R against the entry" if mae is not None else ""))
    if v["avg_win_r"] is not None and v["avg_loss_r"] is not None:
        need = -v["avg_loss_r"] / (v["avg_win_r"] - v["avg_loss_r"])
        out["risk_reward"] = _yes(v["avg_win_r"] < 1.5, f"average win {v['avg_win_r']:+.2f}R, average loss {v['avg_loss_r']:+.2f}R; needs {need:.0%} wins to break even, had {v['win_rate']:.0%}")
    else:
        out["risk_reward"] = (UNKNOWN, "no wins or no losses")
    b = {k: x for k, x in v["by_volatility"].items() if k != "unknown" and x["n"] >= MIN_N}
    if len(b) >= 2:
        hi, lo = max(b, key=lambda k: b[k]["mean_r"]), min(b, key=lambda k: b[k]["mean_r"])
        out["regime"] = _yes(b[hi]["mean_r"] - b[lo]["mean_r"] > 0.15, f"{b[lo]['mean_r']:+.2f}R in {lo} volatility against {b[hi]['mean_r']:+.2f}R in {hi} volatility")
    else:
        out["regime"] = (UNKNOWN, "fewer than two volatility regimes have enough trades")
    p = res["portfolios"].get(_book_of(sid), {}).get("2500")
    if p and not sid.startswith("combo-"):
        out["drawdown"] = _yes(p["max_drawdown"] >= 0.08, f"its book fell {p['max_drawdown']:.1%} at worst (limit 8%); longest losing run {v['max_losing_streak']} trades")
    else:
        out["drawdown"] = (UNKNOWN, f"combinations had no portfolio replay; longest losing run {v['max_losing_streak']} trades")
    out["redundancy"] = _redundancy(sid, res)
    mfe, timed = v["mfe_r_median_losers"], v["exits"]["TIME"] / n
    out["exit_timing"] = _yes((mfe or 0) >= 0.75 or timed > 0.5, f"losing trades were typically {mfe or 0:+.2f}R ahead at best; {timed:.0%} ended on the time limit")
    folds = [x["mean_r"] for x in {**t.get("folds", {}), **v.get("folds", {})}.values() if x["n"] >= 5]
    pos = sum(x > 0 for x in folds)
    out["overfitting"] = _yes((t["expectancy_r"] or 0) > 0 >= net or bool(folds) and 0 < pos <= len(folds) / 3 and net > 0,
                              f"training {t['expectancy_r']:+.2f}R, validation {net:+.2f}R; {pos} of {len(folds)} half-years positive. No parameters were fitted")
    ci = (v["bootstrap"] or {}).get("ci")
    out["weak_evidence"] = (UNKNOWN, "too few independent weeks") if not ci else _yes(ci[0] <= 0 <= ci[1], f"95% interval {ci[0]:+.2f}R to {ci[1]:+.2f}R" + (": clearly negative" if ci[1] < 0 else ""))
    return out


def _redundancy(sid: str, res: dict) -> tuple[str, str]:
    """An indicator is redundant when removing it barely changes the result."""
    if not sid.startswith("combo-") or "-full-" not in sid:
        return UNKNOWN, "only the full combinations have a component-removal test"
    full, notes, dull = res["studies"][sid]["validation"]["base"], [], 0
    for k, s in res["studies"].items():
        if k.startswith(sid.split("-full-")[0] + "-no_") and sid.rsplit("-", 2)[1] in k:
            x = s["validation"]["base"]
            if x["n"] >= MIN_N and full["n"] >= MIN_N:
                d = full["expectancy_r"] - x["expectancy_r"]
                dull += d <= 0.02
                notes.append(f"{k.split('-no_')[1].split('-')[0]} adds {d:+.2f}R")
    return _yes(dull > 0, "; ".join(notes)) if notes else (UNKNOWN, "too few trades")


def diagnose_all(res: dict) -> dict[str, dict[str, tuple[str, str]]]:
    return {sid: diagnose(sid, res) for sid in res["studies"]}


def summary(d: dict) -> list[str]:
    n = len(d)
    return [f"{name}: found in {sum(x[c][0] == FOUND for x in d.values())} of {n}, not measurable in {sum(x[c][0] == UNKNOWN for x in d.values())}" for c, name in CAUSES.items()]
