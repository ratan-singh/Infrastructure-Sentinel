"""Backups: list, prune, and restore (S5).

A backup is a consistent online copy made with SQLite's backup API (`migrate.backup_database`). Restoring is the
reverse and is also safe while Sentinel runs: the backup is checked first (integrity, a Sentinel schema no newer than
this code), the current database is backed up ("pre-restore"), the pages are copied in through SQLite (never by
replacing files under open connections), and pending migrations then bring an older backup forward. Every step is
reversible: restoring the "pre-restore" backup undoes a restore.
"""

from __future__ import annotations

import datetime as dt
import pathlib
import re
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from urllib.parse import quote

from infra_sentinel.clock import UTC, Clock
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import (
    Migration,
    MigrationError,
    MigrationResult,
    backup_database,
    load_migrations,
    migrate,
    schema_status,
)
from infra_sentinel.db.repositories.audit import AuditRepository

BACKUP_NAME_RE = re.compile(r"sentinel-(\d{8}T\d{6}Z)-([a-z0-9][a-z0-9-]{0,48})\.sqlite3")


class BackupError(Exception):
    pass


@dataclass(frozen=True)
class BackupInfo:
    name: str
    created_at: str
    label: str
    size_bytes: int


def list_backups(backups_dir: pathlib.Path) -> list[BackupInfo]:
    """Sentinel backups in the directory, newest first."""
    if not backups_dir.is_dir():
        return []
    out = []
    for path in backups_dir.iterdir():
        match = BACKUP_NAME_RE.fullmatch(path.name)
        if not match or not path.is_file():
            continue
        stamp = dt.datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        out.append(BackupInfo(path.name, stamp.isoformat().replace("+00:00", "Z"), match.group(2), path.stat().st_size))
    return sorted(out, key=lambda b: (b.created_at, b.name), reverse=True)


def prune_backups(backups_dir: pathlib.Path, keep: int) -> list[str]:
    """Delete all but the newest `keep` backups. Returns the names deleted."""
    doomed = list_backups(backups_dir)[keep:]
    for b in doomed:
        (backups_dir / b.name).unlink(missing_ok=True)
    return [b.name for b in doomed]


def backup_path(backups_dir: pathlib.Path, name: str) -> pathlib.Path:
    if not BACKUP_NAME_RE.fullmatch(name):
        raise BackupError("not a Sentinel backup name")
    path = backups_dir / name
    if path.resolve().parent != backups_dir.resolve() or not path.is_file():
        raise BackupError(f"no backup named {name}")
    return path


def verify_backup(path: pathlib.Path, migrations: Sequence[Migration]) -> int:
    """Check that a file is an intact Sentinel database this code can use. Returns its schema version."""
    try:
        with closing(sqlite3.connect(f"file:{quote(path.as_posix())}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError(f"{path.name} is damaged (integrity check failed)")
            status = schema_status(conn, migrations)
    except sqlite3.Error as e:
        raise BackupError(f"{path.name} is not a readable SQLite database ({type(e).__name__})") from None
    except MigrationError as e:
        raise BackupError(f"{path.name} cannot be used: {e}") from None
    if status.current_version < 1:
        raise BackupError(f"{path.name} is not a Sentinel database")
    return status.current_version


@dataclass(frozen=True)
class RestoreResult:
    restored: str
    schema_version: int
    safety_backup: str
    migration: MigrationResult


def restore_database(db: Database, backups_dir: pathlib.Path, name: str, clock: Clock, actor: str,
                     migrations: Sequence[Migration] | None = None) -> RestoreResult:  # fmt: skip
    migs = tuple(migrations) if migrations is not None else load_migrations()
    source = backup_path(backups_dir, name)
    version = verify_backup(source, migs)
    safety = backup_database(db, backups_dir, clock, "pre-restore")
    with closing(sqlite3.connect(f"file:{quote(source.as_posix())}?mode=ro", uri=True)) as src, db.connect() as dst:
        src.backup(dst)
    migration = migrate(db, backups_dir, clock, actor, migs)
    with db.connect() as conn:
        AuditRepository(conn, clock).record(
            actor, "database.restored", name, {"schema_version": version, "safety_backup": safety.name}
        )
    return RestoreResult(name, version, safety.name, migration)
