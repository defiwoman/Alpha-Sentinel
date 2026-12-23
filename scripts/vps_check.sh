# Alpha Sentinel VPS check. READ ONLY: it installs, writes, starts, stops and changes nothing.
# It never prints passwords, keys, environment variables, IP addresses, host names, site names or file contents.
(
G=0 W=0 F=0
ok()   { G=$((G+1)); printf 'PASS  %-17s %s\n' "$1" "$2"; }
warn() { W=$((W+1)); printf 'WARN  %-17s %s\n' "$1" "$2"; }
fail() { F=$((F+1)); printf 'FAIL  %-17s %s\n' "$1" "$2"; }
info() { printf 'INFO  %-17s %s\n' "$1" "$2"; }
have() { command -v "$1" >/dev/null 2>&1; }
echo "===== ALPHA SENTINEL VPS CHECK (read only) ====="
os=$(sed -n 's/^PRETTY_NAME=//p' /etc/os-release 2>/dev/null | tr -d '"')
case "$(uname -m)" in x86_64|aarch64|arm64) ok "System" "${os:-unknown Linux}, $(uname -m)";; *) fail "System" "${os:-unknown}, $(uname -m) is not a supported 64-bit type";; esac
v=$( (have systemd-detect-virt && systemd-detect-virt) 2>/dev/null )
case "$v" in openvz|lxc*) warn "Virtualisation" "$v: Docker may not be possible here";; *) info "Virtualisation" "${v:-unknown}";; esac
c=$(getconf _NPROCESSORS_ONLN); l=$(cut -d' ' -f1-3 /proc/loadavg); l15=$(cut -d' ' -f3 /proc/loadavg)
[ "$c" -ge 2 ] && ok "CPU cores" "$c" || warn "CPU cores" "$c (1 is the minimum, 2 recommended)"
awk -v l="$l15" -v c="$c" 'BEGIN{exit !(l/c<0.7)}' && ok "CPU load" "$l (1, 5, 15 min)" || warn "CPU load" "$l is high for $c core(s)"
m() { awk -v k="$1:" '$1==k{print int($2/1024)}' /proc/meminfo; }
a=$(m MemAvailable); t=$(m MemTotal)
if [ "$a" -ge 2500 ]; then ok "Memory" "$a MB available of $t MB: enough for everything"
elif [ "$a" -ge 1000 ]; then warn "Memory" "$a MB available of $t MB: enough without the research service"
else fail "Memory" "$a MB available of $t MB: at least 1000 MB must be available"; fi
info "Swap" "$(m SwapFree) MB free of $(m SwapTotal) MB"
for d in / /var/lib/docker; do [ -d "$d" ] || continue
  s=$(df -Pm "$d" 2>/dev/null | awk 'NR==2{print $4}'); i=$(df -Pi "$d" 2>/dev/null | awk 'NR==2{print $5}'); [ -n "$s" ] || continue
  if [ "$s" -ge 20000 ]; then ok "Disk $d" "$((s/1024)) GB free, inodes used $i"; elif [ "$s" -ge 10000 ]; then warn "Disk $d" "$((s/1024)) GB free, 20 GB recommended"; else fail "Disk $d" "$((s/1024)) GB free, 10 GB is the minimum"; fi
done
if have docker; then
  ok "Docker" "$(docker --version 2>/dev/null | cut -d, -f1)"
  cv=$(docker compose version --short 2>/dev/null | tr -d v)
  if [ -z "$cv" ]; then warn "Docker Compose" "version 2.24 or newer is needed; none found"
  elif [ "$(printf '%s\n2.24\n' "$cv" | sort -V | head -1)" = 2.24 ]; then ok "Docker Compose" "$cv"; else warn "Docker Compose" "$cv is older than 2.24"; fi
  n=$(docker ps -q 2>/dev/null) && info "Containers" "$(printf '%s' "$n" | grep -c .) already running" || info "Containers" "this login may not query Docker (sudo needed)"
else warn "Docker" "not installed (do not install it yet)"; fi
have python3 && info "Python" "$(python3 --version 2>&1) (only matters if Docker is not used)" || info "Python" "none (not needed with Docker)"
have git && ok "Git" "installed" || warn "Git" "not installed"
if have timedatectl; then [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = yes ] && ok "Clock" "synchronised" || warn "Clock" "not confirmed as synchronised"; else warn "Clock" "could not be checked"; fi
if have ss; then ss -ltnH 2>/dev/null | awk '{print $4}' | grep -q ':8787$' && warn "Port 8787" "in use; another port will be chosen" || ok "Port 8787" "free"; else info "Port 8787" "could not be checked"; fi
info "Uptime" "$(awk '{print int($1/86400)}' /proc/uptime) days"
echo "----- Reaching the public data sources -----"
site() { # name, level, url, optional POST body
  if [ -n "$4" ]; then r=$(curl -s -o /dev/null -m 12 -w '%{http_code}' -H 'Content-Type: application/json' -d "$4" "$3" 2>/dev/null); else r=$(curl -s -o /dev/null -m 12 -A 'alpha-sentinel-paper-research/0.1' -w '%{http_code}' "$3" 2>/dev/null); fi
  case "$r" in 200) ok "$1" "reachable";; *) [ "$2" = need ] && fail "$1" "answer ${r:-000}" || warn "$1" "answer ${r:-000}";; esac; }
if have curl; then
  site "Binance" need "https://data-api.binance.vision/api/v3/time"
  site "Kraken" need "https://api.kraken.com/0/public/Time"
  site "Hyperliquid" need "https://api.hyperliquid.xyz/info" '{"type":"spotMeta"}'
  site "Coinbase" want "https://api.exchange.coinbase.com/time"
  site "CoinGecko" want "https://api.coingecko.com/api/v3/ping"
  site "Federal Reserve" need "https://www.federalreserve.gov/feeds/press_all.xml"
  site "BLS calendar" need "https://www.bls.gov/schedule/news_release/cpi.htm"
  site "SEC" need "https://www.sec.gov/news/pressreleases.rss"
  site "CoinDesk" need "https://www.coindesk.com/arc/outboundfeeds/rss/"
  site "Cointelegraph" need "https://cointelegraph.com/rss"
  site "Kraken status" need "https://status.kraken.com/api/v2/status.json"
  site "Hyperliq. status" need "https://hyperliquid.statuspage.io/api/v2/status.json"
  site "History archive" want "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?prefix=data/spot/monthly/klines/BTCUSDT/15m/&max-keys=1"
  r=$(curl -s -o /dev/null -m 12 -w '%{http_code}' https://api.telegram.org 2>/dev/null); [ "${r:-000}" != 000 ] && ok "Telegram" "reachable" || warn "Telegram" "no answer"
else warn "Network" "curl is not installed, so the data sources were not tested"; fi
echo "===== RESULT: $G pass, $W warn, $F fail. Nothing was changed. ====="
)
