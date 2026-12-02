"""Incident engine: applies the incident rules (domain/incidents.py) to every monitored host and service check.

Runs in the scheduler tick after hosts and checks are evaluated. For each enabled resource it updates the rule
tracking, then opens, escalates, refreshes, resolves or reopens that resource's incident. Incidents of resources that
are no longer monitored (disabled or removed) are resolved. Returns the changes, which drive notifications.
Deterministic; never calls an LLM.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import logging
import sqlite3
from dataclasses import dataclass
from typing import Any

from infra_sentinel.checks import CheckConfigError, target_host
from infra_sentinel.clock import Clock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.repositories.checks import CheckRepository
from infra_sentinel.db.repositories.hosts import HostRepository
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository, Observation
from infra_sentinel.domain.incidents import (
    Action,
    Decision,
    IncidentPolicy,
    corroborated,
    decide,
    track,
    vantage_state,
)
from infra_sentinel.domain.states import HealthState, Severity
from infra_sentinel.trends import risk_observations

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IncidentChange:
    event: str  # opened | escalated | reopened | resolved
    incident: IncidentRecord


def incident_policy(settings: Settings) -> IncidentPolicy:
    return IncidentPolicy(
        critical_after=dt.timedelta(seconds=settings.incident_critical_after_s),
        warning_after=dt.timedelta(seconds=settings.incident_warning_after_s),
        no_data_after=dt.timedelta(seconds=settings.incident_no_data_after_s),
        resolve_after=dt.timedelta(seconds=settings.incident_resolve_after_s),
        reopen_within=dt.timedelta(seconds=settings.incident_reopen_within_s),
    )


VANTAGE_KEY = "sentinel:network"


def _ts(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value) if value else None


def is_remote(kind: str, target: str) -> bool:
    """Whether a check reaches over the network. Loopback targets (such as another service on this machine) answer
    even when this machine is off the network, so they say nothing about Sentinel's vantage point."""
    try:
        host = target_host(kind, target)
    except CheckConfigError:
        return True
    if host.lower().rstrip(".") == "localhost":
        return False
    try:
        return not ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return True


def observations(conn: sqlite3.Connection, clock: Clock) -> list[Observation]:
    """The current state and evidence of every enabled host and check, with the time the state was observed: the
    latest agent sample or check result. OFFLINE and UNKNOWN are observed now (their evidence is the absence)."""
    out: list[Observation] = []
    hosts = HostRepository(conn, clock)
    for host in hosts.list_hosts(enabled_only=True):
        reasons = host.state_reasons
        summary = "; ".join(f"{r['check']} {r['observed']} (expected {r['expected']})" for r in reasons[:3])
        evidence: dict[str, Any] = {"state": host.state.value, "reasons": reasons, "state_since": host.state_since}
        sample = hosts.latest_sample(host.id) if host.state not in (HealthState.OFFLINE, HealthState.UNKNOWN) else None
        out.append(Observation(f"host:{host.id}", "host", host.id, host.name, host.state,
                               summary or f"state {host.state.value}", evidence,
                               _ts(sample.observed_at) if sample else None, True,
                               _ts(host.last_seen_at)))  # fmt: skip
    checks = CheckRepository(conn, clock)
    successes = checks.last_successes()
    for check in checks.list_checks(enabled_only=True):
        latest = checks.latest(check.id)
        if latest is None:
            summary = "not run yet"
            result: dict[str, Any] | None = None
        else:
            summary = f"{latest.observed} (expected {latest.expected})"
            result = {"at": latest.at, "outcome": latest.outcome.value, "observed": latest.observed,
                      "expected": latest.expected, "latency_ms": latest.latency_ms, "error": latest.error}  # fmt: skip
        evidence = {"state": check.state.value, "kind": check.kind, "target": check.target, "latest": result}
        observed = _ts(latest.at) if latest is not None and check.state is not HealthState.UNKNOWN else None
        out.append(Observation(f"check:{check.id}", "check", check.id, check.name, check.state, summary, evidence,
                               observed, is_remote(check.kind, check.target),
                               _ts(successes.get(check.id))))  # fmt: skip
    return out


def vantage_observation(remote: list[Observation]) -> Observation:
    """Sentinel's own vantage point as a resource: DEGRADED when no remote target that ever answered answers now."""
    last = {o.key: o.last_success_at for o in remote if o.last_success_at is not None}
    state = vantage_state({o.key: o.state for o in remote}, last)
    known = [o for o in remote if o.key in last]
    answering = [o for o in known if o.state in (HealthState.HEALTHY, HealthState.DEGRADED)]
    latest = max(last.values(), default=None)
    if state is HealthState.DEGRADED:
        since = f" since {latest.isoformat()}" if latest else ""
        summary = (
            f"none of the {len(known)} remote targets answered{since}: Sentinel's own network, or the whole lab "
            "network, is down (individual targets are not blamed meanwhile)"
        )
    elif len(known) < 2:
        summary = "fewer than two remote targets have ever answered: not assessed"
    else:
        summary = f"{len(answering)} of {len(known)} remote targets answering"
    evidence = {"remote_targets": len(known), "answering": len(answering),
                "last_success_at": latest.isoformat() if latest else None}  # fmt: skip
    return Observation(VANTAGE_KEY, "sentinel", "network", "sentinel-network", state, summary, evidence)


