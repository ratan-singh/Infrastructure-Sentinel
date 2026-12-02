# ADR-0005: Node Agent protocol

- Status: Accepted, implemented in S1 (2026-11-24). Agent: `agent/`; ingestion: `core/.../api/agent.py`.

## Context

The requirements call for a lightweight Linux agent that pushes heartbeats and metrics, needs no inbound port on the
monitored host, survives core outages with bounded buffering, and supports enrollment, revocation and rotation. Lab
hosts (Raspberry Pi, Ubuntu) may run older Python versions.

## Decision

- **Direction:** agent-initiated HTTP(S) push to `POST /api/v1/agent/report`. No listener on the agent.
- **Agent:** one standard-library-only Python file, Python 3.9+, run by systemd as an unprivileged, sandboxed
  `sentinel-agent` user. It reads `/proc`, `/sys` and `statvfs()`; it runs no commands. Collectors: CPU (delta of
  `/proc/stat`), load, memory and swap, configured filesystems and inodes, uptime and `boot_id`, temperature
  (thermal zones), Raspberry Pi throttling flags, network interface state, configured processes (`/proc/*/comm`).
  Optional sources that are absent (no sensor, no Pi firmware) are not errors; a failing collector is reported as
  an error and never stops the others.
- **Enrollment (simplified from the first draft):** an admin runs `sentinel host add --name N --token-file F`. That
  creates the host and an `agent` token bound to it (`api_tokens.host_id`), written to a mode-600 file and copied to
  the host by the installer. There is no separate enrollment-code exchange: one step fewer, same binding. Rotation:
  `sentinel host rotate-token` (old token revoked at once). Revocation: disable the host or rotate.
- **Identity:** the host is the one bound to the token. The report's `hostname` is informational only.
- **Report (protocol 1):** `{protocol, agent_version, hostname, seq, sent_at, dropped, samples: [{observed_at,
  metrics, errors}]}`; at most 50 samples per report, 16 KB per sample, 512 KB per report; unknown fields rejected.
- **Idempotence:** samples are keyed by (host, `observed_at`); a retried report stores nothing twice and the reply
  counts `accepted`, `duplicates` and `rejected`.
- **Clocks:** Sentinel's receive time drives liveness (`last_seen_at`); the agent's `observed_at` dates the metrics and
  must be FRESH (ADR-0006) to be used. `clock_skew_s` (receive time minus `sent_at`) is recorded for diagnosis.
- **Outages:** a bounded in-memory queue (`queue_max`, default 240 = 2 h at 30 s; oldest dropped first, the count
  reported as `dropped` and recorded as a `samples_dropped` event); exponential backoff with jitter up to 5 minutes.
- **Liveness and state (core):** every 10 s the scheduler re-assesses each enabled host (`domain/hosts.py`): never
  reported -> UNKNOWN; no report for more than `host_offline_after_s` (120 s) -> OFFLINE; latest metrics older than
  `host_stale_after_s` (75 s) -> UNKNOWN; otherwise thresholds. Events: `enrolled`, `first_report`, `rebooted`
  (boot id changed), `samples_dropped`, `offline`, `recovered`, `state_changed`, `token_rotated`, `enabled`,
  `disabled`.
- **Limits:** 30 reports per minute per token (429 beyond); request bodies over 1 MB or without a length are refused
  before they are read.
- **Retention:** samples older than `metrics_retention_days` (7) and events older than `events_retention_days` (90)
  are deleted hourly.

## Consequences

- Agents are tested against fixture `/proc` and `/sys` snapshots and end to end against the real API in process.
- Installing an agent on a real host needs administrator access to that host.
- systemd service and process checks via `systemctl` would need a subprocess; deferred (process presence covers the
  common case without one).

## Agent 0.3 (2026-11-25)

More optional, display-only fields (no rule judges them): `platform` (`os`, `kernel`, `cpu_model` or `board`,
`arch`; read once), `net` (`rx_bps`, `tx_bps` and per physical interface) and `disk_io` (`read_bps`, `write_bps`,
`read_iops`, `write_iops` and per physical disk), both rates between the last two samples and absent from the first,
and `process_count` with `top_processes` (`[{"name", "count", "rss_bytes"}]`, the 8 largest names). Protocol 1,
additive: an older agent simply does not send them and the dashboard says which agent version adds them.

## Agent 0.2 (2026-11-25)

New optional metric fields, all read-only and judged by the core (`domain/hosts.py`): `containers` and
`containers_required` (Docker, opt-in), `serial_devices` and `devices_required` (sysfs), `units` (systemd control
groups), `time_synced` and `time_sync_source` (kernel `adjtimex`, else the timesyncd marker), `oom_kills_1h` and
`oom_kills_since_boot` (`/proc/vmstat`), `fs_errors` (ext4 counters), `kernel_tainted` (oops / warning flags), and
`read_only` per disk. The protocol version stays 1: fields are additive, and an older agent simply does not send
them (no claim either way). The clock offset is measured by the core per report (`received_at - sent_at`).
