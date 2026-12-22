-- One row per decision, forever. Rows are chained by hash, so an edit made behind the desk's
-- back is detectable; the triggers stop accidental edits.
CREATE TABLE events (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    kind      TEXT NOT NULL,
    severity  TEXT NOT NULL CHECK (severity IN ('debug', 'info', 'warning', 'critical')),
    ref       TEXT NOT NULL DEFAULT '',
    payload   TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL UNIQUE
) STRICT;
CREATE INDEX events_kind ON events (kind, id);
CREATE INDEX events_ref ON events (ref, id);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

-- Operator switches (kill switch, pause). Every change is also journalled.
CREATE TABLE controls (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    ts    TEXT NOT NULL,
    actor TEXT NOT NULL
) STRICT;

-- One row is the whole life of one trade, from approved intent to settlement. `market` is the lab's name
-- of the instrument, `symbol` the broker's.
CREATE TABLE intents (
    id              TEXT PRIMARY KEY,
    created         TEXT NOT NULL,
    updated         TEXT NOT NULL,
    mode            TEXT NOT NULL CHECK (mode IN ('DRY_RUN', 'DEMO')),
    strategy_id     TEXT NOT NULL,
    fingerprint     TEXT NOT NULL,
    market          TEXT NOT NULL DEFAULT '',
    symbol          TEXT NOT NULL,
    side            INTEGER NOT NULL CHECK (side IN (1, -1)),
    signal_time     TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (state IN
                    ('PENDING', 'SENT', 'UNKNOWN', 'OPEN', 'CLOSING', 'CLOSED', 'REJECTED', 'ABANDONED')),
    volume          REAL NOT NULL,
    stop_distance   REAL NOT NULL,
    sl              REAL NOT NULL,
    tp              REAL NOT NULL,
    hold_until      TEXT NOT NULL,
    risk_money      REAL NOT NULL,
    requested_price REAL,
    fill_price      REAL,
    fill_volume     REAL,
    fill_time       TEXT,
    broker_order    INTEGER,
    position_ticket INTEGER,
    code            INTEGER,
    message         TEXT,
    close_time      TEXT,
    close_price     REAL,
    exit_reason     TEXT,
    gross           REAL,
    costs           REAL,
    net             REAL,
    r_multiple      REAL,
    context         TEXT NOT NULL DEFAULT '{}',
    -- a signal can lead to one order at most, also after a restart
    UNIQUE (mode, strategy_id, symbol, signal_time)
) STRICT;
CREATE INDEX intents_state ON intents (mode, state);

-- The simulated account of DRY_RUN. One row is one position, open while `time_close` is empty.
CREATE TABLE paper (
    identifier  INTEGER PRIMARY KEY,
    symbol      TEXT NOT NULL,
    side        INTEGER NOT NULL CHECK (side IN (1, -1)),
    volume      REAL NOT NULL,
    price_open  REAL NOT NULL,
    sl          REAL NOT NULL,
    tp          REAL NOT NULL,
    time_open   TEXT NOT NULL,
    magic       INTEGER NOT NULL,
    comment     TEXT NOT NULL,
    since       TEXT NOT NULL,     -- the first minute whose prices count for the stop and the target
    account     TEXT,              -- the simulated account that got the result
    time_close  TEXT,
    price_close REAL,
    profit      REAL NOT NULL DEFAULT 0,
    costs       REAL NOT NULL DEFAULT 0,
    reason      TEXT
) STRICT;

CREATE TABLE equity (
    mode      TEXT NOT NULL,
    ts        TEXT NOT NULL,
    balance   REAL NOT NULL,
    equity    REAL NOT NULL,
    open_risk REAL NOT NULL,
    PRIMARY KEY (mode, ts)
) STRICT, WITHOUT ROWID;

-- The memory of the risk manager. `paid_in` is the balance without the results of the desk's own trades:
-- when it rises, money has come from outside. `fallen` marks a halt because of the drawdown.
CREATE TABLE risk_state (
    mode       TEXT PRIMARY KEY,
    account    TEXT NOT NULL,
    beyond     REAL NOT NULL,
    day        TEXT NOT NULL,
    high_water REAL NOT NULL,
    paid_in    REAL NOT NULL,
    halted     TEXT NOT NULL DEFAULT '',
    fallen     INTEGER NOT NULL DEFAULT 0,
    eased      INTEGER NOT NULL DEFAULT 0,
    updated    TEXT NOT NULL
) STRICT;

-- Every trading day: the equity it began with, and why it ended early.
CREATE TABLE risk_days (
    mode  TEXT NOT NULL,
    day   TEXT NOT NULL,
    start REAL NOT NULL,
    over  TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (mode, day)
) STRICT, WITHOUT ROWID;

