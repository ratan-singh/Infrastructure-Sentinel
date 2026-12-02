"""Evidence freshness, health combination and readiness verdicts.

These rules are the foundation that monitoring (S1-S3) and readiness (S4) build on. They are deliberately:
- deterministic: same inputs, same output; time comes in as an argument;
- pessimistic about missing information: missing, stale or untrustworthy evidence yields UNKNOWN, never HEALTHY/READY;
- closed: there is no override parameter, and nothing here accepts AI output (see ADR-0006 and ADR-0008).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from infra_sentinel.clock import require_aware
from infra_sentinel.domain.states import CheckState, Freshness, HealthState, ReadinessVerdict


@dataclass(frozen=True)
class FreshnessPolicy:
    max_age: dt.timedelta
    # How far in the future an observation may be stamped before it is considered untrustworthy (clock skew).
    max_future_skew: dt.timedelta = dt.timedelta(seconds=30)

    def __post_init__(self) -> None:
        if self.max_age <= dt.timedelta(0):
            raise ValueError("max_age must be positive")
        if self.max_future_skew < dt.timedelta(0):
            raise ValueError("max_future_skew must not be negative")


def classify_freshness(observed_at: dt.datetime | None, now: dt.datetime, policy: FreshnessPolicy) -> Freshness:
    """FRESH only if observed_at is timezone-aware, not too far in the future, and at most max_age old (inclusive)."""
    require_aware(now, "now")
    if observed_at is None:
        return Freshness.MISSING
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        return Freshness.INVALID
    if observed_at - now > policy.max_future_skew:
        return Freshness.INVALID
    if now - observed_at > policy.max_age:
        return Freshness.STALE
    return Freshness.FRESH


# Worst first. An unknown component outranks HEALTHY, so missing evidence can never produce an all-clear.
HEALTH_PRECEDENCE: tuple[HealthState, ...] = (
    HealthState.CRITICAL,
    HealthState.OFFLINE,
    HealthState.DEGRADED,
    HealthState.UNKNOWN,
    HealthState.HEALTHY,
)


def combine_health(states: Iterable[HealthState]) -> HealthState:
    """Overall state of several components: the worst one. No components at all is UNKNOWN."""
    present = list(states)
    if not present:
        return HealthState.UNKNOWN
    return min(present, key=HEALTH_PRECEDENCE.index)


def health_from_evidence(state: HealthState, freshness: Freshness) -> HealthState:
    """A reported state counts only while its evidence is fresh; otherwise the state is UNKNOWN.

    (Host OFFLINE detection from a missing heartbeat is a separate, explicit rule added in S1.)
    """
    return state if freshness is Freshness.FRESH else HealthState.UNKNOWN


def check_state_from_evidence(state: CheckState, freshness: Freshness) -> CheckState:
    """A check result counts only while its evidence is fresh. A stale FAIL is UNKNOWN too: we don't know now."""
    return state if freshness is Freshness.FRESH else CheckState.UNKNOWN


@dataclass(frozen=True)
class CheckOutcome:
    name: str
    mandatory: bool
    state: CheckState


def readiness_verdict(outcomes: Sequence[CheckOutcome]) -> ReadinessVerdict:
    """Deterministic readiness verdict.

    1. No mandatory checks                              -> UNKNOWN (nothing trustworthy to base READY on)
    2. Any mandatory FAIL                               -> NOT_READY
    3. Any mandatory UNKNOWN                            -> UNKNOWN
    4. Any mandatory WARN, or any optional not PASS     -> READY_WITH_WARNINGS
    5. Otherwise                                        -> READY
    """
    mandatory = [o for o in outcomes if o.mandatory]
    optional = [o for o in outcomes if not o.mandatory]
    if not mandatory:
        return ReadinessVerdict.UNKNOWN
    if any(o.state is CheckState.FAIL for o in mandatory):
        return ReadinessVerdict.NOT_READY
    if any(o.state is CheckState.UNKNOWN for o in mandatory):
        return ReadinessVerdict.UNKNOWN
    if any(o.state is CheckState.WARN for o in mandatory) or any(o.state is not CheckState.PASS for o in optional):
        return ReadinessVerdict.READY_WITH_WARNINGS
    return ReadinessVerdict.READY
