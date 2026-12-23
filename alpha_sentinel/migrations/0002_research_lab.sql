-- Daily review of paper trading, one row per methodology book and Karachi day.
CREATE TABLE reviews(day TEXT, book TEXT, payload TEXT NOT NULL, created_at INTEGER, PRIMARY KEY(day, book));

-- Controlled research. Everything here is append-only, so failed experiments stay on record.
CREATE TABLE lab_diagnosis(version_id TEXT, cause TEXT, status TEXT, evidence TEXT, source TEXT, ts INTEGER, PRIMARY KEY(version_id, cause, source));
CREATE TABLE lab_hypotheses(
  hyp_id TEXT PRIMARY KEY, parent TEXT NOT NULL, family TEXT NOT NULL, kind TEXT NOT NULL, statement TEXT NOT NULL,
  reason TEXT NOT NULL, spec TEXT NOT NULL, registered_at INTEGER NOT NULL);
-- One look per hypothesis and stage. A window that touches the locked holdout (2025-04-01 to 2026-12-01 UTC) cannot be stored.
CREATE TABLE lab_trials(
  id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, hyp_id TEXT NOT NULL REFERENCES lab_hypotheses(hyp_id), stage TEXT NOT NULL,
  window_start INTEGER NOT NULL, window_end INTEGER NOT NULL, data_hash TEXT, metrics TEXT NOT NULL, UNIQUE(hyp_id, stage),
  CHECK(window_end > window_start AND (window_end <= 1743465600000 OR window_start >= 1796083200000)));
CREATE TABLE lab_status(id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, hyp_id TEXT NOT NULL, status TEXT NOT NULL, note TEXT);
-- The holdout may be opened once for each frozen strategy specification.
CREATE TABLE holdout_openings(spec_hash TEXT PRIMARY KEY, version_id TEXT, ts INTEGER);

CREATE TRIGGER lab_d_nu BEFORE UPDATE ON lab_diagnosis BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_d_nd BEFORE DELETE ON lab_diagnosis BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_h_nu BEFORE UPDATE ON lab_hypotheses BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_h_nd BEFORE DELETE ON lab_hypotheses BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_t_nu BEFORE UPDATE ON lab_trials BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_t_nd BEFORE DELETE ON lab_trials BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_s_nu BEFORE UPDATE ON lab_status BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_s_nd BEFORE DELETE ON lab_status BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_o_nu BEFORE UPDATE ON holdout_openings BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER lab_o_nd BEFORE DELETE ON holdout_openings BEGIN SELECT RAISE(ABORT, 'research records are append-only'); END;
CREATE TRIGGER rev_nu BEFORE UPDATE ON reviews BEGIN SELECT RAISE(ABORT, 'reviews are append-only'); END;
CREATE TRIGGER rev_nd BEFORE DELETE ON reviews BEGIN SELECT RAISE(ABORT, 'reviews are append-only'); END;
