"""Print the study tables in docs/RESEARCH.md from docs/research_results.json."""
import json
import pathlib

R = json.loads((pathlib.Path(__file__).parents[1] / "docs/research_results.json").read_text())


def f(x, spec):
    return "n/a" if x is None else format(x, spec)


print("| Version | Train n | Train exp. R | Valid. n | Win rate (95% Wilson) | Exp. R (95% block bootstrap) | Profit factor | Exp. R at double cost |\n|---|--:|--:|--:|---|---|--:|--:|")
for k, s in R["studies"].items():
    t, v, d = s["train"]["base"], s["validation"]["base"], s["validation"]["double_costs"]
    w, b = v["wilson95"], (v["bootstrap"] or {}).get("ci")
    print(f"| {k} | {t['n']} | {f(t['expectancy_r'], '+.3f')} | {v['n']} | {f(v['win_rate'], '.1%')}" + (f" ({w[0]:.1%} to {w[1]:.1%})" if w else "")
          + f" | {f(v['expectancy_r'], '+.3f')}" + (f" ({b[0]:+.2f} to {b[1]:+.2f})" if b else " (n/a)") + f" | {f(v['profit_factor'], '.2f')} | {f(d['expectancy_r'], '+.3f')} |")
print("\n| Book | Net return, USD 1,000 | USD 2,500 | USD 5,000 | Max drawdown (2,500) | Closed (2,500) |\n|---|--:|--:|--:|--:|--:|")
for k, p in R["portfolios"].items():
    print(f"| {k} | " + " | ".join(f"{p[z]['net_return']:+.2%}" for z in ("1000", "2500", "5000")) + f" | {p['2500']['max_drawdown']:.2%} | {p['2500']['n']} |")
print("\n| Benchmark | Train return | Train max drawdown | Validation return | Validation max drawdown |\n|---|--:|--:|--:|--:|")
for k, t in R["benchmarks"]["train"].items():
    v = R["benchmarks"]["validation"][k]
    print(f"| {k} | {t['net_return']:+.1%} | {t['max_drawdown']:.1%} | {v['net_return']:+.1%} | {v['max_drawdown']:.1%} |")
