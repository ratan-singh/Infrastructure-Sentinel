-- 0010_device_pairing: one-time codes that pair a board with Sentinel (ADR-0023). An admin creates a code for a named
-- board; the board exchanges it, once and before it expires, for an ordinary `device` token with that name.
--
-- Only the SHA-256 of a code is stored; the code itself is shown once. A code is unused until it is used (`used_at`,
-- with the token it became), cancelled (`cancelled_at`) or past `expires_at`. Rows are kept as a record.
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

CREATE TABLE pair_codes (
    id           TEXT PRIMARY KEY CHECK (length(id) = 11 AND id GLOB 'pc_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name         TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 64),
    code_hash    TEXT NOT NULL UNIQUE CHECK (length(code_hash) = 64),
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    expires_at   TEXT NOT NULL CHECK (expires_at > created_at),
    used_at      TEXT,
    token_id     TEXT REFERENCES api_tokens (id),
    cancelled_at TEXT,
    cancelled_by TEXT,
    CHECK ((used_at IS NULL) = (token_id IS NULL)),
    CHECK ((cancelled_at IS NULL) = (cancelled_by IS NULL)),
    CHECK (used_at IS NULL OR cancelled_at IS NULL)
) STRICT;

CREATE INDEX pair_codes_unused ON pair_codes (expires_at) WHERE used_at IS NULL AND cancelled_at IS NULL;
