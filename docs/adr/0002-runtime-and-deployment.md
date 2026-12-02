# ADR-0002: Core runtime and deployment

- Status: Accepted (decision D-S2, 2026-11-24). The deferred deployment was settled on 2026-11-25: the production core
  runs as a systemd user service on an always-on Linux host (`deploy/linux/README.md`); Docker is not used.

## Context

The original plan proposed Python 3.12+/FastAPI, Docker Compose on a Linux host, and preferred a Linux host in the
lab for the core. The only Linux hosts available at first were the test hosts Sentinel is meant to monitor. Docker was
not installed on the development Mac, where another local service already used port 8700.

## Decision

- **Runtime:** Python 3.12+, FastAPI, uvicorn, pydantic-settings. Approved S0 runtime dependencies are exactly
  `fastapi`, `uvicorn`, `pydantic-settings`; dev: `pytest`, `httpx` (ruff and mypy run as pinned tools). New
  dependencies need a stated reason; no brokers, metrics stacks, time-series databases or Kubernetes.
- **Development host:** a Mac (for development only, not as the permanent monitoring host).
- **Port 8710**, loopback by default.
- **Portability:** nothing in the core is macOS-specific. The database location is `SENTINEL_DATA_DIR` (absolute) and
  the settings file is `--env-file` or `SENTINEL_ENV_FILE`. Implicit defaults (`data/` and `.env` at the repository
  root) apply only when running from a source checkout (detected by the `core/src/infra_sentinel` layout and
  `core/pyproject.toml`); an installed package has none and refuses to start without `SENTINEL_DATA_DIR`.
  In `production`, both must be given explicitly even in a checkout. The same package runs on Linux under systemd or
  in a container.
- **Deferred:** a LaunchAgent (S1), a systemd unit and Docker Compose (when an always-on Linux host is chosen,
  D-S11). Until then the service is started by hand.

## Consequences

- When the core runs on a laptop, monitoring stops when the laptop sleeps. Acceptable for development; production
  needs an always-on host (D-S11, settled as stated above).
- Running the core on a host it monitors makes that host a single point of failure; to be weighed when choosing the
  production host.
