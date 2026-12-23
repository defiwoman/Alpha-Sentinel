# Research report

## Result

**No registered version passed validation, so nothing is eligible for the primary accounts.** The final holdout has not been opened. Everything below is a price-only backtest on Binance's public archive with modelled costs. It is not forward performance.

- The specified baseline lost money: 939 validation trades, 21.8% wins, -0.351 R per trade.
- The best rows (Elliott swing, relative-strength swing) are near zero, and their intervals include losses.
- The highest win rate with 30 or more trades was 44.7%.

**On the 90% win-rate target.** With costs included and a reward of twice the risk, a strategy with no edge wins about a third of the time or less. Winning above 90% at that ratio would mean roughly +1.7 R per trade. Nothing here comes near it. I kept the target and the review standard as written, but do not expect them to be met by strategies of this kind.

## Method

| Window | Dates | Use |
|---|---|---|
| Training | 2021-01-01 to 2023-07-01 | Must be positive |
| Validation | 2023-07-01 to 2025-04-01 | Decides qualification |
| Holdout | 2025-04-01 to 2026-12-01 | Locked |

- Universe: the top 20 Binance USDT pairs by trailing 30-day turnover, reset each quarter using only data known then. That gives 80 pairs in total, including 9 that later ended or were delisted. This is not the live top 100 by market cap, because free market-cap history does not exist. Signals use 15m bars built from the archive, which was checked against its published SHA-256 sums.
- Entry is the next 15m open after the confirming bar closes. When a bar touches both stop and target, the stop is assumed first.
- Costs: 0.10% taker fee each side, 2 bps half-spread, 3 bps slippage, and at most 1% of bar volume.
- Parameters were fixed once and not tuned. Runs also cover doubled costs, a one-bar delay, 30% missed fills and weekly outages.
- Intervals: Wilson for win rate; block bootstrap over time clusters for expectancy, because signals across coins overlap.

## All 40 versions

Expectancy is in R, the planned loss per trade. `n/a` means there was too little data to compute it.

