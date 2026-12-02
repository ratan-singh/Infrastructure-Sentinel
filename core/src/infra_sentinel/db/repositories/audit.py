"""Append-only audit trail."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.security.tokens import redact_value


@dataclass(frozen=True)
class AuditEvent:
    seq: int
    at: str
    actor: str
    event: str
    ref: str | None
    data: dict[str, Any]


class AuditRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def record(self, actor: str, event: str, ref: str | None = None, data: Mapping[str, Any] | None = None) -> None:
        # Values are redacted before encoding (a second line of defence: callers must not pass secrets at all).
        # Redacting the encoded text instead could break JSON escapes and fail the table's json_valid() check.
        payload = json.dumps(redact_value(dict(data or {})), ensure_ascii=False, sort_keys=True)
        self._conn.execute(
            "INSERT INTO audit_events (at, actor, event, ref, data) VALUES (?, ?, ?, ?, ?)",
            (isoformat_z(self._clock.now()), actor, event, ref, payload),
        )

    def list_events(self, ref: str | None = None, limit: int = 200) -> list[AuditEvent]:
        query = "SELECT * FROM audit_events"
        args: tuple[str, ...] = ()
        if ref is not None:
            query, args = query + " WHERE ref = ?", (ref,)
        rows = self._conn.execute(query + " ORDER BY seq DESC LIMIT ?", (*args, limit)).fetchall()
        return [AuditEvent(r["seq"], r["at"], r["actor"], r["event"], r["ref"], json.loads(r["data"])) for r in rows]
