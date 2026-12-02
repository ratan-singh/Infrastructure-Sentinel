-- 0005_sentinel_incidents: incidents about Sentinel itself (resource_kind 'sentinel'), such as "Sentinel cannot
-- reach any monitored target" from the observer gate (ADR-0011).
--
-- SQLite cannot change a CHECK constraint, so `incidents` is rebuilt with the same columns, data and indexes. Foreign
-- keys stay enforced throughout: the rows that reference incidents (incident_events, notifications) are set aside,
-- the table is replaced, and they are put back unchanged (same ids).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

CREATE TABLE incidents_rebuilt (
    id               TEXT PRIMARY KEY CHECK (length(id) = 12 AND id GLOB 'inc_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    key              TEXT NOT NULL,
    resource_kind    TEXT NOT NULL CHECK (resource_kind IN ('host', 'check', 'sentinel')),
    resource_id      TEXT NOT NULL,
    resource_name    TEXT NOT NULL,
    severity         TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'WARNING')),
    status           TEXT NOT NULL CHECK (status IN ('ACTIVE', 'RESOLVED')),
    title            TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    summary          TEXT NOT NULL CHECK (length(summary) <= 500),
    evidence         TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(evidence)),
    current_state    TEXT NOT NULL CHECK (current_state IN ('HEALTHY', 'DEGRADED', 'CRITICAL', 'OFFLINE', 'UNKNOWN')),
    started_at       TEXT NOT NULL,
    opened_at        TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    resolved_at      TEXT,
    resolution       TEXT,
    acknowledged_at  TEXT,
    acknowledged_by  TEXT,
    ack_note         TEXT,
    reopen_count     INTEGER NOT NULL DEFAULT 0,
    CHECK ((status = 'RESOLVED') = (resolved_at IS NOT NULL))
) STRICT;

INSERT INTO incidents_rebuilt SELECT * FROM incidents;

CREATE TEMP TABLE saved_incident_events AS SELECT * FROM incident_events;
CREATE TEMP TABLE saved_incident_notifications AS SELECT * FROM notifications WHERE incident_id IS NOT NULL;
DELETE FROM incident_events;
DELETE FROM notifications WHERE incident_id IS NOT NULL;

DROP TABLE incidents;
ALTER TABLE incidents_rebuilt RENAME TO incidents;

INSERT INTO incident_events SELECT * FROM saved_incident_events;
INSERT INTO notifications SELECT * FROM saved_incident_notifications;
DROP TABLE saved_incident_events;
DROP TABLE saved_incident_notifications;

CREATE UNIQUE INDEX incidents_one_active ON incidents (key) WHERE status = 'ACTIVE';
CREATE INDEX incidents_status ON incidents (status, opened_at);
CREATE INDEX incidents_key ON incidents (key, opened_at);
