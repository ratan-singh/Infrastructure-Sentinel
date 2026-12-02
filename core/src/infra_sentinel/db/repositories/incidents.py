"""Incidents: lifecycle (open, escalate, observe, resolve, reopen), acknowledgement, timeline and rule tracking."""

from __future__ import annotations

import datetime as dt
import json
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.domain.incidents import IncidentView, Tracking
from infra_sentinel.domain.states import HealthState, Severity

ACK_NOTE_MAX = 200


class IncidentError(Exception):
    pass


@dataclass(frozen=True)
class IncidentRecord:
    id: str
    key: str
    resource_kind: str
    resource_id: str
    resource_name: str
    severity: Severity
    status: str  # ACTIVE | RESOLVED
    title: str
    summary: str
    evidence: dict[str, Any]
    current_state: HealthState
    started_at: str
    opened_at: str
    last_observed_at: str
    updated_at: str
    resolved_at: str | None
    resolution: str | None
    acknowledged_at: str | None
    acknowledged_by: str | None
    ack_note: str | None
    reopen_count: int

    @property
    def active(self) -> bool:
        return self.status == "ACTIVE"

    def view(self) -> IncidentView:
        return IncidentView(self.id, self.active, self.severity, _ts(self.resolved_at))


@dataclass(frozen=True)
class IncidentEvent:
    seq: int
    at: str
    event: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class Observation:
    """What the rules saw for one resource on this evaluation."""

    key: str
    resource_kind: str
    resource_id: str
    resource_name: str
    state: HealthState
    summary: str
    evidence: dict[str, Any]
    evidence_at: dt.datetime | None = None  # when the state was observed (None: now)
    remote: bool = False  # reached over the network (not loopback): subject to the observer gate
    last_success_at: dt.datetime | None = None  # the last time this resource answered (remote resources)
    title: str | None = None  # a title of its own (forecast risks); otherwise derived from the resource and state


def _ts(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value) if value else None


def _incident(row: sqlite3.Row) -> IncidentRecord:
    return IncidentRecord(
        row["id"], row["key"], row["resource_kind"], row["resource_id"], row["resource_name"],
        Severity(row["severity"]), row["status"], row["title"], row["summary"], json.loads(row["evidence"]),
        HealthState(row["current_state"]), row["started_at"], row["opened_at"], row["last_observed_at"],
        row["updated_at"], row["resolved_at"], row["resolution"], row["acknowledged_at"], row["acknowledged_by"],
        row["ack_note"], row["reopen_count"],
    )  # fmt: skip


class IncidentRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    @property
    def clock(self) -> Clock:
        return self._clock

    # --- Rule tracking ---------------------------------------------------------------------------------------------

    def tracking(self, key: str) -> Tracking:
        row = self._conn.execute("SELECT * FROM incident_tracking WHERE key = ?", (key,)).fetchone()
        if row is None:
            return Tracking()
        return Tracking(
            _ts(row["bad_since"]), _ts(row["critical_since"]), _ts(row["unknown_since"]), _ts(row["good_since"])
        )

    def save_tracking(self, key: str, tracking: Tracking) -> None:
        def s(value: dt.datetime | None) -> str | None:
            return isoformat_z(value) if value else None

        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO incident_tracking (key, bad_since, critical_since, unknown_since, good_since, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (key) DO UPDATE SET bad_since = excluded.bad_since,"
                " critical_since = excluded.critical_since, unknown_since = excluded.unknown_since,"
                " good_since = excluded.good_since, updated_at = excluded.updated_at",
                (key, s(tracking.bad_since), s(tracking.critical_since), s(tracking.unknown_since),
                 s(tracking.good_since), isoformat_z(self._clock.now())),
            )  # fmt: skip

    def forget_tracking(self, keep: set[str]) -> int:
        """Drop tracking rows for resources that are no longer monitored."""
        rows = self._conn.execute("SELECT key FROM incident_tracking").fetchall()
        gone = [r["key"] for r in rows if r["key"] not in keep]
        if gone:
            with transaction(self._conn):
                self._conn.executemany("DELETE FROM incident_tracking WHERE key = ?", [(k,) for k in gone])
        return len(gone)

    # --- Lifecycle -------------------------------------------------------------------------------------------------

    def latest_for(self, key: str) -> IncidentRecord | None:
        row = self._conn.execute(
            "SELECT * FROM incidents WHERE key = ? ORDER BY (status = 'ACTIVE') DESC, opened_at DESC, rowid DESC"
            " LIMIT 1",
            (key,),
        ).fetchone()
        return _incident(row) if row else None

    def open(
        self, obs: Observation, severity: Severity, title: str, started_at: dt.datetime, now: dt.datetime
    ) -> IncidentRecord:
        incident_id = "inc_" + secrets.token_hex(4)
        at = isoformat_z(now)
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO incidents (id, key, resource_kind, resource_id, resource_name, severity, status, title,"
                " summary, evidence, current_state, started_at, opened_at, last_observed_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?, ?, ?, ?, ?)",
                (incident_id, obs.key, obs.resource_kind, obs.resource_id, obs.resource_name, severity.value,
                 title[:200], obs.summary[:500], json.dumps(obs.evidence), obs.state.value, isoformat_z(started_at),
                 at, at, at),
            )  # fmt: skip
            self._event(incident_id, at, "opened", {"severity": severity.value, "summary": obs.summary[:500]})
        return self._require(incident_id)

    def reopen(
        self, incident: IncidentRecord, obs: Observation, severity: Severity, now: dt.datetime
    ) -> IncidentRecord:
        """The condition came back soon after recovery: the same incident becomes active again, unacknowledged."""
        at = isoformat_z(now)
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE incidents SET status = 'ACTIVE', severity = ?, summary = ?, evidence = ?, current_state = ?,"
                " last_observed_at = ?, updated_at = ?, resolved_at = NULL, resolution = NULL, acknowledged_at = NULL,"
                " acknowledged_by = NULL, ack_note = NULL, reopen_count = reopen_count + 1 WHERE id = ?",
                (severity.value, obs.summary[:500], json.dumps(obs.evidence), obs.state.value, at, at, incident.id),
            )
            self._event(incident.id, at, "reopened", {"severity": severity.value, "summary": obs.summary[:500]})
        return self._require(incident.id)

    def retitle(self, incident: IncidentRecord, title: str, now: dt.datetime) -> IncidentRecord:
        at = isoformat_z(now)
        with transaction(self._conn):
            self._conn.execute("UPDATE incidents SET title = ?, updated_at = ? WHERE id = ?",
                               (title[:200], at, incident.id))  # fmt: skip
            self._event(incident.id, at, "retitled", {"from": incident.title, "to": title[:200]})
        return self._require(incident.id)

    def escalate(self, incident: IncidentRecord, obs: Observation, now: dt.datetime) -> IncidentRecord:
        at = isoformat_z(now)
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE incidents SET severity = 'CRITICAL', summary = ?, evidence = ?, current_state = ?,"
                " last_observed_at = ?, updated_at = ? WHERE id = ?",
                (obs.summary[:500], json.dumps(obs.evidence), obs.state.value, at, at, incident.id),
            )
            self._event(incident.id, at, "escalated", {"from": incident.severity.value, "to": "CRITICAL",
                                                       "summary": obs.summary[:500]})  # fmt: skip
        return self._require(incident.id)

    def observe(self, incident: IncidentRecord, obs: Observation, now: dt.datetime) -> bool:
        """Refresh the latest observation. Returns whether anything was written: writes only when the state or
        evidence changed, or (while the condition persists) at most once a minute for `last_observed_at`."""
        still_bad = obs.state in (HealthState.DEGRADED, HealthState.CRITICAL, HealthState.OFFLINE)
        changed = obs.state is not incident.current_state or obs.evidence != incident.evidence
        last_seen = _ts(incident.last_observed_at)
        refresh = still_bad and (last_seen is None or now - last_seen >= dt.timedelta(seconds=60))
        if not (changed or refresh):
            return False
        at = isoformat_z(now)
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE incidents SET summary = ?, evidence = ?, current_state = ?, updated_at = ?,"
                " last_observed_at = CASE WHEN ? THEN ? ELSE last_observed_at END WHERE id = ?",
                (obs.summary[:500], json.dumps(obs.evidence), obs.state.value, at, int(still_bad), at, incident.id),
            )
        return True

    def resolve(self, incident: IncidentRecord, resolution: str, now: dt.datetime, state: HealthState | None = None
                ) -> IncidentRecord:  # fmt: skip
        at = isoformat_z(now)
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE incidents SET status = 'RESOLVED', resolved_at = ?, resolution = ?, updated_at = ?,"
                " current_state = COALESCE(?, current_state) WHERE id = ?",
                (at, resolution[:200], at, state.value if state else None, incident.id),
            )
            self._event(incident.id, at, "resolved", {"resolution": resolution[:200]})
        return self._require(incident.id)

    def acknowledge(self, incident_id: str, actor: str, note: str | None) -> tuple[IncidentRecord, bool]:
        """Returns (incident, whether this call acknowledged it). Acknowledging twice is harmless; a resolved incident
        cannot be acknowledged."""
        if note is not None and len(note) > ACK_NOTE_MAX:
            raise IncidentError(f"note must be at most {ACK_NOTE_MAX} characters")
        incident = self.get(incident_id)
        if incident is None:
            raise IncidentError(f"unknown incident {incident_id}")
        if not incident.active:
            raise IncidentError(f"incident {incident_id} is already resolved")
        if incident.acknowledged_at is not None:
            return incident, False
        at = isoformat_z(self._clock.now())
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE incidents SET acknowledged_at = ?, acknowledged_by = ?, ack_note = ?, updated_at = ?"
                " WHERE id = ?",
                (at, actor[:100], note, at, incident_id),
            )
            self._event(incident_id, at, "acknowledged", {"by": actor[:100], "note": note})
            AuditRepository(self._conn, self._clock).record(actor, "incident.acknowledged", incident_id,
                                                            {"note": note})  # fmt: skip
        return self._require(incident_id), True

    # --- Reading ---------------------------------------------------------------------------------------------------

    def get(self, incident_id: str) -> IncidentRecord | None:
        row = self._conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        return _incident(row) if row else None

    def active(self) -> list[IncidentRecord]:
        rows = self._conn.execute(
            "SELECT * FROM incidents WHERE status = 'ACTIVE'"
            " ORDER BY (severity = 'CRITICAL') DESC, (acknowledged_at IS NULL) DESC, opened_at DESC"
        ).fetchall()
        return [_incident(r) for r in rows]

    def list_incidents(self, status: str = "all", limit: int = 100) -> list[IncidentRecord]:
        where = {"active": "WHERE status = 'ACTIVE'", "resolved": "WHERE status = 'RESOLVED'", "all": ""}[status]
        rows = self._conn.execute(
            f"SELECT * FROM incidents {where} ORDER BY (status = 'ACTIVE') DESC, opened_at DESC, rowid DESC LIMIT ?",  # noqa: S608
            (limit,),
        ).fetchall()
        return [_incident(r) for r in rows]

    def events(self, incident_id: str, limit: int = 100) -> list[IncidentEvent]:
        rows = self._conn.execute(
            "SELECT * FROM incident_events WHERE incident_id = ? ORDER BY seq DESC LIMIT ?", (incident_id, limit)
        ).fetchall()
        return [IncidentEvent(r["seq"], r["at"], r["event"], json.loads(r["detail"])) for r in rows]

    def purge(self, resolved_before: dt.datetime) -> int:
        """Delete incidents resolved before the cut-off, with their timeline and notification history."""
        cutoff = isoformat_z(resolved_before)
        with transaction(self._conn):
            ids = [r["id"] for r in self._conn.execute(
                "SELECT id FROM incidents WHERE status = 'RESOLVED' AND resolved_at < ?", (cutoff,))]  # fmt: skip
            for incident_id in ids:
                self._conn.execute("DELETE FROM notifications WHERE incident_id = ?", (incident_id,))
                self._conn.execute("DELETE FROM incident_events WHERE incident_id = ?", (incident_id,))
                self._conn.execute("DELETE FROM incidents WHERE id = ?", (incident_id,))
        return len(ids)

    # --- Internal --------------------------------------------------------------------------------------------------

    def _event(self, incident_id: str, at: str, event: str, detail: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO incident_events (incident_id, at, event, detail) VALUES (?, ?, ?, ?)",
            (incident_id, at, event, json.dumps(detail)),
        )

    def _require(self, incident_id: str) -> IncidentRecord:
        incident = self.get(incident_id)
        if incident is None:
            raise IncidentError(f"unknown incident {incident_id}")
        return incident
