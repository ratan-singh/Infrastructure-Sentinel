"""Schema migrations: creation, idempotence, version and checksum guards, rollback, backups."""

from __future__ import annotations

import shutil
import sqlite3
import stat
from pathlib import Path

import pytest

from infra_sentinel.clock import FixedClock
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import (
    Migration,
    MigrationError,
    SchemaChecksumError,
    SchemaNewerError,
    load_migrations,
    migrate,
    schema_status,
    validate_migrations,
)
from infra_sentinel.db.repositories.audit import AuditRepository


def _tables(db: Database) -> set[str]:
    with db.connect() as conn:
        return {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _version(db: Database) -> int:
    with db.connect() as conn:
        return schema_status(conn, load_migrations()).current_version


@pytest.fixture
def fresh(tmp_path: Path) -> tuple[Database, Path]:
    return Database(tmp_path / "data" / "sentinel.sqlite3"), tmp_path / "data" / "backups"


SHIPPED = [m.label for m in load_migrations()]
LATEST = len(SHIPPED)
NEXT = LATEST + 1


def test_shipped_migrations() -> None:
    assert SHIPPED == [
        "0001_initial",
        "0002_hosts",
        "0003_checks",
        "0004_incidents",
        "0005_sentinel_incidents",
        "0006_readiness",
        "0007_ai",
        "0008_trends",
        "0009_board_voice",
        "0010_device_pairing",
    ]


def test_fresh_database_created_at_latest_version(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    result = migrate(db, backups, clock, "test")
    assert (result.from_version, result.to_version, result.applied, result.backup) == (0, LATEST, tuple(SHIPPED), None)
    assert {"schema_migrations", "api_tokens", "audit_events"} <= _tables(db)
    assert stat.S_IMODE(db.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(db.path.parent.stat().st_mode) == 0o700
    with db.connect() as conn:
        events = AuditRepository(conn, clock).list_events()
    assert [(e.event, e.ref, e.actor) for e in reversed(events)] == [("schema.migrated", m, "test") for m in SHIPPED]


def test_rerun_is_a_no_op(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    migrate(db, backups, clock, "test")
    again = migrate(db, backups, clock, "test")
    assert again.applied == () and again.backup is None and again.to_version == LATEST
    assert not backups.exists()


def test_edited_migration_is_refused(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    migrate(db, backups, clock, "test")
    original = load_migrations()[0]
    edited = Migration(original.version, original.name, original.sql + "\n-- edited after being applied\n")
    with pytest.raises(SchemaChecksumError, match="modified after it was applied"):
        migrate(db, backups, clock, "test", migrations=[edited])


def test_database_from_newer_code_is_refused(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    migrate(db, backups, clock, "test")
    with db.connect() as conn:
        conn.execute("INSERT INTO schema_migrations VALUES (?, 'future', ?, '2026-12-01T00:00:00Z')", (NEXT, "0" * 64))
    with pytest.raises(SchemaNewerError, match="newer code"):
        migrate(db, backups, clock, "test")


def test_failed_migration_rolls_back_and_backup_restores(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    migrate(db, backups, clock, "test")
    broken = Migration(
        NEXT, "broken", "CREATE TABLE half_done (x INTEGER) STRICT;\nINSERT INTO does_not_exist VALUES (1);\n"
    )
    with pytest.raises(MigrationError, match="rolled back"):
        migrate(db, backups, clock, "test", migrations=[*load_migrations(), broken])
    assert _version(db) == LATEST
    assert "half_done" not in _tables(db)
    # A backup was taken before the attempt and is a complete, usable database at the previous version.
    [backup] = list(backups.iterdir())
    assert backup.name == f"sentinel-20261124T100000Z-pre-{NEXT:04d}.sqlite3"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    for suffix in ("", "-wal", "-shm"):
        Path(str(db.path) + suffix).unlink(missing_ok=True)
    shutil.copyfile(backup, db.path)
    assert _version(db) == LATEST


def test_successful_upgrade_backs_up_previous_state(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    migrate(db, backups, clock, "test")
    extra = Migration(NEXT, "extra", "CREATE TABLE extra (x INTEGER) STRICT;\n")
    result = migrate(db, backups, clock, "test", migrations=[*load_migrations(), extra])
    assert result.applied == (f"{NEXT:04d}_extra",) and result.backup is not None
    assert "extra" in _tables(db)
    assert "extra" not in _tables(Database(result.backup))


@pytest.mark.parametrize(
    "statement",
    ["COMMIT;", "BEGIN TRANSACTION;", "BEGIN IMMEDIATE;", "ROLLBACK;", "SAVEPOINT x;", "END TRANSACTION;", "begin;"],
)
def test_transaction_control_in_migration_is_rejected(statement: str) -> None:
    with pytest.raises(MigrationError, match="transaction control"):
        validate_migrations([Migration(1, "bad", f"CREATE TABLE a (x INTEGER) STRICT;\n{statement}\n")])


def test_trigger_bodies_are_allowed() -> None:
    # 0001 itself contains BEGIN ... END; trigger bodies.
    validate_migrations(load_migrations())


@pytest.mark.parametrize("versions", [[1, 3], [2], [1, 1]])
def test_versions_must_be_contiguous_from_one(versions: list[int]) -> None:
    with pytest.raises(MigrationError, match="without gaps"):
        validate_migrations([Migration(v, f"m{i}", "SELECT 1;") for i, v in enumerate(versions)])


def test_audit_trail_is_append_only(fresh: tuple[Database, Path], clock: FixedClock) -> None:
    db, backups = fresh
    migrate(db, backups, clock, "test")
    with db.connect() as conn:
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("UPDATE audit_events SET actor = 'someone else'")
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("DELETE FROM audit_events")


def test_runtime_connection_never_creates_a_database(tmp_path: Path) -> None:
    db = Database(tmp_path / "missing.sqlite3")
    with pytest.raises(sqlite3.OperationalError), db.connect():
        pass
    assert not db.path.exists()
