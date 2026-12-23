# Project status

Last updated 2026-12-23. The specification is [docs/SPEC.md](docs/SPEC.md).

## Where things stand

- The application is built, tested and has run against live public data.
- No strategy version passed historical validation. Primary accounts stay in cash and **the 90-day evidence clock has not started**.
- Ready for an Oracle Cloud Always Free ARM64 server. It has not been installed on one yet: [docs/VERIFICATION.md](docs/VERIFICATION.md) lists what is proven and what is not.
- The research lab has tested 15 follow-up hypotheses. None passed.
- Forward experience so far is minutes, in a temporary cloud container. It is a smoke test, not evidence.
- Paper only. No order submission exists.

## Resume here

1. `./scripts/setup.sh`, then `.venv/bin/alpha-sentinel health`.
2. Install on the server with [docs/ORACLE_DEPLOYMENT.md](docs/ORACLE_DEPLOYMENT.md).
3. `data/` is not in Git. Accounts start fresh on a new machine unless you restore a backup. `scripts/fetch_history.py` rebuilds the research archive.
4. Never edit a registered strategy. Add a version.

## Verified on 2026-12-23

| Check | Evidence type | Result |
|---|---|---|
| Test suite, x86-64 and ARM64 | Fixtures | 164 tests pass |
| Offline demo with one time exit and one target exit | Fixtures | Works |
| Four venues, calendars, news and status feeds | Live | All read successfully |
| Universe build | Live | 14 candidates, 38 excluded, 86 ineligible, mostly low turnover |
| Scans at two consecutive 15m closes | Live | 14 of 14 assets each time, finished 34 s (first, with backfill) and 14 s after the close. 2 experimental setups, both rejected by hard gates |
| Clean stop and restart | Live | Accounts reload and reconcile |
| Dashboard, desktop and phone | Live | No console errors or overflow |
| `setup.sh` in a clean folder | Linux | Works |
| Docker image, worker and dashboard containers with the compose hardening flags | Live | Work; 401 without password, clean stop. Built with a temporary proxy certificate layer needed only in the cloud sandbox. |
| `docker compose up` with a prebuilt image and no network | Local | Both services run; no accounts open, feeds shown as failed |
| Backup and restore of live records to a new folder | Live | All five databases pass; balances match |
| Five-year study of 40 versions | Historical | None qualified; [report](docs/RESEARCH.md) |

## Not verified

- The full installer on a real server, `docker compose up --build` on an ordinary network, the systemd unit, and `setup.ps1` on Windows.
- Telegram delivery. It needs your bot token, and its host was blocked in the build environment.
- A live paper fill. None has occurred yet.
- Reports at their scheduled times, and any run longer than a few minutes.

## Checklist against the specification

| Section | State |
|---|---|
| 1 Boundaries | Done, enforced by tests |
| 2 Vertical slice | Done |
| 3 Market coverage | Done. HYPE spot mapping verified. 5m data can settle ambiguous bars in the simulator, but the study did not use it. |
| 4 Research | All eight families have at least one tested hypothesis. Shadow books run forward. The weekly report lists every closed trade with excursions, slippage and event exposure, plus expiries and rejections. Proposing changes from it is a human or later-session task. |
| 5 Baseline and A1 | Done |
| 6 News | Done for the sources listed. **Gap:** no free source for unlocks or exchange flows; governance and announcements are partial. See [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md). |
| 7 Risk and broker | Done. Includes the 5,500 to 4,950 halt test. |
| 8 Evidence | Study and review gate done. Holdout locked. **Gap:** depegs and crashes are covered by tests, not replayed over history. |
| 9 Reports | Done, apart from confirmed Telegram delivery |
| 10 Delivery | Done, apart from the items under "Not verified" |

## Known limits

- Hyperliquid's fee assumption is unverified.
- News matching uses keywords, so it will miss some stories and block on some harmless ones.
- One SQLite writer. A second worker is refused.
- Open critical defects: none known.

## Next steps

1. Deploy, then let the experimental books and the lab collect evidence.
2. Set up Telegram and the outside alarm.
3. The holdout can be opened once per version, only by the owner, with `research --open-holdout`.
