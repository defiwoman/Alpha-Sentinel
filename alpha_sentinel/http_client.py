"""The only outbound market/news HTTP path.

Every request must match an explicit (method, host, path) rule. All rules are
reads. Hyperliquid's public info endpoint uses POST for queries, so its body type
is allowlisted too. Credential-bearing headers and signed parameters are refused,
so an authenticated exchange call cannot be made through this client.
"""
from __future__ import annotations

import random
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit

import httpx

MAX_BYTES = 80_000_000
UA = "alpha-sentinel-paper-research/0.1"


class ForbiddenRequest(Exception):
    """The request is outside the read-only allowlist."""


class FeedError(Exception):
    """A feed could not be read. Never evidence that nothing happened."""


@dataclass(frozen=True)
class Rule:
    method: str
    host: str
    path: str  # full-match regex
    min_interval: float = 0.12


_G = "GET"
RULES: tuple[Rule, ...] = (
    # Binance spot public market data
    *(Rule(_G, h, r"/api/v3/(time|ping|exchangeInfo|klines|depth|trades|aggTrades|ticker/24hr|ticker/bookTicker)")
      for h in ("api.binance.com", "data-api.binance.vision")),
    Rule(_G, "s3-ap-northeast-1.amazonaws.com", r"/data\.binance\.vision(/data/[\w./-]*)?", 0.0),
    Rule(_G, "data.binance.vision", r"/data/[\w./-]*", 0.0),
    # Kraken
    Rule(_G, "api.kraken.com", r"/0/public/(Time|SystemStatus|AssetPairs|OHLC|Depth|Trades|Ticker)", 1.0),
    # Coinbase Exchange
    Rule(_G, "api.exchange.coinbase.com", r"/(time|products|products/[A-Z0-9-]+(/(candles|book|trades|ticker|stats))?)", 0.15),
    # Hyperliquid info (read queries only; see HL_TYPES)
    Rule("POST", "api.hyperliquid.xyz", r"/info", 0.3),
    # Rankings
    Rule(_G, "api.coingecko.com", r"/api/v3/(ping|coins/markets|exchanges/[a-z0-9_-]+/tickers)", 13.0),
    # Official calendars, regulators, central bank
    Rule(_G, "www.federalreserve.gov", r"/(feeds/[\w]+\.xml|monetarypolicy/fomccalendars\.htm)", 1.0),
    Rule(_G, "www.bls.gov", r"/schedule/news_release/\w+\.htm", 1.0),
    Rule(_G, "www.sec.gov", r"/news/pressreleases\.rss", 1.0),
    Rule(_G, "fred.stlouisfed.org", r"/graph/fredgraph\.csv", 1.0),
    # Status pages
    *(Rule(_G, h, r"/api/v2/(status|incidents/unresolved|scheduled-maintenances/active|summary)\.json", 1.0)
      for h in ("status.kraken.com", "status.coinbase.com", "status.solana.com", "hyperliquid.statuspage.io")),
    # Project and press feeds
    Rule(_G, "blog.ethereum.org", r"/(en/)?feed\.xml", 1.0),
    Rule(_G, "bitcoincore.org", r"/en/rss\.xml", 1.0),
    Rule(_G, "www.coindesk.com", r"/arc/outboundfeeds/rss/?", 1.0),
    Rule(_G, "cointelegraph.com", r"/rss", 1.0),
    # Optional intelligence (news/sources.py)
    Rule(_G, "www.cftc.gov", r"/RSS/(RSSGP/rssgp|RSSENF/rssenf)\.xml", 1.0),
    Rule(_G, "www.fca.org.uk", r"/news/rss\.xml", 1.0),
    Rule(_G, "www.federalregister.gov", r"/api/v1/documents\.json", 1.0),
    *(Rule(_G, h, r"/latest\.rss", 1.0) for h in ("governance.aave.com", "gov.uniswap.org", "forum.arbitrum.foundation", "forum.solana.com")),
    Rule(_G, "github.com", r"/[\w-]+/[\w-]+/releases\.atom", 1.0),
    Rule(_G, "rekt.news", r"/rss/feed\.xml", 1.0),
    Rule(_G, "api.llama.fi", r"/(hacks|v2/chains)", 1.0),
    Rule(_G, "stablecoins.llama.fi", r"/stablecoins", 1.0),
    Rule(_G, "www.okx.com", r"/api/v5/public/(instruments|liquidation-orders)", 0.5),
)

