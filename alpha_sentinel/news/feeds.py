"""News, incident and calendar collection. Everything fetched is untrusted text.

Classification is a fixed keyword table. Text is stored and displayed (escaped), never
executed, never passed to a model and never able to open a trade. It can only add blocks.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

from defusedxml import ElementTree

from ..db import DB, j
from ..http_client import FeedError, PublicHttp
from ..timeutil import DAY, HOUR, MIN, NEW_YORK, UTC, now_ms, to_ms

RSS = {  # name: (url, reliability)
    "fed_press": ("https://www.federalreserve.gov/feeds/press_all.xml", "official"),
    "sec_press": ("https://www.sec.gov/news/pressreleases.rss", "official"),
    "ethereum_blog": ("https://blog.ethereum.org/en/feed.xml", "official"),
    "bitcoincore": ("https://bitcoincore.org/en/rss.xml", "official"),
    "coindesk": ("https://www.coindesk.com/arc/outboundfeeds/rss/", "press"),
    "cointelegraph": ("https://cointelegraph.com/rss", "press"),
}
STATUS = {  # host: (feed, scope)
    "status.kraken.com": ("status_kraken", "venue:kraken"), "status.coinbase.com": ("status_coinbase", "venue:coinbase"),
    "hyperliquid.statuspage.io": ("status_hyperliquid", "venue:hyperliquid"), "status.solana.com": ("status_solana", "asset:SOL"),
}
NAMES = {"BTC": r"bitcoin|btc", "ETH": r"ethereum|ether|eth", "SOL": r"solana|sol", "HYPE": r"hyperliquid|hype token|\$hype",
         "XRP": r"xrp|ripple", "BNB": r"bnb|binance coin", "DOGE": r"dogecoin", "ADA": r"cardano", "AVAX": r"avalanche", "LINK": r"chainlink"}
HIGH = re.compile(r"\b(hack(ed|s)?|exploit(ed|s)?|drain(ed|s)?|stolen|halt(s|ed)? (withdrawals|trading|the network|chain)|suspend(s|ed)? withdrawals|"
                  r"depeg(s|ged)?|insolven\w+|bankrupt\w*|delist(s|ed|ing)?|network outage|chain halt|emergency)\b", re.I)
MED = re.compile(r"\b(etf|sec (charges|sues)|lawsuit|token unlock|unlock|hard fork|governance vote|rate (hike|cut)|sanction\w*|liquidat\w+)\b", re.I)
SYSTEMIC = re.compile(r"\b(tether|usdt|usdc|circle|binance|coinbase|kraken|crypto market)\b", re.I)
NEG = re.compile(r"\b(hack|exploit|drain|stolen|halt|suspend|depeg|insolv|bankrupt|delist|outage|sue|charge|reject|crash|plunge)", re.I)
POS = re.compile(r"\b(approv|launch|surge|rally|upgrade complete|inflow)", re.I)
STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "as", "is", "after", "with", "by", "at", "from"}


def _text(el, *names) -> str | None:
    for c in el.iter():
        if c.tag.split("}")[-1] in names:
            return (c.text or c.attrib.get("href") or "").strip() or None
    return None


def parse_feed(xml: bytes) -> list[dict]:
    try:
        root = ElementTree.fromstring(xml)
    except Exception as e:  # malformed or hostile XML
        raise FeedError(f"unparseable feed: {type(e).__name__}") from e
    out = []
    for it in root.iter():
        if it.tag.split("}")[-1] not in ("item", "entry"):
            continue
        title, link, when = _text(it, "title"), _text(it, "link"), _text(it, "pubDate", "published", "updated", "date")
        if not title or not link:
            continue
        ts = None
        if when:
            try:
                d = parsedate_to_datetime(when) if "," in when else datetime.fromisoformat(when.replace("Z", "+00:00"))
                ts = to_ms(d if d.tzinfo else d.replace(tzinfo=UTC))
            except (ValueError, TypeError):
                ts = None
        out.append({"title": re.sub(r"\s+", " ", title)[:400], "url": link[:600], "published_at": ts})
    if not out:
        raise FeedError("feed contained no items")
    return out


def classify(title: str) -> dict:
    assets = [a for a, p in NAMES.items() if re.search(rf"(?<!\w)({p})(?!\w)", title, re.I)]
    sev = "high" if HIGH.search(title) else "medium" if MED.search(title) else "low"
    if sev == "high" and SYSTEMIC.search(title):
        assets = ["*"]
    return {"assets": assets, "severity": sev, "direction": "negative" if NEG.search(title) else "positive" if POS.search(title) else "unclear"}


def _tokens(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", t.lower()) if w not in STOP and len(w) > 2}


def ingest(db: DB, source: str, reliability: str, items: list[dict], now: int) -> list[dict]:
    """Store new items, log corrections, link duplicates and return newly important stories."""
    recent = db.all("SELECT id,title,source,story_key,confirmation,severity FROM news WHERE first_observed>?", (now - 2 * DAY,))
    alerts = []
    for it in items:
        nid = hashlib.sha256(it["url"].encode()).hexdigest()[:20]
        old = db.one("SELECT title, published_at FROM news WHERE id=?", (nid,))
        if old:
            for f in ("title", "published_at"):
                if it[f] and old[f] != it[f]:
                    db.x("INSERT INTO news_revisions(news_id,observed_at,field,old,new) VALUES(?,?,?,?,?)", (nid, now, f, str(old[f]), str(it[f])))
                    db.x(f"UPDATE news SET {f}=? WHERE id=?", (it[f], nid))
            continue
        c, tk = classify(it["title"]), _tokens(it["title"])
        match = next((r for r in recent if len(tk & _tokens(r["title"])) / max(1, len(tk | _tokens(r["title"]))) >= 0.5), None)
        story = match["story_key"] if match else nid
        others = {r["source"] for r in recent if r["story_key"] == story} - {source}
        conf = "primary" if reliability == "official" else "corroborated" if others else "unverified"
        if match and others:
            db.x("UPDATE news SET confirmation='corroborated' WHERE story_key=? AND confirmation='unverified'", (story,))
        old_story = it["published_at"] is not None and now - it["published_at"] > DAY
        review = "PENDING" if c["severity"] == "high" and conf == "unverified" and not old_story else ""
        exp = (it["published_at"] or now) + (DAY if c["severity"] == "high" else 6 * HOUR)
        db.x("INSERT INTO news VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (nid, it["url"], source, it["title"], None, it["published_at"], now, j(c["assets"]), reliability, c["severity"], c["direction"], exp, conf, story, review))
        recent.append({"id": nid, "title": it["title"], "source": source, "story_key": story, "confirmation": conf, "severity": c["severity"]})
        if c["severity"] == "high" and not old_story and not match and (c["assets"] or reliability == "press"):
            alerts.append({"title": it["title"], "url": it["url"], "source": source, "assets": c["assets"], "confirmation": conf})
    return alerts


# -- calendars ----------------------------------------------------------------------------------

def et_ms(y: int, m: int, d: int, hhmm: str) -> int:
    h, mi = map(int, hhmm.split(":"))
    return to_ms(datetime(y, m, d, h, mi, tzinfo=NEW_YORK))


MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def parse_fomc(html: str) -> list[dict]:
    """Decision time is 14:00 New York on the last meeting day."""
    out = []
    parts = re.split(r"(20\d\d) FOMC Meetings", html)
    for y, body in zip(parts[1::2], parts[2::2]):
        for mon, days in re.findall(r"fomc-meeting__month[^>]*>\s*(?:<strong>)?\s*([A-Za-z/]+).*?fomc-meeting__date[^>]*>\s*([^<]+)<", body, re.S):
            if "notation" in days.lower() or "cancel" in days.lower():
                continue
            nums = [int(x) for x in re.findall(r"\d+", days)]
            ms = [MONTHS[x[:3].lower()] for x in mon.split("/") if x[:3].lower() in MONTHS]
            if nums and ms:
                d = date(int(y), ms[-1], nums[-1])
                out.append({"kind": "FOMC", "title": f"FOMC decision {d}", "event_time": et_ms(d.year, d.month, d.day, "14:00")})
    if not out:
        raise FeedError("FOMC calendar layout not recognised")
    return out


def parse_bls_schedule(html: str, kind: str) -> list[dict]:
    """Release tables on the per-release schedule pages. BLS times are Eastern."""
    out = []
    for ref, mon, d, y, hm, ap in re.findall(r"<td>([^<]*)</td>\s*<td>\s*([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (20\d\d)\s*</td>\s*<td>\s*(\d\d:\d\d) ([AP]M)", html):
        t = datetime.strptime(f"{y}-{MONTHS[mon.lower()]}-{d} {hm} {ap}", "%Y-%m-%d %I:%M %p").replace(tzinfo=NEW_YORK)
        out.append({"kind": kind, "title": f"{kind} for {ref.strip()}", "event_time": to_ms(t)})
    if not out:
        raise FeedError(f"BLS {kind} schedule layout not recognised")
    return out


def require_upcoming(events: list[dict], kind: str, now: int, days: int) -> None:
    """A calendar that has run out of dates looks healthy but is not coverage."""
    if not any(e["kind"] == kind and now < e["event_time"] <= now + days * DAY for e in events):
        raise FeedError(f"official schedule lists no {kind} within {days} days")


def store_calendar(db: DB, events: list[dict], source: str, url: str, reliability: str, now: int) -> None:
    """An official schedule supersedes earlier future entries of the same kind, which stay as cancelled rows."""
    with db.tx():
        ids = set()
        for e in events:
            i = f"{source}:{e['kind']}:{e['event_time']}"
            ids.add(i)
            db.x("INSERT INTO calendar VALUES(?,?,?,?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET cancelled_at=NULL",
                 (i, e["kind"], e["title"], e["event_time"], source, url, reliability, now))
        if reliability == "official":
            hi = max(e["event_time"] for e in events)
            for k in {e["kind"] for e in events}:
                for r in db.all("SELECT id FROM calendar WHERE kind=? AND event_time>? AND event_time<=? AND cancelled_at IS NULL", (k, now, hi)):
                    if r["id"] not in ids:
                        db.x("UPDATE calendar SET cancelled_at=? WHERE id=?", (now, r["id"]))


def seed_calendar(db: DB, now: int) -> None:
    d = json.loads((Path(__file__).parent / "seed_calendar.json").read_text())
    have = {r["kind"] for r in db.all("SELECT DISTINCT kind FROM calendar WHERE reliability='official'")}
    ev = [{"kind": e["kind"], "title": f"{e['kind']} {e['date']} (secondary source)", "event_time": et_ms(*map(int, e["date"].split("-")), e["time"])}
          for e in d["events"] if e["kind"] not in have]
    if ev:
        store_calendar(db, ev, "seed", "seed_calendar.json", "secondary", now)


# -- collectors -----------------------------------------------------------------------------------

def collect(db: DB, http: PublicHttp, cfg, now: int | None = None) -> list[dict]:
    """Poll every source once. Each failure is recorded against its own feed."""
    now = now or now_ms()
    N = cfg.raw["news"]
    budget, cal_budget = N["max_age_min"] * MIN, N["calendar_max_age_min"] * MIN
    alerts: list[dict] = []

    def run(feed, kind, b, fn):
        try:
            detail = fn()
            db.feed_ok(feed, kind, b, str(detail or ""))
        except Exception as e:  # any parser or network failure is a coverage gap
            db.feed_fail(feed, kind, b, f"{type(e).__name__}: {e}")

    seed_calendar(db, now)

    def due(feed):
        t = db.val("SELECT last_success FROM feeds WHERE feed=?", (feed,))
        return t is None or now - t > 12 * HOUR
    def fomc():
        u = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
        ev = parse_fomc(http.get(u).text)
        store_calendar(db, ev, "federalreserve", u, "official", now)
        require_upcoming(ev, "FOMC", now, 100)
        return f"{sum(e['event_time'] > now for e in ev)} upcoming"

    def bls():
        ev = []
        for kind, page in (("CPI", "cpi"), ("PAYROLLS", "empsit")):
            u = f"https://www.bls.gov/schedule/news_release/{page}.htm"
            x = parse_bls_schedule(http.get(u).text, kind)
            store_calendar(db, x, "bls", u, "official", now)
            ev += x
        for kind in ("CPI", "PAYROLLS"):
            require_upcoming(ev, kind, now, 50)
        return f"{sum(e['event_time'] > now for e in ev)} upcoming"
    if due("fed_calendar"):
        run("fed_calendar", "calendar", cal_budget, fomc)
    if due("bls_calendar"):
        run("bls_calendar", "calendar", cal_budget, bls)
    for name, (url, rel) in RSS.items():
        def go(name=name, url=url, rel=rel):
            items = parse_feed(http.get(url).content)
            with db.tx():
                alerts.extend(ingest(db, name, rel, items, now))
            return f"{len(items)} items"
        run(name, "news", budget, go)
    ok = 0
    for host, (feed, scope) in STATUS.items():
        def st(host=host, scope=scope):
            r = http.get_json(f"https://{host}/api/v2/incidents/unresolved.json")
            store_incidents(db, host, scope, r["incidents"], now)
            return f"{len(r['incidents'])} unresolved"
        run(feed, "status", budget, st)
        ok += db.val("SELECT last_error IS NULL FROM feeds WHERE feed=?", (feed,)) or 0
    need = [f for f, s in STATUS.values() if s.removeprefix("venue:") in cfg.venues]
    bad = [f for f in need if db.val("SELECT last_error FROM feeds WHERE feed=?", (f,)) is not None]
    (db.feed_fail("status_exchanges", "status", budget, "failed: " + ", ".join(bad)) if bad else db.feed_ok("status_exchanges", "status", budget, f"{ok} pages"))
    return alerts


def store_incidents(db: DB, host: str, scope: str, incidents: list[dict], now: int) -> None:
    open_ids = set()
    with db.tx():
        for i in incidents:
            iid = f"{host}:{i['id']}"
            open_ids.add(iid)
            # "Gala Games (GALA) Funding Delays" concerns one asset, not the venue.
            text = " ".join([str(i.get("name")), *(c.get("name", "") for c in i.get("components", []))])
            tickers = sorted(set(re.findall(r"\(([A-Z0-9]{2,10})\)", text)))
            where = f"{scope}:{','.join(tickers)}" if tickers and scope.startswith("venue:") and i.get("impact") in ("none", "minor") else scope
            db.x("INSERT INTO incidents VALUES(?,?,?,?,?,?,?,NULL,?) ON CONFLICT(id) DO UPDATE SET severity=excluded.severity, scope=excluded.scope, resolved_at=NULL",
                 (iid, where, str(i.get("name"))[:300], host, i.get("shortlink"), to_ms(datetime.fromisoformat(i["created_at"].replace("Z", "+00:00"))), now, i.get("impact", "unknown")))
        for r in db.all("SELECT id FROM incidents WHERE source=? AND resolved_at IS NULL", (host,)):
            if r["id"] not in open_ids:
                db.x("UPDATE incidents SET resolved_at=? WHERE id=?", (now, r["id"]))


def macro_context(db: DB, http: PublicHttp, now: int) -> None:
    """Supplementary only. Observations carry their own date so closed markets are visible as such."""
    for sid in ("DGS10", "SP500", "DTWEXBGS"):
        rows = [r.split(",") for r in http.get("https://fred.stlouisfed.org/graph/fredgraph.csv", {"id": sid}).text.strip().splitlines()[1:]]
        d, v = next((d, v) for d, v in reversed(rows) if v not in (".", ""))
        ts = to_ms(datetime.fromisoformat(d).replace(tzinfo=UTC))
        lag = (datetime.fromtimestamp(now / 1000, UTC) - datetime.fromisoformat(d).replace(tzinfo=UTC)) / timedelta(days=1)
        db.x("INSERT OR REPLACE INTO context VALUES(?,?,?,?,?,?)", (sid, ts, float(v), "FRED", f"daily close, {lag:.0f} days old", now))


def derivatives_context(db: DB, http: PublicHttp, now: int, assets=("BTC", "ETH", "SOL", "HYPE")) -> None:
    """Perpetual funding and open interest for research context. Never traded."""
    meta, ctx = http.hl_info({"type": "metaAndAssetCtxs"})
    for u, c in zip(meta["universe"], ctx):
        if u["name"] in assets:
            for k in ("funding", "openInterest"):
                if c.get(k) is not None:
                    db.x("INSERT OR REPLACE INTO context VALUES(?,?,?,?,?,?)", (f"{u['name']}:perp_{k}", now, float(c[k]), "hyperliquid perp", "open", now))


# -- gating ------------------------------------------------------------------------------------------

def coverage_gaps(db: DB, cfg, now: int) -> list[str]:
    """Required feeds that have not succeeded within budget. Silence is never safety."""
    out = []
    for f in cfg.raw["news"]["required_feeds"]:
        r = db.one("SELECT last_success, budget_ms FROM feeds WHERE feed=?", (f,))
        if not r or r["last_success"] is None or now - r["last_success"] > r["budget_ms"]:
            out.append(f)
    return out


def event_blocks(db: DB, cfg, asset: str, venue: str, now: int, normalized: bool | None) -> list[str]:
    """Known reasons to refuse an entry. `normalized` is the measured post-event state, None if unknown."""
    E, out = cfg.raw["events"], []
    b, a = E["block_before_min"] * MIN, E["block_after_min"] * MIN
    for e in db.all("SELECT kind, event_time FROM calendar WHERE cancelled_at IS NULL AND event_time BETWEEN ? AND ?", (now - 6 * HOUR, now + b)):
        if now <= e["event_time"] + a:
            out.append(f"EVENT:{e['kind']}")
        elif normalized is not True:
            out.append(f"POST_EVENT_NOT_NORMALIZED:{e['kind']}")
    for i in db.all("SELECT scope, severity FROM incidents WHERE resolved_at IS NULL"):
        narrow = i["scope"].startswith(f"venue:{venue}:") and asset in i["scope"].rsplit(":", 1)[1].split(",")
        if (narrow or i["scope"] in (f"venue:{venue}", f"asset:{asset}", "systemic")) and i["severity"] not in ("none", "maintenance"):
            out.append(f"INCIDENT:{i['scope']}")
    for n in db.all("SELECT assets, confirmation, review FROM news WHERE severity='high' AND direction='negative' AND expires_at>? AND review NOT LIKE 'CLEARED%'", (now,)):
        x = json.loads(n["assets"])
        if "*" in x or asset in x:
            out.append("NEWS_REVIEW_PENDING" if n["review"] == "PENDING" else "CONFIRMED_ADVERSE_NEWS")
    return sorted(set(out))
