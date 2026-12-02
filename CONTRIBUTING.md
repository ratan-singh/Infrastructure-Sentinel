# Contributing to Infrastructure Sentinel

Thanks for helping. Read `README.md` and the architecture decision records in `docs/adr/` before changing behaviour:
the ADRs record why things are the way they are, and a change that contradicts one should come with a new ADR.

## Before you send a change

- Run the quality gate and make sure it passes: `core/scripts/check.sh` (uv sync, ruff, ruff format, mypy --strict,
  pytest, and the board app's Lua runtime tests). Report exact results; don't claim a test passed without running it.
- Tests are loopback-only: `core/tests/conftest.py` blocks every other connection and name lookup. Keep it that way.
- Changes to the dashboard can be checked in a real browser with `core/scripts/ui_smoke.sh` (needs Chrome and Node).

## Engineering rules

- **Deterministic monitoring.** Monitoring, incidents and readiness never depend on AI. Missing, stale or
  untrustworthy evidence is UNKNOWN, never HEALTHY or READY. Use `infra_sentinel.domain.evidence`; don't
  re-implement verdict logic elsewhere (ADR-0006).
- **AI explains, never decides.** `infra_sentinel.ai` answers on request; only `api/ai.py` imports it, and it may not
  change a state, an incident or a verdict. Its evidence comes from `ai/context.py`, which must stay redacted
  (ADR-0008, ADR-0015).
- **Network and process boundaries.** Only the service-check runners in `core/src/infra_sentinel/checks/` (towards
  targets on `SENTINEL_CHECK_ALLOWLIST`) and `notify/http.py` (configured notification channels and, when enabled,
  the AI provider) may open network connections; only `checks/ping.py` may start a process.
  `core/tests/test_boundaries.py` enforces this, and the list of approved runtime dependencies.
- **Secrets** never go into source, logs, audit records, error messages or AI context. Configuration errors name the
  setting, never the value. Tokens are stored hashed and shown once; credentials live in mode-600 files.
- **Schema changes** are always a new numbered migration in `core/src/infra_sentinel/db/migrations/`; never edit one
  that has been released.
- **The Node Agent** (`agent/sentinel_agent.py`) stays a single file with no dependencies, runs on Python 3.9+, and
  only reads: on Linux it runs no commands; on macOS only the fixed, read-only tools listed in `MAC_TOOLS`.
- **The board app** (`device/app/`) is ASCII-only Lua; every file stays at or under 32 KiB (the board refuses larger
  scripts) and uses only the board APIs listed in `core/tests/test_device_package.py`. The deploy tool writes only
  under `/apps/sentinel/` on the board and never touches firmware, board configuration or other apps.

## Style

- Python: ruff (line length 120) and `mypy --strict`; the settings are in `core/pyproject.toml`.
- Keep comments and docs factual and short; explain why, not what.
- Use documentation addresses (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24) and `example.com` in examples and
  tests, never real hosts, addresses or credentials.

## Security issues

Please report vulnerabilities privately to the maintainers instead of opening a public issue.

## Licence

By contributing you agree that your contributions are licensed under the Apache License, Version 2.0 (`LICENSE`).
