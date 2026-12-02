"""Service checks: definitions, results and state changes."""

from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.checks import CheckOutcome
from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.domain.states import CheckState, HealthState

CHECK_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")  # ASCII: shown on the board
OUTCOME_STATE = {
    CheckState.PASS: HealthState.HEALTHY,
    CheckState.WARN: HealthState.DEGRADED,
    CheckState.FAIL: HealthState.CRITICAL,
    CheckState.UNKNOWN: HealthState.UNKNOWN,
}
STALE_AFTER_INTERVALS = 3
INTERVAL_RANGE = (10, 86400)
TIMEOUT_RANGE = (1, 60)


class CheckError(Exception):
    pass


@dataclass(frozen=True)
class CheckRecord:
    id: str
    name: str
    kind: str
    target: str
    params: dict[str, Any]
    interval_s: int
    timeout_s: int
    enabled: bool
    host_id: str | None
    created_at: str
    state: HealthState
    state_since: str
    last_run_at: str | None


@dataclass(frozen=True)
class CheckResultRecord:
    at: str
    outcome: CheckState
    latency_ms: float | None
    observed: str
    expected: str
    error: str | None
    data: dict[str, Any]


@dataclass(frozen=True)
class CheckEvent:
    seq: int
    at: str
    event: str
    from_state: str | None
    to_state: str | None
    detail: dict[str, Any]


def _check(row: sqlite3.Row) -> CheckRecord:
    return CheckRecord(
        row["id"],
        row["name"],
        row["kind"],
        row["target"],
        json.loads(row["params"]),
        row["interval_s"],
        row["timeout_s"],
        bool(row["enabled"]),
        row["host_id"],
        row["created_at"],
        HealthState(row["state"]),
        row["state_since"],
        row["last_run_at"],
    )


def _result(row: sqlite3.Row) -> CheckResultRecord:
    return CheckResultRecord(
        row["at"],
        CheckState(row["outcome"]),
        row["latency_ms"],
        row["observed"],
        row["expected"],
        row["error"],
        json.loads(row["data"]),
    )


class CheckRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    def create(
        self,
        *,
        name: str,
        kind: str,
        target: str,
        params: dict[str, Any],
        interval_s: int,
        timeout_s: int,
        host_id: str | None,
        actor: str,
    ) -> CheckRecord:
        """Store a check whose target and parameters the caller has already validated against the allowlist."""
        if not CHECK_NAME_RE.fullmatch(name):
            raise CheckError("check name must be 1-64 characters: letters, digits, '.', '_' or '-'")
        if self.get_by_name(name) is not None:
            raise CheckError(f"a check named {name!r} already exists")
        if not INTERVAL_RANGE[0] <= interval_s <= INTERVAL_RANGE[1]:
            raise CheckError(f"interval must be between {INTERVAL_RANGE[0]} and {INTERVAL_RANGE[1]} seconds")
        if not TIMEOUT_RANGE[0] <= timeout_s <= TIMEOUT_RANGE[1]:
            raise CheckError(f"timeout must be between {TIMEOUT_RANGE[0]} and {TIMEOUT_RANGE[1]} seconds")
        if timeout_s >= interval_s:
            raise CheckError("timeout must be shorter than the interval")
        check_id = "chk_" + secrets.token_hex(4)
        now = isoformat_z(self._clock.now())
        with transaction(self._conn):
            self._conn.execute(
                "INSERT INTO checks (id, name, kind, target, params, interval_s, timeout_s, host_id, created_at,"
                " created_by, state, state_since) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'UNKNOWN', ?)",
                (check_id, name, kind, target, json.dumps(params), interval_s, timeout_s, host_id, now, actor, now),
            )
            self._event(check_id, "added", None, "UNKNOWN", {"by": actor})
            AuditRepository(self._conn, self._clock).record(
                actor, "check.created", check_id, {"name": name, "kind": kind, "target": target}
            )
        return self._require(check_id)

    def set_enabled(self, name: str, enabled: bool, actor: str) -> CheckRecord:
        """Enable or disable a check. Either way its old state is no longer current evidence, so it becomes UNKNOWN
        (an enabled check gets a fresh state from its next run)."""
        check = self._require_name(name)
        if check.enabled == enabled:
            return check
        now = isoformat_z(self._clock.now())
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE checks SET enabled = ?, state = 'UNKNOWN', state_since = ?, last_run_at = NULL WHERE id = ?",
                (int(enabled), now, check.id),
            )
            self._event(check.id, "enabled" if enabled else "disabled", None, None, {"by": actor})
            AuditRepository(self._conn, self._clock).record(
                actor, "check.enabled" if enabled else "check.disabled", check.id, {"name": name}
            )
        return self._require(check.id)

    def set_host(self, name: str, host_id: str | None, actor: str) -> CheckRecord:
        """Link a check to the host it runs on (None: unlink). Shown under the host; used by correlation and
        investigations (S8). The host must exist (the foreign key refuses others)."""
        check = self._require_name(name)
        if check.host_id == host_id:
            return check
        with transaction(self._conn):
            self._conn.execute("UPDATE checks SET host_id = ? WHERE id = ?", (host_id, check.id))
            AuditRepository(self._conn, self._clock).record(
                actor, "check.linked" if host_id else "check.unlinked", check.id, {"name": name, "host_id": host_id}
            )
        return self._require(check.id)

    def remove(self, name: str, actor: str) -> CheckRecord:
        """Delete a check with its results and events (to change a check, remove it and add it again). The audit
        trail keeps the removal."""
        check = self._require_name(name)
        with transaction(self._conn):
            self._conn.execute("DELETE FROM check_results WHERE check_id = ?", (check.id,))
            self._conn.execute("DELETE FROM check_events WHERE check_id = ?", (check.id,))
            self._conn.execute("DELETE FROM checks WHERE id = ?", (check.id,))
            AuditRepository(self._conn, self._clock).record(
                actor, "check.removed", check.id, {"name": check.name, "kind": check.kind, "target": check.target}
            )
        return check

    def get(self, check_id: str) -> CheckRecord | None:
        row = self._conn.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone()
        return _check(row) if row else None

    def get_by_name(self, name: str) -> CheckRecord | None:
        row = self._conn.execute("SELECT * FROM checks WHERE name = ?", (name,)).fetchone()
        return _check(row) if row else None

    def list_checks(self, enabled_only: bool = False) -> list[CheckRecord]:
        where = " WHERE enabled = 1" if enabled_only else ""
        return [_check(r) for r in self._conn.execute(f"SELECT * FROM checks{where} ORDER BY name")]  # noqa: S608

    def due(self, now: dt.datetime) -> list[CheckRecord]:
        due = []
        for check in self.list_checks(enabled_only=True):
            last = dt.datetime.fromisoformat(check.last_run_at) if check.last_run_at else None
            if last is None or now - last >= dt.timedelta(seconds=check.interval_s):
                due.append(check)
        return due

    def record(self, check: CheckRecord, outcome: CheckOutcome, at: dt.datetime) -> HealthState:
        """Store one run's outcome and update the check's state (with an event when it changes)."""
        at_s = isoformat_z(at)
        state = OUTCOME_STATE[outcome.outcome]
        with transaction(self._conn):
            self._conn.execute(
                "INSERT OR REPLACE INTO check_results (check_id, at, outcome, latency_ms, observed, expected, error,"
                " data) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    check.id,
                    at_s,
                    outcome.outcome.value,
                    outcome.latency_ms,
                    outcome.observed[:300],
                    outcome.expected[:300],
                    (outcome.error or None),
                    json.dumps(outcome.data),
                ),
            )
            self._conn.execute("UPDATE checks SET last_run_at = ? WHERE id = ?", (at_s, check.id))
            current = self._require(check.id)
            if state is not current.state:
                self._set_state(current, state, at_s, {"observed": outcome.observed[:300]})
        return state

    def mark_stale(self, now: dt.datetime) -> list[str]:
        """Enabled checks with no result for STALE_AFTER_INTERVALS intervals become UNKNOWN. Returns their names."""
        stale = []
        for check in self.list_checks(enabled_only=True):
            reference = dt.datetime.fromisoformat(check.last_run_at or check.created_at)
            if check.state is not HealthState.UNKNOWN and (
                now - reference > dt.timedelta(seconds=STALE_AFTER_INTERVALS * check.interval_s)
            ):
                with transaction(self._conn):
                    self._set_state(check, HealthState.UNKNOWN, isoformat_z(now), {"reason": "no recent result"})
                stale.append(check.name)
        return stale

    def results(self, check_id: str, limit: int = 50) -> list[CheckResultRecord]:
        rows = self._conn.execute(
            "SELECT * FROM check_results WHERE check_id = ? ORDER BY at DESC LIMIT ?", (check_id, limit)
        ).fetchall()
        return [_result(r) for r in reversed(rows)]

    def last_successes(self) -> dict[str, str]:
        """Per check id, the time of its latest PASS or WARN result (the target answered)."""
        rows = self._conn.execute(
            "SELECT check_id, max(at) AS at FROM check_results WHERE outcome IN ('PASS', 'WARN') GROUP BY check_id"
        ).fetchall()
        return {r["check_id"]: r["at"] for r in rows}

    def latest(self, check_id: str) -> CheckResultRecord | None:
        row = self._conn.execute(
            "SELECT * FROM check_results WHERE check_id = ? ORDER BY at DESC LIMIT 1", (check_id,)
        ).fetchone()
        return _result(row) if row else None

    def events(self, check_id: str, limit: int = 50) -> list[CheckEvent]:
        rows = self._conn.execute(
            "SELECT * FROM check_events WHERE check_id = ? ORDER BY seq DESC LIMIT ?", (check_id, limit)
        ).fetchall()
        return [
            CheckEvent(r["seq"], r["at"], r["event"], r["from_state"], r["to_state"], json.loads(r["detail"]))
            for r in rows
        ]

    def purge(self, results_before: dt.datetime, events_before: dt.datetime) -> tuple[int, int]:
        with transaction(self._conn):
            results = self._conn.execute(
                "DELETE FROM check_results WHERE at < ?", (isoformat_z(results_before),)
            ).rowcount
            events = self._conn.execute("DELETE FROM check_events WHERE at < ?", (isoformat_z(events_before),)).rowcount
        return results, events

    def _set_state(self, check: CheckRecord, state: HealthState, at: str, detail: dict[str, Any]) -> None:
        self._conn.execute("UPDATE checks SET state = ?, state_since = ? WHERE id = ?", (state.value, at, check.id))
        if state is HealthState.CRITICAL:
            event = "failing"
        elif state is HealthState.HEALTHY and check.state in (HealthState.CRITICAL, HealthState.DEGRADED):
            event = "recovered"
        elif state is HealthState.UNKNOWN and check.state is not HealthState.UNKNOWN:
            event = "stale" if "reason" in detail else "state_changed"
        else:
            event = "state_changed"
        self._event(check.id, event, check.state.value, state.value, detail)

    def _event(
        self, check_id: str, event: str, from_state: str | None, to_state: str | None, detail: dict[str, Any]
    ) -> None:
        self._conn.execute(
            "INSERT INTO check_events (check_id, at, event, from_state, to_state, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (check_id, isoformat_z(self._clock.now()), event, from_state, to_state, json.dumps(detail)),
        )

    def _require(self, check_id: str) -> CheckRecord:
        check = self.get(check_id)
        if check is None:
            raise CheckError(f"unknown check {check_id}")
        return check

    def _require_name(self, name: str) -> CheckRecord:
        check = self.get_by_name(name)
        if check is None:
            raise CheckError(f"unknown check {name!r}")
        return check
