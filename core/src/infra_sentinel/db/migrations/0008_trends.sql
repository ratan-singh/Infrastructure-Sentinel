-- 0008_trends: long-term trends, forecast risks and read-only investigations (S8, ADR-0018).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

-- One row per host and hour (UTC, completed hours only): averages and maxima from the raw samples, which are kept
-- only `metrics_retention_days`. `data` holds what each sample family gave, e.g.
-- {"cpu": [avg, max], "mem": [avg, max], "temp": [avg, max], "load": avg, "swap": avg,
--  "disks": {"/": used_pct}, "inodes": {"/": used_pct}, "net": [rx_bps, tx_bps], "io": [read_bps, write_bps]}.
CREATE TABLE host_rollups (
    host_id  TEXT NOT NULL REFERENCES hosts (id) ON DELETE CASCADE,
    hour     TEXT NOT NULL,
    samples  INTEGER NOT NULL CHECK (samples > 0),
    data     TEXT NOT NULL CHECK (json_valid(data)),
    PRIMARY KEY (host_id, hour)
) STRICT, WITHOUT ROWID;

CREATE INDEX host_rollups_hour ON host_rollups (hour);

-- One row per service check and hour: how many runs, how many answered (PASS or WARN), and latency.
CREATE TABLE check_rollups (
    check_id     TEXT NOT NULL REFERENCES checks (id) ON DELETE CASCADE,
    hour         TEXT NOT NULL,
    runs         INTEGER NOT NULL CHECK (runs > 0),
    answered     INTEGER NOT NULL CHECK (answered BETWEEN 0 AND runs),
    latency_avg  REAL,
    latency_p95  REAL,
    latency_max  REAL,
    PRIMARY KEY (check_id, hour)
) STRICT, WITHOUT ROWID;

CREATE INDEX check_rollups_hour ON check_rollups (hour);

-- The current forecast for one host resource (a disk, its inodes, memory, swap). `level`: ok, watch (a limit is
-- reached within the watch horizon) or warn (the critical limit within the warn horizon; opens a WARNING incident).
CREATE TABLE risks (
    key            TEXT PRIMARY KEY,
    host_id        TEXT NOT NULL REFERENCES hosts (id) ON DELETE CASCADE,
    metric         TEXT NOT NULL CHECK (length(metric) BETWEEN 1 AND 300),
    level          TEXT NOT NULL CHECK (level IN ('ok', 'watch', 'warn')),
    computable     INTEGER NOT NULL CHECK (computable IN (0, 1)),
    value          REAL,
    slope_per_day  REAL,
    r2             REAL,
    eta_warn_days  REAL,
    eta_crit_days  REAL,
    eta_full_days  REAL,
    points         INTEGER NOT NULL,
    window_days    REAL NOT NULL,
    computed_at    TEXT NOT NULL,
    level_since    TEXT NOT NULL,
    detail         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail))
) STRICT;

CREATE INDEX risks_host ON risks (host_id);

-- A read-only investigation: the steps run, what each found, and the conclusion.
CREATE TABLE investigations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_kind  TEXT NOT NULL CHECK (subject_kind IN ('incident', 'check', 'host')),
    subject_id    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    actor         TEXT NOT NULL,
    duration_ms   INTEGER,
    summary       TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 1000),
    steps         TEXT NOT NULL CHECK (json_valid(steps))
) STRICT;

CREATE INDEX investigations_subject ON investigations (subject_kind, subject_id, id);
