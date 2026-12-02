"""Readiness engine service: profile definitions, evidence gathering, runs and scheduled evaluation (S4, ADR-0012).

The verdict logic is pure (`domain/readiness.py`, `domain/evidence.readiness_verdict`); this module validates
profiles, collects the evidence they refer to, optionally re-runs the referenced checks first (`refresh`), and
stores runs. Scheduled evaluation never re-runs checks (the monitoring schedule already does); it stores a run when
anything changed, and at least once an hour, so history stays meaningful without growing without bound.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import logging
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from infra_sentinel.clock import Clock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.readiness import ProfileRecord, ReadinessError, ReadinessRepository, RunRecord
from infra_sentinel.domain.readiness import CheckEvidence, Evaluation, HostEvidence, Requirement, evaluate

log = logging.getLogger(__name__)

NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
SCHEDULED_HEARTBEAT = dt.timedelta(hours=1)  # a scheduled run is stored at least this often, even if nothing changed
REFRESH_WAIT_S = 75.0


class ProfileError(ValueError):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class RequirementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME)
    mandatory: bool = True
    depends_on: list[str] = Field(default_factory=list, max_length=10)
    max_age_s: int | None = Field(default=None, ge=30, le=86400)
    remediation: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=300)
    check: str | None = Field(default=None, pattern=NAME)
    field: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,40}(\.[A-Za-z0-9_-]{1,40}){0,3}$")
    equals: str | None = Field(default=None, min_length=1, max_length=100)
    one_of: list[str] | None = Field(default=None, min_length=1, max_length=10)
    host: str | None = Field(default=None, pattern=NAME)
    mount: str = Field(default="/", pattern=r"^/[^\x00-\x1f]{0,200}$")
    max_cpu_pct: float | None = Field(default=None, ge=0, le=100)
    max_mem_pct: float | None = Field(default=None, ge=0, le=100)
    max_disk_pct: float | None = Field(default=None, ge=0, le=100)
    min_disk_free_gb: float | None = Field(default=None, ge=0, le=100000)
    max_temp_c: float | None = Field(default=None, ge=-40, le=150)
    processes: list[str] = Field(default_factory=list, max_length=20)
    containers: list[str] = Field(default_factory=list, max_length=30)
    devices: list[str] = Field(default_factory=list, max_length=20)
    units: list[str] = Field(default_factory=list, max_length=20)
    require_time_sync: bool = False
    max_clock_skew_s: float | None = Field(default=None, ge=0, le=86400)

    @model_validator(mode="after")
    def _consistent(self) -> RequirementIn:
        if (self.check is None) == (self.host is None):
            raise ValueError("needs exactly one source: check or host")
        if self.field is not None and self.check is None:
            raise ValueError("field applies to check requirements")
        if self.field is not None and (self.equals is None) == (self.one_of is None):
            raise ValueError("field needs exactly one of equals or one_of")
        if self.field is None and (self.equals is not None or self.one_of is not None):
            raise ValueError("equals and one_of need a field")
        host_only = (
            self.max_cpu_pct,
            self.max_mem_pct,
            self.max_disk_pct,
            self.min_disk_free_gb,
            self.max_temp_c,
            self.max_clock_skew_s,
        )
        lists = self.processes or self.containers or self.devices or self.units or self.require_time_sync
        if self.check is not None and (any(v is not None for v in host_only) or lists or self.mount != "/"):
            raise ValueError(
                "host limits (max_*_pct, min_disk_free_gb, max_temp_c, processes, containers, devices, units, "
                "require_time_sync, max_clock_skew_s, mount) apply to hosts"
            )
        for value in (*self.containers, *self.units):
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@:-]{0,127}", value):
                raise ValueError(f"{value!r} is not a container or service name")
        for value in self.devices:
            if not re.fullmatch(r"tty(ACM|USB)\d+|[0-9a-f]{4}:[0-9a-f]{4}|serial:[A-Za-z0-9_.:-]{1,64}", value):
                raise ValueError(f"{value!r} is not a device (ttyACM0, 303a:1001 or serial:<USB serial>)")
        return self


class ProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=NAME)
    title: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    max_age_s: int = Field(default=300, ge=30, le=86400)
    schedule_every_s: int = Field(default=0, ge=0, le=86400)
    requirements: list[RequirementIn] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _consistent(self) -> ProfileIn:
        if 0 < self.schedule_every_s < 60:
            raise ValueError("schedule_every_s must be 0 (on demand only) or at least 60")
        seen: set[str] = set()
        for req in self.requirements:
            if req.name in seen:
                raise ValueError(f"requirement {req.name!r} appears twice")
            for dep in req.depends_on:
                if dep not in seen:
                    raise ValueError(f"requirement {req.name!r} depends on {dep!r}, which must be listed before it")
            seen.add(req.name)
        if not any(r.mandatory for r in self.requirements):
            raise ValueError("at least one requirement must be mandatory (an optional-only profile is never READY)")
        return self


def parse_profile(data: Any) -> dict[str, Any]:
    """Validate a profile definition; returns it normalised (defaults filled in). Raises ProfileError."""
    try:
        profile = ProfileIn.model_validate(data)
    except ValidationError as e:
        problems = []
        for err in e.errors():
            where = ".".join(str(p) for p in err.get("loc", ()))
            message = str(err.get("msg", "invalid")).removeprefix("Value error, ")
            problems.append(f"{where}: {message}" if where else message)
        raise ProfileError(problems) from None
    return profile.model_dump(exclude_none=True)


def requirements_of(definition: dict[str, Any]) -> list[Requirement]:
    default_age = int(definition.get("max_age_s", 300))
    out = []
    for r in definition["requirements"]:
        out.append(
            Requirement(
                name=r["name"],
                mandatory=r.get("mandatory", True),
                max_age=dt.timedelta(seconds=r.get("max_age_s") or default_age),
                depends_on=tuple(r.get("depends_on", [])),
                remediation=r.get("remediation"),
                check=r.get("check"),
                field=r.get("field"),
                equals=r.get("equals"),
                one_of=tuple(r["one_of"]) if r.get("one_of") else None,
                host=r.get("host"),
                mount=r.get("mount", "/"),
                max_cpu_pct=r.get("max_cpu_pct"),
                max_mem_pct=r.get("max_mem_pct"),
                max_disk_pct=r.get("max_disk_pct"),
                min_disk_free_gb=r.get("min_disk_free_gb"),
                max_temp_c=r.get("max_temp_c"),
                processes=tuple(r.get("processes", [])),
                containers=tuple(r.get("containers", [])),
                devices=tuple(r.get("devices", [])),
                units=tuple(r.get("units", [])),
                require_time_sync=bool(r.get("require_time_sync", False)),
                max_clock_skew_s=r.get("max_clock_skew_s"),
            )
        )
    return out


def rename_host_in_profiles(conn: sqlite3.Connection, clock: Clock, old: str, new: str, actor: str) -> list[str]:
    """After a host is renamed, the profiles that require it by its old name follow (each saved as a new version)."""
    repo = ReadinessRepository(conn, clock)
    updated = []
    for profile in repo.profiles():
        requirements = profile.definition.get("requirements") or []
        if not any(isinstance(r, dict) and r.get("host") == old for r in requirements):
            continue
        definition = dict(profile.definition)
        definition["requirements"] = [
            r | {"host": new} if isinstance(r, dict) and r.get("host") == old else r for r in requirements
        ]
        repo.save_profile(parse_profile(definition), actor)
        updated.append(profile.name)
    return updated


def unresolved_references(conn: sqlite3.Connection, clock: Clock, definition: dict[str, Any]) -> list[str]:
    """Checks and hosts the profile names that do not exist (allowed, but they will evaluate UNKNOWN)."""
    checks = CheckRepository(conn, clock)
    hosts = HostRepository(conn, clock)
    missing = []
    for r in definition["requirements"]:
        if r.get("check") and checks.get_by_name(r["check"]) is None:
            missing.append(f"check {r['check']} (requirement {r['name']})")
        if r.get("host") and hosts.get_by_name(r["host"]) is None:
            missing.append(f"host {r['host']} (requirement {r['name']})")
    return missing


# --- Evidence -------------------------------------------------------------------------------------------------------


def _ts(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value) if value else None


def gather_evaluation(conn: sqlite3.Connection, clock: Clock, requirements: list[Requirement]) -> Evaluation:
    checks = CheckRepository(conn, clock)
    hosts = HostRepository(conn, clock)

    def check_evidence(name: str) -> CheckEvidence:
        check = checks.get_by_name(name)
        if check is None:
            return CheckEvidence(exists=False)
        latest = checks.latest(check.id)
        if latest is None:
            return CheckEvidence(exists=True, enabled=check.enabled)
        captured = latest.data.get("captured") if isinstance(latest.data.get("captured"), dict) else {}
        return CheckEvidence(True, check.enabled, latest.outcome, _ts(latest.at), latest.observed, captured or {})

    def host_evidence(name: str) -> HostEvidence:
        host = hosts.get_by_name(name)
        if host is None:
            return HostEvidence(exists=False)
        sample = hosts.latest_sample(host.id)
        return HostEvidence(
            True,
            host.enabled,
            host.state,
            _ts(host.last_seen_at),
            _ts(sample.observed_at) if sample else None,
            sample.metrics if sample else None,
            host.state_reasons,
            host.clock_skew_s,
        )

    return evaluate(requirements, check_evidence, host_evidence, clock.now())


def refresh_checks(db: Database, clock: Clock, settings: Settings, names: list[str]) -> dict[str, str]:
    """Run the named checks now, in parallel, and record their results. Returns {name: outcome or problem}."""
    from infra_sentinel.monitor import execute_check

    with db.connect() as conn:
        repo = CheckRepository(conn, clock)
        targets = [c for c in (repo.get_by_name(n) for n in dict.fromkeys(names)) if c is not None and c.enabled]
    if not targets:
        return {}
    allowlist = settings.allowlist
    outcomes: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(min(8, len(targets)), thread_name_prefix="readiness") as pool:
        futures = {pool.submit(execute_check, c, allowlist): c for c in targets}
        done, pending = concurrent.futures.wait(futures, timeout=REFRESH_WAIT_S)
        with db.connect() as conn:
            repo = CheckRepository(conn, clock)
            for future in done:
                check = futures[future]
                try:
                    outcome = future.result()
                except Exception as e:  # a runner bug: no new evidence, never a pass
                    log.exception("readiness refresh: check failed", extra={"check": check.name})
                    outcomes[check.name] = f"error ({type(e).__name__})"
                    continue
                repo.record(check, outcome, clock.now())
                outcomes[check.name] = outcome.outcome.value
        for future in pending:
            outcomes[futures[future].name] = "timed out"
            future.cancel()
    return outcomes


# --- Runs -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunOutcome:
    profile: ProfileRecord
    run: RunRecord
    evaluation: Evaluation
    refreshed: dict[str, str]


def run_profile(
    db: Database, clock: Clock, settings: Settings, name: str, trigger: str, actor: str, refresh: bool = False
) -> RunOutcome:
    started = clock.now()
    with db.connect() as conn:
        profile = ReadinessRepository(conn, clock).profile_by_name(name)
    if profile is None:
        raise ReadinessError(f"unknown readiness profile {name!r}")
    requirements = requirements_of(profile.definition)
    refreshed = refresh_checks(db, clock, settings, [r.check for r in requirements if r.check]) if refresh else {}
    with db.connect() as conn:
        evaluation = gather_evaluation(conn, clock, requirements)
        run = ReadinessRepository(conn, clock).record_run(
            profile, evaluation, started, clock.now(), trigger, actor, refresh
        )
    log.info(
        "readiness run",
        extra={"profile": name, "verdict": evaluation.verdict.value, "trigger": trigger, "refreshed": refresh},
    )
    return RunOutcome(profile, run, evaluation, refreshed)


def run_scheduled(db: Database, clock: Clock) -> int:
    """Evaluate profiles whose schedule is due (no refresh). Stores a run when the verdict or any requirement state
    changed since the last stored run, or that run is an hour old; otherwise only the profile's last verdict moves.
    Returns the number of runs stored."""
    now = clock.now()
    stored = 0
    with db.connect() as conn:
        repo = ReadinessRepository(conn, clock)
        for profile in repo.profiles():
            last = _ts(profile.last_evaluated_at)
            if not profile.schedule_every_s or (last and now - last < dt.timedelta(seconds=profile.schedule_every_s)):
                continue
            evaluation = gather_evaluation(conn, clock, requirements_of(profile.definition))
            latest = next(iter(repo.runs(profile.id, 1)), None)
            previous_states = [(r.name, r.state.value) for r in repo.results(latest.id)] if latest else []
            current_states = [(r.name, r.state.value) for r in evaluation.results]
            changed = (
                latest is None
                or latest.verdict is not evaluation.verdict
                or previous_states != current_states
                or latest.definition_sha != profile.definition_sha
                or now - dt.datetime.fromisoformat(latest.finished_at) >= SCHEDULED_HEARTBEAT
            )
            if changed:
                repo.record_run(profile, evaluation, now, now, "schedule", "scheduler", False)
                stored += 1
            else:
                repo.mark_evaluated(profile.id, evaluation.verdict, now)
    return stored
