-- 0006_readiness: readiness profiles, their runs and per-requirement results (S4, ADR-0012).
--
-- Applied by infra_sentinel.db.migrate inside one transaction. Never edit once applied; add a new numbered file.

-- A profile is a validated JSON definition: requirements on service checks and hosts, mandatory or optional, with
-- dependencies, stale-data limits and remediation hints. Only references; it never adds monitoring targets.
CREATE TABLE readiness_profiles (
    id                TEXT PRIMARY KEY CHECK (length(id) = 12 AND id GLOB 'rdy_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'),
    name              TEXT NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 64),
    title             TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 100),
    definition        TEXT NOT NULL CHECK (json_valid(definition)),
    definition_sha    TEXT NOT NULL,
    schedule_every_s  INTEGER NOT NULL DEFAULT 0 CHECK (schedule_every_s = 0 OR schedule_every_s BETWEEN 60 AND 86400),
    created_at        TEXT NOT NULL,
    created_by        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    last_evaluated_at TEXT,
    last_verdict      TEXT CHECK (last_verdict IN ('READY', 'READY_WITH_WARNINGS', 'NOT_READY', 'UNKNOWN'))
) STRICT;

CREATE TABLE readiness_runs (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id     TEXT NOT NULL REFERENCES readiness_profiles (id),
    started_at     TEXT NOT NULL,
    finished_at    TEXT NOT NULL,
    trigger        TEXT NOT NULL CHECK (trigger IN ('cli', 'api', 'schedule')),
    actor          TEXT NOT NULL,
    refreshed      INTEGER NOT NULL CHECK (refreshed IN (0, 1)),  -- the referenced checks were re-run first
    verdict        TEXT NOT NULL CHECK (verdict IN ('READY', 'READY_WITH_WARNINGS', 'NOT_READY', 'UNKNOWN')),
    counts         TEXT NOT NULL CHECK (json_valid(counts)),
    definition_sha TEXT NOT NULL                                   -- which version of the profile was evaluated
) STRICT;

CREATE INDEX readiness_runs_profile ON readiness_runs (profile_id, id);

CREATE TABLE readiness_results (
    run_id      INTEGER NOT NULL REFERENCES readiness_runs (id),
    seq         INTEGER NOT NULL,
    name        TEXT NOT NULL,
    mandatory   INTEGER NOT NULL CHECK (mandatory IN (0, 1)),
    state       TEXT NOT NULL CHECK (state IN ('PASS', 'WARN', 'FAIL', 'UNKNOWN')),
    observed    TEXT NOT NULL,
    expected    TEXT NOT NULL,
    observed_at TEXT,
    rationale   TEXT NOT NULL,
    remediation TEXT,
    source      TEXT NOT NULL CHECK (json_valid(source)),
    PRIMARY KEY (run_id, seq)
) STRICT, WITHOUT ROWID;
