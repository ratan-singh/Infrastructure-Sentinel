"""Monitored hosts, their Node Agent samples and lifecycle events."""

from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.db.repositories.tokens import TokenRepository
from infra_sentinel.domain.states import HealthState
from infra_sentinel.security.tokens import Scope

HOST_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # ASCII: host names appear on the board's screen
ROLE_RE = re.compile(r"[A-Za-z0-9 ._-]{0,64}")
MAX_SAMPLE_BYTES = 16 * 1024


class HostError(Exception):
    pass


@dataclass(frozen=True)
class HostRecord:
    id: str
    name: str
    role: str
    enabled: bool
    created_at: str
    created_by: str
    last_seen_at: str | None
    hostname: str | None
    agent_version: str | None
    boot_id: str | None
    clock_skew_s: float | None
    state: HealthState
    state_since: str
    state_reasons: list[dict[str, str]]


@dataclass(frozen=True)
class Sample:
    observed_at: str
    received_at: str
    metrics: dict[str, Any]
    errors: list[dict[str, Any]]


@dataclass(frozen=True)
class HostEvent:
    seq: int
    at: str
    event: str
    from_state: str | None
    to_state: str | None
    detail: dict[str, Any]


@dataclass(frozen=True)
class SampleData:
    observed_at: dt.datetime
    metrics: dict[str, Any]
    errors: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class ReportData:
    hostname: str
    agent_version: str
    sent_at: dt.datetime
    dropped: int
    samples: list[SampleData]


@dataclass(frozen=True)
class IngestResult:
    accepted: int
    duplicates: int
    rejected: int


def _host(row: sqlite3.Row) -> HostRecord:
    return HostRecord(
        row["id"],
        row["name"],
        row["role"],
        bool(row["enabled"]),
        row["created_at"],
        row["created_by"],
        row["last_seen_at"],
        row["hostname"],
        row["agent_version"],
        row["boot_id"],
        row["clock_skew_s"],
        HealthState(row["state"]),
        row["state_since"],
        json.loads(row["state_reasons"]),
    )


class HostRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    # --- Inventory -------------------------------------------------------------------------------------------------

    def create(self, name: str, role: str, actor: str) -> tuple[HostRecord, str]:
        """Add a host and issue its agent token (returned once; only its hash is stored)."""
        if not HOST_NAME_RE.fullmatch(name):
            raise HostError("host name must be 1-64 characters: letters, digits, '.', '_' or '-'")
        if not ROLE_RE.fullmatch(role):
            raise HostError("role must be at most 64 characters: letters, digits, spaces, '.', '_' or '-'")
        if self.get_by_name(name) is not None:
            raise HostError(f"a host named {name!r} already exists")
        host_id = "host_" + secrets.token_hex(4)
        now = isoformat_z(self._clock.now())
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO hosts (id, name, role, created_at, created_by, state, state_since)"
                " VALUES (?, ?, ?, ?, ?, 'UNKNOWN', ?)",
                (host_id, name, role, now, actor, now),
            )
            _, token = TokenRepository(self._conn, self._clock).insert(f"agent:{name}", Scope.AGENT, actor, host_id)
            self._event(host_id, "enrolled", None, "UNKNOWN", {"by": actor})
            AuditRepository(self._conn, self._clock).record(
                actor, "host.created", host_id, {"name": name, "role": role}
            )
        return self._require(host_id), token

    def rotate_token(self, name: str, actor: str) -> tuple[HostRecord, str, list[str]]:
        """Revoke the host's agent token(s) and issue a new one. Returns the host, the new token and revoked ids."""
        host = self._require_name(name)
        with transaction(self._conn):
            tokens = TokenRepository(self._conn, self._clock)
            revoked = tokens.revoke_host_tokens(host.id, actor)
            _, token = tokens.insert(f"agent:{name}", Scope.AGENT, actor, host.id)
            self._event(host.id, "token_rotated", None, None, {"revoked": revoked})
        return host, token, revoked

    def set_enabled(self, name: str, enabled: bool, actor: str) -> HostRecord:
        host = self._require_name(name)
        if host.enabled == enabled:
            return host
        with transaction(self._conn):
            self._conn.execute("UPDATE hosts SET enabled = ? WHERE id = ?", (int(enabled), host.id))
            self._event(host.id, "enabled" if enabled else "disabled", None, None, {"by": actor})
            AuditRepository(self._conn, self._clock).record(
                actor, "host.enabled" if enabled else "host.disabled", host.id, {"name": name}
            )
        return self._require(host.id)

    def rename(self, name: str, new_name: str, actor: str) -> HostRecord:
        """Give a host another name. Its id stays, and with it its agent token, samples, events, checks, trends and
        incidents; its active agent token's label follows. Readiness profiles name hosts: the caller updates them
        (readiness.rename_host_in_profiles)."""
        host = self._require_name(name)
        if new_name == host.name:
            return host
        if not HOST_NAME_RE.fullmatch(new_name):
            raise HostError("host name must be 1-64 characters: letters, digits, '.', '_' or '-'")
        if self.get_by_name(new_name) is not None:
            raise HostError(f"a host named {new_name!r} already exists")
        with transaction(self._conn):
            self._conn.execute("UPDATE hosts SET name = ? WHERE id = ?", (new_name, host.id))
            self._conn.execute(
                "UPDATE api_tokens SET name = ? WHERE host_id = ? AND name = ? AND revoked_at IS NULL",
                (f"agent:{new_name}", host.id, f"agent:{host.name}"),
            )
            self._event(host.id, "renamed", None, None, {"from": host.name, "to": new_name, "by": actor})
            AuditRepository(self._conn, self._clock).record(
                actor, "host.renamed", host.id, {"from": host.name, "to": new_name}
            )
        return self._require(host.id)

    def set_role(self, name: str, role: str, actor: str) -> HostRecord:
        host = self._require_name(name)
        if not ROLE_RE.fullmatch(role):
            raise HostError("role must be at most 64 characters: letters, digits, spaces, '.', '_' or '-'")
        if role == host.role:
            return host
        with transaction(self._conn):
            self._conn.execute("UPDATE hosts SET role = ? WHERE id = ?", (role, host.id))
            AuditRepository(self._conn, self._clock).record(
                actor, "host.role_changed", host.id, {"name": host.name, "role": role}
            )
        return self._require(host.id)

    def remove(self, name: str, actor: str) -> HostRecord:
        """Delete a host with its samples and events. Its agent tokens are revoked and kept (unlinked) for the audit
        trail; checks shown under it are detached. Its incidents resolve on the next evaluation."""
        host = self._require_name(name)
        with transaction(self._conn):
            revoked = TokenRepository(self._conn, self._clock).revoke_host_tokens(host.id, actor)
            self._conn.execute("UPDATE api_tokens SET host_id = NULL WHERE host_id = ?", (host.id,))
            self._conn.execute("UPDATE checks SET host_id = NULL WHERE host_id = ?", (host.id,))
            self._conn.execute("DELETE FROM metric_samples WHERE host_id = ?", (host.id,))
            self._conn.execute("DELETE FROM host_events WHERE host_id = ?", (host.id,))
            self._conn.execute("DELETE FROM hosts WHERE id = ?", (host.id,))
            AuditRepository(self._conn, self._clock).record(
                actor, "host.removed", host.id, {"name": host.name, "revoked_tokens": revoked}
            )
        return host

    def get(self, host_id: str) -> HostRecord | None:
        row = self._conn.execute("SELECT * FROM hosts WHERE id = ?", (host_id,)).fetchone()
        return _host(row) if row else None

    def get_by_name(self, name: str) -> HostRecord | None:
        row = self._conn.execute("SELECT * FROM hosts WHERE name = ?", (name,)).fetchone()
        return _host(row) if row else None

    def list_hosts(self, enabled_only: bool = False) -> list[HostRecord]:
        where = " WHERE enabled = 1" if enabled_only else ""
        return [_host(r) for r in self._conn.execute(f"SELECT * FROM hosts{where} ORDER BY name")]  # noqa: S608

    # --- Agent reports -------------------------------------------------------------------------------------------

    def ingest(self, host_id: str, report: ReportData) -> IngestResult:
        """Store a report's samples (idempotent on (host, observed_at)) and update the host's last-seen data."""
        received = self._clock.now()
        received_at = isoformat_z(received)
        accepted = duplicates = rejected = 0
        newest_boot: tuple[str, str] | None = None  # (observed_at, boot_id) of the newest accepted sample
        with transaction(self._conn):
            host = self._require(host_id)
            if not host.enabled:
                raise HostError(f"host {host.name} is disabled")
            for sample in report.samples:
                observed_at = isoformat_z(sample.observed_at)
                metrics = json.dumps(sample.metrics, ensure_ascii=False, separators=(",", ":"))
                errors = json.dumps(sample.errors[:20], ensure_ascii=False, separators=(",", ":"))
                if len(metrics) + len(errors) > MAX_SAMPLE_BYTES:
                    rejected += 1
                    continue
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO metric_samples (host_id, observed_at, received_at, metrics, errors)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (host_id, observed_at, received_at, metrics, errors),
                )
                if cur.rowcount:
                    accepted += 1
                    boot_id = sample.metrics.get("boot_id")
                    if isinstance(boot_id, str) and (newest_boot is None or observed_at > newest_boot[0]):
                        newest_boot = (observed_at, boot_id[:64])
                else:
                    duplicates += 1
            if host.last_seen_at is None:
                self._event(
                    host_id,
                    "first_report",
                    None,
                    None,
                    {"hostname": report.hostname[:255], "agent_version": report.agent_version[:32]},
                )
            boot_id = host.boot_id
            if newest_boot is not None:
                if host.boot_id is not None and newest_boot[1] != host.boot_id:
                    self._event(
                        host_id, "rebooted", None, None, {"previous_boot_id": host.boot_id, "boot_id": newest_boot[1]}
                    )
                boot_id = newest_boot[1]
            if report.dropped > 0:
                self._event(host_id, "samples_dropped", None, None, {"count": report.dropped})
            skew = round((received - report.sent_at).total_seconds(), 1)
            self._conn.execute(
                "UPDATE hosts SET last_seen_at = ?, hostname = ?, agent_version = ?, boot_id = ?, clock_skew_s = ?"
                " WHERE id = ?",
                (received_at, report.hostname[:255], report.agent_version[:32], boot_id, skew, host_id),
            )
        return IngestResult(accepted, duplicates, rejected)

    def latest_sample(self, host_id: str) -> Sample | None:
        row = self._conn.execute(
            "SELECT * FROM metric_samples WHERE host_id = ? ORDER BY observed_at DESC LIMIT 1", (host_id,)
        ).fetchone()
        return _sample(row) if row else None

    def samples(self, host_id: str, since: str | None, limit: int) -> list[Sample]:
        rows = self._conn.execute(
            "SELECT * FROM metric_samples WHERE host_id = ? AND observed_at >= ? ORDER BY observed_at DESC LIMIT ?",
            (host_id, since or "", limit),
        ).fetchall()
        return [_sample(r) for r in reversed(rows)]

    # --- State and events ----------------------------------------------------------------------------------------

    def set_state(self, host: HostRecord, state: HealthState, reasons: list[dict[str, str]], event: str | None) -> None:
        now = isoformat_z(self._clock.now())
        with transaction(self._conn):
            if state is not host.state:
                self._conn.execute(
                    "UPDATE hosts SET state = ?, state_since = ?, state_reasons = ? WHERE id = ?",
                    (state.value, now, json.dumps(reasons), host.id),
                )
                self._event(host.id, event or "state_changed", host.state.value, state.value, {"reasons": reasons})
            else:
                self._conn.execute("UPDATE hosts SET state_reasons = ? WHERE id = ?", (json.dumps(reasons), host.id))

    def events(self, host_id: str, limit: int = 50) -> list[HostEvent]:
        rows = self._conn.execute(
            "SELECT * FROM host_events WHERE host_id = ? ORDER BY seq DESC LIMIT ?", (host_id, limit)
        ).fetchall()
        return [
            HostEvent(r["seq"], r["at"], r["event"], r["from_state"], r["to_state"], json.loads(r["detail"]))
            for r in rows
        ]

    def purge(self, samples_before: dt.datetime, events_before: dt.datetime) -> tuple[int, int]:
        """Retention: delete samples and events older than the given instants. Returns (samples, events) removed."""
        with transaction(self._conn):
            samples = self._conn.execute(
                "DELETE FROM metric_samples WHERE received_at < ?", (isoformat_z(samples_before),)
            ).rowcount
            events = self._conn.execute("DELETE FROM host_events WHERE at < ?", (isoformat_z(events_before),)).rowcount
        return samples, events

    def _event(
        self, host_id: str, event: str, from_state: str | None, to_state: str | None, detail: dict[str, Any]
    ) -> None:
        self._conn.execute(
            "INSERT INTO host_events (host_id, at, event, from_state, to_state, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (host_id, isoformat_z(self._clock.now()), event, from_state, to_state, json.dumps(detail)),
        )

    def _require(self, host_id: str) -> HostRecord:
        host = self.get(host_id)
        if host is None:
            raise HostError(f"unknown host {host_id}")
        return host

    def _require_name(self, name: str) -> HostRecord:
        host = self.get_by_name(name)
        if host is None:
            raise HostError(f"unknown host {name!r}")
        return host


def _sample(row: sqlite3.Row) -> Sample:
    return Sample(row["observed_at"], row["received_at"], json.loads(row["metrics"]), json.loads(row["errors"]))
