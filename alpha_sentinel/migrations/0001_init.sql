CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- market data ---------------------------------------------------------------
CREATE TABLE candles(
  venue TEXT, symbol TEXT, tf TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, qv REAL, n REAL, tb REAL,
  source TEXT NOT NULL, ingested_at INTEGER NOT NULL, PRIMARY KEY(venue, symbol, tf, t)) WITHOUT ROWID;
CREATE TABLE instruments(
  venue TEXT, symbol TEXT, asset TEXT NOT NULL, quote TEXT NOT NULL, tick TEXT NOT NULL, lot TEXT NOT NULL,
  min_qty TEXT NOT NULL, min_notional TEXT NOT NULL, status TEXT NOT NULL, mapping TEXT NOT NULL,
  fetched_at INTEGER NOT NULL, PRIMARY KEY(venue, symbol));
CREATE TABLE quotes(
  venue TEXT, symbol TEXT, ts INTEGER, recv_ts INTEGER, bid TEXT, ask TEXT, bids TEXT, asks TEXT, seq INTEGER,
  PRIMARY KEY(venue, symbol, recv_ts)) WITHOUT ROWID;
CREATE TABLE public_trades(
  venue TEXT, symbol TEXT, trade_id TEXT, ts INTEGER, price TEXT, qty TEXT, taker_side TEXT,
  PRIMARY KEY(venue, symbol, trade_id)) WITHOUT ROWID;
CREATE TABLE fx(ccy TEXT, ts INTEGER, usd TEXT, source TEXT, PRIMARY KEY(ccy, ts)) WITHOUT ROWID;
CREATE TABLE context(name TEXT, ts INTEGER, value REAL, source TEXT, market_state TEXT, observed_at INTEGER,
  PRIMARY KEY(name, ts)) WITHOUT ROWID;
CREATE TABLE universe(
  day TEXT, asset_id TEXT, symbol TEXT, name TEXT, rank INTEGER, source TEXT, market_cap REAL, eligible INTEGER,
  status TEXT, reasons TEXT, listings TEXT, observed_at INTEGER, PRIMARY KEY(day, asset_id));
CREATE TABLE feeds(
  feed TEXT PRIMARY KEY, kind TEXT, last_attempt INTEGER, last_success INTEGER, last_error TEXT, budget_ms INTEGER, detail TEXT);
CREATE TABLE feed_events(id INTEGER PRIMARY KEY, feed TEXT, ts INTEGER, status TEXT, detail TEXT);
CREATE TABLE heartbeats(component TEXT, ts INTEGER, PRIMARY KEY(component, ts)) WITHOUT ROWID;

-- news ------------------------------------------------------------------------
CREATE TABLE news(
  id TEXT PRIMARY KEY, url TEXT, source TEXT, title TEXT, event_time INTEGER, published_at INTEGER,
  first_observed INTEGER NOT NULL, assets TEXT, reliability TEXT, severity TEXT, direction TEXT, expires_at INTEGER,
  confirmation TEXT, story_key TEXT, review TEXT);
CREATE TABLE news_revisions(id INTEGER PRIMARY KEY, news_id TEXT, observed_at INTEGER, field TEXT, old TEXT, new TEXT);
CREATE TABLE calendar(
  id TEXT PRIMARY KEY, kind TEXT, title TEXT, event_time INTEGER, source TEXT, url TEXT, reliability TEXT,
  first_observed INTEGER, cancelled_at INTEGER);
CREATE TABLE incidents(
  id TEXT PRIMARY KEY, scope TEXT, title TEXT, source TEXT, url TEXT, opened_at INTEGER, first_observed INTEGER,
  resolved_at INTEGER, severity TEXT);

-- research --------------------------------------------------------------------
CREATE TABLE strategies(
  version_id TEXT PRIMARY KEY, family TEXT, name TEXT, horizon TEXT, spec TEXT NOT NULL, spec_hash TEXT NOT NULL,
  status TEXT NOT NULL, registered_at INTEGER NOT NULL);
CREATE TABLE strategy_status_log(id INTEGER PRIMARY KEY, version_id TEXT, ts INTEGER, status TEXT, note TEXT);
CREATE TABLE trials(
  id INTEGER PRIMARY KEY, ts INTEGER, version_id TEXT, spec_hash TEXT, kind TEXT, window TEXT, scenario TEXT,
  universe_hash TEXT, metrics TEXT, note TEXT);

-- decisions -------------------------------------------------------------------
CREATE TABLE signals(
  signal_id TEXT PRIMARY KEY, book TEXT, version_id TEXT, family TEXT, horizon TEXT, venue TEXT, symbol TEXT, asset TEXT,
  known_at INTEGER, payload TEXT NOT NULL, created_at INTEGER);
CREATE TABLE decisions(
  id INTEGER PRIMARY KEY, signal_id TEXT, account_id TEXT, ts INTEGER, outcome TEXT, label TEXT, score INTEGER,
  score_detail TEXT, gates TEXT, reasons TEXT, snapshot TEXT, UNIQUE(signal_id, account_id));
