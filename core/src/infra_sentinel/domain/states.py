"""State vocabularies shared by every later phase (see docs/adr/0006-evidence-and-verdicts.md)."""

from __future__ import annotations

from enum import StrEnum


class HealthState(StrEnum):
    """State of a system or component. UNKNOWN is a first-class state, never silently mapped to HEALTHY."""

    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    CRITICAL = "CRITICAL"
    OFFLINE = "OFFLINE"
    UNKNOWN = "UNKNOWN"


class Severity(StrEnum):
    CRITICAL = "CRITICAL"
    WARNING = "WARNING"
    INFO = "INFO"


class Freshness(StrEnum):
    """Whether a piece of evidence may be used for a verdict. Only FRESH evidence may."""

    FRESH = "FRESH"
    STALE = "STALE"  # older than the allowed age
    MISSING = "MISSING"  # no observation at all
    INVALID = "INVALID"  # unusable timestamp: naive, or too far in the future


class CheckState(StrEnum):
    """Outcome of one check, as used by readiness."""

    PASS = "PASS"  # noqa: S105 (a check outcome, not a password)
    WARN = "WARN"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class ReadinessVerdict(StrEnum):
    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    NOT_READY = "NOT_READY"
    UNKNOWN = "UNKNOWN"
