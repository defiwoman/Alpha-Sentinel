# Oracle Cloud Always Free: step by step from a Windows laptop

For one new, empty server used by nothing else. No existing VPS or website is involved. Do one step, check the result, then go on. Oracle changes its screens, so a button may be named slightly differently.

**Three rules**

1. Never paste a password, private key, Telegram token or the `.env` file into a chat, Claude included.
2. Never click **Upgrade** or **Pay As You Go**, and never pick anything without the **Always Free-eligible** label.
3. If a screen shows a price other than zero, stop.

## What is free (checked 2026-12-23)

| Item | Always Free limit | This plan uses |
|---|---|---|
| Ampere A1 compute | 1,500 OCPU hours and 9,000 GB hours a month: 2 OCPU and 12 GB running all month | All of it, on one server |
| Boot and block storage | 200 GB in total | 100 GB |
| Volume backups | 5 | 0 |
| Outbound traffic | 10 TB a month | Far below |

Source: [Oracle, Always Free Resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm). Older guides say 4 OCPU and 24 GB. That is out of date. A second A1 server would exceed the limit.

**Risks you should know**

- **Capacity.** "Out of capacity" is common for A1. The remedy is to try again later.
- **Idle reclaim.** Oracle may stop an Always Free server if, over 7 days, CPU (95th percentile), network and memory all stay under 20%. Alpha Sentinel is light and could fall under that. I do not fake load to avoid it. The outside alarm (step 9) tells you, and backups on your PC let you rebuild.
- **Region.** The home region can never be changed, and free servers exist only there. Binance refuses some countries.

## Requirements

| | Minimum | Recommended | This plan |
|---|---|---|---|
| Processor | 1 core, ARM64 or x86-64 | 2 cores | 2 OCPU ARM64 |
| Memory | 2 GB (without research) | 4 GB | 12 GB |
| Free disk | 15 GB | 40 GB | 100 GB |
| System | Ubuntu 24.04 | same | same |
| Software | Docker and Compose 2.24+ | installed by the script | same |
| Network | Outgoing HTTPS, incoming SSH only | same | same |

## Step 1. Create the account

1. Open https://www.oracle.com/cloud/free/ and choose **Start for free**.
2. Enter your real details. A credit card, or a debit card that works like one, is needed for identity. Prepaid and virtual cards are refused. A small hold may appear and then disappear.
3. **Home region: think before you click.** Avoid the United States, Canada, the Netherlands and Malaysia, which have appeared on Binance's restricted list. A region near you, such as UAE or India, or Germany (Frankfurt), is a reasonable choice. I could not confirm any region in advance. Step 6 tests it before any virtual money is allocated.
4. Finish and wait for the "account ready" email. Turn on two-step sign-in.

## Step 2. Create the server

1. Menu > **Compute** > **Instances** > **Create instance**. Name: `alpha-sentinel`.
2. **Image**: Change image > Ubuntu > **Canonical Ubuntu 24.04** (the aarch64 one if listed separately; not "Minimal").
3. **Shape**: Change shape > Ampere > **VM.Standard.A1.Flex**, 2 OCPU, 12 GB. It must say **Always Free-eligible**.
4. **Networking**: create a new network and public subnet; assign a public IPv4 address. Change no rules.
5. **SSH keys**: Generate a key pair > **Download private key**. You only get this once. Move it to `C:\Users\YOU\.ssh\oracle-sentinel.key`.
6. **Boot volume**: specify a custom size, **100** GB. Leave performance at 10 VPU (Balanced).
7. The estimate must say it is free or zero. Then **Create**. When it says **Running**, copy the **Public IP address**.

## Step 3. Connect from Windows

Open **PowerShell** from the Start menu. Protect the key file once:

```powershell
icacls "$HOME\.ssh\oracle-sentinel.key" /inheritance:r /grant:r "$($env:USERNAME):(R)"
```

Connect, with your server's address in place of `SERVER_IP`:

```powershell
ssh -i "$HOME\.ssh\oracle-sentinel.key" ubuntu@SERVER_IP
```

Type `yes` the first time. You are in when the line starts with `ubuntu@`.

## Step 4. Download the program

In that same window (you are now typing on the server):

```bash
git clone -b claude/sleepy-cori-kfxo2x https://github.com/defiwoman/alpha-sentinel ~/alpha-sentinel
```

If the work has been merged into `main`, leave out `-b claude/sleepy-cori-kfxo2x`.

