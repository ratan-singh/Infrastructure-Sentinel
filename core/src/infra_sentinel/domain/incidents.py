"""Incident rules: when a resource's state becomes an incident, escalates, recovers or comes back (ADR-0011).

Pure and deterministic: given the tracked history of one resource, its current state and the latest incident for it,
`decide` says what to do. No I/O, no clock of its own, never an LLM.

- A resource is *bad* while DEGRADED, CRITICAL or OFFLINE, *critical* while CRITICAL or OFFLINE, *good* while HEALTHY.
  UNKNOWN (missing or stale evidence) is neither: it breaks a good streak (recovery is never assumed) but does not
  end a bad one.
- Sustained windows: an incident opens when the resource has been critical for `critical_after`, bad for
  `warning_after` (and is still so: opening needs current evidence), or UNKNOWN for `no_data_after` (a WARNING
  "no current data" incident).
- Windows are spanned by *evidence*: the time of each observation (a check result, an agent sample), not the time
  a state merely stays unchanged between observations. One failed check result, however long its state is held
  until the next run, never opens an incident; at least two observations must span the window. Missing data is
  measured by the clock (its evidence is the absence).
- A WARNING incident escalates to CRITICAL once the resource has been critical for `critical_after`. Severity never
  drops while the incident is open: it records the worst that happened.
- Recovery (time hysteresis): an incident resolves only after the resource has been HEALTHY for `resolve_after`.
  UNKNOWN never resolves anything.
- Flapping: a condition that returns within `reopen_within` of the resolution reopens the same incident instead of
  creating a new one.
- One active incident per resource at a time (also enforced by a unique index in the database).

Observer gate (Sentinel's own vantage point): a failing *remote* resource is only blamed when another remote
resource has answered since its trouble began, which proves Sentinel itself could reach the network. When no remote
resource answers at all, the resources are not blamed one by one; instead the vantage point itself is DEGRADED and
gives one "Sentinel cannot reach any monitored target" incident. Resources that never answered carry no information
about the vantage point and are left out; with fewer than two that ever answered, each is judged on its own.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum

from infra_sentinel.domain.states import HealthState, Severity

SEVERITY_RANK = {Severity.WARNING: 1, Severity.CRITICAL: 2}


class Condition(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    UNKNOWN = "unknown"
    OK = "ok"


def condition_of(state: HealthState) -> Condition:
    if state in (HealthState.CRITICAL, HealthState.OFFLINE):
        return Condition.CRITICAL
    if state is HealthState.DEGRADED:
        return Condition.WARNING
    if state is HealthState.HEALTHY:
        return Condition.OK
    return Condition.UNKNOWN


@dataclass(frozen=True)
class IncidentPolicy:
    critical_after: dt.timedelta = dt.timedelta(seconds=60)
    warning_after: dt.timedelta = dt.timedelta(seconds=300)
    no_data_after: dt.timedelta = dt.timedelta(seconds=600)
    resolve_after: dt.timedelta = dt.timedelta(seconds=120)
    reopen_within: dt.timedelta = dt.timedelta(seconds=900)

    def __post_init__(self) -> None:
        if min(self.critical_after, self.warning_after, self.resolve_after, self.reopen_within) < dt.timedelta(0):
            raise ValueError("incident windows must not be negative")
        if self.no_data_after < dt.timedelta(seconds=60):
            raise ValueError("no_data_after must be at least 60 s")


@dataclass(frozen=True)
class Tracking:
    """How long the resource has continuously been in each condition (None: not currently)."""

    bad_since: dt.datetime | None = None
    critical_since: dt.datetime | None = None
    unknown_since: dt.datetime | None = None
    good_since: dt.datetime | None = None


def track(previous: Tracking, state: HealthState, now: dt.datetime) -> Tracking:
    condition = condition_of(state)
    if condition is Condition.CRITICAL:
        return Tracking(previous.bad_since or now, previous.critical_since or now, None, None)
    if condition is Condition.WARNING:
        return Tracking(previous.bad_since or now, None, None, None)
    if condition is Condition.OK:
        return Tracking(None, None, None, previous.good_since or now)
    # UNKNOWN: no evidence either way. A bad streak is not ended by missing data, a good one is.
    return replace(previous, unknown_since=previous.unknown_since or now, good_since=None)


@dataclass(frozen=True)
class IncidentView:
    """The latest incident for a resource, as far as the rules need it."""

    id: str
    active: bool
    severity: Severity
    resolved_at: dt.datetime | None


class Action(StrEnum):
    NONE = "none"  # nothing open, nothing to open
    OPEN = "open"
    REOPEN = "reopen"
    ESCALATE = "escalate"
    OBSERVE = "observe"  # still open: refresh the evidence
    RESOLVE = "resolve"


@dataclass(frozen=True)
class Decision:
    action: Action
    severity: Severity | None = None
    no_data: bool = False  # the incident is (being opened) for missing evidence
    started_at: dt.datetime | None = None


def decide(
    tracking: Tracking,
    state: HealthState,
    latest: IncidentView | None,
    now: dt.datetime,
    policy: IncidentPolicy,
    evidence_at: dt.datetime | None = None,
) -> Decision:
    """What the rules require now. `tracking` must already include the current state (see `track`, called with the
    same `evidence_at`). `evidence_at` is when the current state was observed (default: now)."""
    at = evidence_at or now
    condition = condition_of(state)
    # Opening and escalating need current evidence of the condition, not only a streak that missing data left open.
    critical_due = (
        condition is Condition.CRITICAL
        and tracking.critical_since is not None
        and at - tracking.critical_since >= policy.critical_after
    )
    bad_due = (
        condition in (Condition.CRITICAL, Condition.WARNING)
        and tracking.bad_since is not None
        and at - tracking.bad_since >= policy.warning_after
    )

    if latest is not None and latest.active:
        if condition is Condition.OK:
            if tracking.good_since is not None and at - tracking.good_since >= policy.resolve_after:
                return Decision(Action.RESOLVE)
            return Decision(Action.OBSERVE)
        if critical_due and latest.severity is not Severity.CRITICAL:
            return Decision(Action.ESCALATE, Severity.CRITICAL)
        return Decision(Action.OBSERVE)

    if critical_due:
        opening = Decision(Action.OPEN, Severity.CRITICAL, started_at=tracking.bad_since)
    elif bad_due:
        opening = Decision(Action.OPEN, Severity.WARNING, started_at=tracking.bad_since)
    elif (
        condition is Condition.UNKNOWN
        and tracking.unknown_since is not None
        and now - tracking.unknown_since >= policy.no_data_after
    ):
        opening = Decision(Action.OPEN, Severity.WARNING, no_data=True, started_at=tracking.unknown_since)
    else:
        return Decision(Action.NONE)

    if latest is not None and latest.resolved_at is not None and now - latest.resolved_at <= policy.reopen_within:
        return replace(opening, action=Action.REOPEN)
    return opening


def corroborated(key: str, since: dt.datetime | None, last_successes: Mapping[str, dt.datetime]) -> bool:
    """Whether a remote resource's trouble since `since` can be blamed on it: another remote resource (not `key`)
    answered at or after `since`, or there is no other resource that ever answered to compare with."""
    others = [at for k, at in last_successes.items() if k != key]
    if not others or since is None:
        return True
    return any(at >= since for at in others)


def vantage_state(remote_states: Mapping[str, HealthState], last_successes: Mapping[str, dt.datetime]) -> HealthState:
    """Sentinel's own network vantage: DEGRADED when none of the remote resources that ever answered is answering
    now (and at least one is failing), HEALTHY otherwise, including when fewer than two ever answered."""
    known = {k: s for k, s in remote_states.items() if k in last_successes}
    if len(known) < 2:
        return HealthState.HEALTHY
    answering = any(s in (HealthState.HEALTHY, HealthState.DEGRADED) for s in known.values())
    failing = any(condition_of(s) is Condition.CRITICAL for s in known.values())
    return HealthState.DEGRADED if failing and not answering else HealthState.HEALTHY


def worse(a: Severity, b: Severity) -> Severity:
    return a if SEVERITY_RANK[a] >= SEVERITY_RANK[b] else b
