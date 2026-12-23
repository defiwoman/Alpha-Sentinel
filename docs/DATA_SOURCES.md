# Data sources, research sources and costs

## Data matrix

"Live" means read successfully from this software on 2026-12-23.

| Source | Used for | Status | Notes |
|---|---|---|---|
| Binance Spot REST and WebSocket | Candles, trades, depth, filters | Live | USDT quoted. Not available in every region. |
| Binance public archive | Five years of candles | Live | Checksummed. No order books. |
| Kraken Spot | Candles, trades, depth, USDT/USDC rate | Live | USD quoted. Limited candle history per request. |
| Coinbase Exchange | Price cross-check | Live | Not an execution venue. |
| Hyperliquid spot | HYPE only | Live | BTC, ETH, SOL unsupported: bridged tokens. |
| CoinGecko, keyless | Top-100 ranking, listing identity | Live | Rate limited, so it is polled slowly. |
| Federal Reserve | FOMC dates, press releases | Live | Required for primary entries. |
| BLS | CPI and payroll dates | Live | Required for primary entries. |
| SEC press releases | Regulator news | Live | |
| Kraken, Coinbase, Solana, Hyperliquid status pages | Incidents | Live | Binance has no machine-readable status page here; its status comes from its trading flags. |
| Ethereum blog, Bitcoin Core feed | Project news | Live | |
| CoinDesk, Cointelegraph RSS | Press | Live | Headlines and links only. |
| FRED | Macro context | Live | Context only. |
| Hyperliquid perpetual statistics | Funding, open interest | Live | Context only. |

### Optional intelligence, added for the server version

All free and keyless. If one fails, the Sources page and the reports say so and nothing else changes. Forum posts can never block trading; a reported hack of USD 10 million or more can.

| Category | Source | Status | Limit |
|---|---|---|---|
| Token unlocks | None | **Not covered** | Known calendars are paid. Only headlines that mention an unlock are caught |
| Governance | Aave, Uniswap, Arbitrum, Solana forums | Not tested live | Discussion only, not binding votes |
| Project announcements | GitHub releases of seven chains, plus the feeds above | Not tested live | Most top-100 projects have no source |
| Liquidations | OKX public endpoint | Live | One exchange, so a sample |
| On-chain flows | DefiLlama stablecoin supply and locked value | Live | Rough proxies. **Exchange inflows and outflows are not covered**: paid only |
| Security incidents | DefiLlama hacks, rekt.news | Live | Hours, not minutes |
| Regulation | Federal Register | Live | |
| Regulation | CFTC, UK FCA | Not tested live | United States and United Kingdom only |

## Source register

| Source | Hypothesis or use | Limits | Experiment |
|---|---|---|---|
| Liu and Tsyvinski, [NBER w24877](https://www.nber.org/papers/w24877) | Momentum exists in crypto returns | Early sample; long-short factors | q-trend, q-relstr |
| Moskowitz, Ooi and Pedersen, [Time Series Momentum](https://ideas.repec.org/a/eee/jfinec/v104y2012i2p228-250.html), JFE 2012 | Trends persist | Futures, not crypto spot | Trend filters, trend benchmark |
| Harvey, Liu and Zhu, [NBER w20592](https://www.nber.org/papers/w20592) | Many tests require a higher bar | Equity factors | Multiple-testing policy |
| Bailey et al., [Probability of Backtest Overfitting](https://papers.ssrn.com/abstract=2326253) | Picking the best backtest misleads | | No selection by best result |
| Lo, Mamaysky and Wang, J. Finance 2000, 55, 1705-1765 | Chart patterns can be tested mechanically | Citation confirmed; paper not read | Pivot definitions |
| Cont, Kukanov and Stoikov, J. Fin. Econometrics 2014 | Order-flow imbalance moves price | Citation confirmed; paper not read | flow |
| StockCharts ChartSchool, Wyckoff tutorial | Springs and tests | Educational, not evidence | wyckoff |
| The specification, sections 4 and 5 | Baseline rules and family definitions | | base and all families |
| [Binance](https://developers.binance.com/docs/binance-spot-api-docs), [Kraken](https://docs.kraken.com/api/), [Coinbase](https://docs.cdp.coinbase.com/exchange/), [Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint/spot) API documentation | Endpoints | Behaviour confirmed by live calls | Adapters |

Retrieved 2026-12-23 through search results and abstracts, not full papers. I found no authoritative research source for ICT, SMC, Elliott Wave, VSA or Fibonacci levels, so those definitions come from the specification and common usage and are untested claims.

## Costs

| Item | Monthly cost |
|---|--:|
| Market data, news, calendars, rankings | USD 0 |
| Software | USD 0 |
| Telegram bot, optional | USD 0 |
| Oracle Always Free server | USD 0 within the limits in [ORACLE_DEPLOYMENT.md](ORACLE_DEPLOYMENT.md) |
| Outside alarm (healthchecks.io free plan), optional | USD 0 |

No paid data is recommended. With no validated strategy there is no return for it to improve at USD 1,000, 2,500 or 5,000.

## Fee assumptions, please verify

Taker fees in `config/default.toml`: Binance 0.10%, Kraken 0.40%, Coinbase 0.60%, Hyperliquid 0.07%. The first three match secondary sources. **The Hyperliquid figure is unverified.** Check all of them against your own account pages.
