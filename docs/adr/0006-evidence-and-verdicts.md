# ADR-0006: Evidence, freshness and verdict semantics

- Status: Accepted (S0, 2026-11-24). Implemented in `core/src/infra_sentinel/domain/evidence.py`; exhaustively tested
  in `core/tests/test_states.py`.

## Context

A monitoring system that shows green when it simply has no data is worse than none. The requirements call for distinct
UNKNOWN/STALE states, deterministic readiness, and that AI may explain but never override a verdict.

## Decision

**Vocabularies:** health `HEALTHY | DEGRADED | CRITICAL | OFFLINE | UNKNOWN`; severity `CRITICAL | WARNING | INFO`;
freshness `FRESH | STALE | MISSING | INVALID`; check outcome `PASS | WARN | FAIL | UNKNOWN`; readiness
`READY | READY_WITH_WARNINGS | NOT_READY | UNKNOWN`.

**Freshness.** An observation is FRESH only if its timestamp is timezone-aware, at most `max_age` old (inclusive) and
no more than `max_future_skew` (default 30 s) in the future. No observation is MISSING; too old is STALE; a naive or
far-future timestamp is INVALID. **Only FRESH evidence keeps its state**; anything else becomes UNKNOWN. A stale FAIL is
UNKNOWN too: we don't know the current state.

**Combining health.** The overall state is the worst component state, with precedence
CRITICAL > OFFLINE > DEGRADED > UNKNOWN > HEALTHY. No components at all is UNKNOWN. One unknown component means the
overall state cannot be HEALTHY.

**Readiness verdict** (in order):
1. no mandatory checks → UNKNOWN (an empty or optional-only profile is never READY);
2. any mandatory FAIL → NOT_READY;
3. any mandatory UNKNOWN → UNKNOWN;
4. any mandatory WARN, or any optional check that is not PASS → READY_WITH_WARNINGS;
5. otherwise READY.

**Closed rules.** These functions are pure: time is an argument, there is no I/O, and there is no override parameter.
Host OFFLINE detection from a missing heartbeat (S1) is an explicit additional rule, not a reinterpretation of these.

## Consequences

- Every later phase (agent ingestion, checks, incidents, readiness profiles, device and dashboard views) builds on
  these functions instead of re-implementing state logic.
- UIs must display UNKNOWN/STALE distinctly from HEALTHY/READY.
