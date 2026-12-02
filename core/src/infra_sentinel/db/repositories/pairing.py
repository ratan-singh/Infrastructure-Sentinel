"""Pairing codes (ADR-0023): create, list, cancel, and redeem one for a `device` token.

A code is stored only as its SHA-256. It lives `ttl_min` minutes (1-60, default 10), works once, and can be
cancelled; at most MAX_UNUSED unused codes exist at a time. Redeeming creates an ordinary device token named after
the code, in the same transaction that marks the code used, so a code can never yield two tokens.
"""

from __future__ import annotations

import datetime as dt
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Literal

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.tokens import TokenRecord, TokenRepository
from infra_sentinel.security.pairing import generate_code, hash_code, normalize_code
from infra_sentinel.security.tokens import Scope, hashes_match

DEFAULT_TTL_MIN = 10
MIN_TTL_MIN, MAX_TTL_MIN = 1, 60
MAX_UNUSED = 5

CodeState = Literal["unused", "used", "expired", "cancelled"]


class PairingError(Exception):
    """Invalid input (a name or lifetime out of range)."""


class PairingConflict(PairingError):
    """Too many unused codes, or a code that is no longer unused."""


class PairCodeNotFound(PairingError):
    pass


@dataclass(frozen=True)
class PairCodeRecord:
    id: str
    name: str
    created_at: str
    created_by: str
    expires_at: str
    used_at: str | None
    token_id: str | None
    cancelled_at: str | None
    cancelled_by: str | None

    def state(self, now: dt.datetime) -> CodeState:
        if self.used_at is not None:
            return "used"
        if self.cancelled_at is not None:
            return "cancelled"
        # Same comparison as the SQL below (both second-precision UTC text), so the two never disagree.
        return "expired" if self.expires_at <= isoformat_z(now) else "unused"

    def expires_in_s(self, now: dt.datetime) -> int:
        return max(0, int((dt.datetime.fromisoformat(self.expires_at) - now).total_seconds()))


@dataclass(frozen=True)
class Paired:
    code: PairCodeRecord
    token: TokenRecord
    secret: str  # the new device token: returned to the board once, never stored


@dataclass(frozen=True)
class Rejected:
    reason: Literal["malformed", "unknown", "used", "expired", "cancelled"]
    code_id: str | None  # when the code exists, for the server log


_COLUMNS = "id, name, created_at, created_by, expires_at, used_at, token_id, cancelled_at, cancelled_by"
_UNUSED = "used_at IS NULL AND cancelled_at IS NULL AND expires_at > ?"


def _record(row: sqlite3.Row) -> PairCodeRecord:
    return PairCodeRecord(
        row["id"],
        row["name"],
        row["created_at"],
        row["created_by"],
        row["expires_at"],
        row["used_at"],
        row["token_id"],
        row["cancelled_at"],
        row["cancelled_by"],
    )


class PairingRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def create(self, name: str, actor: str, ttl_min: int = DEFAULT_TTL_MIN) -> tuple[PairCodeRecord, str]:
        """Returns the record and the code (normalised, without its dash). The code cannot be retrieved later."""
        name = name.strip()
        if not 1 <= len(name) <= 64 or not name.isprintable():
            raise PairingError("board name must be 1-64 printable characters")
        if not MIN_TTL_MIN <= ttl_min <= MAX_TTL_MIN:
            raise PairingError(f"a pairing code lives {MIN_TTL_MIN}-{MAX_TTL_MIN} minutes")
        now = self._clock.now()
        with transaction(self._conn):
            unused = self._conn.execute(f"SELECT count(*) FROM pair_codes WHERE {_UNUSED}", (isoformat_z(now),))  # noqa: S608
            if int(unused.fetchone()[0]) >= MAX_UNUSED:
                raise PairingConflict(
                    f"at most {MAX_UNUSED} unused pairing codes may exist; cancel one or wait for one to expire"
                )
            code = generate_code()
            while self._conn.execute("SELECT 1 FROM pair_codes WHERE code_hash = ?", (hash_code(code),)).fetchone():
                code = generate_code()  # the same 40 bits as an earlier code: vanishingly rare, but never ambiguous
            code_id = "pc_" + secrets.token_hex(4)
            expires_at = isoformat_z(now + dt.timedelta(minutes=ttl_min))
            self._conn.execute(
                "INSERT INTO pair_codes (id, name, code_hash, created_at, created_by, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (code_id, name, hash_code(code), isoformat_z(now), actor, expires_at),
            )
            AuditRepository(self._conn, self._clock).record(
                actor, "pair_code.created", code_id, {"name": name, "expires_at": expires_at}
            )
        return self._require(code_id), code

    def get(self, code_id: str) -> PairCodeRecord | None:
        row = self._conn.execute(f"SELECT {_COLUMNS} FROM pair_codes WHERE id = ?", (code_id,)).fetchone()  # noqa: S608
        return _record(row) if row else None

    def list_unused(self) -> list[PairCodeRecord]:
        rows = self._conn.execute(
            f"SELECT {_COLUMNS} FROM pair_codes WHERE {_UNUSED} ORDER BY created_at, id",  # noqa: S608
            (isoformat_z(self._clock.now()),),
        ).fetchall()
        return [_record(r) for r in rows]

    def cancel(self, code_id: str, actor: str) -> PairCodeRecord:
        now = self._clock.now()
        with transaction(self._conn):
            record = self.get(code_id)
            if record is None:
                raise PairCodeNotFound(f"unknown pairing code id {code_id!r}")
            state = record.state(now)
            if state != "unused":
                raise PairingConflict(f"pairing code {code_id} is {state}; only an unused code can be cancelled")
            self._conn.execute(
                "UPDATE pair_codes SET cancelled_at = ?, cancelled_by = ? WHERE id = ?",
                (isoformat_z(now), actor, code_id),
            )
            audit = AuditRepository(self._conn, self._clock)
            audit.record(actor, "pair_code.cancelled", code_id, {"name": record.name})
        return self._require(code_id)

    def redeem(self, text: str, client: str | None = None) -> Paired | Rejected:
        """Exchange a code (as typed) for a new device token. Never raises on bad input; storage errors propagate."""
        code = normalize_code(text)
        if code is None:
            return Rejected("malformed", None)
        digest = hash_code(code)
        now = self._clock.now()
        with transaction(self._conn):
            row = self._conn.execute(
                f"SELECT {_COLUMNS}, code_hash FROM pair_codes WHERE code_hash = ?",  # noqa: S608
                (digest,),
            ).fetchone()
            if row is None or not hashes_match(row["code_hash"], digest):
                return Rejected("unknown", None)
            record = _record(row)
            state = record.state(now)
            if state != "unused":
                return Rejected(state, record.id)
            actor = f"pair:{record.id}"
            token_id, token = TokenRepository(self._conn, self._clock).insert(record.name, Scope.DEVICE, actor)
            self._conn.execute(
                "UPDATE pair_codes SET used_at = ?, token_id = ? WHERE id = ?", (isoformat_z(now), token_id, record.id)
            )
            AuditRepository(self._conn, self._clock).record(
                actor, "device.paired", record.id, {"token_id": token_id, "name": record.name, "client": client}
            )
        token_record = TokenRepository(self._conn, self._clock).get(token_id)
        if token_record is None:
            raise PairingError(f"token {token_id} not found after write")
        return Paired(self._require(record.id), token_record, token)

    def _require(self, code_id: str) -> PairCodeRecord:
        record = self.get(code_id)
        if record is None:
            raise PairingError(f"pairing code {code_id} not found after write")
        return record
