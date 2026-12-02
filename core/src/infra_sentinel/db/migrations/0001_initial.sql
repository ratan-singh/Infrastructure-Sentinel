-- 0001_initial: S0 foundation tables.
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit this file once it has been applied anywhere:
-- the runner records its SHA-256 and refuses to run against a database whose applied checksum differs. Add a new
-- numbered file instead. Transaction control statements are not allowed in migration files.

CREATE TABLE schema_migrations (
    version    INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    checksum   TEXT NOT NULL CHECK (length(checksum) = 64),
    applied_at TEXT NOT NULL
) STRICT;

-- Scoped API tokens. Only the SHA-256 of each token is stored; the token itself is shown once, at creation.
-- 'agent' and 'read' are reserved for later phases; the CLI issues only 'admin' and 'device' in S0.
CREATE TABLE api_tokens (
    id           TEXT PRIMARY KEY CHECK (length(id) = 12 AND id GLOB 'tok_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name         TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    scope        TEXT NOT NULL CHECK (scope IN ('admin', 'device', 'agent', 'read')),
    token_hash   TEXT NOT NULL UNIQUE CHECK (length(token_hash) = 64),
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT,
    revoked_by   TEXT,
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
) STRICT;

-- Audit trail: token lifecycle and schema changes in S0; configuration changes, acknowledgements and approvals later.
CREATE TABLE audit_events (
    seq   INTEGER PRIMARY KEY AUTOINCREMENT,
    at    TEXT NOT NULL,
    actor TEXT NOT NULL,
    event TEXT NOT NULL,
    ref   TEXT,
    data  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(data))
) STRICT;

CREATE INDEX audit_events_ref ON audit_events (ref);
CREATE INDEX audit_events_at ON audit_events (at);

-- Append-only. A future retention policy (spec section 14) will replace these triggers in its own migration.
CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;

CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
