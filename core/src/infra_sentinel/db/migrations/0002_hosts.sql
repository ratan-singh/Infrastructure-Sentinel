-- 0002_hosts: monitored Linux hosts, their Node Agent samples and state changes (S1).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

-- A monitored host. Its identity is the agent token bound to it (api_tokens.host_id), never a name the agent claims.
CREATE TABLE hosts (
    id            TEXT PRIMARY KEY CHECK (length(id) = 13 AND id GLOB 'host_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name          TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 64),
    role          TEXT NOT NULL DEFAULT '' CHECK (length(role) <= 64),
    enabled       INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at    TEXT NOT NULL,
    created_by    TEXT NOT NULL,
    -- Latest report (received_at is Sentinel's clock; agents' clocks are only used for observations).
    last_seen_at  TEXT,
    hostname      TEXT,
    agent_version TEXT,
    boot_id       TEXT,
    clock_skew_s  REAL,
    -- Evaluated state (HEALTHY / DEGRADED / CRITICAL / OFFLINE / UNKNOWN) and since when.
    state         TEXT NOT NULL DEFAULT 'UNKNOWN'
                  CHECK (state IN ('HEALTHY', 'DEGRADED', 'CRITICAL', 'OFFLINE', 'UNKNOWN')),
    state_since   TEXT NOT NULL,
    state_reasons TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(state_reasons))
) STRICT;

-- Agent tokens are bound to exactly one host.
ALTER TABLE api_tokens ADD COLUMN host_id TEXT REFERENCES hosts (id);

-- One row per agent sample. The primary key makes retried reports idempotent. Bounded by the retention job.
CREATE TABLE metric_samples (
    host_id     TEXT NOT NULL REFERENCES hosts (id),
    observed_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    metrics     TEXT NOT NULL CHECK (json_valid(metrics)),
    errors      TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(errors)),
    PRIMARY KEY (host_id, observed_at)
) STRICT, WITHOUT ROWID;

CREATE INDEX metric_samples_received ON metric_samples (received_at);

-- State changes and lifecycle events (offline, recovered, rebooted, enrolled, ...). Bounded by the retention job.
CREATE TABLE host_events (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    host_id    TEXT NOT NULL REFERENCES hosts (id),
    at         TEXT NOT NULL,
    event      TEXT NOT NULL,
    from_state TEXT,
    to_state   TEXT,
    detail     TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail))
) STRICT;

CREATE INDEX host_events_host ON host_events (host_id, seq);
