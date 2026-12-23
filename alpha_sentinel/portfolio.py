"""One virtual account: risk engine, reservations, positions and append-only ledger.

State is persisted on every change inside a transaction. On restart it is rebuilt from
the ledger and reconciled; a mismatch raises instead of being repaired silently.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable

from . import broker
from .broker import Instrument, Quote
from .config import Config
from .db import DB, j
from .money import D, ONE, ZERO, cash, cash_against, floor_step, s
from .strategies.base import Candidate
from .timeutil import HOUR, period_end, period_start

MANUAL = ("DRAWDOWN_PAUSE", "EMERGENCY_HALT", "MANUAL_PAUSE")


@dataclass
class Env:
    """Everything a decision may use, captured once and stored with the decision."""
    now: int
    quote: Quote | None
    instrument: Instrument | None
    fx: Callable[[str], Decimal | None]
    corr: Callable[[str, str], float | None]
    freshness_ms: int
    data_problems: list[str] = field(default_factory=list)
    event_blocks: list[str] = field(default_factory=list)      # known events or incidents
    coverage_gaps: list[str] = field(default_factory=list)     # missing news coverage
    strategy_primary: bool = False
    score: int = 0
    score_detail: dict = field(default_factory=dict)
    latency_ms: int = 1500


class ReconcileError(Exception):
    pass


def _dec(d: dict, keys) -> dict:
    return d | {k: D(d[k]) for k in keys if d.get(k) is not None}


POS_DEC = ("qty", "open_qty", "entry", "stop", "target", "cost", "proceeds", "fees", "loss_per_unit", "planned_loss_usd",
           "cost_usd", "proceeds_usd", "fees_usd", "mae", "mfe", "slip_usd")
ORD_DEC = ("qty", "filled", "limit", "stop", "reserved", "risk_usd")


class Portfolio:
    def __init__(self, db: DB, cfg: Config, account_id: str, book: str, size: Decimal):
        self.db, self.cfg, self.id, self.book, self.size = db, cfg, account_id, book, size
        self.cash: dict[tuple[str, str], Decimal] = {}
        self.orders: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.risk = {"hwm": size, "opens": {}, "streak": 0, "ack_pause": False, "ack_halt_dd": None, "last_equity": size}
        self.halts: dict[str, dict] = {}
        self.marks: dict[tuple[str, str], tuple[Decimal, int]] = {}
        self.fx_last: dict[str, Decimal] = {"USD": ONE}
        self.alerts: list[dict] = []
        self.dirty_equity = True

    # -- lifecycle -------------------------------------------------------------------
    @classmethod
    def open(cls, db: DB, cfg: Config, book: str, size: Decimal, funding: dict[str, str], fx, now: int) -> "Portfolio":
        """Load an account, creating it once. `funding` maps venue -> quote currency."""
        aid = f"{book}:{size}"
        self = cls(db, cfg, aid, book, size)
        if db.one("SELECT 1 FROM accounts WHERE account_id=?", (aid,)):
            self._load()
            return self
        share = size / len(funding)
        rates = {ccy: fx(ccy) for ccy in funding.values()}
        if any(r is None or r <= 0 for r in rates.values()):
            raise ReconcileError(f"cannot fund {aid}: no conversion rate for {[c for c, r in rates.items() if not r]}")
        with db.tx():
            note = {"split": "equal across enabled venues", "rates_usd": {k: s(v) for k, v in rates.items()},
                    "assumption": "converted once at inception at the observed rate with no conversion fee; no later transfers"}
            db.x("INSERT INTO accounts VALUES(?,?,?,?,?)", (aid, book, s(size), now, j(note)))
            for venue, ccy in funding.items():
                self._post(now, venue, ccy, cash_against(share / rates[ccy]), "FUNDING", aid, f"{aid}|fund|{venue}", note)
            self.fx_last.update(rates)
            self._save_risk(now)
        self.mark(now, fx)
        return self

    def _load(self) -> None:
        d = self.db
        for r in d.all("SELECT venue,asset,amount FROM ledger WHERE account_id=? ORDER BY id", (self.id,)):
            k = (r["venue"], r["asset"])
            self.cash[k] = self.cash.get(k, ZERO) + D(r["amount"])
        for r in d.all("SELECT payload FROM positions WHERE account_id=? AND state='OPEN'", (self.id,)):
            p = _dec(json.loads(r["payload"]), POS_DEC)
            self.positions[p["position_id"]] = p
        for r in d.all("SELECT payload FROM orders WHERE account_id=? AND state='PENDING'", (self.id,)):
            o = _dec(json.loads(r["payload"]), ORD_DEC)
            self.orders[o["order_id"]] = o
        r = json.loads(d.val("SELECT payload FROM risk_state WHERE account_id=?", (self.id,)))
        self.risk = r | {"hwm": D(r["hwm"]), "last_equity": D(r["last_equity"]),
                         "opens": {k: {"start": v["start"], "equity": D(v["equity"])} for k, v in r["opens"].items()}}
        self.fx_last = {k: D(v) for k, v in r["fx_last"].items()}
        self.marks = {tuple(k.split("|", 1)): (D(v[0]), v[1]) for k, v in r["marks"].items()}
        for h in d.all("SELECT * FROM halts WHERE account_id=? AND cleared_at IS NULL", (self.id,)):
            self.halts[h["kind"]] = h
        self.reconcile()

    def reconcile(self) -> None:
        """Ledger inventory must equal open positions; cash must never be negative."""
        inv: dict[tuple[str, str], Decimal] = {}
        for p in self.positions.values():
            k = (p["venue"], "INV:" + p["symbol"])
            inv[k] = inv.get(k, ZERO) + p["open_qty"]
        for (venue, asset), amt in self.cash.items():
            if asset.startswith("INV:"):
                if amt != inv.pop((venue, asset), ZERO):
                    raise ReconcileError(f"{self.id}: {asset} at {venue}: ledger {amt} differs from positions")
            elif amt < 0:
                raise ReconcileError(f"{self.id}: negative cash at {venue}: {amt} {asset}")
        if any(v != 0 for v in inv.values()):
            raise ReconcileError(f"{self.id}: positions without ledger entries: {inv}")

    # -- persistence helpers -----------------------------------------------------------
    def _post(self, ts, venue, asset, amount: Decimal, kind, ref, idem, detail=None) -> None:
        self.db.x("INSERT INTO ledger(account_id,ts,venue,asset,amount,kind,ref,idem,detail) VALUES(?,?,?,?,?,?,?,?,?)",
                  (self.id, ts, venue, asset, s(amount), kind, ref, idem, j(detail or {})))
        self.cash[(venue, asset)] = self.cash.get((venue, asset), ZERO) + amount

    def _save_risk(self, ts) -> None:
        p = self.risk | {"fx_last": self.fx_last, "marks": {f"{a}|{b}": v for (a, b), v in self.marks.items()
                                                           if any(q["venue"] == a and q["symbol"] == b for q in self.positions.values())}}
        self.db.x("INSERT INTO risk_state VALUES(?,?,?) ON CONFLICT(account_id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at",
                  (self.id, j(p), ts))

    def _save_order(self, o, state, ts, event, detail=None) -> None:
        o["state"] = state
        self.db.x("INSERT INTO orders VALUES(?,?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET state=excluded.state,payload=excluded.payload,updated_at=excluded.updated_at",
                  (o["order_id"], self.id, o["signal_id"], state, j(o), ts))
        n = self.db.val("SELECT COUNT(*) FROM order_events WHERE order_id=?", (o["order_id"],))
        self.db.x("INSERT INTO order_events(order_id,ts,event,detail,idem) VALUES(?,?,?,?,?)",
                  (o["order_id"], ts, event, j(detail or {}), f"{o['order_id']}|{n}"))

    def _save_pos(self, p, ts) -> None:
        self.db.x("INSERT INTO positions VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(position_id) DO UPDATE SET state=excluded.state,"
                  "closed_at=excluded.closed_at,payload=excluded.payload,updated_at=excluded.updated_at",
                  (p["position_id"], self.id, p["signal_id"], p["state"], p["opened_at"], p.get("closed_at"), j(p), ts))

    # -- valuation ------------------------------------------------------------------------
    def fx_of(self, ccy: str, fx=None) -> Decimal:
        if ccy == "USD":
            return ONE
        r = fx(ccy) if fx else None
        if r is not None and r > 0:
            self.fx_last[ccy] = r
        return self.fx_last[ccy]

    def valuation(self, now: int, fx=None) -> dict:
        cash_usd = sum((amt * self.fx_of(a, fx) for (_, a), amt in self.cash.items() if not a.startswith("INV:")), ZERO)
        dep, unreal, stale = ZERO, ZERO, False
        for p in self.positions.values():
            bid, ts = self.marks.get((p["venue"], p["symbol"]), (p["stop"], 0))
            stale |= now - ts > 2 * self.cfg.freshness.get(p["venue"], 5000) + 15 * 60_000 * bool(p.get("modelled"))
            v = p["open_qty"] * bid * (ONE - self.cfg.fee(p["venue"])) * self.fx_of(p["ccy"], fx)
            dep += v
            unreal += v - p["cost_usd"] * p["open_qty"] / p["qty"]
        return {"equity": cash(cash_usd + dep), "cash": cash(cash_usd), "deployed": cash(dep), "unrealized": cash(unreal), "stale": stale}

    def drawdown(self, equity: Decimal) -> Decimal:
        return max(ZERO, (self.risk["hwm"] - equity) / self.risk["hwm"])

    def mark(self, now: int, fx=None, record: bool = True) -> dict:
        """Revalue, update the high-water mark and evaluate every halt, even while paused."""
        v = self.valuation(now, fx)
        with self.db.tx():
            self.evaluate(now, v["equity"])
            if record:
                self.db.x("INSERT OR REPLACE INTO equity VALUES(?,?,?,?,?,?,?,?,?)",
                          (self.id, now, s(v["equity"]), s(v["cash"]), s(v["deployed"]), s(self.risk["hwm"]),
                           s(self.drawdown(v["equity"]).quantize(D("0.000001"))), s(v["unrealized"]), int(v["stale"])))
            self._save_risk(now)
        return v

    # -- risk state ------------------------------------------------------------------------
    def evaluate(self, now: int, equity: Decimal) -> None:
        R, r = self.cfg.risk, self.risk
        for kind in ("day", "week", "month"):
            st = period_start(now, kind)
            if r["opens"].get(kind, {}).get("start") != st:
                # The last known equity before the boundary opens the new period.
                r["opens"][kind] = {"start": st, "equity": r["last_equity"]}
        r["last_equity"] = equity
        r["hwm"] = max(r["hwm"], equity)
        dd = self.drawdown(equity)
        for k in [k for k, h in self.halts.items() if h["until"] is not None and h["until"] <= now]:
            self._clear(k, now, "expired")
        if dd < R.pause_at_drawdown:
            r["ack_pause"] = False
        if dd >= R.pause_at_drawdown and not r["ack_pause"]:
            self._halt("DRAWDOWN_PAUSE", now, None, f"drawdown {dd:.4%}")
        limit = R.halt_at_drawdown if r["ack_halt_dd"] is None else D(r["ack_halt_dd"]) + D("0.02")
        if dd >= limit:
            self._halt("EMERGENCY_HALT", now, None, f"drawdown {dd:.4%} from high-water mark {r['hwm']}")
        for kind, lim in (("day", R.daily_loss), ("week", R.weekly_loss), ("month", R.monthly_loss)):
            o = r["opens"][kind]["equity"]
            if o > 0 and (o - equity) / o >= lim:
                self._halt({"day": "DAILY_LOSS", "week": "WEEKLY_LOSS", "month": "MONTHLY_LOSS"}[kind], now, period_end(now, kind),
                           f"loss {(o - equity) / o:.4%}")
        if "EMERGENCY_HALT" in self.halts:
            for o in list(self.orders.values()):
                self._cancel(o, now, "EMERGENCY_HALT")
            for p in self.positions.values():
                if p.get("exiting") != "EMERGENCY_HALT":
                    p["exiting"] = "EMERGENCY_HALT"
                    self._save_pos(p, now)

    def _halt(self, kind, now, until, note) -> None:
        if kind in self.halts:
            return
        self.db.x("INSERT OR IGNORE INTO halts(account_id,kind,started_at,until,note) VALUES(?,?,?,?,?)", (self.id, kind, now, until, note))
        self.halts[kind] = {"kind": kind, "started_at": now, "until": until, "note": note}
        self.alerts.append({"type": "HALT", "account": self.id, "kind": kind, "until": until, "note": note, "ts": now,
                            "unfilled_exposure": [[p["symbol"], s(p["open_qty"])] for p in self.positions.values()]})

    def _clear(self, kind, now, note) -> None:
        self.db.x("UPDATE halts SET cleared_at=?, note=note||' | '||? WHERE account_id=? AND kind=? AND cleared_at IS NULL", (now, note, self.id, kind))
        self.halts.pop(kind, None)

    def pause(self, now: int, note: str) -> None:
        with self.db.tx():
            self._halt("MANUAL_PAUSE", now, None, note)
            for o in list(self.orders.values()):
                self._cancel(o, now, "MANUAL_PAUSE")

    def review(self, kind: str, now: int, note: str) -> None:
        """Owner review of a latched halt. The high-water mark is never changed."""
        if kind not in MANUAL or kind not in self.halts:
            raise ValueError(f"no active {kind} on {self.id}")
        if not note.strip():
            raise ValueError("a review note is required")
        if kind == "EMERGENCY_HALT" and self.positions:
            raise ValueError("liquidation is incomplete; exposure remains")
        with self.db.tx():
            self._clear(kind, now, "reviewed: " + note)
            if kind == "DRAWDOWN_PAUSE":
                self.risk["ack_pause"] = True
            if kind == "EMERGENCY_HALT":
                self.risk["ack_halt_dd"] = str(self.drawdown(self.risk["last_equity"]))
                self.risk["ack_pause"] = True
            self._save_risk(now)

    # -- decision -----------------------------------------------------------------------------
    def _committed(self) -> list[tuple[str, Decimal, Decimal]]:
        """(asset, usd exposure at cost, usd planned risk) of positions and pending reservations."""
        out = [(p["asset"], p["cost_usd"] * p["open_qty"] / p["qty"], p["planned_loss_usd"] * p["open_qty"] / p["qty"])
               for p in self.positions.values()]
        for o in self.orders.values():
            left = (o["qty"] - o["filled"]) / o["qty"]
            out.append((o["asset"], o["reserved"] * self.fx_of(o["ccy"]) * left, o["risk_usd"] * left))
        return out

    def free_cash(self, venue: str, ccy: str) -> Decimal:
        held = sum((o["reserved"] * (o["qty"] - o["filled"]) / o["qty"] for o in self.orders.values() if o["venue"] == venue), ZERO)
        return self.cash.get((venue, ccy), ZERO) - held

    def risk_fraction(self, equity: Decimal) -> Decimal:
        R = self.cfg.risk
        return R.reduced_risk_per_trade if self.drawdown(equity) >= R.reduce_at_drawdown else R.risk_per_trade

    def decide(self, c: Candidate, env: Env, primary: bool, min_score: int = 90) -> dict:
        """Evaluate every gate, record the decision once, and reserve capital if it passes."""
        prev = self.db.one("SELECT outcome, reasons FROM decisions WHERE signal_id=? AND account_id=?", (c.signal_id, self.id))
        if prev:
            return {"outcome": "DUPLICATE_SIGNAL", "reasons": ["DUPLICATE_SIGNAL"], "previous": prev["outcome"]}
        with self.db.tx():
            return self._decide(c, env, primary, min_score)

    def _decide(self, c: Candidate, env: Env, primary: bool, min_score: int) -> dict:
        R, now, q, ins = self.cfg.risk, env.now, env.quote, env.instrument
        v = self.valuation(now, env.fx)
        self.evaluate(now, v["equity"])
        eq = v["equity"]
        g: dict[str, list[str]] = {}
        g["strategy_eligible"] = [] if env.strategy_primary else ["STRATEGY_NOT_VALIDATED"]
        g["regime"] = [f"REGIME_{'INSUFFICIENT_HISTORY' if x is None else 'FAIL'}:{k}" for k, x in c.regime.items() if x is not True]
        g["trigger"] = [] if c.known_at <= now <= c.expires_at else ["SIGNAL_EXPIRED" if now > c.expires_at else "TRIGGER_NOT_CONFIRMED"]
        data = list(env.data_problems)
        data += ["NO_QUOTE"] if q is None else q.problems(now, env.freshness_ms)
        if ins is None:
            data.append("NO_INSTRUMENT")
        elif ins.status != "TRADING":
            data.append("NOT_TRADING")
        rate = env.fx(ins.quote) if ins else None
        if ins and (rate is None or rate <= 0):
            data.append("NO_FX_RATE")
        elif ins and abs(rate - ONE) > D("0.02"):
            data.append("QUOTE_CURRENCY_DEPEG")
        g["data_current"] = data
        g["events_clear"] = list(env.event_blocks)
        g["news_coverage"] = [f"COVERAGE:{x}" for x in env.coverage_gaps]
        plan, qty, order = None, ZERO, None
        px, liq, stopg, rr, cashg, corrg, riskg = [], [], [], [], [], [], []
        riskg += [f"HALT:{k}" for k in sorted(self.halts)]
        com = self._committed()
        if len(self.positions) + sum(1 for o in self.orders.values() if o["filled"] == 0) >= R.max_positions:
            riskg.append("MAX_POSITIONS")
        if any(a == c.asset for a, _, _ in com):
            riskg.append("DUPLICATE_ASSET")
        if q is None or ins is None or not q.asks or not q.bids or rate is None or rate <= 0:
            px.append("NO_EXECUTABLE_PRICE")
            liq.append("NO_BOOK")
        else:
            limit = floor_step(D(c.max_entry), ins.tick)
            stop = broker.stop_price(c.stop, ins.tick)
            fee, slip = self.cfg.fee(c.venue), self.cfg.ex("stop_slippage_bps")
            if q.ask > limit:
                px.append("PRICE_ABOVE_MAX_ENTRY")
            if q.bid <= stop:
                px.append("PRICE_AT_OR_BELOW_STOP")
            if q.spread_bps > D(self.cfg.raw["limits"]["max_spread_bps"]):
                liq.append("SPREAD_TOO_WIDE")
            worst = broker.make_plan(limit, stop, ins.tick, fee, slip, R.min_reward_risk)
            plan = broker.make_plan(q.ask, stop, ins.tick, fee, slip, R.min_reward_risk)
            if worst is None or plan is None:
                stopg.append("INVALID_STOP")
            else:
                if plan.rr < R.min_reward_risk:
                    rr.append("NET_RR_BELOW_2")
                if any(q.ask < D(x) < plan.target for x in c.overhead):
                    rr.append("OVERHEAD_RESISTANCE")
                # Risk is sized at the worst permitted entry, so any actual fill risks no more than budget.
                budget = eq * self.risk_fraction(eq)
                open_risk = sum((x for _, _, x in com), ZERO)
                cl = [x for a, _, x in com if self._linked(env.corr(a, c.asset))]
                room, croom = eq * R.max_open_risk - open_risk, eq * R.max_cluster_risk - sum(cl, ZERO)
                if room < budget / 2:
                    riskg.append("OPEN_RISK_LIMIT")
                if croom < budget / 2:
                    corrg.append("CLUSTER_RISK_LIMIT")
                unit = worst.loss_per_unit * rate
                caps = {"risk": max(ZERO, min(budget, room, croom)) / unit}
                per = limit * (ONE + fee)
                caps["venue_cash"] = max(ZERO, self.free_cash(c.venue, ins.quote)) / per
                caps["asset_exposure"] = max(ZERO, eq * R.max_asset_exposure - sum((e for a, e, _ in com if a == c.asset), ZERO)) / (per * rate)
                caps["deployed"] = max(ZERO, eq * R.max_deployed - sum((e for _, e, _ in com), ZERO)) / (per * rate)
                caps["depth"] = broker.depth_within(q.asks, lambda p: p <= limit) * R.max_depth_participation
                qty = floor_step(min(caps.values()), ins.lot)
                binding = min(caps, key=caps.get)
                if not px and (qty < ins.min_qty or qty * q.bid < ins.min_notional or qty <= 0):
                    code = {"venue_cash": cashg, "depth": liq}.get(binding, riskg)
                    code.append(f"BELOW_MIN_SIZE:{binding}")
                order = {"caps": {k: s(x) for k, x in caps.items()}, "binding": binding}
        g |= {"entry_price": px, "liquidity": liq, "valid_stop": stopg, "net_reward_risk": rr, "venue_cash": cashg,
              "correlation": corrg, "risk_limits": riskg}
        exempt = set() if primary else {"strategy_eligible", "news_coverage"}
        score_fail = primary and env.score < min_score
        reasons = [r for k, rs in g.items() if k not in exempt for r in rs] + (["SCORE_BELOW_90"] if score_fail else [])
        ok = not reasons
        label = "PRIMARY_A1" if primary else "EXPERIMENTAL_PRICE_ONLY"
        snap = {"equity": s(eq), "drawdown": str(self.drawdown(eq)), "candidate": c.to_dict(), "sizing": order, "qty": s(qty),
                "quote": None if q is None or not q.bids or not q.asks else
                {"bid": s(q.bid), "ask": s(q.ask), "ts": q.ts, "recv_ts": q.recv_ts, "seq": q.seq, "modelled": q.modelled},
                "plan": plan and {"entry": s(plan.entry), "stop": s(plan.stop), "target": s(plan.target), "net_rr": f"{plan.rr:.4f}",
                                  "loss_per_unit": s(plan.loss_per_unit)},
                "exempt_gates": sorted(exempt), "config": self.cfg.version}
        self.db.x("INSERT INTO decisions(signal_id,account_id,ts,outcome,label,score,score_detail,gates,reasons,snapshot) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (c.signal_id, self.id, now, "OPEN_ORDER" if ok else "NO_TRADE", label, env.score, j(env.score_detail), j(g), j(reasons), j(snap)))
        if ok:
            oid = hashlib.sha256(f"{self.id}|{c.signal_id}".encode()).hexdigest()[:20]
            o = {"order_id": oid, "signal_id": c.signal_id, "version_id": c.version_id, "family": c.family, "horizon": c.horizon,
                 "venue": c.venue, "symbol": c.symbol, "asset": c.asset, "ccy": ins.quote, "qty": qty, "filled": ZERO, "limit": limit,
                 "stop": stop, "tick": s(ins.tick), "lot": s(ins.lot), "active_at": now + env.latency_ms, "expires_at": c.expires_at,
                 "hold_ms": c.hold_ms, "overhead": c.overhead, "reserved": cash(qty * limit * (ONE + fee)),
                 "risk_usd": cash(qty * worst.loss_per_unit * rate), "label": label, "position_id": None, "modelled": q.modelled,
                 "features": {k: c.features.get(k) for k in ("atr_percentile",)}}
            self.orders[oid] = o
            self._save_order(o, "PENDING", now, "RESERVED", {"reserved": o["reserved"]})
        self._save_risk(now)
        return {"outcome": "OPEN_ORDER" if ok else "NO_TRADE", "reasons": reasons, "gates": g, "qty": qty, "plan": plan, "score": env.score}

    def _linked(self, corr: float | None) -> bool:
        """Unknown correlation is treated as fully correlated."""
        return corr is None or corr != corr or corr >= self.cfg.risk.cluster_correlation

    # -- execution ------------------------------------------------------------------------------
    def on_quote(self, q: Quote, now: int, fx=None) -> None:
        """Advance orders and exits with one observed book. Invalid books never fill anything."""
        if q.problems(now, self.cfg.freshness.get(q.venue, 5000)):
            return
        rel_o = [o for o in self.orders.values() if o["venue"] == q.venue and o["symbol"] == q.symbol]
        rel_p = [p for p in self.positions.values() if p["venue"] == q.venue and p["symbol"] == q.symbol]
        if not rel_o and not rel_p:
            return
        with self.db.tx():
            self.marks[(q.venue, q.symbol)] = (q.bid, q.ts)
            for p in rel_p:
                self._exit(p, q, now, fx)
            for o in rel_o:
                self._enter(o, q, now, fx)
            self._save_risk(now)

    def expire(self, now: int) -> None:
        for o in list(self.orders.values()):
            if now > o["expires_at"]:
                with self.db.tx():
                    self._cancel(o, now, "ENTRY_EXPIRED")

    def _cancel(self, o, now, why) -> None:
        self.orders.pop(o["order_id"], None)
        self._save_order(o, "FILLED_PARTIAL" if o["filled"] > 0 else "CANCELLED", now, why, {"filled": o["filled"]})
        if o["filled"] == 0:
            self.alerts.append({"type": "INVALIDATED", "account": self.id, "signal_id": o["signal_id"], "symbol": o["symbol"], "reason": why, "ts": now})

    def _fill(self, kind, p, oid, side, f, q, now, reason, fx) -> tuple[Decimal, Decimal, Decimal]:
        fee = cash(f.qty * f.price * self.cfg.fee(q.venue))
        gross = f.qty * f.price
        rate = self.fx_of(p["ccy"], fx)
        n = self.db.val("SELECT COUNT(*) FROM fills WHERE position_id=?", (p["position_id"],))
        fid = f"{p['position_id']}-{n}"
        self.db.x("INSERT INTO fills VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (fid, self.id, p["position_id"], oid, side, now, q.ts, q.venue, q.symbol, s(f.qty), s(f.price), s(fee), s(q.mid), reason, s(rate)))
        sign = -1 if side == "BUY" else 1
        amt = cash_against(sign * gross)
        self._post(now, q.venue, p["ccy"], amt, kind, fid, fid + "|cash", {"price": f.price, "qty": f.qty})
        self._post(now, q.venue, p["ccy"], -fee, "FEE", fid, fid + "|fee")
        self._post(now, q.venue, "INV:" + p["symbol"], -sign * f.qty, kind, fid, fid + "|inv")
        p["slip_usd"] += cash(abs(f.price - q.mid) * f.qty * rate)
        return abs(amt), fee, rate

    def _enter(self, o, q: Quote, now: int, fx) -> None:
        if q.ts < o["active_at"]:
            return  # simulated latency: an earlier book cannot fill this order
        if now > o["expires_at"]:
            self._cancel(o, now, "ENTRY_EXPIRED")
            return
        if self.halts:
            self._cancel(o, now, "HALTED")
            return
        if q.bid <= o["stop"]:
            self._cancel(o, now, "STOP_BREACHED_BEFORE_ENTRY")
            return
        lot, tick, fee = D(o["lot"]), D(o["tick"]), self.cfg.fee(q.venue)
        f = broker.buy(q, o["qty"] - o["filled"], o["limit"], self.cfg.risk.max_depth_participation, lot)
        if f.qty <= 0:
            return
        p = self.positions.get(o["position_id"]) if o["position_id"] else None
        q0, c0 = (p["qty"], p["entry"] * p["qty"]) if p else (ZERO, ZERO)
        avg = (c0 + f.qty * f.price) / (q0 + f.qty)
        plan = broker.make_plan(avg, o["stop"], tick, fee, self.cfg.ex("stop_slippage_bps"), self.cfg.risk.min_reward_risk)
        if any(avg < D(x) < plan.target for x in o["overhead"]):
            self._cancel(o, now, "OVERHEAD_RESISTANCE_AT_FILL")
            return
        if p is None:
            pid = "P" + o["order_id"]
            p = {"position_id": pid, "signal_id": o["signal_id"], "version_id": o["version_id"], "family": o["family"], "horizon": o["horizon"],
                 "venue": o["venue"], "symbol": o["symbol"], "asset": o["asset"], "ccy": o["ccy"], "label": o["label"], "lot": o["lot"],
                 "state": "OPEN", "opened_at": now, "deadline": now + o["hold_ms"], "qty": ZERO, "open_qty": ZERO, "entry": ZERO,
                 "stop": o["stop"], "max_entry": s(o["limit"]), "cost": ZERO, "proceeds": ZERO, "fees": ZERO, "cost_usd": ZERO, "proceeds_usd": ZERO,
                 "fees_usd": ZERO, "slip_usd": ZERO, "mae": f.price, "mfe": f.price, "exiting": None, "modelled": o["modelled"],
                 "planned_loss_usd": ZERO}
            self.positions[pid] = p
            o["position_id"] = pid
        amt, feeamt, rate = self._fill("BUY", p, o["order_id"], "BUY", f, q, now, "ENTRY", fx)
        p["qty"] += f.qty
        p["open_qty"] += f.qty
        p["entry"], p["target"], p["loss_per_unit"] = avg, plan.target, plan.loss_per_unit
        p["cost"] += amt + feeamt
        p["fees"] += feeamt
        p["cost_usd"] += cash((amt + feeamt) * rate)
        p["fees_usd"] += cash(feeamt * rate)
        p["planned_loss_usd"] = cash(p["qty"] * plan.loss_per_unit * rate)
        p["net_rr"] = f"{plan.rr:.4f}"
        self._save_pos(p, now)
        o["filled"] += f.qty
        done = o["filled"] >= o["qty"]
        if done:
            self.orders.pop(o["order_id"])
        self._save_order(o, "FILLED" if done else "PENDING", now, "FILL", {"qty": f.qty, "price": f.price})
        if q0 == 0:
            self.alerts.append({"type": "OPENED", "account": self.id, "position": dict(p), "ts": now})

    def _exit(self, p, q: Quote, now: int, fx) -> None:
        bid = q.bid
        p["mae"], p["mfe"] = min(p["mae"], bid), max(p["mfe"], bid)
        if not p["exiting"]:
            if bid <= p["stop"]:
                p["exiting"] = "STOP"
            elif bid >= p["target"]:
                pass
            elif now >= p["deadline"]:
                p["exiting"] = "TIME"
            else:
                return
        # Any exit cancels the unfilled remainder of its entry: never add to a position being closed.
        for o in [o for o in self.orders.values() if o["position_id"] == p["position_id"]]:
            self._cancel(o, now, "EXIT_STARTED")
        why = p["exiting"] or "TARGET"
        part = self.cfg.risk.max_depth_participation if why == "TARGET" else ONE
        slip = self.cfg.ex("liquidation_slippage_bps" if why == "EMERGENCY_HALT" else "stop_slippage_bps")
        f = broker.sell(q, p["open_qty"], p["target"] if why == "TARGET" else None, part, D(p["lot"]), slip)
        if f.qty <= 0:
            self._save_pos(p, now)
            return
        amt, feeamt, rate = self._fill("SELL", p, None, "SELL", f, q, now, why, fx)
        p["open_qty"] -= f.qty
        p["proceeds"] += amt - feeamt
        p["fees"] += feeamt
        p["proceeds_usd"] += cash((amt - feeamt) * rate)
        p["fees_usd"] += cash(feeamt * rate)
        if p["open_qty"] == 0:
            pnl = p["proceeds_usd"] - p["cost_usd"]
            p |= {"state": "CLOSED", "closed_at": now, "exit_reason": why, "pnl_usd": s(pnl), "r": f"{pnl / p['planned_loss_usd']:.6f}",
                  "exit": s(p["proceeds"] / p["qty"])}
            self.positions.pop(p["position_id"])
            self.risk["streak"] = 0 if pnl >= 0 else self.risk["streak"] + 1
            if self.risk["streak"] >= self.cfg.risk.consecutive_losses:
                self._halt("LOSS_STREAK", now, now + self.cfg.risk.loss_streak_pause_hours * HOUR, "3 consecutive net losses")
                self.risk["streak"] = 0
            self.alerts.append({"type": "CLOSED", "account": self.id, "position": dict(p), "ts": now})
        self._save_pos(p, now)

    def take_alerts(self) -> list[dict]:
        a, self.alerts = self.alerts, []
        return a
