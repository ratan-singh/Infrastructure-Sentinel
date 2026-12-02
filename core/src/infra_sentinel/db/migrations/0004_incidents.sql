-- 0004_incidents: incidents, their timelines and rule tracking; notification channels and the delivery outbox (S3).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

-- One incident per affected resource at a time (a host or a service check), opened by the incident rules (ADR-0011).
CREATE TABLE incidents (
    id               TEXT PRIMARY KEY CHECK (length(id) = 12 AND id GLOB 'inc_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    key              TEXT NOT NULL,              -- stable dedupe key: 'host:<host id>' or 'check:<check id>'
    resource_kind    TEXT NOT NULL CHECK (resource_kind IN ('host', 'check')),
    resource_id      TEXT NOT NULL,
    resource_name    TEXT NOT NULL,
    severity         TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'WARNING')),  -- highest reached
    status           TEXT NOT NULL CHECK (status IN ('ACTIVE', 'RESOLVED')),
    title            TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    summary          TEXT NOT NULL CHECK (length(summary) <= 500),               -- the latest observation
    evidence         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(evidence)),
    current_state    TEXT NOT NULL CHECK (current_state IN ('HEALTHY', 'DEGRADED', 'CRITICAL', 'OFFLINE', 'UNKNOWN')),
    started_at       TEXT NOT NULL,              -- when the condition began (before the sustained window)
    opened_at        TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,              -- the latest time the condition was seen
    updated_at       TEXT NOT NULL,
    resolved_at      TEXT,
    resolution       TEXT,
    acknowledged_at  TEXT,
    acknowledged_by  TEXT,
    ack_note         TEXT,
    reopen_count     INTEGER NOT NULL DEFAULT 0,
    CHECK ((status = 'RESOLVED') = (resolved_at IS NOT NULL))
) STRICT;

-- The deduplication guarantee: never two active incidents for one resource, whatever the code does.
CREATE UNIQUE INDEX incidents_one_active ON incidents (key) WHERE status = 'ACTIVE';
CREATE INDEX incidents_status ON incidents (status, opened_at);
CREATE INDEX incidents_key ON incidents (key, opened_at);

-- Timeline: opened, escalated, reopened, acknowledged, resolved.
CREATE TABLE incident_events (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL REFERENCES incidents (id),
    at          TEXT NOT NULL,
    event       TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(detail))
) STRICT;

CREATE INDEX incident_events_incident ON incident_events (incident_id, seq);

-- Rule state per resource (sustained windows survive a restart).
CREATE TABLE incident_tracking (
    key            TEXT PRIMARY KEY,
    bad_since      TEXT,   -- continuously DEGRADED/CRITICAL/OFFLINE since (UNKNOWN neither breaks nor extends it)
    critical_since TEXT,   -- continuously CRITICAL/OFFLINE since
    unknown_since  TEXT,   -- continuously UNKNOWN since
    good_since     TEXT,   -- continuously HEALTHY since
    updated_at     TEXT NOT NULL
) STRICT, WITHOUT ROWID;

-- Remote notification channels. Secrets are never stored here: they stay in a mode-600 file named in params.
CREATE TABLE notification_channels (
    id              TEXT PRIMARY KEY CHECK (length(id) = 11 AND id GLOB 'ch_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name            TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 64),
    kind            TEXT NOT NULL CHECK (kind IN ('webhook', 'telegram')),
    params          TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(params)),
    min_severity    TEXT NOT NULL CHECK (min_severity IN ('WARNING', 'CRITICAL')),
    enabled         INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL,
    last_success_at TEXT,
    last_failure_at TEXT,
    last_error      TEXT
) STRICT;

-- Delivery outbox and history. PENDING rows are sent from `not_before` on (quiet hours and cooldown defer them);
-- relevance is re-checked when sending (SUPERSEDED if the incident moved on). Retries are bounded (FAILED), and so is
-- the queue (DROPPED).
CREATE TABLE notifications (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id      TEXT NOT NULL REFERENCES notification_channels (id),
    incident_id     TEXT REFERENCES incidents (id),
    event           TEXT NOT NULL CHECK (event IN ('opened', 'escalated', 'reopened', 'reminder', 'resolved', 'test')),
    severity        TEXT CHECK (severity IN ('CRITICAL', 'WARNING')),
    created_at      TEXT NOT NULL,
    not_before      TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('PENDING', 'SENT', 'FAILED', 'SUPERSEDED', 'DROPPED')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    sent_at         TEXT,
    error           TEXT,
    message         TEXT,
    reason          TEXT    -- why it was deferred, superseded or dropped
) STRICT;

CREATE INDEX notifications_due ON notifications (status, not_before);
CREATE INDEX notifications_incident ON notifications (incident_id, channel_id, id);
