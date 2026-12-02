"""Schema migrations: ordered SQL files, checksums, version guard, backup before change.

- Files are `db/migrations/NNNN_name.sql`, numbered 1..N without gaps.
- Each pending migration runs in its own transaction together with its `schema_migrations` row and audit event,
  so a failure leaves the database exactly at the previous version.
- The runner refuses a database that has a migration this code does not know (written by newer code) or whose applied
  checksum differs from the file (the file was edited after being applied).
- Before changing an existing database, it writes a consistent copy with SQLite's online backup API.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import os
import pathlib
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass

from infra_sentinel.clock import UTC, Clock, isoformat_z
from infra_sentinel.db.connection import Database

_FILE_RE = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")
_LABEL_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
# Statements that would break the runner's one-transaction-per-migration guarantee. Checked per statement (boundaries
# found by SQLite's own sqlite3_complete, which understands trigger bodies), so a trigger's BEGIN ... END is allowed.
_TXN_KEYWORD_RE = re.compile(r"(BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b", re.IGNORECASE)
_LEADING_NOISE_RE = re.compile(r"(\s+|--[^\n]*(\n|$)|/\*.*?\*/)*", re.DOTALL)


def _statements(sql: str) -> list[str]:
    statements: list[str] = []
    buffer = ""
    pieces = sql.split(";")
    for i, piece in enumerate(pieces):
        last = i == len(pieces) - 1
        buffer += piece if last else piece + ";"
        if not last and sqlite3.complete_statement(buffer):
            statements.append(buffer)
            buffer = ""
    if buffer.strip():
        statements.append(buffer)
    return statements


def _has_transaction_control(sql: str) -> bool:
    for statement in _statements(sql):
        body = statement[_LEADING_NOISE_RE.match(statement).end() :]  # type: ignore[union-attr]
        if _TXN_KEYWORD_RE.match(body):
            return True
    return False


class MigrationError(Exception):
    """The schema cannot be brought to (or verified at) the version this code expects."""


class SchemaNewerError(MigrationError):
    pass


class SchemaChecksumError(MigrationError):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SchemaStatus:
    current_version: int
    latest_version: int
    pending: tuple[Migration, ...]

    @property
    def up_to_date(self) -> bool:
        return not self.pending


@dataclass(frozen=True)
class MigrationResult:
    from_version: int
    to_version: int
    applied: tuple[str, ...]
    backup: pathlib.Path | None


def load_migrations() -> tuple[Migration, ...]:
    """The migrations shipped with this package, validated."""
    folder = importlib.resources.files("infra_sentinel.db") / "migrations"
    found: list[Migration] = []
    for entry in folder.iterdir():
        if not entry.name.endswith(".sql"):
            continue
        match = _FILE_RE.fullmatch(entry.name)
        if not match:
            raise MigrationError(f"migration file name {entry.name!r} does not match NNNN_name.sql")
        found.append(Migration(int(match[1]), match[2], entry.read_text(encoding="utf-8")))
    return validate_migrations(found)


def validate_migrations(migrations: Sequence[Migration]) -> tuple[Migration, ...]:
    ordered = tuple(sorted(migrations, key=lambda m: m.version))
    versions = [m.version for m in ordered]
    if versions != list(range(1, len(ordered) + 1)):
        raise MigrationError(f"migration versions must be 1..N without gaps or duplicates, got {versions}")
    for m in ordered:
        if _has_transaction_control(m.sql):
            raise MigrationError(
                f"migration {m.label} contains a transaction control statement; the runner manages transactions"
            )
    return ordered


def schema_status(conn: sqlite3.Connection, migrations: Sequence[Migration]) -> SchemaStatus:
    """Compare the database with the known migrations. Raises if the database cannot be trusted."""
    known = {m.version: m for m in migrations}
    latest = max(known, default=0)
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'").fetchone()
    rows = (
        conn.execute("SELECT version, name, checksum FROM schema_migrations ORDER BY version").fetchall()
        if table
        else []
    )
    for row in rows:
        migration = known.get(row["version"])
        if migration is None:
            raise SchemaNewerError(
                f"the database contains schema migration {row['version']:04d}_{row['name']}, which this Sentinel "
                f"version does not know (latest is {latest:04d}); it was written by newer code. Refusing to use it."
            )
        if migration.checksum != row["checksum"]:
            raise SchemaChecksumError(
                f"migration {migration.label} was modified after it was applied (checksum mismatch); restore the "
                "original file or the database from a backup."
            )
    applied = [row["version"] for row in rows]
    if applied != list(range(1, len(applied) + 1)):
        raise MigrationError(f"applied schema migrations have gaps: {applied}")
    current = applied[-1] if applied else 0
    return SchemaStatus(current, latest, tuple(m for m in migrations if m.version > current))


def migrate(
    db: Database, backup_dir: pathlib.Path, clock: Clock, actor: str, migrations: Sequence[Migration] | None = None
) -> MigrationResult:
    """Apply pending migrations, each in its own transaction. Backs up an existing database first."""
    migs = validate_migrations(migrations) if migrations is not None else load_migrations()
    existed = db.path.exists()
    with db.connect(create=True) as conn:
        status = schema_status(conn, migs)
        if status.up_to_date:
            return MigrationResult(status.current_version, status.current_version, (), None)
        backup = None
        if existed and status.current_version > 0:
            backup = backup_database(db, backup_dir, clock, f"pre-{status.pending[-1].version:04d}")
        applied: list[str] = []
        for m in status.pending:
            try:
                # executescript() runs the whole file; the BEGIN keeps it inside one transaction with the bookkeeping
                # rows below, which are committed (or rolled back) together.
                conn.executescript("BEGIN IMMEDIATE;\n" + m.sql)
                now = isoformat_z(clock.now())
                conn.execute(
                    "INSERT INTO schema_migrations (version, name, checksum, applied_at) VALUES (?, ?, ?, ?)",
                    (m.version, m.name, m.checksum, now),
                )
                conn.execute(
                    "INSERT INTO audit_events (at, actor, event, ref, data) VALUES (?, ?, ?, ?, ?)",
                    (
                        now,
                        actor,
                        "schema.migrated",
                        m.label,
                        json.dumps(
                            {"version": m.version, "checksum": m.checksum, "backup": backup.name if backup else None}
                        ),
                    ),
                )
                conn.execute("COMMIT")
            except sqlite3.Error as e:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise MigrationError(f"migration {m.label} failed and was rolled back: {e}") from e
            applied.append(m.label)
    return MigrationResult(status.current_version, status.pending[-1].version, tuple(applied), backup)


def backup_database(db: Database, backup_dir: pathlib.Path, clock: Clock, label: str) -> pathlib.Path:
    """Consistent online copy of the database (safe while the service runs). Returns the backup's path."""
    if not _LABEL_RE.fullmatch(label):
        raise ValueError(f"invalid backup label {label!r}")
    if not db.path.exists():
        raise FileNotFoundError(f"no database at {db.path}")
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = clock.now().astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = backup_dir / f"sentinel-{stamp}-{label}.sqlite3"
    n = 1
    while target.exists():
        n += 1
        target = backup_dir / f"sentinel-{stamp}-{label}-{n}.sqlite3"
    with db.connect() as src, closing(sqlite3.connect(target)) as dst:
        os.chmod(target, 0o600)
        src.backup(dst)
    return target