| Version | Train n | Train exp. R | Valid. n | Win rate (95% Wilson) | Exp. R (95% block bootstrap) | Profit factor | Exp. R at double cost |
|---|--:|--:|--:|---|---|--:|--:|
| base-intraday-v1 | 551 | -0.344 | 939 | 21.8% (19.3% to 24.6%) | -0.351 (-0.44 to -0.26) | 0.55 | -0.508 |
| base-swing-v1 | 203 | -0.231 | 370 | 28.4% (24.0% to 33.2%) | -0.148 (-0.30 to -0.00) | 0.79 | -0.287 |
| ict-intraday-v1 | 69 | -0.230 | 121 | 43.0% (34.5% to 51.9%) | -0.042 (-0.29 to +0.18) | 0.89 | -0.086 |
| ict-swing-v1 | 15 | +0.025 | 28 | 42.9% (26.5% to 60.9%) | +0.018 (-0.36 to +0.44) | 1.04 | +0.005 |
| smc-intraday-v1 | 192 | -0.396 | 323 | 31.9% (27.0% to 37.2%) | -0.207 (-0.34 to -0.07) | 0.66 | -0.294 |
| smc-swing-v1 | 53 | -0.520 | 89 | 27.0% (18.8% to 37.0%) | -0.259 (-0.59 to +0.07) | 0.64 | -0.336 |
| wyckoff-intraday-v1 | 28 | -0.318 | 80 | 28.7% (20.0% to 39.5%) | -0.315 (-0.53 to -0.07) | 0.45 | -0.309 |
| wyckoff-swing-v1 | 1 | -1.000 | 2 | 0.0% (0.0% to 65.8%) | -1.000 (n/a) | 0.00 | n/a |
| elliott-intraday-v1 | 83 | -0.183 | 147 | 44.2% (36.4% to 52.3%) | -0.011 (-0.13 to +0.09) | 0.95 | -0.042 |
| elliott-swing-v1 | 30 | +0.023 | 38 | 44.7% (30.1% to 60.3%) | +0.047 (-0.34 to +0.36) | 1.11 | +0.015 |
| vsa-intraday-v1 | 20 | -0.295 | 32 | 40.6% (25.5% to 57.7%) | -0.040 (-0.32 to +0.27) | 0.88 | -0.095 |
| vsa-swing-v1 | 6 | -0.645 | 6 | 16.7% (3.0% to 56.4%) | -0.297 (n/a) | 0.53 | -0.761 |
| fib-intraday-v1 | 4 | -0.430 | 10 | 30.0% (10.8% to 60.3%) | -0.193 (n/a) | 0.39 | -0.219 |
| fib-swing-v1 | 1 | -1.000 | 2 | 50.0% (9.5% to 90.5%) | -0.397 (n/a) | 0.21 | -1.000 |
| flow-intraday-v1 | 44 | -0.020 | 138 | 36.2% (28.7% to 44.5%) | -0.205 (-0.37 to -0.02) | 0.67 | -0.360 |
| flow-swing-v1 | 8 | +0.501 | 18 | 33.3% (16.3% to 56.3%) | +0.031 (-0.65 to +0.74) | 1.05 | +0.294 |
| q-trend-intraday-v1 | 23 | +0.171 | 50 | 30.0% (19.1% to 43.8%) | -0.311 (-0.55 to -0.07) | 0.44 | -0.303 |
| q-trend-swing-v1 | 12 | -0.213 | 24 | 12.5% (4.3% to 31.0%) | -0.573 (-1.00 to -0.22) | 0.27 | -0.553 |
| q-revert-intraday-v1 | 376 | -0.132 | 590 | 39.2% (35.3% to 43.1%) | -0.160 (-0.30 to -0.01) | 0.62 | -0.249 |
| q-revert-swing-v1 | 72 | -0.131 | 103 | 36.9% (28.2% to 46.5%) | -0.099 (-0.45 to +0.30) | 0.83 | -0.271 |
| q-volbreak-intraday-v1 | 276 | -0.226 | 460 | 32.2% (28.1% to 36.6%) | -0.135 (-0.25 to -0.02) | 0.78 | -0.260 |
| q-volbreak-swing-v1 | 104 | -0.149 | 173 | 32.9% (26.4% to 40.3%) | -0.001 (-0.21 to +0.19) | 1.00 | -0.097 |
| q-relstr-intraday-v1 | 149 | -0.182 | 305 | 38.0% (32.8% to 43.6%) | -0.093 (-0.24 to +0.04) | 0.81 | -0.132 |
| q-relstr-swing-v1 | 59 | -0.579 | 146 | 37.0% (29.6% to 45.1%) | +0.035 (-0.22 to +0.27) | 1.06 | -0.054 |
| combo-base-full-intraday-v1 | 185 | -0.439 | 306 | 19.6% (15.5% to 24.4%) | -0.418 (-0.54 to -0.28) | 0.48 | -0.562 |
| combo-base-no_orderflow-intraday-v1 | 243 | -0.435 | 385 | 18.7% (15.1% to 22.9%) | -0.450 (-0.57 to -0.32) | 0.45 | -0.602 |
| combo-base-no_smc-intraday-v1 | 248 | -0.407 | 416 | 21.9% (18.2% to 26.1%) | -0.351 (-0.47 to -0.22) | 0.55 | -0.502 |
| combo-base-no_vsa-intraday-v1 | 309 | -0.356 | 536 | 21.3% (18.0% to 24.9%) | -0.362 (-0.47 to -0.26) | 0.54 | -0.520 |
| combo-base-full-swing-v1 | 47 | -0.106 | 99 | 27.3% (19.5% to 36.8%) | -0.182 (-0.48 to +0.09) | 0.75 | -0.393 |
| combo-base-no_orderflow-swing-v1 | 74 | -0.189 | 144 | 28.5% (21.7% to 36.3%) | -0.146 (-0.38 to +0.08) | 0.80 | -0.362 |
| combo-base-no_smc-swing-v1 | 70 | -0.185 | 132 | 26.5% (19.7% to 34.6%) | -0.204 (-0.46 to +0.04) | 0.72 | -0.339 |
| combo-base-no_vsa-swing-v1 | 86 | -0.127 | 175 | 30.9% (24.5% to 38.1%) | -0.074 (-0.29 to +0.15) | 0.89 | -0.289 |
| combo-fib-full-intraday-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |
| combo-fib-no_orderflow-intraday-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |
| combo-fib-no_quant-intraday-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |
| combo-fib-no_vsa-intraday-v1 | 3 | -0.465 | 4 | 25.0% (4.6% to 69.9%) | -0.371 (n/a) | 0.33 | -0.405 |
| combo-fib-full-swing-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |
| combo-fib-no_orderflow-swing-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |
| combo-fib-no_quant-swing-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |
| combo-fib-no_vsa-swing-v1 | 0 | n/a | 0 | n/a | n/a (n/a) | n/a | n/a |


## Portfolio replay, validation window

Each book ran the full risk engine. It closes fewer trades than the table above because of position, cash and halt limits.

