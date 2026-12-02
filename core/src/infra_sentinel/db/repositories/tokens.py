"""API token storage: create, list, revoke, look up by hash."""

from __future__ import annotations

import datetime as dt
import secrets
import sqlite3
from dataclasses import dataclass

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.security.tokens import (
    ISSUABLE_SCOPES,
    Scope,
    generate_token,
    hash_token,
    hashes_match,
    is_well_formed,
)

# last_used_at is informational; writing it on every device poll would only churn the database.
LAST_USED_RESOLUTION = dt.timedelta(seconds=60)


class TokenError(Exception):
    pass


@dataclass(frozen=True)
class TokenRecord:
    id: str
    name: str
    scope: Scope
    created_at: str
    created_by: str
    last_used_at: str | None
    revoked_at: str | None
    revoked_by: str | None
    host_id: str | None = None  # set only for agent tokens, which are bound to one host

    @property
    def active(self) -> bool:
        return self.revoked_at is None


_COLUMNS = "id, name, scope, created_at, created_by, last_used_at, revoked_at, revoked_by, host_id"


def _record(row: sqlite3.Row) -> TokenRecord:
    return TokenRecord(
        row["id"],
        row["name"],
        Scope(row["scope"]),
        row["created_at"],
        row["created_by"],
        row["last_used_at"],
        row["revoked_at"],
        row["revoked_by"],
        row["host_id"],
    )


class TokenRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def create(self, name: str, scope: Scope, actor: str) -> tuple[TokenRecord, str]:
        """Returns the record and the token. The token is not stored and cannot be retrieved later."""
        name = name.strip()
        if not 1 <= len(name) <= 64 or not name.isprintable():
            raise TokenError("token name must be 1-64 printable characters")
        if scope not in ISSUABLE_SCOPES:
            raise TokenError(
                f"scope {scope.value!r} is reserved for a later phase; S0 issues: "
                + ", ".join(s.value for s in ISSUABLE_SCOPES)
            )
        with transaction(self._conn):
            token_id, token = self.insert(name, scope, actor)
        return self._require(token_id), token

    def create_agent_token(self, host_id: str, name: str, actor: str) -> tuple[TokenRecord, str]:
        """An `agent` token bound to one host. Used when a host is added or its token rotated."""
        with transaction(self._conn):
            token_id, token = self.insert(name, Scope.AGENT, actor, host_id=host_id)
        return self._require(token_id), token

    def insert(self, name: str, scope: Scope, actor: str, host_id: str | None = None) -> tuple[str, str]:
        """Insert a token inside the caller's transaction. Agent tokens must, and only they may, name a host."""
        if (scope is Scope.AGENT) != (host_id is not None):
            raise TokenError("agent tokens, and only agent tokens, are bound to a host")
        token = generate_token()
        token_id = "tok_" + secrets.token_hex(4)
        self._conn.execute(
            "INSERT INTO api_tokens (id, name, scope, token_hash, created_at, created_by, host_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (token_id, name, scope.value, hash_token(token), isoformat_z(self._clock.now()), actor, host_id),
        )
        data = {"name": name, "scope": scope.value} | ({"host_id": host_id} if host_id else {})
        AuditRepository(self._conn, self._clock).record(actor, "token.created", token_id, data)
        return token_id, token

    def revoke_host_tokens(self, host_id: str, actor: str) -> list[str]:
        """Revoke every active token of a host, inside the caller's transaction. Returns their ids."""
        ids = [
            r["id"]
            for r in self._conn.execute(
                "SELECT id FROM api_tokens WHERE host_id = ? AND revoked_at IS NULL ORDER BY id", (host_id,)
            )
        ]
        for token_id in ids:
            self._conn.execute(
                "UPDATE api_tokens SET revoked_at = ?, revoked_by = ? WHERE id = ?",
                (isoformat_z(self._clock.now()), actor, token_id),
            )
            AuditRepository(self._conn, self._clock).record(actor, "token.revoked", token_id, {"host_id": host_id})
        return ids

    def get(self, token_id: str) -> TokenRecord | None:
        row = self._conn.execute(f"SELECT {_COLUMNS} FROM api_tokens WHERE id = ?", (token_id,)).fetchone()  # noqa: S608
        return _record(row) if row else None

    def list_tokens(self, include_revoked: bool = False) -> list[TokenRecord]:
        where = "" if include_revoked else " WHERE revoked_at IS NULL"
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM api_tokens{where} ORDER BY created_at, id").fetchall()  # noqa: S608
        return [_record(r) for r in rows]

    def revoke(self, token_id: str, actor: str) -> TokenRecord:
        with transaction(self._conn):
            cur = self._conn.execute(
                "UPDATE api_tokens SET revoked_at = ?, revoked_by = ? WHERE id = ? AND revoked_at IS NULL",
                (isoformat_z(self._clock.now()), actor, token_id),
            )
            if cur.rowcount == 0:
                existing = self.get(token_id)
                raise TokenError(
                    f"unknown token id {token_id!r}" if existing is None else f"token {token_id} is already revoked"
                )
            AuditRepository(self._conn, self._clock).record(actor, "token.revoked", token_id)
        return self._require(token_id)

    def _require(self, token_id: str) -> TokenRecord:
        record = self.get(token_id)
        if record is None:
            raise TokenError(f"token {token_id} not found after write")
        return record

    def lookup(self, token: str) -> TokenRecord | None:
        """The record for a presented token (active or revoked), or None. Never raises on bad input."""
        if not is_well_formed(token):
            return None
        digest = hash_token(token)
        row = self._conn.execute(
            f"SELECT {_COLUMNS}, token_hash FROM api_tokens WHERE token_hash = ?",  # noqa: S608
            (digest,),
        ).fetchone()
        if row is None or not hashes_match(row["token_hash"], digest):
            return None
        return _record(row)

    def touch(self, record: TokenRecord) -> None:
        now = self._clock.now()
        if record.last_used_at is not None:
            last = dt.datetime.fromisoformat(record.last_used_at)
            if now - last < LAST_USED_RESOLUTION:
                return
        self._conn.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (isoformat_z(now), record.id))