CREATE TABLE strategies (
    id          TEXT PRIMARY KEY,
    family      TEXT NOT NULL,
    version     INTEGER NOT NULL,
    params      TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    symbols     TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('RESEARCH', 'EXPERIMENT', 'APPROVED', 'SUSPENDED', 'RETIRED')),
    reason      TEXT NOT NULL,
    evidence    TEXT NOT NULL DEFAULT '',
    updated     TEXT NOT NULL
) STRICT;

-- Every configuration ever tested. Its count feeds the deflated Sharpe ratio.
CREATE TABLE trials (
    id       INTEGER PRIMARY KEY,
    run_id   TEXT NOT NULL,
    family   TEXT NOT NULL,
    params   TEXT NOT NULL,
    universe TEXT NOT NULL,
    data_fp  TEXT NOT NULL,
    code_fp  TEXT NOT NULL,
    metrics  TEXT NOT NULL,
    created  TEXT NOT NULL,
    UNIQUE (family, params, universe, data_fp, code_fp)
) STRICT;

CREATE TABLE lab_runs (
    id      TEXT PRIMARY KEY,
    created TEXT NOT NULL,
    kind    TEXT NOT NULL,
    config  TEXT NOT NULL,
    report  TEXT NOT NULL
) STRICT;

CREATE TABLE holdout_access (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    data_fp     TEXT NOT NULL,
    reason      TEXT NOT NULL,
    result      TEXT NOT NULL
) STRICT;

CREATE TABLE ai_calls (
    id                 INTEGER PRIMARY KEY,
    ts                 TEXT NOT NULL,
    role               TEXT NOT NULL,
    model              TEXT NOT NULL,
    status             TEXT NOT NULL,
    input_tokens       INTEGER NOT NULL DEFAULT 0,
    output_tokens      INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    reserved_usd       REAL NOT NULL,
    cost_usd           REAL,
    request_hash       TEXT NOT NULL,
    error              TEXT NOT NULL DEFAULT ''
) STRICT;
CREATE INDEX ai_calls_ts ON ai_calls (ts);

CREATE TABLE ai_reports (
    id      INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL,
    role    TEXT NOT NULL,
    model   TEXT NOT NULL,
    content TEXT NOT NULL,
    sources TEXT NOT NULL,
    call_id INTEGER REFERENCES ai_calls (id)
) STRICT;

CREATE TABLE proposals (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    source     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('NEW', 'ACCEPTED', 'REJECTED')),
    decided_at TEXT,
    decided_by TEXT,
    note       TEXT NOT NULL DEFAULT ''
) STRICT;

-- Windows in which nothing may be opened. They can only be added, which only lowers risk.
CREATE TABLE blackouts (
    id      INTEGER PRIMARY KEY,
    start   TEXT NOT NULL,
    stop    TEXT NOT NULL,
    symbols TEXT NOT NULL,
    reason  TEXT NOT NULL,
    source  TEXT NOT NULL,
    created TEXT NOT NULL,
    UNIQUE (start, stop, symbols, reason)
) STRICT;
CREATE INDEX blackouts_stop ON blackouts (stop);

CREATE TABLE calendar (
    id      TEXT PRIMARY KEY,
    ts      TEXT NOT NULL,
    country TEXT NOT NULL,
    title   TEXT NOT NULL,
    impact  TEXT NOT NULL,
    source  TEXT NOT NULL,
    fetched TEXT NOT NULL
) STRICT;
CREATE INDEX calendar_ts ON calendar (ts);

-- Contract terms as they changed over time. A change that alters the risk wakes the owner; before every
-- order the gate compares the loss with the broker's own calculator anyway.
CREATE TABLE instruments (
    symbol TEXT NOT NULL,
    hash   TEXT NOT NULL,
    ts     TEXT NOT NULL,
    spec   TEXT NOT NULL,
    PRIMARY KEY (symbol, hash)
) STRICT, WITHOUT ROWID;

CREATE TABLE scans (
    ts       TEXT NOT NULL,
    symbol   TEXT NOT NULL,
    eligible INTEGER NOT NULL,
    score    REAL NOT NULL,
    metrics  TEXT NOT NULL,
    reasons  TEXT NOT NULL,
    PRIMARY KEY (ts, symbol)
) STRICT, WITHOUT ROWID;

CREATE TABLE heartbeats (
    process TEXT PRIMARY KEY,
    ts      TEXT NOT NULL,
    pid     INTEGER NOT NULL,
    status  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
) STRICT;

-- What the trader last saw, one row per view; `ts` lets a reader show that a row is old.
CREATE TABLE board (
    name    TEXT PRIMARY KEY,
    ts      TEXT NOT NULL,
    payload TEXT NOT NULL
) STRICT;
