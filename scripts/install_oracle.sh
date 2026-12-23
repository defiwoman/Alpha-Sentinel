#!/usr/bin/env bash
# One-step install on a NEW Ubuntu 24.04 server (built for Oracle Cloud Always Free, ARM64).
#   sudo bash scripts/install_oracle.sh
# Safe to run again: it updates the program and keeps your settings, records and backups.
# It opens no port, buys nothing, and asks for no password or key.
set -euo pipefail
APP=/opt/alpha-sentinel
SRC=$(cd "$(dirname "$0")/.." && pwd)
CHECK=${1:-}
say()  { printf '\n==> %s\n' "$*"; }
stop() { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }

say "1/7 Checking this server"
[ "$(id -u)" = 0 ] || stop "run it with sudo"
. /etc/os-release
[ "$ID" = ubuntu ] || stop "this needs Ubuntu, found $PRETTY_NAME"
[ "$VERSION_ID" = 24.04 ] || echo "Note: written for Ubuntu 24.04, found $VERSION_ID"
case "$(uname -m)" in aarch64) ;; x86_64) echo "Note: this is not an ARM server. It still works, but check you chose the Always Free shape.";; *) stop "unsupported processor $(uname -m)";; esac
mem=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
free=$(df -Pm / | awk 'NR==2{print $4}')
[ "$mem" -ge 1800 ] || stop "only $mem MB of memory"
[ "$free" -ge 15000 ] || stop "only $((free/1024)) GB of free disk"
for d in /var/www /etc/nginx/sites-enabled /etc/apache2/sites-enabled; do
  [ -e "$d" ] && [ ! -d "$APP" ] && stop "found $d. This installer is only for a new, empty server, never one that hosts websites."
done
echo "$(uname -m), $mem MB memory, $((free/1024)) GB free disk"

say "2/7 Installing Docker from Ubuntu's own packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q docker.io docker-compose-v2 docker-buildx rsync openssl ca-certificates curl
[ "$CHECK" = --packages-only ] && { docker --version; docker compose version; exit 0; }
systemctl enable --now docker
docker compose version

say "3/7 Copying the program to $APP/app"
install -d -m 755 "$APP" "$APP/app"
if [ "$SRC" != "$APP/app" ]; then
  rsync -a --delete --exclude .git --exclude .venv --exclude data --exclude .env "$SRC/" "$APP/app/"
fi
install -d -m 755 -o 10001 -g 10001 "$APP/backups"
cd "$APP/app"

say "4/7 Settings"
if [ ! -f .env ]; then
  install -m 600 .env.example .env
  sed -i "s|^ALPHA_DASHBOARD_PASSWORD=.*|ALPHA_DASHBOARD_PASSWORD=$(openssl rand -hex 16)|; s|^ALPHA_BACKUP_HOST_DIR=.*|ALPHA_BACKUP_HOST_DIR=$APP/backups|" .env
  echo "Created $APP/app/.env with a random dashboard password"
else
  echo "Kept your existing settings"
fi
chmod 600 .env
cat > /usr/local/bin/sentinel <<'CMD'
#!/bin/sh
# Shortcut:  sudo sentinel status | verify | logs | preflight | telegram-chats | notify-test ...
cd /opt/alpha-sentinel/app || exit 1
case "${1:-}" in
  start)   exec docker compose up -d ;;
  stop)    exec docker compose stop ;;
  restart) docker compose stop && exec docker compose up -d ;;
  ps)      exec docker compose ps ;;
  logs)    exec docker compose logs --tail 60 "${2:-worker}" ;;
  verify)  exec docker compose exec -T ops alpha-sentinel verify ;;
  "")      echo "Use: sudo sentinel start|stop|restart|ps|logs|verify|status|preflight|telegram-chats|notify-test|pause" ;;
  *)       exec docker compose run --rm -T --no-deps worker "$@" ;;
esac
CMD
chmod 755 /usr/local/bin/sentinel

say "5/7 Building (a few minutes)"
docker compose build -q worker

say "6/7 Checking every exchange and required news feed. No account is created by this check"
if docker compose run --rm -T --no-deps worker preflight; then ready=1; else ready=0; fi

say "7/7 Starting"
if [ "$ready" = 0 ]; then
  echo "NOT STARTED, because something above says FAIL. Nothing is broken and no virtual money was allocated."
  echo "Copy the PASS/FAIL lines above to Claude (they contain no secrets)."
  echo "To start later:  sudo sentinel start"
  exit 2
fi
docker compose up -d
echo
echo "Started. Virtual accounts open by themselves after the worker repeats the same check."
echo "In ten minutes run:  sudo sentinel verify"
