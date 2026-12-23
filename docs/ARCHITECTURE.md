# Architecture

One worker process writes the trading records. A research process writes only `research.db`. The dashboard and the backup process read. All money is `Decimal`, all storage is UTC, all display is Asia/Karachi.

```
public APIs -> http_client (allowlist) -> adapters -> market/store -> market.db
                                       -> news/feeds, universe   -> market.db
market.db -> strategies (causal detectors) -> engine -> portfolio risk gates -> simulated broker
                                                    -> primary.db (A1 only) / experimental.db (12 shadow books)
databases -> reports -> outbox -> local files, optional Telegram
databases -> dashboard (GET only, read-only connections)
```

| Part | Role |
|---|---|
| `http_client.py` | The only outbound path. Allowlists host, path and method. The only POST is Hyperliquid's public `/info`, limited to six read queries. Credential-like headers and parameters are refused. |
| `engine.py`, `worker.py` | Scans each completed 15m bar; checks exits about every 5 seconds. News, rankings and trade collection run on a separate thread so they cannot delay exits. |
| `strategies/` | 24 family versions and 16 combinations, hashed when registered. Changing one in place is refused. The same detector code runs live and in the study. |
| `portfolio.py` | Risk engine and ledger for one account: reservations, halts, high-water mark, reconciliation at start. |
| `broker.py` | Fills by walking a real order book after latency, with a cap on participation. |
| `scoring.py` | The frozen 100-point rubric. Missing features score zero. |
| `research/` | Historical simulation, block bootstrap, qualification, portfolio replay. Also the diagnosis, the controlled lab and the daily review. |
| `preflight.py` | Checks every exchange, dollar rate and required feed. No account opens until all pass. |
| `ops.py` | Separate process: daily verified backups, disk warning, and an alarm if the worker stops. |
| `verify.py` | Checklist built from stored records. Missing evidence is never a pass. |

Fixtures, backtests, experimental and primary results live in separate database files, and each file refuses to open under another namespace. Ledger tables reject updates and deletes through triggers.

## How ambiguous requirements were read

| Topic | Choice |
|---|---|
| Entry style | Marketable orders only, filled against displayed depth. No resting limit orders, so queue position never has to be guessed. |
| Execution venues | Binance, Kraken and Hyperliquid. Coinbase is used for price checks only. |
| Hyperliquid | HYPE only, pinned by token id. Its BTC, ETH and SOL markets are bridged tokens, so they are reported as unsupported. |
| Shadow accounts | Each family has its own three accounts and risk engine. Intraday and swing versions share it. |
| Combinations | Tested historically only. They do not run forward. |
| Price-only experiments | News coverage gaps are recorded but do not stop experimental entries. They always stop primary entries. |
| Qualification bar | At least 30 validation trades, profit factor 1.3, bootstrap lower bound above zero, and positive expectancy in training and at double cost. The specification set no number, so this is mine and was fixed before results were seen. |
