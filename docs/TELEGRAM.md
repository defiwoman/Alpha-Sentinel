# Telegram and the outside alarm

Free. The token is a password: it goes only into the server's settings file, never into a chat.

## 1. Create the bot (phone or PC)

1. In Telegram, search **@BotFather** (blue tick), press Start, send `/newbot`.
2. Give a name, then a user name ending in `bot`. BotFather replies with a token. Leave it there.
3. Open your new bot and send it `hello`.

## 2. Enter the token on the server

This asks for the token without showing it, and keeps it out of the command history:

```bash
read -rsp "Paste the token, press Enter: " T; printf '%s' "$T" | sudo python3 -c 'import sys,re,pathlib; p=pathlib.Path("/opt/alpha-sentinel/app/.env"); t=sys.stdin.read().strip(); assert re.fullmatch(r"\d+:[\w-]{30,}",t),"that does not look like a bot token"; p.write_text(re.sub(r"(?m)^TELEGRAM_BOT_TOKEN=.*$","TELEGRAM_BOT_TOKEN="+t,p.read_text())); print("\nsaved")'; unset T
```

## 3. Find and save your chat number

```bash
sudo sentinel telegram-chats
```

Put the number shown in place of `NUMBER`:

```bash
sudo sed -i 's/^TELEGRAM_CHAT_ID=.*/TELEGRAM_CHAT_ID=NUMBER/' /opt/alpha-sentinel/app/.env
```

## 4. Restart and test

```bash
sudo sentinel start
```

```bash
sudo sentinel notify-test
```

`DELIVERED` and a message on your phone mean it works.

## 5. Alarm for a dead server

A server that is off cannot send its own alarm. healthchecks.io has a free plan that does it from outside:

1. Sign up at https://healthchecks.io, add a check: period 5 minutes, grace 15 minutes. Connect its Telegram or email notification.
2. The ping address ends in a long id. Put only that id in place of `ID`:

```bash
sudo sed -i 's/^ALPHA_HEALTHCHECK_ID=.*/ALPHA_HEALTHCHECK_ID=ID/' /opt/alpha-sentinel/app/.env
```

```bash
sudo sentinel start
```

## What you will receive (Pakistan time)

| Message | When |
|---|---|
| Morning market report | 09:00 daily |
| Daily performance report | 23:00 daily |
| Weekly research report, with failed experiments | Sunday 19:00 |
| `VALIDATED PAPER (A1)`: opened, closed, halted | At once. None until a strategy qualifies |
| `EXPERIMENTAL PAPER, NOT VALIDATED` | Halts, and closed trades of 0.9 R or more, wins and losses alike. The rest are in the daily report |
| High-severity news | At once |
| Exchange or feed down, and recovered | At once |
| Worker stopped, or was offline, and recovered | Within about 10 minutes |
| Strategy qualification changes | At once |

Messages are never resent when it is unclear whether they arrived. Reports late by up to 24 hours are still sent, marked LATE.