CREATE TABLE scans(
  id INTEGER PRIMARY KEY, ts INTEGER, bar_close INTEGER, book TEXT, assets INTEGER, scanned INTEGER, unscanned INTEGER,
  setups INTEGER, gate_failures TEXT, coverage TEXT, UNIQUE(bar_close, book));
CREATE TABLE hypothetical(
  signal_id TEXT PRIMARY KEY, outcome TEXT, r REAL, exit_reason TEXT, evaluated_at INTEGER);

-- accounts --------------------------------------------------------------------
CREATE TABLE accounts(account_id TEXT PRIMARY KEY, book TEXT, size TEXT, created_at INTEGER, funding TEXT);
CREATE TABLE ledger(
  id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, ts INTEGER NOT NULL, venue TEXT NOT NULL, asset TEXT NOT NULL,
  amount TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT, idem TEXT NOT NULL UNIQUE, detail TEXT);
CREATE INDEX ledger_acct ON ledger(account_id, id);
CREATE TABLE orders(
  order_id TEXT PRIMARY KEY, account_id TEXT, signal_id TEXT, state TEXT, payload TEXT NOT NULL, updated_at INTEGER);
CREATE TABLE order_events(id INTEGER PRIMARY KEY, order_id TEXT, ts INTEGER, event TEXT, detail TEXT, idem TEXT UNIQUE);
CREATE TABLE fills(
  fill_id TEXT PRIMARY KEY, account_id TEXT, position_id TEXT, order_id TEXT, side TEXT, ts INTEGER, quote_ts INTEGER,
  venue TEXT, symbol TEXT, qty TEXT, price TEXT, fee TEXT, mid TEXT, reason TEXT, fx TEXT);
CREATE TABLE positions(
  position_id TEXT PRIMARY KEY, account_id TEXT, signal_id TEXT, state TEXT, opened_at INTEGER, closed_at INTEGER,
  payload TEXT NOT NULL, updated_at INTEGER);
CREATE TABLE risk_state(account_id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at INTEGER);
CREATE TABLE halts(
  id INTEGER PRIMARY KEY, account_id TEXT, kind TEXT, started_at INTEGER, until INTEGER, cleared_at INTEGER, note TEXT,
  UNIQUE(account_id, kind, started_at));
CREATE TABLE equity(
  account_id TEXT, ts INTEGER, equity TEXT, cash TEXT, deployed TEXT, hwm TEXT, drawdown TEXT, unrealized TEXT, stale INTEGER,
  PRIMARY KEY(account_id, ts)) WITHOUT ROWID;

-- operations ------------------------------------------------------------------
CREATE TABLE outbox(
  key TEXT PRIMARY KEY, kind TEXT, body TEXT, created_at INTEGER, state TEXT, attempts INTEGER DEFAULT 0,
  next_attempt INTEGER, receipt TEXT, last_error TEXT, delivered_at INTEGER);
CREATE TABLE reports(
  key TEXT PRIMARY KEY, kind TEXT, window_start INTEGER, window_end INTEGER, created_at INTEGER, body TEXT, data TEXT);
CREATE TABLE control(id INTEGER PRIMARY KEY, ts INTEGER, command TEXT, note TEXT, applied_at INTEGER);

-- append-only guarantees ------------------------------------------------------
CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER fills_no_update BEFORE UPDATE ON fills BEGIN SELECT RAISE(ABORT, 'fills are append-only'); END;
CREATE TRIGGER fills_no_delete BEFORE DELETE ON fills BEGIN SELECT RAISE(ABORT, 'fills are append-only'); END;
CREATE TRIGGER oe_no_update BEFORE UPDATE ON order_events BEGIN SELECT RAISE(ABORT, 'order events are append-only'); END;
CREATE TRIGGER oe_no_delete BEFORE DELETE ON order_events BEGIN SELECT RAISE(ABORT, 'order events are append-only'); END;
CREATE TRIGGER dec_no_update BEFORE UPDATE ON decisions BEGIN SELECT RAISE(ABORT, 'decisions are append-only'); END;
CREATE TRIGGER dec_no_delete BEFORE DELETE ON decisions BEGIN SELECT RAISE(ABORT, 'decisions are append-only'); END;
CREATE TRIGGER trials_no_update BEFORE UPDATE ON trials BEGIN SELECT RAISE(ABORT, 'trials are append-only'); END;
CREATE TRIGGER trials_no_delete BEFORE DELETE ON trials BEGIN SELECT RAISE(ABORT, 'trials are append-only'); END;
CREATE TRIGGER strat_frozen BEFORE UPDATE OF spec, spec_hash, version_id ON strategies
  BEGIN SELECT RAISE(ABORT, 'a registered strategy version is frozen; register a new version'); END;