def title_for(obs: Observation, no_data: bool) -> str:
    if obs.title:
        return obs.title
    if obs.resource_kind == "sentinel":
        return "Sentinel cannot reach any monitored target"
    if no_data:
        return f"{obs.resource_name}: no current data"
    if obs.resource_kind == "host":
        return f"{obs.resource_name} {obs.state.value}"
    if obs.state is HealthState.DEGRADED:
        return f"{obs.resource_name} degraded"
    return f"{obs.resource_name} failing"


def _forecast_observations(conn: sqlite3.Connection, clock: Clock) -> list[Observation] | None:
    """The forecasts' observations (S8), or None when they cannot be read: a fault there must never stop incidents."""
    try:
        return risk_observations(conn, clock)
    except Exception:
        log.exception("forecast observations failed; incidents are evaluated without them")
        return None


def evaluate_incidents(db: Database, clock: Clock, policy: IncidentPolicy) -> list[IncidentChange]:
    now = clock.now()
    changes: list[IncidentChange] = []
    with db.connect() as conn:
        repo = IncidentRepository(conn, clock)
        seen: set[str] = set()
        risks = _forecast_observations(conn, clock)  # S8, ADR-0018
        resources = [*observations(conn, clock), *(risks or [])]
        remote = [o for o in resources if o.remote]
        last_successes = {o.key: o.last_success_at for o in remote if o.last_success_at is not None}
        for obs in [*resources, vantage_observation(remote)]:
            seen.add(obs.key)
            previous = repo.tracking(obs.key)
            tracking = track(previous, obs.state, obs.evidence_at or now)
            if tracking != previous:
                repo.save_tracking(obs.key, tracking)
            latest = repo.latest_for(obs.key)
            decision = decide(tracking, obs.state, latest.view() if latest else None, now, policy, obs.evidence_at)
            if obs.remote and decision.action in (Action.OPEN, Action.REOPEN, Action.ESCALATE):
                since = tracking.critical_since if decision.action is Action.ESCALATE else decision.started_at
                if not corroborated(obs.key, since, last_successes):
                    # Nothing else answered since this began: it may be Sentinel's own network. Hold.
                    decision = Decision(Action.OBSERVE if latest is not None and latest.active else Action.NONE)
            change = _apply(repo, decision, latest, obs, now, policy)
            if change is not None:
                changes.append(change)
        if risks is None:  # forecasts unreadable this time: their open incidents stay as they are
            seen.update(i.key for i in repo.active() if i.key.startswith("risk:"))
        for incident in repo.active():
            if incident.key not in seen:
                resolved = repo.resolve(incident, "monitoring stopped (the resource was disabled or removed)", now)
                changes.append(IncidentChange("resolved", resolved))
        repo.forget_tracking(seen)
    for change in changes:
        log.info(
            "incident " + change.event,
            extra={
                "incident": change.incident.id,
                "resource": change.incident.resource_name,
                "severity": change.incident.severity.value,
            },
        )
    return changes


def _retitle(repo: IncidentRepository, latest: IncidentRecord, obs: Observation, now: dt.datetime) -> IncidentRecord:
    """An open incident's title follows the current problem: "X: no current data" becomes "X CRITICAL" once the host
    reports again with another problem, "X DEGRADED" becomes "X CRITICAL", so no message names a stale problem.
    A recovering observation keeps the title: the resolved incident is named after what it was."""
    if not latest.active or obs.state is HealthState.HEALTHY:
        return latest
    fresh = title_for(obs, obs.state is HealthState.UNKNOWN)
    return repo.retitle(latest, fresh, now) if fresh != latest.title else latest


def _apply(
    repo: IncidentRepository,
    decision: Decision,
    latest: IncidentRecord | None,
    obs: Observation,
    now: dt.datetime,
    policy: IncidentPolicy,
) -> IncidentChange | None:
    action = decision.action
    if action in (Action.OPEN, Action.REOPEN):
        severity = decision.severity or Severity.WARNING
        if action is Action.REOPEN and latest is not None:
            return IncidentChange("reopened", repo.reopen(latest, obs, severity, now))
        incident = repo.open(obs, severity, title_for(obs, decision.no_data), decision.started_at or now, now)
        return IncidentChange("opened", incident)
    if latest is None or action is Action.NONE:
        return None
    latest = _retitle(repo, latest, obs, now)
    if action is Action.ESCALATE:
        return IncidentChange("escalated", repo.escalate(latest, obs, now))
    repo.observe(latest, obs, now)
    if action is Action.RESOLVE:
        held = int(policy.resolve_after.total_seconds())
        resolution = str(obs.evidence.get("resolution") or f"recovered: {obs.state.value} for at least {held} s")
        return IncidentChange("resolved", repo.resolve(latest, resolution, now, obs.state))
    return None
