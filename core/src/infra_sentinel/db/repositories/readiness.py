"""Readiness profiles, runs and per-requirement results."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.db.connection import transaction
from infra_sentinel.db.repositories.audit import AuditRepository
from infra_sentinel.domain.readiness import Evaluation
from infra_sentinel.domain.states import CheckState, ReadinessVerdict


class ReadinessError(Exception):
    pass


@dataclass(frozen=True)
class ProfileRecord:
    id: str
    name: str
    title: str
    definition: dict[str, Any]
    definition_sha: str
    schedule_every_s: int
    created_at: str
    updated_at: str
    last_evaluated_at: str | None
    last_verdict: ReadinessVerdict | None


@dataclass(frozen=True)
class RunRecord:
    id: int
    profile_id: str
    started_at: str
    finished_at: str
    trigger: str
    actor: str
    refreshed: bool
    verdict: ReadinessVerdict
    counts: dict[str, int]
    definition_sha: str


@dataclass(frozen=True)
class ResultRecord:
    seq: int
    name: str
    mandatory: bool
    state: CheckState
    observed: str
    expected: str
    observed_at: str | None
    rationale: str
    remediation: str | None
    source: dict[str, Any]


def definition_sha(definition: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:16]


def _profile(row: sqlite3.Row) -> ProfileRecord:
    verdict = ReadinessVerdict(row["last_verdict"]) if row["last_verdict"] else None
    return ProfileRecord(
        row["id"],
        row["name"],
        row["title"],
        json.loads(row["definition"]),
        row["definition_sha"],
        row["schedule_every_s"],
        row["created_at"],
        row["updated_at"],
        row["last_evaluated_at"],
        verdict,
    )


def _run(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        row["id"],
        row["profile_id"],
        row["started_at"],
        row["finished_at"],
        row["trigger"],
        row["actor"],
        bool(row["refreshed"]),
        ReadinessVerdict(row["verdict"]),
        json.loads(row["counts"]),
        row["definition_sha"],
    )


def _result(row: sqlite3.Row) -> ResultRecord:
    return ResultRecord(
        row["seq"],
        row["name"],
        bool(row["mandatory"]),
        CheckState(row["state"]),
        row["observed"],
        row["expected"],
        row["observed_at"],
        row["rationale"],
        row["remediation"],
        json.loads(row["source"]),
    )


VERDICT_ORDER = {"NOT_READY": 0, "UNKNOWN": 1, "READY_WITH_WARNINGS": 2, "READY": 3}


def profiles_worst_first(profiles: list[ProfileRecord]) -> list[ProfileRecord]:
    """Profiles needing attention first (not ready, unknown, with warnings, ready), then by name: what the board
    shows first (2026-11-26: five profiles, and the board lists a few)."""
    return sorted(profiles, key=lambda p: (VERDICT_ORDER.get(p.last_verdict.value if p.last_verdict else "UNKNOWN", 1),
                                           p.name))  # fmt: skip


class ReadinessRepository:
    def __init__(self, conn: sqlite3.Connection, clock: Clock) -> None:
        self._conn = conn
        self._clock = clock

    # --- Profiles -----------------------------------------------------------------------------------------------------

    def save_profile(
        self, definition: dict[str, Any], actor: str, create_only: bool = False
    ) -> tuple[ProfileRecord, bool]:
        """Create or replace a profile from a validated definition. Returns (profile, created)."""
        name, title = definition["name"], definition["title"]
        now = isoformat_z(self._clock.now())
        sha = definition_sha(definition)
        existing = self.profile_by_name(name)
        if existing is not None and create_only:
            raise ReadinessError(f"a profile named {name!r} already exists (use update)")
        with transaction(self._conn):
            if existing is None:
                profile_id = "rdy_" + secrets.token_hex(4)
                self._conn.execute(
                    "INSERT INTO readiness_profiles (id, name, title, definition, definition_sha, schedule_every_s,"
                    " created_at, created_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        profile_id,
                        name,
                        title,
                        json.dumps(definition),
                        sha,
                        definition.get("schedule_every_s", 0),
                        now,
                        actor,
                        now,
                    ),
                )
            else:
                profile_id = existing.id
                self._conn.execute(
                    "UPDATE readiness_profiles SET title = ?, definition = ?, definition_sha = ?, schedule_every_s = ?,"
                    " updated_at = ? WHERE id = ?",
                    (title, json.dumps(definition), sha, definition.get("schedule_every_s", 0), now, profile_id),
                )
            AuditRepository(self._conn, self._clock).record(
                actor,
                "readiness.profile_created" if existing is None else "readiness.profile_updated",
                profile_id,
                {"name": name, "definition_sha": sha},
            )
        return self._require(profile_id), existing is None

    def remove_profile(self, name: str, actor: str) -> ProfileRecord:
        profile = self._require_name(name)
        with transaction(self._conn):
            self._conn.execute(
                "DELETE FROM readiness_results WHERE run_id IN (SELECT id FROM readiness_runs WHERE profile_id = ?)",
                (profile.id,),
            )
            self._conn.execute("DELETE FROM readiness_runs WHERE profile_id = ?", (profile.id,))
            self._conn.execute("DELETE FROM readiness_profiles WHERE id = ?", (profile.id,))
            AuditRepository(self._conn, self._clock).record(
                actor, "readiness.profile_removed", profile.id, {"name": name}
            )
        return profile

    def profile(self, profile_id: str) -> ProfileRecord | None:
        row = self._conn.execute("SELECT * FROM readiness_profiles WHERE id = ?", (profile_id,)).fetchone()
        return _profile(row) if row else None

    def profile_by_name(self, name: str) -> ProfileRecord | None:
        row = self._conn.execute("SELECT * FROM readiness_profiles WHERE name = ?", (name,)).fetchone()
        return _profile(row) if row else None

    def profiles(self) -> list[ProfileRecord]:
        return [_profile(r) for r in self._conn.execute("SELECT * FROM readiness_profiles ORDER BY name")]

    def mark_evaluated(self, profile_id: str, verdict: ReadinessVerdict, at: dt.datetime) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE readiness_profiles SET last_evaluated_at = ?, last_verdict = ? WHERE id = ?",
                (isoformat_z(at), verdict.value, profile_id),
            )

    # --- Runs ---------------------------------------------------------------------------------------------------------

    def record_run(
        self,
        profile: ProfileRecord,
        evaluation: Evaluation,
        started: dt.datetime,
        finished: dt.datetime,
        trigger: str,
        actor: str,
        refreshed: bool,
    ) -> RunRecord:
        with transaction(self._conn):
            cursor = self._conn.execute(
                "INSERT INTO readiness_runs (profile_id, started_at, finished_at, trigger, actor, refreshed, verdict,"
                " counts, definition_sha) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    profile.id,
                    isoformat_z(started),
                    isoformat_z(finished),
                    trigger,
                    actor[:100],
                    int(refreshed),
                    evaluation.verdict.value,
                    json.dumps(evaluation.counts()),
                    profile.definition_sha,
                ),
            )
            run_id = int(cursor.lastrowid or 0)
            self._conn.executemany(
                "INSERT INTO readiness_results (run_id, seq, name, mandatory, state, observed, expected, observed_at,"
                " rationale, remediation, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        run_id,
                        i,
                        r.name,
                        int(r.mandatory),
                        r.state.value,
                        r.observed,
                        r.expected,
                        isoformat_z(r.observed_at) if r.observed_at else None,
                        r.rationale,
                        r.remediation,
                        json.dumps(r.source),
                    )
                    for i, r in enumerate(evaluation.results)
                ],
            )
            self._conn.execute(
                "UPDATE readiness_profiles SET last_evaluated_at = ?, last_verdict = ? WHERE id = ?",
                (isoformat_z(finished), evaluation.verdict.value, profile.id),
            )
        return self._require_run(run_id)

    def run(self, run_id: int) -> RunRecord | None:
        row = self._conn.execute("SELECT * FROM readiness_runs WHERE id = ?", (run_id,)).fetchone()
        return _run(row) if row else None

    def runs(self, profile_id: str, limit: int = 20) -> list[RunRecord]:
        rows = self._conn.execute(
            "SELECT * FROM readiness_runs WHERE profile_id = ? ORDER BY id DESC LIMIT ?", (profile_id, limit)
        ).fetchall()
        return [_run(r) for r in rows]

    def previous_run(self, run: RunRecord) -> RunRecord | None:
        row = self._conn.execute(
            "SELECT * FROM readiness_runs WHERE profile_id = ? AND id < ? ORDER BY id DESC LIMIT 1",
            (run.profile_id, run.id),
        ).fetchone()
        return _run(row) if row else None

    def results(self, run_id: int) -> list[ResultRecord]:
        rows = self._conn.execute("SELECT * FROM readiness_results WHERE run_id = ? ORDER BY seq", (run_id,))
        return [_result(r) for r in rows]

    def purge(self, before: dt.datetime) -> int:
        """Delete runs older than the cut-off, always keeping each profile's latest run."""
        cutoff = isoformat_z(before)
        with transaction(self._conn):
            ids = [
                r["id"]
                for r in self._conn.execute(
                    "SELECT id FROM readiness_runs r WHERE finished_at < ? AND id < (SELECT max(id) FROM readiness_runs"
                    " WHERE profile_id = r.profile_id)",
                    (cutoff,),
                )
            ]
            for run_id in ids:
                self._conn.execute("DELETE FROM readiness_results WHERE run_id = ?", (run_id,))
                self._conn.execute("DELETE FROM readiness_runs WHERE id = ?", (run_id,))
        return len(ids)

    def _require(self, profile_id: str) -> ProfileRecord:
        profile = self.profile(profile_id)
        if profile is None:
            raise ReadinessError(f"unknown profile {profile_id}")
        return profile

    def _require_name(self, name: str) -> ProfileRecord:
        profile = self.profile_by_name(name)
        if profile is None:
            raise ReadinessError(f"unknown readiness profile {name!r}")
        return profile

    def _require_run(self, run_id: int) -> RunRecord:
        run = self.run(run_id)
        if run is None:
            raise ReadinessError(f"unknown run {run_id}")
        return run
