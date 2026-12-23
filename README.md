# Alpha Sentinel

A paper-only research record that tests whether highly selective crypto spot trading survives its costs. It reads public market data, simulates orders against real order books and keeps an auditable ledger. **It cannot send an order anywhere**: there are no exchange credentials, no signing code and no live mode, and tests enforce that.

**Current finding:** none of the 40 registered strategy versions passed historical validation, and none of the first 15 follow-up experiments did either, so the primary accounts stay in cash. See [docs/RESEARCH.md](docs/RESEARCH.md).

| Document | Contents |
|---|---|
| [PROJECT_STATUS.md](PROJECT_STATUS.md) | Verified state, checklist and how to resume |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Components, data flow, conventions, interpretations of the spec |
| [docs/RESEARCH.md](docs/RESEARCH.md) | Plan, historical results, limits |
| [docs/ORACLE_DEPLOYMENT.md](docs/ORACLE_DEPLOYMENT.md) | Free Oracle server, step by step from Windows |
| [docs/TELEGRAM.md](docs/TELEGRAM.md) | Alerts, reports and the outside alarm |
| [docs/VERIFICATION.md](docs/VERIFICATION.md) | What was tested, and what only the real server can prove |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Windows, Linux VPS, Docker, remote access, backup, pause and review |
| [docs/DATA_SOURCES.md](docs/DATA_SOURCES.md) | Source matrix, source register, cost register |
| [docs/SPEC.md](docs/SPEC.md) | The original specification |

## Commands

Linux or macOS (Python 3.12 or newer):

```bash
./scripts/setup.sh
```

Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

On Windows, replace `.venv/bin/alpha-sentinel` below with `.venv\Scripts\alpha-sentinel`.

| Task | Command |
|---|---|
| Offline demo (fixture data) | `.venv/bin/alpha-sentinel demo --out examples` |
| View the demo | `.venv/bin/alpha-sentinel dashboard --fixture` |
| Live public feed check | `.venv/bin/alpha-sentinel health` |
| Start the paper worker | `.venv/bin/alpha-sentinel worker` (Ctrl+C stops it cleanly) |
| Dashboard | `.venv/bin/alpha-sentinel dashboard`, then open http://127.0.0.1:8787 |
| Report preview | `.venv/bin/alpha-sentinel report daily` (or `morning`, `weekly`) |
| Telegram test | `.venv/bin/alpha-sentinel notify-test` |
| Emergency pause | `.venv/bin/alpha-sentinel pause --note "reason"` |
| Check every exchange and feed | `.venv/bin/alpha-sentinel preflight` |
| Deployment checklist | `.venv/bin/alpha-sentinel verify` |
| Research lab, one session or a report | `.venv/bin/alpha-sentinel lab run` (or `lab report`) |
| Status | `.venv/bin/alpha-sentinel status` |
| Tests | `.venv/bin/python -m pytest` |
| Rebuild history and rerun the study | `.venv/bin/python scripts/fetch_history.py` then `.venv/bin/alpha-sentinel research` |

`examples/` holds reports generated from synthetic data and labelled FIXTURE.
