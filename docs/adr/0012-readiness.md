# ADR-0012: Readiness profiles

- Status: Accepted (S4, 2026-11-25).

## Context

The question: "Is my environment ready to run a test?" A profile is a configurable set of mandatory and optional
requirements with thresholds, target references, dependency order and stale-data limits; it runs on demand or on a
schedule, its runs are stored and compared, every result is explained, and the verdict is deterministic (AI may
explain, never change it). Known pass / warn / fail / stale scenarios must all give the correct verdict, and stale
data gives UNKNOWN, not PASS.

## Decision

**Profiles reference evidence; they never create it.** A requirement names an existing service check (`check`) or
enrolled host (`host`). Profiles therefore add no monitoring targets, so they can be edited through the API and the
dashboard by an admin token without widening what Sentinel contacts (targets stay CLI-only behind the allowlist).

**Definition** (JSON, validated; unknown keys refused):

```json
{"name": "test-bench", "title": "...", "description": "...", "max_age_s": 300, "schedule_every_s": 300,
 "requirements": [
   {"name": "reachable", "check": "lab-pi-1-ping", "remediation": "..."},
   {"name": "harness-version", "check": "lab-pi-1-harness-api", "field": "version", "equals": "2.4.0",
    "depends_on": ["reachable"]},
   {"name": "host-resources", "host": "lab-pi-1", "mandatory": false, "max_disk_pct": 90,
    "min_disk_free_gb": 5, "max_mem_pct": 90, "max_temp_c": 80, "processes": ["dockerd"]}]}
```

- `mandatory` (default true); at least one requirement must be mandatory (an optional-only profile is never READY).
- `depends_on` may only name requirements listed earlier: the list order is the dependency order and cycles are
  impossible. A requirement whose dependency is not PASS/WARN is not evaluated (UNKNOWN, naming the dependency).
- `max_age_s` per profile (default 300 s), overridable per requirement: evidence older than that is UNKNOWN.
- Check requirements map the latest result (PASS/WARN/FAIL/UNKNOWN). `field` with `equals` or `one_of` asserts on a
  value the HTTP check captured (`--capture version`): this is how, for example, a test harness's version and runner
  state are verified. A field the check did not report is UNKNOWN; a different value is FAIL.
- Host requirements: not enrolled / never reported / stale metrics / unreported metric → UNKNOWN; offline or a limit
  exceeded → FAIL; within limits but DEGRADED/CRITICAL by monitoring rules → WARN.

**Verdict**: `domain.evidence.readiness_verdict` (ADR-0006), unchanged. Each result carries state, observed value,
expected requirement, evidence timestamp, rationale and remediation (the profile's text, or a default for the
situation; omitted when PASS).

**Runs.** On demand (CLI `sentinel readiness run`, API, dashboard), optionally with `refresh`: the referenced checks
are run first, in parallel (each within its timeout, at most 75 s overall), so the answer reflects now. Scheduled
evaluation (`schedule_every_s`) uses existing evidence and stores a run only when the verdict or any requirement
state changed, the profile changed, or the last stored run is an hour old; the profile's latest verdict always moves.
Every run stores its results and the profile version (`definition_sha`); runs are compared with the previous one.
Retention follows events retention but always keeps each profile's latest run. The device summary reports each
profile's verdict, or UNKNOWN when a scheduled profile has not been evaluated for three periods.

**Example** (`profiles/` in this repository holds an example profile): a certification test bench might require,
mandatory: the test-harness host reachable (ping) → its API answers → the expected harness version → its test runner
idle; optional: other machines the bench uses reachable, and the harness host's resources (disk, memory, temperature,
Docker) which stay UNKNOWN until the host is enrolled with the Node Agent.

## Consequences

- "Ready" means: every mandatory requirement passed on fresh evidence. Without fresh evidence the answer is UNKNOWN,
  with the reason and what to do.
- A profile can pin a tool's version on purpose: an unplanned upgrade then makes a certification bench NOT_READY. An
  intended upgrade means updating the profile (`sentinel readiness update --file ...`).
- Readiness verdicts do not raise incidents or notifications: they answer a question when asked (and on schedule
  for the dashboard and board). Incidents remain the alerting path.
