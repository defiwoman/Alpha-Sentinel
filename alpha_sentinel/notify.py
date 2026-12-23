"""Persistent outbox with local preview and optional private Telegram delivery.

The Telegram sender can reach exactly one host and one method. The token is read from the
environment, never stored, and scrubbed from every error.
"""
from __future__ import annotations

import os
import re

import httpx

from .db import DB
from .timeutil import MIN, now_ms

MAX_ATTEMPTS = 5
PART = 3800  # Telegram refuses messages above 4096 characters


class Telegram:
    def __init__(self, token: str, chat_id: str, transport=None):
        self._token, self._chat = token, chat_id
        self._c = httpx.Client(timeout=20, follow_redirects=False, transport=transport)

    @classmethod
    def from_env(cls) -> "Telegram | None":
        t, c = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
        return cls(t, c) if t and c else None

    def send(self, text: str) -> str:
        """Returns Telegram's message id. Raises on anything short of confirmation."""
        try:
            r = self._c.post(f"https://api.telegram.org/bot{self._token}/sendMessage",
                             json={"chat_id": self._chat, "text": text[:4000], "disable_web_page_preview": True})
            d = r.json()
        except httpx.ConnectError as e:
            raise ConnectionError(self._scrub(e)) from None
        except Exception as e:
            raise TimeoutError(self._scrub(e)) from None
        if r.status_code != 200 or not d.get("ok"):
            raise ConnectionError(self._scrub(f"HTTP {r.status_code}: {d.get('description')}"))
        return f"telegram message {d['result']['message_id']}"

    def chats(self) -> list[tuple[str, str]]:
        """Chats that recently messaged the bot, for finding your own chat id during setup."""
        try:
            d = self._c.get(f"https://api.telegram.org/bot{self._token}/getUpdates").json()
        except Exception as e:
            raise ConnectionError(self._scrub(e)) from None
        if not d.get("ok"):
            raise ConnectionError(self._scrub(d.get("description")))
        seen = [m["chat"] for u in d["result"] if (m := u.get("message") or u.get("channel_post"))]
        return sorted({(str(c["id"]), str(c.get("type"))) for c in seen})

    def _scrub(self, e) -> str:
        return f"{type(e).__name__ if isinstance(e, Exception) else ''} {e}".replace(self._token, "[token]").strip()


class Deadman:
    """Optional ping to healthchecks.io. If the whole server dies the pings stop, and that service
    alerts the owner. Off unless the owner supplies a check id. The ping carries no data."""

    def __init__(self, check_id: str, transport=None):
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", check_id):
            raise ValueError("ALPHA_HEALTHCHECK_ID must be the 36-character id only")
        self._id, self._c = check_id, httpx.Client(timeout=10, follow_redirects=False, transport=transport)

    @classmethod
    def from_env(cls) -> "Deadman | None":
        i = os.environ.get("ALPHA_HEALTHCHECK_ID", "").strip()
        return cls(i) if i else None

    def ping(self) -> None:
        try:
            r = self._c.get(f"https://hc-ping.com/{self._id}")
        except Exception as e:
            raise ConnectionError(f"{type(e).__name__}: {e}".replace(self._id, "[id]")) from None
        if r.status_code != 200:
            raise ConnectionError(f"HTTP {r.status_code}")


def split(body: str, size: int = PART) -> list[str]:
    """Cut long text at line breaks so nothing is dropped on delivery."""
    out, cur = [], ""
    for line in body.split("\n"):
        while len(line) > size:
            out, cur, line = [*out, *([cur] if cur else []), line[:size]], "", line[size:]
        if cur and len(cur) + len(line) + 1 > size:
            out, cur = [*out, cur], line
        else:
            cur = f"{cur}\n{line}" if cur else line
    return [*out, cur]


def enqueue(db: DB, key: str, kind: str, body: str, now: int | None = None) -> bool:
    """One message per key, forever. Restarts cannot duplicate it. Long texts become numbered parts."""
    now, parts = now or now_ms(), split(body)
    with db.tx():
        new = False
        for i, p in enumerate(parts):
            text = p if len(parts) == 1 else f"({i + 1}/{len(parts)})\n{p}"
            new |= db.x("INSERT OR IGNORE INTO outbox(key,kind,body,created_at,state,next_attempt) VALUES(?,?,?,?,'QUEUED',?)",
                        (key if i == 0 else f"{key}#{i + 1}", kind, text, now + i, now)).rowcount == 1
    return new


def flush(db: DB, sender: Telegram | None, now: int | None = None) -> dict:
    now = now or now_ms()
    # A crash between send and receipt leaves the outcome unknown. Say so; do not risk a duplicate.
    db.x("UPDATE outbox SET state='UNCONFIRMED', last_error='process stopped during delivery; outcome unknown' WHERE state='SENDING'")
    if sender is None:
        n = db.x("UPDATE outbox SET state='LOCAL_PREVIEW' WHERE state='QUEUED'").rowcount
        return {"local_preview": n}
    out = {"delivered": 0, "failed": 0}
    for m in db.all("SELECT * FROM outbox WHERE state='QUEUED' AND next_attempt<=? ORDER BY created_at LIMIT 20", (now,)):
        db.x("UPDATE outbox SET state='SENDING', attempts=attempts+1 WHERE key=?", (m["key"],))
        try:
            rec = sender.send(m["body"])
        except TimeoutError as e:  # may or may not have arrived
            db.x("UPDATE outbox SET state='UNCONFIRMED', last_error=? WHERE key=?", (str(e)[:300], m["key"]))
            out["failed"] += 1
        except Exception as e:
            n = m["attempts"] + 1
            db.x("UPDATE outbox SET state=?, last_error=?, next_attempt=? WHERE key=?",
                 ("FAILED" if n >= MAX_ATTEMPTS else "QUEUED", str(e)[:300], now + MIN * 2 ** n, m["key"]))
            out["failed"] += 1
        else:
            db.x("UPDATE outbox SET state='DELIVERED', receipt=?, delivered_at=?, last_error=NULL WHERE key=?", (rec, now_ms(), m["key"]))
            out["delivered"] += 1
    return out
