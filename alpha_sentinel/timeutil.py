"""All storage is integer milliseconds UTC. Display and periods use Asia/Karachi."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

PKT = ZoneInfo("Asia/Karachi")
NEW_YORK = ZoneInfo("America/New_York")
UTC = timezone.utc

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR
TF_MS = {"5m": 5 * MIN, "15m": 15 * MIN, "1h": HOUR, "4h": 4 * HOUR, "1d": DAY, "1w": 7 * DAY}


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        raise ValueError("naive datetime refused; attach a timezone")
    return int(dt.timestamp() * 1000)


def utc_ms(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> int:
    return to_ms(datetime(y, m, d, hh, mm, tzinfo=UTC))


def from_ms(ms: int, tz=UTC) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz)


def pkt(ms: int | None) -> str:
    return "n/a" if ms is None else from_ms(ms, PKT).strftime("%Y-%m-%d %H:%M PKT")


def iso(ms: int | None) -> str | None:
    return None if ms is None else from_ms(ms).strftime("%Y-%m-%dT%H:%M:%SZ")


def period_start(ms: int, kind: str) -> int:
    """Opening instant of the Karachi day, Monday week or calendar month containing ms."""
    d = from_ms(ms, PKT).replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "week":
        d -= timedelta(days=d.weekday())
    elif kind == "month":
        d = d.replace(day=1)
    elif kind != "day":
        raise ValueError(kind)
    return to_ms(d)


def period_end(ms: int, kind: str) -> int:
    d = from_ms(period_start(ms, kind), PKT)
    if kind == "day":
        d += timedelta(days=1)
    elif kind == "week":
        d += timedelta(days=7)
    else:
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    return to_ms(d)
