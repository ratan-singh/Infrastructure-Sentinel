"""SQLite connections.

One short-lived connection per operation (WAL mode lets readers and the single writer proceed concurrently), so no
connection is ever shared between threads. Runtime connections open the file read-write *without* create: if the
database file disappears while Sentinel runs, requests fail loudly instead of silently starting from an empty database.
Only the migration runner creates the file.
"""

from __future__ import annotations

import os
import pathlib
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import quote

MIN_SQLITE_VERSION = (3, 37, 0)  # STRICT tables


class Database:
    def __init__(self, path: pathlib.Path) -> None:
        self.path = path

    @contextmanager
    def connect(self, *, create: bool = False) -> Iterator[sqlite3.Connection]:
        if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
            # A sqlite3.Error subclass, so every database-error handler (CLI messages, API 503) covers it too.
            raise sqlite3.NotSupportedError(f"SQLite {sqlite3.sqlite_version} is too old; Sentinel needs 3.37 or newer")
        if create:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        existed = self.path.exists()
        mode = "rwc" if create else "rw"
        uri = f"file:{quote(self.path.as_posix())}?mode={mode}"
        conn = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5.0)
        try:
            if create and not existed:
                # Token hashes and the audit trail live here: owner-only. SQLite gives -wal/-shm the same mode.
                os.chmod(self.path, 0o600)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            yield conn
        finally:
            conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")
