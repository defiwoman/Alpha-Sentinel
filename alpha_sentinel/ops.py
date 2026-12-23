"""Housekeeping beside the worker: verified backups and an independent alarm when the worker stops.

Runs as its own process so that a dead worker is still reported. A dead *server* cannot report
itself; the optional outside check (ALPHA_HEALTHCHECK_ID) covers that case.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import tarfile
import tempfile
import threading
from datetime import date
from pathlib import Path

from .config import Config
from .notify import Telegram
from .timeutil import DAY, HOUR, MIN, PKT, from_ms, now_ms, pkt

KEEP_DAILY, KEEP_WEEKLY = 7, 4
STALE = {"worker": 10 * MIN, "research": 26 * HOUR}


def heartbeat(cfg: Config, component: str) -> int | None:
    """Newest heartbeat, read without touching anything."""
    ns = "market" if component == "worker" else "research"
    f = cfg.db(ns)
    if not f.exists():
        return None
    c = sqlite3.connect(f"{f.resolve().as_uri()}?mode=ro", uri=True, timeout=15)
    try:
        return c.execute("SELECT MAX(ts) FROM heartbeats WHERE component=?", (component,)).fetchone()[0]
    finally:
        c.close()


def backup_archive(cfg: Config, dest: Path, now: int | None = None) -> Path:
    """Consistent copy of every database while the worker runs, checked, packed into one file."""
    now = now or now_ms()
    dest.mkdir(parents=True, exist_ok=True)
    dbs = sorted(f for f in cfg.data_dir.glob("*.db"))
    if not dbs:
        raise RuntimeError("nothing to back up yet")
    need = 2 * sum(f.stat().st_size for f in dbs)
    if shutil.disk_usage(dest).free < need + 1_000_000_000:
        raise RuntimeError("not enough free disk space for a safe backup")
    name = f"alpha-sentinel-{from_ms(now, PKT):%Y-%m-%d_%H%M}.tar.gz"
    with tempfile.TemporaryDirectory(dir=dest, prefix=".work-") as tmp:
        out = []
        for f in dbs:
            src, dst = sqlite3.connect(f, timeout=60), sqlite3.connect(Path(tmp) / f.name, isolation_level=None)
            try:
                src.backup(dst)
                if f.name == "market.db":  # raw ticks can be collected again; leaving them out keeps the file small
                    dst.execute("PRAGMA journal_mode=DELETE")
                    dst.execute("DELETE FROM public_trades")
                    dst.execute("DELETE FROM quotes")
                    dst.execute(f"VACUUM INTO '{tmp}/slim.db'")
                if (res := dst.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
                    raise RuntimeError(f"{f.name}: {res}")
            finally:
                dst.close(), src.close()
            if (slim := Path(tmp) / "slim.db").exists():
                slim.replace(Path(tmp) / f.name)
            out.append(Path(tmp) / f.name)
        part = dest / f".{name}.part"
        with tarfile.open(part, "w:gz", compresslevel=6) as t:
            for f in out:
                t.add(f, arcname=f.name)
        part.replace(dest / name)
    return dest / name


def rotate(dest: Path) -> list[str]:
    """Keep the newest seven and the newest from each of the last four weeks."""
    files = sorted(dest.glob("alpha-sentinel-*.tar.gz"), reverse=True)
    keep, weeks = set(files[:KEEP_DAILY]), {}
    for f in files:
        y, m, d = map(int, f.name[15:25].split("-"))
        weeks.setdefault(date(y, m, d).isocalendar()[:2], f)
    keep |= set(list(weeks.values())[:KEEP_WEEKLY])
    gone = [f for f in files if f not in keep]
    for f in gone:
        f.unlink()
    return [f.name for f in gone]


class Ops:
    def __init__(self, cfg: Config, dest: Path, sender=None, log=print):
        self.cfg, self.dest, self.log, self.tg = cfg, dest, log, sender or Telegram.from_env()
        self.file = dest / "ops_state.json"
        self.s = json.loads(self.file.read_text()) if self.file.exists() else {}
        self.stop = threading.Event()

    def tell(self, text: str) -> None:
        self.log(text.replace("\n", " | "))
        if self.tg:
            try:
                self.tg.send("PAPER ONLY | " + text)
            except Exception as e:
                self.log(f"alert not delivered: {e}")

    def tick(self, now: int | None = None) -> None:
        now = now or now_ms()
        for c, limit in STALE.items():
            hb = heartbeat(self.cfg, c)
            if hb is None:
                continue
            late = now - hb > limit
            if late and not self.s.get(f"{c}_down"):
                self.s[f"{c}_down"] = now
                self.tell(f"{c.upper()} STOPPED RESPONDING\nLast sign of life {pkt(hb)}. " + ("No scans or exits are running. Docker should restart it by itself." if c == "worker" else "Paper trading is not affected."))
            elif not late and self.s.pop(f"{c}_down", None):
                self.tell(f"{c.upper()} IS RUNNING AGAIN")
        if now - self.s.get("last_backup", 0) >= DAY and now - self.s.get("last_try", 0) >= HOUR and any(self.cfg.data_dir.glob("*.db")):
            self.s["last_try"] = now
            try:
                f = backup_archive(self.cfg, self.dest, now)
                self.s |= {"last_backup": now, "last_file": f.name, "failed": False}
                self.log(f"backup {f.name} {f.stat().st_size / 1e6:.1f} MB; removed {rotate(self.dest)}")
            except Exception as e:
                self.log(f"backup failed: {e}")
                if not self.s.get("failed"):
                    self.tell(f"BACKUP FAILED\n{type(e).__name__}: {str(e)[:200]}\nIt will be tried again every hour.")
                self.s["failed"] = True
        free = shutil.disk_usage(self.dest).free
        if free < 5e9 and not self.s.get("disk_low"):
            self.tell(f"DISK SPACE LOW\n{free / 1e9:.1f} GB left on the server.")
        self.s["disk_low"] = free < 5e9
        self.s["seen"] = now
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s))
        os.replace(tmp, self.file)

    def run(self) -> None:
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: self.stop.set())
        self.dest.mkdir(parents=True, exist_ok=True)
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:
                self.log(f"ops: {type(e).__name__}: {e}")
            self.stop.wait(60)
