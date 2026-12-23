"""Persistent outbox with local preview and optional private Telegram delivery.

The Telegram sender can reach exactly one host and one method. The token is read from the
environment, never stored, and scrubbed from every error.
"""
from __future__ import annotations

import os

import httpx

from .db import DB
from .timeutil import MIN, now_ms

MAX_ATTEMPTS = 5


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

    def _scrub(self, e) -> str:
        return f"{type(e).__name__ if isinstance(e, Exception) else ''} {e}".replace(self._token, "[token]").strip()


def enqueue(db: DB, key: str, kind: str, body: str, now: int | None = None) -> bool:
    """One message per key, forever. Restarts cannot duplicate it."""
    now = now or now_ms()
    return db.x("INSERT OR IGNORE INTO outbox(key,kind,body,created_at,state,next_attempt) VALUES(?,?,?,?,'QUEUED',?)", (key, kind, body, now, now)).rowcount == 1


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
