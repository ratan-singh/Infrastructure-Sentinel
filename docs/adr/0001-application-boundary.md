# ADR-0001: Application boundary and repository placement

- Status: Accepted (decision D-S1, 2026-11-24)

## Context

Sentinel was first developed inside a larger ESP-Mosaico platform repository that also hosted another application with
its own backend, worker and board app. Sentinel must coexist with neighbours like that without coupling: its own
monitoring engine, configuration, state, integrations and lifecycle. A future one-way integration (another
application reading Sentinel's readiness and incident evidence) is allowed in principle.

## Decision

1. Sentinel is self-contained in one directory tree (this repository): `core/` (the service, with the dashboard),
   `agent/`, `device/` (the Mosaico app source), `deploy/` and `docs/`.
2. No code is shared with other applications: no imports from their packages, no shared database, port, env file,
   tokens or service label. Sentinel's board app copies any helper it needs (the board's app package rules forbid
   apps referencing each other's files anyway).
3. Dependencies point one way. Another application may later consume Sentinel's API with its own scoped read-only
   token (scope `read`, reserved). Sentinel never calls, reads or requires it. Sentinel may *monitor* another
   application's public health endpoint as an ordinary configured target; if that application is gone, the target is
   simply down.
4. Board tooling carries its own copy of the serial console helper (`deploy/device/claw_console.py`).

## Consequences

- Sentinel could be moved to its own repository (this one) with only path changes.
- Some small duplication with other board apps (e.g. device HTTP helpers) is accepted as the price of independence.
- `core/tests/test_boundaries.py` fails the build if Sentinel imports another application's packages.
