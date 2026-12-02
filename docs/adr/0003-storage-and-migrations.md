# ADR-0003: Storage and migrations

- Status: Accepted (S0, 2026-11-24)

## Context

Single-user, LAN-first service with modest data volumes. The requirements ask for SQLite first, a clean path to
PostgreSQL, versioned schemas, migrations, bounded retention and backup/restore.

## Decision

- **SQLite** (3.37+ for `STRICT` tables), WAL mode, foreign keys on, 5 s busy timeout. One short-lived connection per
  operation; no connection is shared between threads.
- **Runtime connections never create the file** (`mode=rw`). Only the migration runner creates it (`mode=rwc`). A
  database that disappears while running makes requests fail (503) instead of silently starting empty.
- **File permissions:** data directory 700, database and backups 600 (they hold token hashes and the audit trail).
- **Migrations:** plain SQL files `NNNN_name.sql` shipped in the package, numbered 1..N without gaps. Each pending
  migration runs in one transaction together with its `schema_migrations` row (version, name, SHA-256, time) and a
  `schema.migrated` audit event; a failure rolls back to the previous version. Transaction-control statements inside
  migration files are rejected (statement boundaries found with SQLite's own `sqlite3_complete`, so trigger bodies
  are fine).
- **Trust checks:** the runner and the self-check refuse a database containing a migration this code does not know
  (written by newer code) or whose recorded checksum differs from the file (the file was edited after being applied).
  Applied migrations are never edited; changes are new files.
- **Backups:** SQLite's online backup API (consistent while the service runs), automatically before migrating an
  existing database, and on demand (`sentinel db backup`). Restore is documented in the README.
- **Repositories:** all SQL for domain tables lives in `db/repositories/`, so a later PostgreSQL move is contained.
  No ORM or Alembic until PostgreSQL is actually needed.
- **Audit trail:** `audit_events` is append-only (triggers abort UPDATE and DELETE). A future retention policy will
  replace the triggers in its own migration.

## Consequences

- S0 schema: `schema_migrations`, `api_tokens`, `audit_events`. Monitoring tables arrive with their phases.
- Retention/cleanup jobs are added with the first unbounded table (metrics, S1).
