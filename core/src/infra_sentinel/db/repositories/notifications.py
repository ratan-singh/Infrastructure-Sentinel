"""Notification channels and the delivery outbox / history."""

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
from infra_sentinel.db.repositories.checks import CHECK_NAME_RE
from infra_sentinel.domain.states import Severity

MAX_PENDING = 200  # bounded queue: beyond this the oldest pending message is dropped
# Pulled channels (ADR-0021): the board collects its messages, so its PENDING rows wait for the board, not for the
# dispatcher. Kept in sync with notify.PULL_KINDS (tests/test_voice.py).
PULL_KINDS_SQL = "('board')"


class ChannelError(Exception):
    pass


@dataclass(frozen=True)
class ChannelRecord:
    id: str
    name: str
    kind: str
    params: dict[str, Any]
    min_severity: Severity
    enabled: bool
    created_at: str
    last_success_at: str | None
    last_failure_at: str | None
    last_error: str | None

    @property
    def failing(self) -> bool:
        return self.last_failure_at is not None and (
            self.last_success_at is None or self.last_failure_at > self.last_success_at
        )


@dataclass(frozen=True)
class NotificationRecord:
    id: int
    channel_id: str
    incident_id: str | None
    event: str
    severity: str | None
    created_at: str
    not_before: str
    status: str
    attempts: int
    last_attempt_at: str | None
    sent_at: str | None
    error: str | None
    message: str | None
    reason: str | None


def _channel(row: sqlite3.Row) -> ChannelRecord:
    return ChannelRecord(row["id"], row["name"], row["kind"], json.loads(row["params"]), Severity(row["min_severity"]),
                         bool(row["enabled"]), row["created_at"], row["last_success_at"], row["last_failure_at"],
                         row["last_error"])  # fmt: skip


def _notification(row: sqlite3.Row) -> NotificationRecord:
    return NotificationRecord(*(row[k] for k in NotificationRecord.__dataclass_fields__))


class NotificationRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    # --- Channels -----------------------------------------------------------------------------------------------------

    def add_channel(self, name: str, kind: str, params: dict[str, Any], min_severity: Severity, actor: str
                    ) -> ChannelRecord:  # fmt: skip
        if not CHECK_NAME_RE.fullmatch(name):
            raise ChannelError("channel name must be 1-64 characters: letters, digits, '.', '_' or '-'")
        if self.channel_by_name(name) is not None:
            raise ChannelError(f"a channel named {name!r} already exists")
        channel_id = "ch_" + secrets.token_hex(4)
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO notification_channels (id, name, kind, params, min_severity, created_at, created_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (channel_id, name, kind, json.dumps(params), min_severity.value, isoformat_z(self._clock.now()),
                 actor),
            )  # fmt: skip
            AuditRepository(self._conn, self._clock).record(actor, "channel.created", channel_id,
                                                            {"name": name, "kind": kind})  # fmt: skip
        return self._require(channel_id)

    def set_channel_enabled(self, name: str, enabled: bool, actor: str) -> ChannelRecord:
        channel = self._require_name(name)
        if channel.enabled != enabled:
            with transaction(self._conn):
                self._conn.execute(
                    "UPDATE notification_channels SET enabled = ? WHERE id = ?", (int(enabled), channel.id)
                )
                if not enabled:
                    self._conn.execute(
                        "UPDATE notifications SET status = 'SUPERSEDED', reason = 'channel disabled'"
                        " WHERE channel_id = ? AND status = 'PENDING'",
                        (channel.id,),
                    )
                AuditRepository(self._conn, self._clock).record(
                    actor, "channel.enabled" if enabled else "channel.disabled", channel.id, {"name": name}
                )
        return self._require(channel.id)

    def set_channel_credential(self, name: str, credential_file: str, actor: str) -> ChannelRecord:
        """Point a channel at another credential file (the core moved to another host, or the file did). The caller
        has checked the file; the audit record names the channel, not where its secret lives."""
        channel = self._require_name(name)
        params = {**channel.params, "credential_file": credential_file}
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE notification_channels SET params = ? WHERE id = ?", (json.dumps(params), channel.id)
            )
            AuditRepository(self._conn, self._clock).record(
                actor, "channel.credential_changed", channel.id, {"name": name, "kind": channel.kind}
            )
        return self._require(channel.id)

    def remove_channel(self, name: str, actor: str) -> ChannelRecord:
        channel = self._require_name(name)
        with transaction(self._conn):
            self._conn.execute("DELETE FROM notifications WHERE channel_id = ?", (channel.id,))
            self._conn.execute("DELETE FROM notification_channels WHERE id = ?", (channel.id,))
            AuditRepository(self._conn, self._clock).record(actor, "channel.removed", channel.id,
                                                            {"name": name, "kind": channel.kind})  # fmt: skip
        return channel

    def channel(self, channel_id: str) -> ChannelRecord | None:
        row = self._conn.execute("SELECT * FROM notification_channels WHERE id = ?", (channel_id,)).fetchone()
        return _channel(row) if row else None

    def channel_by_name(self, name: str) -> ChannelRecord | None:
        row = self._conn.execute("SELECT * FROM notification_channels WHERE name = ?", (name,)).fetchone()
        return _channel(row) if row else None

    def channels(self, enabled_only: bool = False) -> list[ChannelRecord]:
        where = " WHERE enabled = 1" if enabled_only else ""
        return [_channel(r) for r in self._conn.execute(f"SELECT * FROM notification_channels{where} ORDER BY name")]  # noqa: S608

    def channel_result(self, channel_id: str, error: str | None, at: dt.datetime) -> None:
        when = isoformat_z(at)
        with transaction(self._conn):
            if error is None:
                self._conn.execute("UPDATE notification_channels SET last_success_at = ? WHERE id = ?",
                                   (when, channel_id))  # fmt: skip
            else:
                self._conn.execute(
                    "UPDATE notification_channels SET last_failure_at = ?, last_error = ? WHERE id = ?",
                    (when, error[:300], channel_id),
                )

    # --- Outbox -------------------------------------------------------------------------------------------------------

    def enqueue(self, channel_id: str, incident_id: str | None, event: str, severity: str | None,
                not_before: dt.datetime, reason: str | None = None) -> int:  # fmt: skip
        now = isoformat_z(self._clock.now())
        with transaction(self._conn):
            pending = self._conn.execute("SELECT count(*) FROM notifications WHERE status = 'PENDING'").fetchone()[0]
            if pending >= MAX_PENDING:
                self._conn.execute(
                    "UPDATE notifications SET status = 'DROPPED', reason = 'queue full' WHERE id IN (SELECT id FROM"
                    " notifications WHERE status = 'PENDING' ORDER BY id LIMIT ?)",
                    (pending - MAX_PENDING + 1,),
                )
            cursor = self._conn.execute(
                "INSERT INTO notifications (channel_id, incident_id, event, severity, created_at, not_before, status,"
                " reason) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)",
                (channel_id, incident_id, event, severity, now, isoformat_z(not_before), reason),
            )
        return int(cursor.lastrowid or 0)

    def record_test(self, channel_id: str, message: str, error: str | None, at: dt.datetime) -> int:
        when = isoformat_z(at)
        with transaction(self._conn):
            cursor = self._conn.execute(
                "INSERT INTO notifications (channel_id, event, created_at, not_before, status, attempts,"
                " last_attempt_at, sent_at, error, message) VALUES (?, 'test', ?, ?, ?, 1, ?, ?, ?, ?)",
                (channel_id, when, when, "SENT" if error is None else "FAILED", when,
                 when if error is None else None, error[:300] if error else None, message),
            )  # fmt: skip
        return int(cursor.lastrowid or 0)

    def enqueue_test(self, channel_id: str, at: dt.datetime) -> int:
        """A test message for a pulled channel: PENDING until the board collects and confirms it."""
        when = isoformat_z(at)
        with transaction(self._conn):
            cursor = self._conn.execute(
                "INSERT INTO notifications (channel_id, event, created_at, not_before, status)"
                " VALUES (?, 'test', ?, ?, 'PENDING')",
                (channel_id, when, when),
            )
        return int(cursor.lastrowid or 0)

    def due(self, now: dt.datetime, limit: int = 20, pull: bool = False) -> list[NotificationRecord]:
        """PENDING messages due by `now`, oldest first: those the dispatcher sends, or (`pull`) those a device
        collects. Kept apart, so messages waiting for an absent board never hold up the other channels."""
        kinds = "IN" if pull else "NOT IN"
        rows = self._conn.execute(
            "SELECT n.* FROM notifications n JOIN notification_channels c ON c.id = n.channel_id"  # noqa: S608
            f" WHERE n.status = 'PENDING' AND n.not_before <= ? AND c.kind {kinds} {PULL_KINDS_SQL}"
            " ORDER BY n.not_before, n.id LIMIT ?",
            (isoformat_z(now), limit),
        ).fetchall()
        return [_notification(r) for r in rows]

    def get(self, notification_id: int) -> NotificationRecord | None:
        row = self._conn.execute("SELECT * FROM notifications WHERE id = ?", (notification_id,)).fetchone()
        return _notification(row) if row else None

    def has_pending(self, incident_id: str, channel_id: str, event: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM notifications WHERE incident_id = ? AND channel_id = ? AND event = ? AND status = 'PENDING'",
            (incident_id, channel_id, event),
        ).fetchone()
        return row is not None

    def sent_history(self, incident_id: str, channel_id: str) -> list[tuple[str, str | None, str]]:
        rows = self._conn.execute(
            "SELECT event, severity, sent_at FROM notifications WHERE incident_id = ? AND channel_id = ?"
            " AND status = 'SENT' ORDER BY id",
            (incident_id, channel_id),
        ).fetchall()
        return [(r["event"], r["severity"], r["sent_at"]) for r in rows]

    def mark_sent(self, notification_id: int, message: str, at: dt.datetime) -> None:
        when = isoformat_z(at)
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE notifications SET status = 'SENT', sent_at = ?, last_attempt_at = ?, attempts = attempts + 1,"
                " message = ?, error = NULL WHERE id = ?",
                (when, when, message, notification_id),
            )

    def mark_failed_attempt(self, notification_id: int, message: str, error: str, at: dt.datetime,
                            retry_at: dt.datetime | None) -> None:  # fmt: skip
        """Record a failed attempt: PENDING again from `retry_at`, or FAILED when there are no retries left."""
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE notifications SET attempts = attempts + 1, last_attempt_at = ?, error = ?, message = ?,"
                " status = ?, not_before = COALESCE(?, not_before) WHERE id = ?",
                (isoformat_z(at), error[:300], message, "PENDING" if retry_at else "FAILED",
                 isoformat_z(retry_at) if retry_at else None, notification_id),
            )  # fmt: skip

    def supersede(self, notification_id: int, reason: str) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE notifications SET status = 'SUPERSEDED', reason = ? WHERE id = ?", (reason, notification_id)
            )

    def history(self, limit: int = 100, incident_id: str | None = None) -> list[NotificationRecord]:
        if incident_id is None:
            rows = self._conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM notifications WHERE incident_id = ? ORDER BY id DESC LIMIT ?", (incident_id, limit)
            ).fetchall()
        return [_notification(r) for r in rows]

    def failures_since(self, since: dt.datetime) -> int:
        row = self._conn.execute(
            "SELECT count(*) FROM notifications WHERE status = 'FAILED' AND last_attempt_at >= ?",
            (isoformat_z(since),),
        ).fetchone()
        return int(row[0])

    def overdue(self, before: dt.datetime) -> int:
        """Pending messages that should have gone out before `before` (a stuck dispatcher). Messages waiting for the
        board to collect them are not overdue: the board may be off, or showing another app."""
        row = self._conn.execute(
            "SELECT count(*) FROM notifications n JOIN notification_channels c ON c.id = n.channel_id"  # noqa: S608
            f" WHERE n.status = 'PENDING' AND n.not_before < ? AND c.kind NOT IN {PULL_KINDS_SQL}",
            (isoformat_z(before),),
        ).fetchone()
        return int(row[0])

    def purge(self, before: dt.datetime) -> int:
        """Delete finished test messages older than the cut-off (incident messages go with their incident)."""
        with transaction(self._conn):
            return int(self._conn.execute(
                "DELETE FROM notifications WHERE incident_id IS NULL AND status != 'PENDING' AND created_at < ?",
                (isoformat_z(before),)).rowcount)  # fmt: skip

    def _require(self, channel_id: str) -> ChannelRecord:
        channel = self.channel(channel_id)
        if channel is None:
            raise ChannelError(f"unknown channel {channel_id}")
        return channel

    def _require_name(self, name: str) -> ChannelRecord:
        channel = self.channel_by_name(name)
        if channel is None:
            raise ChannelError(f"unknown channel {name!r}")
        return channel