| Book | Net return, USD 1,000 | USD 2,500 | USD 5,000 | Max drawdown (2,500) | Closed (2,500) |
|---|--:|--:|--:|--:|--:|
| base | -7.97% | -7.97% | -7.97% | 8.69% | 237 |
| ict | -2.67% | -2.68% | -2.82% | 2.93% | 188 |
| smc | -7.44% | -7.45% | -7.45% | 8.01% | 120 |
| wyckoff | -5.94% | -5.95% | -5.95% | 6.24% | 103 |
| elliott | +0.33% | +0.33% | +0.33% | 1.41% | 157 |
| vsa | -2.35% | -2.35% | -2.35% | 3.26% | 54 |
| fib | -1.03% | -1.03% | -1.03% | 1.30% | 12 |
| flow | -3.46% | -3.40% | -3.31% | 6.06% | 173 |
| q-trend | -3.93% | -3.93% | -4.02% | 5.24% | 98 |
| q-revert | -5.66% | -5.66% | -5.66% | 8.12% | 351 |
| q-volbreak | -7.49% | -7.48% | -7.64% | 8.27% | 331 |
| q-relstr | -4.69% | -4.69% | -4.69% | 7.71% | 368 |


## Benchmarks

Full investment, so their risk is not comparable with a portfolio that risks 0.25% per trade.

| Benchmark | Train return | Train max drawdown | Validation return | Validation max drawdown |
|---|--:|--:|--:|--:|
| cash | +0.0% | 0.0% | +0.0% | 0.0% |
| BTC buy and hold | +5.0% | 76.6% | +170.1% | 26.2% |
| BTC trend (daily close > EMA200) | +5.1% | 47.0% | +64.7% | 36.1% |
| ETH buy and hold | +161.8% | 79.3% | -6.0% | 55.5% |

The baseline book reached the 8% drawdown pause and stopped trading, as designed.

## Limits

- **No news in history.** Point-in-time news cannot be rebuilt for free, so the event blocks are untested historically.
- **No historical order books.** Spread and slippage are assumptions. Forward fills use real books.
- **One venue.** History is Binance only. Kraken's 0.40% fee would make every result worse.
- **Order flow is a proxy.** Taker volume stands in for trade-level delta. No trader identity is inferred.
- **Small samples.** Wyckoff swing, VSA swing and both Fibonacci versions produced 10 or fewer validation trades. The Fibonacci combinations produced almost none, so they are unevaluated, not disproved.
- **Definitions are mine.** ICT, SMC, Elliott, VSA and Wyckoff are discretionary. A failure here is a failure of one mechanical reading.
- **Repeat runs.** The first study run crashed after the trade study, in the replay stage, and was rerun. Both runs are in the trials log. One combination was replaced before any returns were computed because its conditions contradicted each other.
- **Not built:** funding, open interest, liquidations and on-chain flows as strategy inputs, and simulated depegs or crashes over the historical replay. Depeg and crash behaviour is covered by tests only.

## Why the 40 versions failed

`research/diagnose.py` checks each version against eleven causes. One version can have several. "Cannot tell" mostly means too few trades. These are leads, not proof.

| Cause | Found in | Cannot tell |
|---|--:|--:|
| Insufficient sample size | 18 | 0 |
| Excessive trading costs | 17 | 15 |
| Inappropriate market regime | 14 | 20 |
| Poor entry timing | 13 | 15 |
| Weak statistical evidence | 13 | 15 |
| Poor risk-to-reward | 11 | 15 |
| Excessive drawdown | 8 | 23 |
| Incorrect exit timing | 4 | 15 |
| Overfitting | 2 | 15 |
| Indicator redundancy | 2 | 38 |
| Missing market intelligence | 0 | 40 |

Costs are not the whole story. The baseline intraday version lost 0.35 R per trade, and about 0.19 R even before costs. Volatility breakout swing made about 0.09 R before costs and nothing after.

## The research lab

The `research` service continues this work every day, within limits it cannot change:

- At most 3 new hypotheses a day, 15 a week and 200 ever, from a fixed menu of single changes to existing versions. Never a lower reward-to-risk ratio.
- Each is registered before it runs, and runs once. Failures cannot be edited or deleted.
- Walk-forward over 2021-01-01 to 2025-04-01: settings are chosen on past half-years and scored on the next.
- To pass: every study gate above, better than its unchanged parent, and significant after allowing for **every** test ever made, the first 40 included.
- The holdout, 2025-04-01 to 2026-12-01, is refused by the code and by the database.
- A survivor then waits for at least 180 days of new market data. The best outcome is "owner review". Nothing is ever promoted automatically.

**First session, 2026-12-23: 15 tested, 12 failed, 3 had too little data, 0 passed.** Changes to entry chase limits, stop size, stop room, reward ratio, holding time and volatility filter did not rescue the versions they were applied to. The closest, relative-strength swing limited by volatility, had an interval of -0.15 R to +0.81 R, which includes a loss. Your server tests the same first ideas and should reach the same answers.

The daily review looks at closed, rejected and missed experimental trades. The weekly report lists every experiment, failed ones included.

Regenerate the tables with `.venv/bin/python scripts/research_report.py`.
