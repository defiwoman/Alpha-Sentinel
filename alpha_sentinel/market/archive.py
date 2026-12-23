"""Binance public historical archive (the official data.binance.vision bucket).

Real candles including delisted pairs. Each zip is checked against its published
SHA-256. Higher timeframes are aggregated from 15m so every timeframe agrees.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..http_client import FeedError, PublicHttp
from ..timeutil import from_ms, now_ms
from .series import Series

BASE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
COLS = ("t", "o", "h", "l", "c", "v", "qv", "n", "tb")


class Archive:
    def __init__(self, root: Path, http: PublicHttp | None = None, workers: int = 32):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.http = http or PublicHttp(timeout=60)
        self.workers = workers

    def listing(self, prefix: str, delimiter: str = "/") -> list[str]:
        out, marker = [], ""
        while True:
            p = {"prefix": prefix, "delimiter": delimiter}
            if marker:
                p["marker"] = marker
            x = self.http.get(BASE, p).text
            keys = re.findall(r"<(?:Key|CommonPrefixes><Prefix)>([^<]+)", x)
            out += keys
            if "<IsTruncated>true" not in x or not keys:
                return out
            m = re.search(r"<NextMarker>([^<]+)", x)
            marker = m.group(1) if m else keys[-1]

    def symbols(self, quote: str = "USDT") -> list[str]:
        syms = [k.rstrip("/").split("/")[-1] for k in self.listing("data/spot/monthly/klines/")]
        return sorted(x for x in syms if x.endswith(quote) and x.isascii())

    def _fetch_zip(self, key: str) -> tuple[np.ndarray, str]:
        blob = self.http.get(f"{BASE}/{key}").content
        want = self.http.get(f"{BASE}/{key}.CHECKSUM").text.split()[0]
        got = hashlib.sha256(blob).hexdigest()
        if want != got:
            raise FeedError(f"checksum mismatch: {key}")
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            text = z.read(z.namelist()[0]).decode()
        rows = []
        for line in text.splitlines():
            f = line.split(",")
            if not f[0].isdigit():
                continue
            t = int(f[0])
            if t > 10 ** 14:  # microseconds from 2025 onwards
                t //= 1000
            rows.append((t, *map(float, (f[1], f[2], f[3], f[4], f[5], f[7], f[8], f[9]))))
        return np.array(rows, dtype=float).reshape(-1, 9), got

    def path(self, symbol: str, tf: str) -> Path:
        return self.root / tf / f"{symbol}.npz"

    def update(self, symbol: str, tf: str, start_month: str = "2017-01", end_month: str = "9999-12") -> dict:
        """Download any missing monthly files (incremental and resumable)."""
        p = self.path(symbol, tf)
        p.parent.mkdir(parents=True, exist_ok=True)
        man_p = p.with_suffix(".json")
        man = json.loads(man_p.read_text()) if man_p.exists() else {"files": {}}
        keys = [k for k in self.listing(f"data/spot/monthly/klines/{symbol}/{tf}/") if k.endswith(".zip")]
        keys = [k for k in keys if start_month <= k[-11:-4] <= end_month and k not in man["files"]]
        if not keys:
            return man
        with ThreadPoolExecutor(8) as ex:
            parts = list(ex.map(self._fetch_zip, keys))
        arrs = [a for a, _ in parts]
        if p.exists():
            with np.load(p) as z:
                arrs.append(z["a"])
        a = np.concatenate(arrs)
        a = a[np.unique(a[:, 0], return_index=True)[1]]
        with open(p, "wb") as f:
            np.savez_compressed(f, a=a)
        man["files"].update({k: h for k, (_, h) in zip(keys, parts)})
        man["updated"] = now_ms()
        man_p.write_text(json.dumps(man))
        return man

    def update_many(self, symbols, tf: str, start_month: str, progress=print) -> dict[str, str]:
        errors, done = {}, 0

        def one(sym):
            try:
                self.update(sym, tf, start_month)
            except Exception as e:  # recorded and reported, never hidden
                errors[sym] = str(e)

        with ThreadPoolExecutor(self.workers // 4) as ex:
            for _ in ex.map(one, symbols):
                done += 1
                if done % 50 == 0:
                    progress(f"{tf}: {done}/{len(symbols)}, errors {len(errors)}")
        return errors

    def load(self, symbol: str, tf: str = "15m") -> Series:
        with np.load(self.path(symbol, tf)) as z:
            a = z["a"]
        return Series.from_rows(a, tf, venue="binance", symbol=symbol)

    def has(self, symbol: str, tf: str) -> bool:
        return self.path(symbol, tf).exists()

    def span(self, symbol: str, tf: str) -> str:
        x = self.load(symbol, tf)
        return f"{from_ms(int(x.t[0])).date()}..{from_ms(int(x.t[-1])).date()} n={len(x)} gaps={x.gap_count()}"
