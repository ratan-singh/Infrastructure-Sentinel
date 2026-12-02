-- 0003_checks: service checks (HTTP, TCP, DNS, ping, Jenkins), their results and state changes (S2).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

-- A configured check. Targets must be on SENTINEL_CHECK_ALLOWLIST (validated when added and again before every run).
CREATE TABLE checks (
    id          TEXT PRIMARY KEY CHECK (length(id) = 12 AND id GLOB 'chk_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name        TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 64),
    kind        TEXT NOT NULL CHECK (kind IN ('http', 'tcp', 'dns', 'ping', 'jenkins')),
    target      TEXT NOT NULL CHECK (length(target) BETWEEN 1 AND 512),
    params      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(params)),
    interval_s  INTEGER NOT NULL CHECK (interval_s BETWEEN 10 AND 86400),
    timeout_s   INTEGER NOT NULL CHECK (timeout_s BETWEEN 1 AND 60),
    enabled     INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    host_id     TEXT REFERENCES hosts (id),
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    -- Evaluated state (HEALTHY = pass, DEGRADED = warning, CRITICAL = fail, UNKNOWN = no fresh result).
    state       TEXT NOT NULL DEFAULT 'UNKNOWN'
                CHECK (state IN ('HEALTHY', 'DEGRADED', 'CRITICAL', 'OFFLINE', 'UNKNOWN')),
    state_since TEXT NOT NULL,
    last_run_at TEXT
) STRICT;

-- One row per run. Bounded by the retention job (SENTINEL_METRICS_RETENTION_DAYS).
CREATE TABLE check_results (
    check_id   TEXT NOT NULL REFERENCES checks (id),
    at         TEXT NOT NULL,
    outcome    TEXT NOT NULL CHECK (outcome IN ('PASS', 'WARN', 'FAIL', 'UNKNOWN')),
    latency_ms REAL,
    observed   TEXT NOT NULL,
    expected   TEXT NOT NULL,
    error      TEXT,
    data       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data)),
    PRIMARY KEY (check_id, at)
) STRICT, WITHOUT ROWID;

CREATE INDEX check_results_at ON check_results (at);

-- State changes (failing, recovered, state_changed) and lifecycle (added, enabled, disabled). Bounded by retention.
CREATE TABLE check_events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id   TEXT NOT NULL REFERENCES checks (id),
    at         TEXT NOT NULL,
    event      TEXT NOT NULL,
    from_state TEXT,
    to_state   TEXT,
    detail     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail))
) STRICT;

CREATE INDEX check_events_check ON check_events (check_id, seq);
