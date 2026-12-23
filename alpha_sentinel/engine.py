"""Forward paper engine: scan completed bars, decide, simulate, monitor exits.

One process owns the databases. Market data, the primary account set and the experimental
shadow books live in separate files. Nothing here can send an order anywhere.
"""
from __future__ import annotations

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import preflight, scoring
from .adapters import ADAPTERS
from .adapters.ws import BinanceStream
from .broker import depth_within
from .config import Config
from .db import DB, j
from .http_client import PublicHttp
from .market import store, universe
from .money import D, ONE
from .news import feeds
from .notify import enqueue
from .portfolio import Env, Portfolio
from .reports import closed
from .research.stats import summarize
from .strategies.base import Candidate, SymbolContext, regime
from .strategies.registry import BOOKS, STRATEGIES, register
from .timeutil import DAY, HOUR, MIN, from_ms, now_ms, pkt

TFS = ("1d", "4h", "1h", "15m")


class Engine:
    def __init__(self, cfg: Config, http: PublicHttp | None = None, adapters: dict | None = None, clock=now_ms, dbs: dict | None = None,
                 use_ws: bool = False, log=print):
        self.cfg, self.clock, self.log = cfg, clock, log
        self.http = http or PublicHttp()
        # Execution venues plus Coinbase as an independent price check.
        self.ad = adapters if adapters is not None else {v: ADAPTERS[v](self.http) for v in dict.fromkeys((*cfg.venues, "kraken", "coinbase"))}  # Kraken also supplies the stablecoin rates
        dbs = dbs or {n: DB(cfg.db(n), n) for n in ("market", "primary", "experimental")}
        self.mkt, self.primary, self.exp = dbs["market"], dbs["primary"], dbs["experimental"]
        for d in {id(x): x for x in (self.primary, self.exp)}.values():
            register(d, clock())
        self.instruments: dict[str, dict] = {}
        self.books: dict[str, tuple[DB, tuple[str, ...], list[Portfolio]]] = {}
        self.use_ws, self.ws, self._last_monitor = use_ws, None, 0
        self.beat = lambda: None  # the worker records a heartbeat here, also during long scans
        self._load_instruments()

    # -- setup ---------------------------------------------------------------------------------
    def _load_instruments(self) -> None:
        for r in self.mkt.all("SELECT venue, symbol, asset FROM instruments"):
            self.instruments.setdefault(r["venue"], {})[r["asset"]] = store.instrument(self.mkt, r["venue"], r["symbol"])

    def fx(self, ccy: str):
        return store.fx_rate(self.mkt, ccy, self.clock())

    def refresh_venues(self) -> dict[str, str]:
        """Instruments, trading status and clock skew for every venue. Failures are recorded, not hidden."""
        out = {}
        for v, ad in self.ad.items():
            now, feed = self.clock(), f"venue_{v}"
            try:
                skew = ad.clock_skew()
                if abs(skew) > self.cfg.raw["limits"]["max_clock_skew_ms"]:
                    raise RuntimeError(f"clock differs from venue by {skew} ms")
                if v == "kraken" and hasattr(ad, "system_status") and (st := ad.system_status()) != "online":
                    raise RuntimeError(f"system status {st}")
                ins = ad.instruments()
                store.save_instruments(self.mkt, ins.values(), now)
                self.instruments[v] = {i.asset: i for i in ins.values()}
                self.mkt.feed_ok(feed, "venue", 90 * MIN, f"{len(ins)} spot pairs, clock skew {skew} ms", now)
                out[v] = "ok"
            except Exception as e:
                self.mkt.feed_fail(feed, "venue", 90 * MIN, f"{type(e).__name__}: {e}", now)
                out[v] = str(e)
        return out

    def refresh_fx(self) -> None:
        now = self.clock()
        try:
            r = store.update_fx(self.mkt, self.ad["kraken"], now)
            self.mkt.feed_ok("fx", "market", store.FX_MAX_AGE, j(r), now)
        except Exception as e:
            self.mkt.feed_fail("fx", "market", store.FX_MAX_AGE, f"{type(e).__name__}: {e}", now)

    def open_books(self) -> None:
        """Create or reload accounts. Creation needs a clean preflight of every venue and required feed,
        so an unreachable exchange can never be given virtual capital. Until then it waits."""
        if self.books:
            return
        now = self.clock()
        fund = {v: self.ad[v].quote for v in self.cfg.venues}
        prim = tuple(r["version_id"] for r in self.primary.all("SELECT version_id FROM strategies WHERE status='primary'"))
        books = {"primary": (self.primary, prim)} | {b: (self.exp, vs) for b, vs in BOOKS.items()}
        new = []
        for name, (db, _) in books.items():
            for z in self.cfg.sizes:
                aid = f"{name}:{z}"
                if not db.one("SELECT 1 FROM accounts WHERE account_id=?", (aid,)):
                    new.append(aid)
                elif lost := {r["venue"] for r in db.all("SELECT DISTINCT venue FROM ledger WHERE account_id=? AND kind='FUNDING'", (aid,))} - set(fund):
                    raise RuntimeError(f"{aid} holds virtual capital at {', '.join(sorted(lost))}, which is no longer enabled. Enable it again; venues are fixed at inception.")
        if new:
            r = preflight.check(self.cfg, self.ad, self.mkt, self.clock, self.fx)
            preflight.save(self.mkt, r)
            if not r["ok"]:
                raise preflight.PreflightError(f"{len(new)} accounts wait for: {', '.join(r['failed'])}")
        ready = {}
        for name, (db, vs) in books.items():
            ready[name] = (db, vs, [Portfolio.open(db, self.cfg, name, z, fund, self.fx, now) for z in self.cfg.sizes])
        self.books = ready

    def portfolios(self):
        return [p for _, _, ps in self.books.values() for p in ps]

    # -- quotes and monitoring -------------------------------------------------------------------
    def quote(self, venue: str, symbol: str):
        budget = self.cfg.freshness[venue]
        if self.ws and venue == "binance" and (q := self.ws.get(symbol, budget)):
            return q
        return self.ad[venue].book(symbol)

    def active_symbols(self) -> set[tuple[str, str]]:
        return {(x["venue"], x["symbol"]) for p in self.portfolios() for x in (*p.positions.values(), *p.orders.values())}

    def monitor(self) -> None:
        """Protective exits and pending entries. Runs regardless of pauses, news or coverage."""
        self._last_monitor = self.clock()
        self.beat()
        active = self.active_symbols()
        idle = [v for v in self.cfg.venues if v not in {a for a, _ in active}]
        # Quotes are only polled while something is open. An idle venue is neither healthy nor late.
        self.mkt.x(f"DELETE FROM feeds WHERE feed IN ({','.join('?' * len(idle))})", [f"quotes_{v}" for v in idle])
        for venue, sym in active:
            feed = f"quotes_{venue}"
            try:
                q = self.quote(venue, sym)
                store.save_quote(self.mkt, q)
                self.mkt.feed_ok(feed, "market", 2 * MIN, sym, self.clock())
            except Exception as e:
                self.mkt.feed_fail(feed, "market", 2 * MIN, f"{sym}: {type(e).__name__}: {e}", self.clock())
                continue
            now = self.clock()
            for p in self.portfolios():
                p.on_quote(q, now, self.fx)
        now = self.clock()
        for p in self.portfolios():
            p.expire(now)
        self.dispatch_alerts()

    def mark_all(self) -> None:
        now = self.clock()
        for p in self.portfolios():
            p.mark(now, self.fx)
        self.dispatch_alerts()

    # -- scanning -----------------------------------------------------------------------------------
    def _context(self, asset: str, venue: str, symbol: str, bar_close: int) -> tuple[SymbolContext, list[str]]:
        fr, probs = {}, []
        for tf in TFS:
            s = store.load(self.mkt, venue, symbol, tf, 1500, until=bar_close)
            fr[tf] = s = s.until(bar_close)
            probs += store.series_problems(s, bar_close)
        return SymbolContext(asset, fr), probs

    def _sync(self, venue: str, symbol: str) -> str | None:
        try:
            for tf in TFS:
                store.sync(self.mkt, self.ad[venue], symbol, tf, self.clock())
            return None
        except Exception as e:
            return f"{type(e).__name__}: {e}"

    def normalized(self, venue: str, symbol: str, ctx: SymbolContext, q) -> bool | None:
        """Post-event check: spread and latest range both within 1.5x their recent norm."""
        E = self.cfg.raw["events"]
        r = [float((D(x["ask"]) - D(x["bid"])) / D(x["bid"])) for x in
             self.mkt.all("SELECT bid, ask FROM quotes WHERE venue=? AND symbol=? AND recv_ts>?", (venue, symbol, self.clock() - DAY))]
        t = ctx["15m"]
        if len(r) < 20 or q is None or len(t.s) < 20 or np.isnan(t.atr[-2]):
            return None
        sp = float((q.ask - q.bid) / q.bid)
        return sp <= E["normalize_spread_multiple"] * float(np.median(r)) and (t.s.h[-1] - t.s.l[-1]) <= E["normalize_atr_multiple"] * t.atr[-2]

    def systemic_blocks(self, btc: SymbolContext | None) -> list[str]:
        out = []
        for ccy in ("USDT", "USDC"):
            r = self.fx(ccy)
            if r is None:
                out.append(f"STABLECOIN_RATE_UNKNOWN:{ccy}")
            elif abs(r - ONE) > D("0.02"):
                out.append(f"STABLECOIN_STRESS:{ccy}")
        if btc is not None and len(btc["1h"].s) >= 4:
            s = btc["1h"].s
            if s.c[-1] / np.max(s.h[-4:]) - 1 <= -0.05:
                out.append("BTC_LIQUIDITY_SHOCK")
        return out

    def scan(self, bar_close: int) -> dict:
        """Evaluate one completed 15m bar across the universe."""
        targets, uni = universe.current(self.mkt, self.cfg.raw["universe"]["core"], {v: m for v, m in self.instruments.items() if v in self.cfg.venues})
        by_asset: dict[str, list[tuple[str, str]]] = {}
        for a, v, sym in targets:
            by_asset.setdefault(a, []).append((v, sym))
        order = sorted(by_asset, key=lambda a: (a != "BTC", a not in self.cfg.raw["universe"]["core"], a))
        btc_ctx: dict[str, SymbolContext] = {}
        unscanned: dict[str, str] = {}
        regimes, found = Counter(), []
        scanned, seasoned, young = set(), set(), {}
        for asset in order:
            if self.clock() - self._last_monitor > 10_000:
                self.monitor()
            vs = by_asset[asset]
            with ThreadPoolExecutor(len(vs)) as ex:
                errs = list(ex.map(lambda x: self._sync(*x), vs))
            for (venue, sym), err in zip(vs, errs):
                feed = f"candles_{venue}"
                if err:
                    self.mkt.feed_fail(feed, "market", 40 * MIN, f"{sym}: {err}", self.clock())
                    unscanned[f"{asset}@{venue}"] = err
                    continue
                self.mkt.feed_ok(feed, "market", 40 * MIN, sym, self.clock())
                ctx, probs = self._context(asset, venue, sym, bar_close)
                if asset == "BTC":
                    btc_ctx[venue] = ctx
                if any(p.startswith(("NO_CANDLES", "CANDLES_NOT_CURRENT")) for p in probs):
                    unscanned[f"{asset}@{venue}"] = ", ".join(probs)
                    continue
                btc = btc_ctx.get(venue) or next(iter(btc_ctx.values()), None)
                scanned.add(asset)
                U = self.cfg.raw["universe"]
                if asset not in U["core"] and len(ctx["1d"].s) < U["min_history_days"]:
                    young[asset] = max(young.get(asset, 0), len(ctx["1d"].s))
                    continue  # research watchlist: too new to trade
                seasoned.add(asset)
                for k, v in regime(ctx, btc, bar_close).items():
                    if v is not True:
                        regimes[f"{'REGIME_FAIL' if v is False else 'INSUFFICIENT_HISTORY'}:{k}"] += 1
                for st in STRATEGIES.values():
                    if not st.confirm:
                        found += [(c, ctx, probs) for c in st.detect(ctx, btc, bar_close - 1) if c.known_at == bar_close]
        for asset, vs in by_asset.items():  # assets with no venue able to serve them
            if asset not in scanned and not any(k.startswith(asset + "@") for k in unscanned):
                unscanned[asset] = "no venue"
        for asset, days in young.items():
            if asset not in seasoned:
                universe.set_watchlist(self.mkt, uni, asset, days, self.cfg.raw["universe"]["min_history_days"])
        missing = [a for a in self.cfg.raw["universe"]["core"] if a not in by_asset]
        for a in missing:
            unscanned[a] = "no verified spot listing on an enabled venue"
        sysb = self.systemic_blocks(next(iter(btc_ctx.values()), None))
        groups: dict[tuple[str, str], list] = {}
        for c, ctx, pr in found:
            groups.setdefault((c.version_id, c.asset), []).append((c, ctx, pr))
        fails = {b: Counter() for b in self.books}
        setups = Counter()
        for (vid, asset), opts in sorted(groups.items()):
            self._decide_group(vid, opts, sysb, fails, setups)
        cov = {"universe": uni, "unscanned": unscanned, "news_gaps": feeds.coverage_gaps(self.mkt, self.cfg, self.clock()), "systemic": sysb,
               "regime": dict(regimes), "watchlist": young, "complete": not unscanned and not missing}
        for b, (db, vs, _) in self.books.items():
            db.x("INSERT OR IGNORE INTO scans(ts,bar_close,book,assets,scanned,unscanned,setups,gate_failures,coverage) VALUES(?,?,?,?,?,?,?,?,?)",
                 (self.clock(), bar_close, b, len(by_asset) + len(missing), len(scanned), len(by_asset) + len(missing) - len(scanned), setups[b], j(fails[b]), j(cov)))
        self.dispatch_alerts()
        return {"assets": len(by_asset), "scanned": len(scanned), "setups": len(groups), "unscanned": unscanned}

    def _decide_group(self, vid, opts, sysb, fails, setups) -> None:
        """Pick one funded venue by executable net USD cost, then offer the idea to each account."""
        ranked = []
        for c, ctx, probs in opts:
            q, err = None, []
            try:
                q = self.quote(c.venue, c.symbol)
                store.save_quote(self.mkt, q)
            except Exception as e:
                err = [f"QUOTE_ERROR:{type(e).__name__}"]
            ins, rate = self.instruments[c.venue].get(c.asset), self.fx(self.ad[c.venue].quote)
            usable = q is not None and rate is not None and not q.problems(self.clock(), self.cfg.freshness[c.venue])
            net = q.ask * (ONE + self.cfg.fee(c.venue)) * rate if usable else D("1e30")
            depth = depth_within(q.asks, lambda p, c=c: p <= D(c.max_entry)) if usable else D(0)
            ranked.append((net, -depth, self.cfg.freshness[c.venue], c.venue, c, ctx, probs + err, q, ins))
        ranked.sort(key=lambda r: r[:4])
        net, _, _, _, c, ctx, probs, q, ins = ranked[0]
        now = self.clock()
        gaps = feeds.coverage_gaps(self.mkt, self.cfg, now)
        blocks = sysb + feeds.event_blocks(self.mkt, self.cfg, c.asset, c.venue, now, self.normalized(c.venue, c.symbol, ctx, q))
        loss = dr = None
        if q and q.asks and q.bids:
            loss = float(q.ask) - c.stop if float(q.ask) > c.stop else None
            ref = float(self.cfg.reference * self.cfg.risk.max_asset_exposure / q.ask)
            dr = float(depth_within(q.asks, lambda p: p <= D(c.max_entry))) / ref
        sc, detail = scoring.score(c.features, c.regime, entry=float(q.ask) if q and q.asks else c.close, level=c.level, atr=c.atr, loss=loss, overhead=c.overhead,
                                   spread_bps=float(q.spread_bps) if q and q.asks and q.bids else None, depth_ratio=dr, news_clear=not blocks and not gaps)
        syms = {a: (c.venue, i.symbol) for a, i in self.instruments[c.venue].items()}

        def corr(a, b):
            return store.correlation(self.mkt, syms.get(a), syms.get(b), self.cfg.risk.correlation_days, now)
        payload = c.to_dict() | {"venue_choice": [{"venue": r[3], "net_usd": None if r[0] > D("1e29") else str(r[0]), "depth": str(-r[1])} for r in ranked]}
        for b, (db, vs, ps) in self.books.items():
            if vid not in vs:
                continue
            setups[b] += 1
            db.x("INSERT OR IGNORE INTO signals VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 (c.signal_id, b, vid, c.family, c.horizon, c.venue, c.symbol, c.asset, c.known_at, j(payload), now))
            for p in ps:
                r = p.decide(c, Env(self.clock(), q, ins, self.fx, corr, self.cfg.freshness[c.venue], probs, blocks, gaps, b == "primary", sc, detail,
                                    int(self.cfg.raw["execution"]["latency_ms"])), primary=b == "primary", min_score=self.cfg.raw["a1"]["min_score"])
                if p.size == self.cfg.reference:
                    fails[b].update({x.split(":")[0] for x in r["reasons"]})

    # -- hypothetical outcomes ---------------------------------------------------------------------------
    def evaluate_rejected(self) -> int:
        """What rejected and missed (never filled) setups would have done. Stored apart from realised results."""
        from .research.sim import Costs, simulate
        n, now = 0, self.clock()
        for db in (self.exp, self.primary):
            for r in db.all("SELECT s.signal_id, s.payload FROM signals s LEFT JOIN hypothetical h USING(signal_id) WHERE h.signal_id IS NULL AND s.known_at<? "
                            "AND NOT EXISTS(SELECT 1 FROM positions p WHERE p.signal_id=s.signal_id) LIMIT 500", (now - 8 * DAY,)):
                c = Candidate.from_dict(json.loads(r["payload"]))
                bars = store.load(self.mkt, c.venue, c.symbol, "15m", 5000)
                i = int(np.searchsorted(bars.t, c.known_at))
                if i >= len(bars) or bars.t[i] != c.known_at:
                    db.x("INSERT INTO hypothetical VALUES(?,?,NULL,NULL,?)", (c.signal_id, "NO_DATA", now))
                    continue
                x = simulate(bars, c, Costs.of(self.cfg, c.venue))
                db.x("INSERT INTO hypothetical VALUES(?,?,?,?,?)", (c.signal_id, x["outcome"], x.get("r"), x.get("exit_reason"), now))
                n += 1
        return n

    # -- alerts ---------------------------------------------------------------------------------------------
    def dispatch_alerts(self) -> None:
        """Events are grouped across the three sizes into one message. Primary books report everything.
        Experimental books report halts and closes of at least the configured size, winners and losers alike."""
        floor = float(self.cfg.raw.get("alerts", {}).get("experimental_min_abs_r", "0.9"))
        for name, (db, _, ps) in self.books.items():
            groups: dict[tuple, list] = {}
            for p in ps:
                for a in p.take_alerts():
                    ident = a.get("signal_id") or (a.get("position") or {}).get("signal_id") or a.get("kind")
                    groups.setdefault((a["type"], ident), []).append((p, a))
            for (typ, ident), xs in groups.items():
                text, key = self.alert_text(db, typ, ident, xs), f"{typ}:{ident}:{xs[0][1]['ts'] // MIN}"
                if name == "primary":
                    enqueue(self.primary, key, typ, "VALIDATED PAPER (A1)\n" + text, self.clock())
                    continue
                ref = next((a for p, a in xs if p.size == self.cfg.reference), xs[0][1])
                if typ == "HALT" or typ == "CLOSED" and abs(float(ref["position"]["r"])) >= floor:
                    tr = summarize(closed(db, f"{name}:{self.cfg.reference}"), False)
                    total = "" if not tr["n"] else f"\nBook '{name}' so far (USD {self.cfg.reference}): {tr['n']} closed, {tr['total_r']:+.2f}R, win rate {tr['win_rate']:.0%}."
                    enqueue(self.primary, f"{name}:{key}", "EXPERIMENT", f"EXPERIMENTAL PAPER, NOT VALIDATED | book {name}\n{text}{total}", self.clock())

    def alert_text(self, db: DB, typ: str, ident, xs) -> str:
        L = [f"PAPER ONLY | {typ} | {ident}"]
        sig = db.one("SELECT payload FROM signals WHERE signal_id=?", (ident,))
        if sig:
            c = json.loads(sig["payload"])
            f = c["features"]
            L += [f"{c['asset']} {c['symbol']} on {c['venue']}, {c['horizon']}, {c['version_id']}", f"Trigger: confirmed close {c['close']} at {pkt(c['known_at'])}",
                  f"Maximum entry {c['max_entry']:.8g}; entry expires {pkt(c['expires_at'])}"]
            sup = [k for k, v in {**c["regime"], "higher_high": f.get("higher_high"), "higher_low": f.get("higher_low"), "weekly_above_ema20": f.get("weekly_above_ema20")}.items() if v is True]
            con = [k for k, v in {**c["regime"], "higher_high": f.get("higher_high"), "higher_low": f.get("higher_low"), "weekly_above_ema20": f.get("weekly_above_ema20")}.items() if v is not True]
            L += [f"Supporting: {', '.join(sup) or 'none'}", f"Conflicting or missing: {', '.join(con) or 'none'}"]
            n = db.val("SELECT COUNT(DISTINCT signal_id) FROM positions WHERE state='CLOSED' AND signal_id IN (SELECT signal_id FROM signals WHERE version_id=?)", (c["version_id"],))
            L.append(f"Closed sample for this version: {n}")
            news = self.mkt.all("SELECT url FROM news WHERE assets LIKE ? ORDER BY first_observed DESC LIMIT 3", (f'%"{c["asset"]}"%',))
            L += ["News: " + (" ".join(x["url"] for x in news) or "none linked")]
        for p, a in xs:
            q = a.get("position")
            if q:
                L.append(f"USD {p.size}: qty {q['qty']}, fill {q['entry']:.8g}, stop {q['stop']}, target {q['target']}, net R/R {q.get('net_rr')}, planned loss USD {q['planned_loss_usd']:.2f}, "
                         f"time limit {pkt(q['deadline'])}" + (f", exit {q['exit_reason']} net USD {q['pnl_usd']} ({q['r']}R)" if typ == "CLOSED" else ""))
            else:
                L.append(f"USD {p.size}: {a.get('kind') or a.get('reason')} {a.get('note', '')} {('until ' + pkt(a['until'])) if a.get('until') else ''} exposure {a.get('unfilled_exposure', [])}")
        return "\n".join([*L, f"Recorded {pkt(self.clock())}. Simulated result. Not an instruction to trade."])

    # -- universe / side data ------------------------------------------------------------------------------------
    def refresh_universe(self, db: DB | None = None, http: PublicHttp | None = None) -> None:
        db, http = db or self.mkt, http or self.http
        now = self.clock()
        if db.one("SELECT 1 FROM universe WHERE day=? LIMIT 1", (from_ms(now).date().isoformat(),)):
            return
        try:
            c = universe.build(db, http, self.cfg, now, self.instruments)
            db.feed_ok("universe", "market", 30 * HOUR, j(c), now)
        except Exception as e:
            db.feed_fail("universe", "market", 30 * HOUR, f"{type(e).__name__}: {e}", now)

    def side_data(self, db: DB | None = None, http: PublicHttp | None = None) -> None:
        """Core quotes (spread history) and public trades. Context fetchers never affect entries."""
        db, http = db or self.mkt, http or self.http
        now = self.clock()
        for a in self.cfg.raw["universe"]["core"]:
            for v in self.ad:
                ins = self.instruments.get(v, {}).get(a)
                if not ins:
                    continue
                try:
                    q = self.quote(v, ins.symbol)
                    if q.problems(self.clock(), self.cfg.freshness[v]):
                        raise RuntimeError(",".join(q.problems(self.clock(), self.cfg.freshness[v])))
                    store.save_quote(db, q)
                    store.save_trades(db, v, ins.symbol, self.ad[v].trades(ins.symbol))
                    db.feed_ok(f"ticks_{v}", "market", 20 * MIN, ins.symbol, self.clock())
                except Exception as e:
                    db.feed_fail(f"ticks_{v}", "market", 20 * MIN, f"{ins.symbol}: {e}", self.clock())
        for name, fn in (("context_derivatives", lambda: feeds.derivatives_context(db, http, now)), ("context_macro", lambda: feeds.macro_context(db, http, now))):
            last = db.val("SELECT last_attempt FROM feeds WHERE feed=?", (name,))
            if last and now - last < (6 * HOUR if name == "context_macro" else 15 * MIN):
                continue
            try:
                fn()
                db.feed_ok(name, "context", 12 * HOUR, "", now)
            except Exception as e:
                db.feed_fail(name, "context", 12 * HOUR, f"{type(e).__name__}: {e}", now)

    def start_ws(self) -> None:
        if self.use_ws and self.ws is None and "binance" in self.instruments and "binance" in self.ad:
            syms = [self.instruments["binance"][a].symbol for a in self.cfg.raw["universe"]["core"] if a in self.instruments["binance"]]
            events = []
            self.ws_events = events
            self.ws = BinanceStream(syms, self.ad["binance"].book, lambda s, d: events.append((s, d, self.clock())))
            self.ws.start()

    def drain_ws(self) -> None:
        while self.ws and self.ws_events:
            st, d, ts = self.ws_events.pop(0)
            (self.mkt.feed_ok if st == "ok" else self.mkt.feed_fail)("ws_binance", "stream", 5 * MIN, d, ts=ts)
        if self.ws and (live := [s for s in self.ws.books if self.ws.get(s, self.cfg.freshness["binance"])]):
            self.mkt.feed_ok("ws_binance", "stream", 5 * MIN, f"{len(live)}/{len(self.ws.books)} books synchronised", self.clock())

    def apply_control(self) -> None:
        for r in self.primary.all("SELECT * FROM control WHERE applied_at IS NULL ORDER BY id"):
            now = self.clock()
            cmd = r["command"].split()
            res = "ok"
            try:
                if cmd[0] == "pause":
                    for p in self.portfolios():
                        p.pause(now, r["note"])
                elif cmd[0] == "review":
                    next(p for p in self.portfolios() if p.id == cmd[1]).review(cmd[2], now, r["note"])
                elif cmd[0] == "clear-news":
                    self.mkt.x("UPDATE news SET review=? WHERE id=?", ("CLEARED: " + r["note"], cmd[1]))
            except Exception as e:
                res = f"rejected: {e}"
            self.primary.x("UPDATE control SET applied_at=?, note=note||? WHERE id=?", (now, f" [{res}]", r["id"]))
