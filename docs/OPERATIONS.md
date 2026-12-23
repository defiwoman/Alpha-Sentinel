# Operations

**Oracle Cloud server: follow [ORACLE_DEPLOYMENT.md](ORACLE_DEPLOYMENT.md) and [TELEGRAM.md](TELEGRAM.md).** The rest of this page covers other ways to run it, and pauses and reviews. On the Oracle server, write `sudo sentinel` where this page says `.venv/bin/alpha-sentinel`.

The worker must run continuously to accumulate evidence. A laptop that sleeps produces gaps, and the reports show them as downtime. Nothing here is deployed for you.

## Windows

1. Install Python 3.12 or newer from python.org and tick "Add to PATH".
2. In the project folder run `powershell -ExecutionPolicy Bypass -File scripts\setup.ps1`.
3. Start `.venv\Scripts\alpha-sentinel worker` in one window and `.venv\Scripts\alpha-sentinel dashboard` in another.
4. To start it at logon, create a Task Scheduler task that runs `.venv\Scripts\alpha-sentinel.exe` with the argument `worker` and "Start in" set to the project folder. Turn off sleep in the power settings.

The scripts were written for Windows but have only been run on Linux so far.

## Linux VPS

```bash
sudo useradd -r -m -d /opt/alpha-sentinel sentinel
```

Copy the project to `/opt/alpha-sentinel`, owned by `sentinel`. Then:

```bash
sudo -u sentinel /opt/alpha-sentinel/scripts/setup.sh
```

```bash
sudo cp /opt/alpha-sentinel/scripts/alpha-sentinel.service /etc/systemd/system/ && sudo systemctl enable --now alpha-sentinel
```

Logs: `journalctl -u alpha-sentinel -f`. Stop: `sudo systemctl stop alpha-sentinel`. Keep the clock synchronised; a skew above two seconds blocks the affected venue.

Binance does not serve some regions. Run `alpha-sentinel preflight` first. No account opens until every exchange passes. To leave one out, set `ALPHA_EXECUTION_VENUES` **before the first start** (at least two), because funding is split across venues once.

## Docker

Copy `.env.example` to `.env` and set `ALPHA_DASHBOARD_PASSWORD`. Then:

```bash
docker compose up -d --build
```

The dashboard is published on 127.0.0.1:8787 only. Any user name works with that password. Stop with `docker compose down`; the `sentinel-data` volume keeps the records.

## Remote access

Do not publish the dashboard port. Use an SSH tunnel:

```bash
ssh -N -L 8787:127.0.0.1:8787 you@your-server
```

Then open http://127.0.0.1:8787 locally. If you put a TLS reverse proxy in front instead, set `ALPHA_DASHBOARD_PASSWORD`, add the host name to `ALPHA_ALLOWED_HOSTS`, and allow only TLS. The dashboard refuses to bind beyond localhost without a password, answers only GET, and opens the databases read-only.

## Telegram (optional)

1. In Telegram, message @BotFather, send `/newbot` and copy the token.
2. Send your new bot any message, then open `https://api.telegram.org/bot<token>/getUpdates` in your own browser and copy `chat.id`.
3. Put both in `.env`. Never paste the token into a chat or commit it.
4. Run `alpha-sentinel notify-test`. `DELIVERED` with a message id is a confirmed receipt.

Without these, messages stay in the outbox as `LOCAL_PREVIEW`. States: `QUEUED`, `DELIVERED` (Telegram confirmed), `FAILED` (five attempts used), `UNCONFIRMED` (a timeout or crash left the outcome unknown, so it is not resent).

## Reports

Asia/Karachi: 09:00 covers 23:00 to 09:00. 23:00 covers the previous 24 hours. Sunday 19:00 covers the previous seven days. Each is generated once. After downtime of up to 24 hours it is generated on restart and marked LATE. Copies are written to `data/reports/`.

## Emergency pause and reviews

```bash
.venv/bin/alpha-sentinel pause --note "reason"
```

This blocks entries on every account and cancels pending orders within seconds. Exits keep running. Latched halts need a recorded review:

```bash
.venv/bin/alpha-sentinel review primary:2500 MANUAL_PAUSE --note "what I checked"
```

`DRAWDOWN_PAUSE` and `EMERGENCY_HALT` use the same command. The high-water mark never changes, so risk stays reduced while drawdown is at or above 5%. After a reviewed emergency halt the account halts again if drawdown worsens by two more points. Clear a news block after reading the story with `alpha-sentinel clear-news <id> --note "..."` (ids are in the news CSV).

## Backup and restore

```bash
.venv/bin/alpha-sentinel backup backups/2027-01-01
```

This is safe while the worker runs and checks each copy. Store copies on another machine, weekly at least. To restore, stop the worker, then:

```bash
.venv/bin/alpha-sentinel restore backups/2027-01-01
```

Existing files are renamed, not deleted. On the next start every account is rebuilt from its ledger and reconciled, and a mismatch stops the worker.

## If something looks wrong

| Symptom | Meaning |
|---|---|
| "Another worker already holds the writer lock" | One is already running. |
| Accounts never appear | An exchange, dollar rate or required feed is failing. Run `preflight`; it names it. |
| Every setup fails `COVERAGE:*` | A required news or calendar feed is late. The Sources page names it. |
| `CANDLE_GAP` | The venue omitted bars. Entries stay blocked until the window is clean. |
| "changed after it was frozen" | Strategy code was edited in place. Add a new version instead. |
