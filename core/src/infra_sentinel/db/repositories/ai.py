"""AI explanations (S7, ADR-0015): advisory text kept for display and audit. Nothing in monitoring, incidents,
notifications or readiness reads this table; the board shows the stored summary, it never asks the model itself."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.readiness import ProfileRecord, ReadinessRepository

RETAIN_DAYS = 90
SUBJECT_MAX = 300


@dataclass(frozen=True)
class ExplanationRecord:
    id: int
    kind: str
    subject: str
    created_at: str
    actor: str
    model: str
    basis: str
    status: str
    output: dict[str, Any]
    error: str | None
    duration_ms: int | None
    tokens: int | None


def basis(*parts: Any) -> str:
    """What an explanation was based on; it is reused (and shown as current) while this is unchanged."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def incident_basis(repo: IncidentRepository, incident: IncidentRecord) -> str:
    events = repo.events(incident.id, 1)
    return basis(
        incident.id,
        incident.status,
        incident.severity.value,
        incident.current_state.value,
        incident.acknowledged_at,
        events[0].seq if events else 0,
    )


def readiness_basis(repo: ReadinessRepository, profile: ProfileRecord) -> str:
    runs = repo.runs(profile.id, 1)
    return basis(profile.id, profile.definition_sha, runs[0].id if runs else None)


def _record(row: sqlite3.Row) -> ExplanationRecord:
    return ExplanationRecord(
        row["id"],
        row["kind"],
        row["subject"],
        row["created_at"],
        row["actor"],
        row["model"],
        row["evidence_sha"],
        row["status"],
        json.loads(row["output"]),
        row["error"],
        row["duration_ms"],
        row["tokens"],
    )


class AIRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def record(
        self,
        kind: str,
        subject: str,
        actor: str,
        model: str,
        basis_sha: str,
        output: dict[str, Any],
        error: str | None = None,
        duration_ms: int | None = None,
        tokens: int | None = None,
    ) -> ExplanationRecord:
        now = self._clock.now()
        status = "failed" if error else "ok"
        with transaction(self._conn):
            cur = self._conn.execute(
                "INSERT INTO ai_explanations (kind, subject, created_at, actor, model, evidence_sha, status, output,"
                " error, duration_ms, tokens) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    kind,
                    subject[:SUBJECT_MAX],
                    isoformat_z(now),
                    actor,
                    model,
                    basis_sha,
                    status,
                    json.dumps(output, ensure_ascii=False),
                    error,
                    duration_ms,
                    tokens,
                ),
            )
            # Retention lives here so that the monitoring scheduler never has to know this table exists.
            cutoff = isoformat_z(now - dt.timedelta(days=RETAIN_DAYS))
            self._conn.execute("DELETE FROM ai_explanations WHERE created_at < ?", (cutoff,))
            AuditRepository(self._conn, self._clock).record(
                actor,
                f"ai.{kind}",
                subject[:100] if kind != "question" else None,
                {"status": status, "model": model, "tokens": tokens, "error": error},
            )
        found = self.get(int(cur.lastrowid or 0))
        if found is None:  # pragma: no cover (just written, in the same connection)
            raise sqlite3.DatabaseError("explanation not stored")
        return found

    def get(self, explanation_id: int) -> ExplanationRecord | None:
        row = self._conn.execute("SELECT * FROM ai_explanations WHERE id = ?", (explanation_id,)).fetchone()
        return _record(row) if row else None

    def latest(self, kind: str, subject: str) -> ExplanationRecord | None:
        """The latest successful explanation of a subject."""
        row = self._conn.execute(
            "SELECT * FROM ai_explanations WHERE kind = ? AND subject = ? AND status = 'ok' ORDER BY id DESC LIMIT 1",
            (kind, subject),
        ).fetchone()
        return _record(row) if row else None

    def history(self, limit: int = 50) -> list[ExplanationRecord]:
        rows = self._conn.execute("SELECT * FROM ai_explanations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [_record(r) for r in rows]

    def calls_since(self, since: dt.datetime) -> int:
        """Provider calls made (successful or not) since `since`: the daily limit counts these."""
        row = self._conn.execute(
            "SELECT count(*) AS n FROM ai_explanations WHERE created_at >= ?", (isoformat_z(since),)
        ).fetchone()
        return int(row["n"])
