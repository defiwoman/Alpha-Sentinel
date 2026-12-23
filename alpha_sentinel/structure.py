"""Causal market structure: pivots carry the bar at which they became knowable."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

WING = 3  # bars needed on each side of a pivot


@dataclass(frozen=True)
class Pivot:
    i: int        # bar of the extreme
    known: int    # bar whose close confirmed it (i + wing)
    price: float
    kind: str     # "H" or "L"


def pivots(h: np.ndarray, l: np.ndarray, wing: int = WING) -> list[Pivot]:
    """Fractal pivots. A high must strictly exceed the wing before it and be >= the wing after."""
    out: list[Pivot] = []
    n = len(h)
    if n < 2 * wing + 1:
        return out
    W = np.lib.stride_tricks.sliding_window_view
    hw, lw = W(h, wing), W(l, wing)
    i = np.arange(wing, n - wing)
    ph = (h[i] > hw[i - wing].max(1)) & (h[i] >= hw[i + 1].max(1))
    pl = (l[i] < lw[i - wing].min(1)) & (l[i] <= lw[i + 1].min(1))
    for k in i[ph | pl]:
        k = int(k)
        if ph[k - wing]:
            out.append(Pivot(k, k + wing, float(h[k]), "H"))
        if pl[k - wing]:
            out.append(Pivot(k, k + wing, float(l[k]), "L"))
    return out


class PivotIndex:
    """Answers 'what was known at bar k' without exposing later pivots."""

    def __init__(self, h, l, c, wing: int = WING):
        ps = pivots(h, l, wing)
        self.hi = [p for p in ps if p.kind == "H"]
        self.lo = [p for p in ps if p.kind == "L"]
        self._hk = np.array([p.known for p in self.hi], dtype=int)
        self._lk = np.array([p.known for p in self.lo], dtype=int)
        self.c = c

    def highs(self, k: int, last: int | None = None) -> list[Pivot]:
        e = int(np.searchsorted(self._hk, k, side="right"))
        return self.hi[max(0, e - last) if last else 0:e]

    def lows(self, k: int, last: int | None = None) -> list[Pivot]:
        e = int(np.searchsorted(self._lk, k, side="right"))
        return self.lo[max(0, e - last) if last else 0:e]

    def overhead(self, k: int, above: float, lookback: int = 300) -> list[float]:
        """Confirmed swing highs above a price, not since closed through, as known at bar k."""
        out = []
        for p in self.highs(k):
            if p.i >= k - lookback and p.price > above and not np.any(self.c[p.i + 1:k + 1] > p.price):
                out.append(p.price)
        return sorted(out)


def zigzag(h, l, atr, mult: float = 3.0) -> list[Pivot]:
    """Alternating swings. A swing is confirmed (known) only when price reverses mult*ATR from it."""
    out: list[Pivot] = []
    H, L, A = h.tolist(), l.tolist(), atr.tolist()
    s = next((i for i, a in enumerate(A) if a == a), None)
    if s is None:
        return out
    up, hi_i, lo_i = None, s, s
    for i in range(s + 1, len(H)):
        thr = mult * A[i]
        if up is not False and H[i] > H[hi_i]:
            hi_i = i
        if up is not True and L[i] < L[lo_i]:
            lo_i = i
        if up is not False and i > hi_i and H[hi_i] - L[i] >= thr:
            out.append(Pivot(hi_i, i, H[hi_i], "H"))
            up, lo_i = False, min(range(hi_i + 1, i + 1), key=L.__getitem__)
        elif up is not True and i > lo_i and H[i] - L[lo_i] >= thr:
            out.append(Pivot(lo_i, i, L[lo_i], "L"))
            up, hi_i = True, max(range(lo_i + 1, i + 1), key=H.__getitem__)
    return out