## Step 5. Read-only server check

It changes nothing and prints no password, key, address or setting. Its output is safe to share.

```bash
bash ~/alpha-sentinel/scripts/vps_check.sh
```

"Docker not installed" is expected here.

## Step 6. Install

```bash
sudo bash ~/alpha-sentinel/scripts/install_oracle.sh
```

This installs Docker, copies the program, creates a random dashboard password, builds, and tests every exchange and required news feed. Only if all pass does it start. The worker repeats the same test before opening any account.

**If it says NOT STARTED**, no account was opened. Share the PASS and FAIL lines. If only Binance fails for good, you may choose Kraken and Hyperliquid alone. That must be decided before accounts open, and results will then not be comparable with the Binance-based history:

```bash
sudo sed -i 's/^ALPHA_EXECUTION_VENUES=.*/ALPHA_EXECUTION_VENUES=kraken,hyperliquid/' /opt/alpha-sentinel/app/.env
```

```bash
sudo sentinel start
```

After ten minutes:

```bash
sudo sentinel verify
```

`PASS` is proven, `NOT YET` needs time, `FAIL` needs attention.

## Step 7. Open the private dashboard

Nothing is published on the internet. An encrypted tunnel brings the page to your laptop. In a **new** PowerShell window:

```powershell
ssh -N -i "$HOME\.ssh\oracle-sentinel.key" -L 8787:127.0.0.1:8787 ubuntu@SERVER_IP
```

It looks frozen; that is normal. Leave it open and go to http://127.0.0.1:8787. Any user name works. See the password, on your own screen only, in the server window:

```bash
sudo grep DASHBOARD_PASSWORD /opt/alpha-sentinel/app/.env
```

Do not open port 8787 in Oracle's settings.

## Step 8. Prove that it recovers

Crash test. This kills the worker the way a crash would:

```bash
sudo pkill -9 -f "alpha-sentinel [w]orker"
```

Wait a minute, then check that the worker is `Up` with a short age:

```bash
sudo sentinel ps
```

Reboot test:

```bash
sudo reboot
```

Reconnect after two minutes, start nothing by hand, and run `sudo sentinel verify`. "Records survive a restart" and "Automatic restart" must both say PASS.

## Step 9. Telegram and the outside alarm

Follow [TELEGRAM.md](TELEGRAM.md).

## Step 10. Backups on your own PC

The server makes a checked backup every day and keeps 7 daily and 4 weekly ones. Those vanish with the server, so copy them to your PC each week. In PowerShell, first fetch the small script (once):

```powershell
scp -i "$HOME\.ssh\oracle-sentinel.key" ubuntu@SERVER_IP:/opt/alpha-sentinel/app/scripts/windows/get-backup.ps1 "$HOME\Documents\"
```

Then, each week:

```powershell
powershell -ExecutionPolicy Bypass -File "$HOME\Documents\get-backup.ps1" -Server SERVER_IP -Key "$HOME\.ssh\oracle-sentinel.key"
```

Backups hold all records but no password or token. Market history is left out because it can be downloaded again for free.

### Rebuild on a new server

1. Do steps 2 to 6 again. If virtual accounts open on the new server, that is fine: they are set aside, not deleted.
2. Send the backup, with its real file name, from PowerShell:

```powershell
scp -i "$HOME\.ssh\oracle-sentinel.key" "$HOME\Documents\AlphaSentinelBackups\FILE.tar.gz" ubuntu@SERVER_IP:/tmp/
```

3. On the server, one line at a time:

```bash
sudo sentinel stop
```

```bash
sudo cp /tmp/FILE.tar.gz /opt/alpha-sentinel/backups/
```

```bash
cd /opt/alpha-sentinel/app && sudo docker compose run --rm -T --no-deps ops restore /backups/FILE.tar.gz
```

```bash
sudo sentinel start
```

## Everyday commands

| On the server | Does |
|---|---|
| `sudo sentinel verify` | Full checklist |
| `sudo sentinel ps` | Are the four parts running |
| `sudo sentinel logs` | Latest worker messages (`logs research`, `logs ops`) |
| `sudo sentinel stop`, `start` | Stop and start, records kept |
| `sudo sentinel pause --note "reason"` | Block new paper entries |

**Update:** `cd ~/alpha-sentinel && git pull`, then step 6 again. Settings and records are kept.

**Remove everything:** in the Oracle console, terminate the instance and tick "permanently delete the boot volume".