HL_TYPES = frozenset({"spotMeta", "spotMetaAndAssetCtxs", "metaAndAssetCtxs", "candleSnapshot", "l2Book", "recentTrades"})
_BAD_HEADER = re.compile(r"(authorization|api[-_]?key|api[-_]?sign|signature|passphrase|cb-access|secret|cookie)", re.I)
_BAD_PARAM = re.compile(r"^(signature|apikey|api_key|nonce|recvwindow|secret)$", re.I)


def match_rule(method: str, url: str) -> Rule:
    u = urlsplit(url)
    if u.scheme != "https" or u.port not in (None, 443) or u.username or u.password:
        raise ForbiddenRequest(f"only plain https is allowed: {url}")
    if ".." in u.path or "//" in u.path:
        raise ForbiddenRequest(url)
    for r in RULES:
        if r.method == method and r.host == u.hostname and re.fullmatch(r.path, u.path):
            return r
    raise ForbiddenRequest(f"{method} {u.hostname}{u.path} is not on the public read allowlist")


class PublicHttp:
    def __init__(self, timeout: float = 20.0, retries: int = 3, transport: httpx.BaseTransport | None = None):
        limits = httpx.Limits(max_connections=64, max_keepalive_connections=64)
        self._c = httpx.Client(timeout=timeout, follow_redirects=False, transport=transport, limits=limits,
                               headers={"User-Agent": UA})
        self.retries = retries
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()
        self._banned: dict[str, float] = {}

    def _pace(self, rule: Rule) -> None:
        with self._lock:
            t = time.monotonic()
            if self._banned.get(rule.host, 0) > t:
                raise FeedError(f"{rule.host}: backing off after a rate-limit response")
            at = max(t, self._next.get(rule.host, 0))
            self._next[rule.host] = at + rule.min_interval
        if at > t:
            time.sleep(at - t)

    def request(self, method: str, url: str, *, params: dict | None = None, json: dict | None = None,
                headers: dict | None = None) -> httpx.Response:
        rule = match_rule(method, url)
        for k in headers or {}:
            if _BAD_HEADER.search(k):
                raise ForbiddenRequest(f"credential header refused: {k}")
        names = list(params or {}) + [k for k, _ in parse_qsl(urlsplit(url).query)]
        for k in names:
            if _BAD_PARAM.match(k):
                raise ForbiddenRequest(f"signed/credential parameter refused: {k}")
        if method == "POST":
            if not isinstance(json, dict) or json.get("type") not in HL_TYPES:
                raise ForbiddenRequest("POST body is not an allowlisted read query")
        elif json is not None:
            raise ForbiddenRequest("GET with a body refused")
        err = "unknown"
        for attempt in range(self.retries + 1):
            self._pace(rule)
            try:
                r = self._c.request(method, url, params=params, json=json, headers=headers)
            except httpx.HTTPError as e:
                err = f"{type(e).__name__}: {e}"
                if "403" in str(e):  # an egress proxy refused the host; retrying cannot help
                    break
            else:
                if r.status_code == 200:
                    if len(r.content) > MAX_BYTES:
                        raise FeedError(f"{rule.host}: response too large")
                    return r
                err = f"HTTP {r.status_code}"
                if r.status_code in (418, 429):
                    try:
                        wait = float(r.headers.get("retry-after", 30))
                    except ValueError:
                        wait = 30.0
                    with self._lock:
                        self._banned[rule.host] = time.monotonic() + min(wait, 3600)
                    break
                if r.status_code < 500:
                    break
            if attempt < self.retries:
                time.sleep(min(8, 0.5 * 2 ** attempt) + random.random() * 0.3)
        raise FeedError(f"{rule.host}{urlsplit(url).path}: {err}")

    def get(self, url: str, params: dict | None = None) -> httpx.Response:
        return self.request("GET", url, params=params)

    def get_json(self, url: str, params: dict | None = None):
        r = self.get(url, params)
        try:
            return r.json()
        except ValueError as e:
            raise FeedError(f"{urlsplit(url).hostname}: invalid JSON") from e

    def hl_info(self, body: dict):
        r = self.request("POST", "https://api.hyperliquid.xyz/info", json=body)
        try:
            return r.json()
        except ValueError as e:
            raise FeedError("hyperliquid: invalid JSON") from e

    def close(self) -> None:
        self._c.close()


def dashboard_answers(password: str) -> bool:
    """Container health probe. Reaches this machine only."""
    try:
        return httpx.get("http://127.0.0.1:8787/", auth=("health", password), timeout=5, trust_env=False).status_code == 200
    except httpx.HTTPError:
        return False
