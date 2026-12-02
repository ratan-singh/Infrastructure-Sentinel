"""Hourly rollups of host samples and check results, current forecast risks, and read-only investigations (S8)."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository

INVESTIGATIONS_KEEP_DAYS = 90


@dataclass(frozen=True)
class HostRollup:
    hour: str
    samples: int
    data: dict[str, Any]


@dataclass(frozen=True)
class CheckRollup:
    hour: str
    runs: int
    answered: int
    latency_avg: float | None
    latency_p95: float | None
    latency_max: float | None


@dataclass(frozen=True)
class RiskRecord:
    key: str
    host_id: str
    metric: str
    level: str
    computable: bool
    value: float | None
    slope_per_day: float | None
    r2: float | None
    eta_warn_days: float | None
    eta_crit_days: float | None
    eta_full_days: float | None
    points: int
    window_days: float
    computed_at: str
    level_since: str
    detail: dict[str, Any]


@dataclass(frozen=True)
class InvestigationRecord:
    id: int
    subject_kind: str
    subject_id: str
    created_at: str
    actor: str
    duration_ms: int | None
    summary: str
    steps: list[dict[str, Any]]


def _risk(row: sqlite3.Row) -> RiskRecord:
    return RiskRecord(
        row["key"],
        row["host_id"],
        row["metric"],
        row["level"],
        bool(row["computable"]),
        row["value"],
        row["slope_per_day"],
        row["r2"],
        row["eta_warn_days"],
        row["eta_crit_days"],
        row["eta_full_days"],
        row["points"],
        row["window_days"],
        row["computed_at"],
        row["level_since"],
        json.loads(row["detail"]),
    )


def _investigation(row: sqlite3.Row) -> InvestigationRecord:
    return InvestigationRecord(
        row["id"],
        row["subject_kind"],
        row["subject_id"],
        row["created_at"],
        row["actor"],
        row["duration_ms"],
        row["summary"],
        json.loads(row["steps"]),
    )


class TrendRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    # --- Raw data to roll up ---------------------------------------------------------------------------------------

    def host_samples(self, host_id: str, start: str, end: str) -> list[tuple[str, dict[str, Any]]]:
        rows = self._conn.execute(
            "SELECT observed_at, metrics FROM metric_samples WHERE host_id = ? AND observed_at >= ? AND observed_at < ?"
            " ORDER BY observed_at",
            (host_id, start, end),
        ).fetchall()
        return [(r["observed_at"], json.loads(r["metrics"])) for r in rows]

    def check_results(self, check_id: str, start: str, end: str) -> list[tuple[str, str, float | None]]:
        rows = self._conn.execute(
            "SELECT at, outcome, latency_ms FROM check_results WHERE check_id = ? AND at >= ? AND at < ? ORDER BY at",
            (check_id, start, end),
        ).fetchall()
        return [(r["at"], r["outcome"], r["latency_ms"]) for r in rows]

    def oldest_sample(self, host_id: str) -> str | None:
        row = self._conn.execute("SELECT min(observed_at) AS t FROM metric_samples WHERE host_id = ?", (host_id,))
        value = row.fetchone()["t"]
        return str(value) if value is not None else None

    def oldest_result(self, check_id: str) -> str | None:
        row = self._conn.execute("SELECT min(at) AS t FROM check_results WHERE check_id = ?", (check_id,))
        value = row.fetchone()["t"]
        return str(value) if value is not None else None

    # --- Rollups ---------------------------------------------------------------------------------------------------

    def last_host_hour(self, host_id: str) -> str | None:
        row = self._conn.execute("SELECT max(hour) AS h FROM host_rollups WHERE host_id = ?", (host_id,)).fetchone()
        return str(row["h"]) if row["h"] is not None else None

    def last_check_hour(self, check_id: str) -> str | None:
        row = self._conn.execute("SELECT max(hour) AS h FROM check_rollups WHERE check_id = ?", (check_id,)).fetchone()
        return str(row["h"]) if row["h"] is not None else None

    def save_host_rollups(self, host_id: str, rows: list[HostRollup]) -> None:
        with transaction(self._conn):
            self._conn.executemany(
                "INSERT OR REPLACE INTO host_rollups (host_id, hour, samples, data) VALUES (?, ?, ?, ?)",
                [(host_id, r.hour, r.samples, json.dumps(r.data)) for r in rows],
            )

    def save_check_rollups(self, check_id: str, rows: list[CheckRollup]) -> None:
        with transaction(self._conn):
            self._conn.executemany(
                "INSERT OR REPLACE INTO check_rollups (check_id, hour, runs, answered, latency_avg, latency_p95,"
                " latency_max) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(check_id, r.hour, r.runs, r.answered, r.latency_avg, r.latency_p95, r.latency_max) for r in rows],
            )

    def host_rollups(self, host_id: str, since: str) -> list[HostRollup]:
        rows = self._conn.execute(
            "SELECT hour, samples, data FROM host_rollups WHERE host_id = ? AND hour >= ? ORDER BY hour",
            (host_id, since),
        ).fetchall()
        return [HostRollup(r["hour"], r["samples"], json.loads(r["data"])) for r in rows]

    def check_rollups(self, check_id: str, since: str) -> list[CheckRollup]:
        rows = self._conn.execute(
            "SELECT * FROM check_rollups WHERE check_id = ? AND hour >= ? ORDER BY hour", (check_id, since)
        ).fetchall()
        return [
            CheckRollup(r["hour"], r["runs"], r["answered"], r["latency_avg"], r["latency_p95"], r["latency_max"])
            for r in rows
        ]

    def purge_rollups(self, before: dt.datetime) -> int:
        cutoff = isoformat_z(before)
        with transaction(self._conn):
            a = self._conn.execute("DELETE FROM host_rollups WHERE hour < ?", (cutoff,)).rowcount
            b = self._conn.execute("DELETE FROM check_rollups WHERE hour < ?", (cutoff,)).rowcount
        return a + b

    # --- Risks -----------------------------------------------------------------------------------------------------

    def risks(self, host_id: str | None = None) -> list[RiskRecord]:
        if host_id is None:
            rows = self._conn.execute("SELECT * FROM risks ORDER BY key").fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM risks WHERE host_id = ? ORDER BY key", (host_id,)).fetchall()
        return [_risk(r) for r in rows]

    def save_risks(self, host_id: str, risks: list[RiskRecord]) -> None:
        """Replace the host's risks with these (resources that disappeared lose their row)."""
        with transaction(self._conn):
            keep = [r.key for r in risks]
            placeholders = ",".join("?" * len(keep)) or "''"
            self._conn.execute(
                f"DELETE FROM risks WHERE host_id = ? AND key NOT IN ({placeholders})",  # noqa: S608
                (host_id, *keep),
            )
            self._conn.executemany(
                "INSERT OR REPLACE INTO risks (key, host_id, metric, level, computable, value, slope_per_day, r2,"
                " eta_warn_days, eta_crit_days, eta_full_days, points, window_days, computed_at, level_since, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r.key,
                        r.host_id,
                        r.metric,
                        r.level,
                        int(r.computable),
                        r.value,
                        r.slope_per_day,
                        r.r2,
                        r.eta_warn_days,
                        r.eta_crit_days,
                        r.eta_full_days,
                        r.points,
                        r.window_days,
                        r.computed_at,
                        r.level_since,
                        json.dumps(r.detail),
                    )
                    for r in risks
                ],
            )

    def drop_risks_except(self, host_ids: set[str]) -> int:
        """Risks of hosts that are no longer monitored (disabled) go: their forecasts are not current."""
        rows = self._conn.execute("SELECT DISTINCT host_id FROM risks").fetchall()
        gone = [r["host_id"] for r in rows if r["host_id"] not in host_ids]
        with transaction(self._conn):
            for host_id in gone:
                self._conn.execute("DELETE FROM risks WHERE host_id = ?", (host_id,))
        return len(gone)

    # --- Investigations --------------------------------------------------------------------------------------------

    def record_investigation(
        self,
        subject_kind: str,
        subject_id: str,
        actor: str,
        summary: str,
        steps: list[dict[str, Any]],
        duration_ms: int,
    ) -> InvestigationRecord:
        now = self._clock.now()
        with transaction(self._conn):
            cur = self._conn.execute(
                "INSERT INTO investigations (subject_kind, subject_id, created_at, actor, duration_ms, summary, steps)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (subject_kind, subject_id, isoformat_z(now), actor, duration_ms, summary[:1000], json.dumps(steps)),
            )
            cutoff = isoformat_z(now - dt.timedelta(days=INVESTIGATIONS_KEEP_DAYS))
            self._conn.execute("DELETE FROM investigations WHERE created_at < ?", (cutoff,))
            AuditRepository(self._conn, self._clock).record(
                actor, "investigation.run", subject_id, {"kind": subject_kind, "steps": len(steps)}
            )
        found = self.investigation(int(cur.lastrowid or 0))
        if found is None:  # pragma: no cover (just written, in the same connection)
            raise sqlite3.DatabaseError("investigation not stored")
        return found

    def investigation(self, investigation_id: int) -> InvestigationRecord | None:
        row = self._conn.execute("SELECT * FROM investigations WHERE id = ?", (investigation_id,)).fetchone()
        return _investigation(row) if row else None

    def investigations(
        self, subject_kind: str | None = None, subject_id: str | None = None, limit: int = 20
    ) -> list[InvestigationRecord]:
        """Newest first. A check's or a host's include those run from its incidents."""
        if subject_kind is None:
            rows = self._conn.execute("SELECT * FROM investigations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        elif subject_kind in ("check", "host"):
            rows = self._conn.execute(
                "SELECT * FROM investigations WHERE (subject_kind = ? AND subject_id = ?) OR (subject_kind = 'incident'"
                " AND subject_id IN (SELECT id FROM incidents WHERE resource_kind = ? AND resource_id = ?))"
                " ORDER BY id DESC LIMIT ?",
                (subject_kind, subject_id, subject_kind, subject_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM investigations WHERE subject_kind = ? AND subject_id = ? ORDER BY id DESC LIMIT ?",
                (subject_kind, subject_id, limit),
            ).fetchall()
        return [_investigation(r) for r in rows]
