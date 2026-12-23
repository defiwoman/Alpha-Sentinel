"""SQLite access: migrations, strict namespaces and a single-writer lock.

Each namespace is its own file and is stamped with its name. Opening a file under
another namespace fails, so fixtures or backtests cannot leak into forward results.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .timeutil import now_ms

NAMESPACES = ("market", "primary", "experimental", "backtest", "research", "fixture")
_MIG = Path(__file__).parent / "migrations"


class NamespaceError(Exception):
    pass


class DB:
    def __init__(self, path: Path | str, namespace: str, read_only: bool = False):
        if namespace not in NAMESPACES:
            raise NamespaceError(namespace)
        self.path, self.namespace = str(path), namespace
        if self.path != ":memory:" and not read_only:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        if read_only:
            self.con = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, check_same_thread=False, isolation_level=None)
        else:
            self.con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA busy_timeout=15000")
        self.con.execute("PRAGMA foreign_keys=ON")
        self._depth = 0
        self._lock = threading.RLock()  # candle syncs and the news collector use other threads
        if not read_only:
            self.con.execute("PRAGMA journal_mode=WAL")
            self.con.execute("PRAGMA synchronous=FULL")
            self._migrate()
        got = self.meta("namespace")
        if got != namespace:
            raise NamespaceError(f"{self.path} belongs to namespace {got!r}, not {namespace!r}")

    def _migrate(self) -> None:
        ver = self.con.execute("PRAGMA user_version").fetchone()[0]
        for f in sorted(_MIG.glob("*.sql")):
            n = int(f.name[:4])
            if n <= ver:
                continue
            self.con.executescript(f"BEGIN;\n{f.read_text(encoding='utf-8')}\nPRAGMA user_version={n};\nCOMMIT;")
        self.con.execute("INSERT OR IGNORE INTO meta VALUES('namespace', ?)", (self.namespace,))

    @contextmanager
    def tx(self):
        """Nested use joins the outer transaction; any exception rolls the whole unit back."""
        with self._lock:
            if self._depth == 0:
                self.con.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self.con.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self.con.execute("COMMIT")

    def x(self, sql: str, args=()) -> sqlite3.Cursor:
        """For writes. Every call holds the lock until SQLite is finished: threads share this
        connection, and interleaved statements can fail or silently return another thread's rows."""
        with self._lock:
            return self.con.execute(sql, args)

    def many(self, sql: str, rows) -> None:
        with self.tx():
            self.con.executemany(sql, rows)

    def all(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        r = self._first(sql, args)
        return dict(r) if r else None

    def val(self, sql: str, args=()):
        r = self._first(sql, args)
        return r[0] if r else None

    def _first(self, sql: str, args):
        with self._lock:
            c = self.con.execute(sql, args)
            r = c.fetchone()
            c.close()
            return r

    def meta(self, key: str) -> str | None:
        return self.val("SELECT value FROM meta WHERE key=?", (key,))

    def set_meta(self, key: str, value: str) -> None:
        self.x("INSERT INTO meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    # feeds
    def feed_ok(self, feed: str, kind: str, budget_ms: int, detail: str = "", ts: int | None = None) -> None:
        ts = ts or now_ms()
        prev = self.one("SELECT last_error FROM feeds WHERE feed=?", (feed,))
        if prev is None or prev["last_error"]:
            self.x("INSERT INTO feed_events(feed,ts,status,detail) VALUES(?,?,?,?)", (feed, ts, "ok", detail))
        self.x("INSERT INTO feeds VALUES(?,?,?,?,NULL,?,?) ON CONFLICT(feed) DO UPDATE SET last_attempt=excluded.last_attempt,"
               "last_success=excluded.last_success,last_error=NULL,budget_ms=excluded.budget_ms,detail=excluded.detail",
               (feed, kind, ts, ts, budget_ms, detail))

    def feed_fail(self, feed: str, kind: str, budget_ms: int, error: str, ts: int | None = None) -> None:
        ts = ts or now_ms()
        prev = self.one("SELECT last_error FROM feeds WHERE feed=?", (feed,))
        if prev is None or not prev["last_error"]:
            self.x("INSERT INTO feed_events(feed,ts,status,detail) VALUES(?,?,?,?)", (feed, ts, "error", error[:500]))
        self.x("INSERT INTO feeds VALUES(?,?,?,NULL,?,?,'') ON CONFLICT(feed) DO UPDATE SET last_attempt=excluded.last_attempt,"
               "last_error=excluded.last_error,budget_ms=excluded.budget_ms", (feed, kind, ts, error[:500], budget_ms))

    def close(self) -> None:
        self.con.close()


class WriterLock:
    """Cross-platform exclusive lock held for the life of a worker process."""

    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(data_dir / "writer.lock", timeout=0, isolation_level=None)
        try:
            self.con.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as e:
            self.con.close()
            raise RuntimeError("another worker already holds the writer lock") from e

    def release(self) -> None:
        self.con.close()


def j(x) -> str:
    return json.dumps(x, default=str, sort_keys=True, separators=(",", ":"))
