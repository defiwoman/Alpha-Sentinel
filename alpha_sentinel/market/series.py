"""Column arrays of completed candles, with causal alignment helpers."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..timeutil import TF_MS

_WEEK_OFFSET = 4 * 86_400_000  # 1970-01-05 was a Monday


@dataclass
class Series:
    tf: str
    venue: str
    symbol: str
    t: np.ndarray  # open time ms
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray
    c: np.ndarray
    v: np.ndarray
    qv: np.ndarray
    n: np.ndarray
    tb: np.ndarray  # taker buy base volume; NaN where the venue does not publish it

    @classmethod
    def from_rows(cls, a: np.ndarray, tf: str, venue: str, symbol: str) -> "Series":
        a = np.asarray(a, dtype=float).reshape(-1, 9)
        return cls(tf, venue, symbol, a[:, 0].astype(np.int64), *(a[:, i].copy() for i in range(1, 9)))

    def __len__(self) -> int:
        return len(self.t)

    @property
    def ms(self) -> int:
        return TF_MS[self.tf]

    @property
    def ct(self) -> np.ndarray:
        """Instant at which each bar became complete and therefore knowable."""
        return self.t + self.ms

    def cut(self, a: int | None, b: int | None) -> "Series":
        return Series(self.tf, self.venue, self.symbol, *(getattr(self, k)[a:b] for k in
                      ("t", "o", "h", "l", "c", "v", "qv", "n", "tb")))

    def until(self, known_at: int) -> "Series":
        """Only bars completed at or before known_at."""
        return self.cut(None, int(np.searchsorted(self.ct, known_at, side="right")))

    def idx_at(self, known_at) -> np.ndarray:
        """Index of the last bar completed at or before each instant (-1 if none)."""
        return np.searchsorted(self.ct, known_at, side="right") - 1

    def gap_count(self) -> int:
        return int(np.sum(np.diff(self.t) != self.ms)) if len(self) > 1 else 0

    def recent_gap(self, bars: int) -> bool:
        d = np.diff(self.t[-bars:])
        return bool(np.any(d != self.ms))

    def problems(self) -> list[str]:
        """Impossible bars. A feed with any of these is not usable."""
        out = []
        if np.any(np.diff(self.t) <= 0):
            out.append("non-monotonic time")
        if np.any(self.t % self.ms != (_WEEK_OFFSET if self.tf == "1w" else 0)):
            out.append("misaligned bars")
        if np.any((self.h < np.maximum(self.o, self.c)) | (self.l > np.minimum(self.o, self.c)) | (self.l <= 0)):
            out.append("invalid OHLC")
        if np.any(self.v < 0):
            out.append("negative volume")
        return out

    def resample(self, tf: str, require_full: bool = True) -> "Series":
        """Aggregate to a higher timeframe. Buckets with missing bars at the live edge are dropped;
        interior buckets are kept if at least 90% complete, mirroring exchange candles."""
        ms = TF_MS[tf]
        off = _WEEK_OFFSET if tf == "1w" else 0
        if len(self) == 0:
            return Series.from_rows(np.empty((0, 9)), tf, self.venue, self.symbol)
        b = (self.t - off) // ms
        start = np.flatnonzero(np.r_[True, np.diff(b) != 0])
        end = np.r_[start[1:], len(b)]
        cnt = end - start
        t = b[start] * ms + off
        need = ms // self.ms
        keep = cnt >= (0.9 * need if require_full else 1)
        last_done = self.t[-1] + self.ms >= t[-1] + ms
        keep[-1] &= last_done
        add = np.add.reduceat
        rows = np.column_stack([t, self.o[start], np.maximum.reduceat(self.h, start), np.minimum.reduceat(self.l, start),
                                self.c[end - 1], add(self.v, start), add(self.qv, start), add(self.n, start), add(self.tb, start)])
        return Series.from_rows(rows[keep], tf, self.venue, self.symbol)
