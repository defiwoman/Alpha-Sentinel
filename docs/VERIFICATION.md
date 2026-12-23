# Verification record, 2026-12-23

`sudo sentinel verify` repeats the live part of this list on your server at any time.

## Tested here

"Here" is a temporary x86-64 cloud container. ARM64 checks ran in emulation, not on an Oracle machine.

| Item | Result |
|---|---|
| Tests | 164 pass on x86-64 and on ARM64 |
| ARM64 dependencies | All 26 pinned packages install ready-made, with no compiler |
| Dockerfile | Builds for ARM64 and x86-64 |
| Installer, package step | Works on ARM64 Ubuntu 24.04 (Docker 29.1.3, Compose 2.40.3) |
| Live preflight | Binance, Kraken, Hyperliquid, both dollar rates and all 7 required news feeds pass |
| Exchanges unreachable | No account opened, no money allocated, each failure named |
| Exchanges reachable | 3 primary accounts (USD 1,000, 2,500, 5,000) opened after preflight; 12 experimental books opened and scanned |
| Four containers | All healthy on live data. After 20 minutes: worker about 130 MB, research about 255 MB |
| Full scan on live data | 14 of 14 assets, 33 seconds after the candle closed, no errors. The wider coin list took about 10 minutes to build, because the free service is polled slowly |
| Research service in its container | Downloaded its history in 14 minutes, tested 3 hypotheses in 5, same verdicts as the first run |
| Checklist after 20 minutes | 13 PASS, 0 FAIL, 3 NOT YET (a full day of uptime, scheduled reports, Telegram) |
| Crash | All four killed; all back within seconds, records reconciled |
| Backup and restore | Live records restored into an empty "new server"; accounts and ledgers match |
| Dashboard | 401 without password; desktop and phone sizes work |
| Research lab | 15 real experiments: 12 failed, 3 had too little data, 0 passed |
| Optional sources | Hacks, rekt.news, Federal Register, OKX liquidations, stablecoin supply and locked value read live |
| Windows backup script | Runs in PowerShell 7 on Linux against a stand-in server |
| Real-money trading | Impossible by design; enforced by tests |

**Defect found and fixed by the live run.** Threads shared one database connection without waiting for each other. One live scan skipped ETH, and under heavy load wrong rows could be returned silently. Every query now waits its turn, and a new test covers it. The historical study was not affected: it does not use this path.

## Must be checked on the Oracle server

| Item | How |
|---|---|
| Always Free server can be created in your region | Guide, step 2 |
| Binance and the rest answer from that region | Installer, step 6 |
| Full installer run | Step 6 |
| Dashboard through the Windows tunnel | Step 7 |
| Recovery after a real reboot | Step 8 |
| Telegram delivery, outside alarm | Step 9 |
| Windows backup copy from the real server | Step 10 |
| Reports at 09:00, 23:00 and Sunday 19:00 | The day after |
| Memory and speed over days, with the full asset list | `verify` after a week |
| Governance, CFTC, FCA, GitHub release, Ethereum, Bitcoin Core and Solana feeds, and the Binance trade stream | Sources page. All were blocked in the test environment; all are optional |
| A live simulated fill | Happens when a setup passes every gate |
