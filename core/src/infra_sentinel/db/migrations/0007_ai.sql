-- 0007_ai: AI explanations (S7, ADR-0015). Advisory text only: nothing in monitoring, incidents, notifications or
-- readiness reads this table.
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

CREATE TABLE ai_explanations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL CHECK (kind IN ('incident', 'readiness', 'question')),
    subject      TEXT NOT NULL,            -- incident id, profile name, or the question
    created_at   TEXT NOT NULL,
    actor        TEXT NOT NULL,
    model        TEXT NOT NULL,
    evidence_sha TEXT NOT NULL,            -- what the explanation was based on (reused while unchanged)
    status       TEXT NOT NULL CHECK (status IN ('ok', 'failed')),
    output       TEXT NOT NULL CHECK (json_valid(output)),
    error        TEXT,
    duration_ms  INTEGER,
    tokens       INTEGER
) STRICT;

CREATE INDEX ai_explanations_subject ON ai_explanations (kind, subject, id);
CREATE INDEX ai_explanations_created ON ai_explanations (created_at);
