# Sentinel API v1 (S0 to S8)

Base path `/api/v1`. JSON. This document is the contract; there is no unauthenticated OpenAPI or docs page.
`tests/test_health_api.py::test_route_contract` fails if a route is added or removed without updating the tests.

## Versioning

- Breaking changes (removing or renaming a field or endpoint, changing a field's meaning or type) need `/api/v2`.
- Adding optional response fields or new endpoints is allowed within v1. Clients must ignore unknown fields.
- The device payload carries its own schema number `v` (currently 1), because the board firmware is updated
  separately from the core.

## Authentication

`Authorization: Bearer <token>`. Admin and device tokens: `sentinel token create`; a board can also get its device
token with a one-time pairing code (see "Pairing a board"). Agent tokens: `sentinel host add` /
`sentinel host rotate-token` (each bound to one host).

| Scope | May call |
|---|---|
| `admin` | everything (reporting as an agent excepted: that needs a host-bound agent token) |
| `device` | `/api/v1/device/*` only (not the pairing-code endpoints, which are `admin`) |
| `agent` | `POST /api/v1/agent/report` only, for its own host |
| `read` | reserved for a later, separately approved read-only consumer |

| Situation | Status | `error.code` |
|---|---|---|
| Missing, malformed, unknown or revoked token | 401 (+ `WWW-Authenticate: Bearer`) | `unauthorized` |
| Valid token, wrong scope | 403 | `forbidden` |
| Token store unreadable (fail closed) | 503 | `auth_unavailable` |
| 20 failed authentications from one client address within a minute | 429 (+ `Retry-After: 60`) until the window clears; checked before any database lookup | `too_many_requests` |

The 401 message is identical for every cause, so a caller cannot probe which tokens exist; the cause is logged
server-side by token id, never by token value.

## Errors

Every error has the same shape:

```json
{"error": {"code": "not_found", "message": "Not Found"}}
```

Codes: `bad_request`, `unauthorized`, `forbidden`, `not_found`, `method_not_allowed`, `length_required`,
`too_large`, `invalid_request` (request input is never echoed), `too_many_requests`, `auth_unavailable`,
`unavailable`, `internal_error` (adds `request_id`, the same value as the
response's `X-Request-ID` header and the server log line, so a failure can be traced).

Request bodies over 1 MB, and POST/PUT/PATCH requests without a `Content-Length`, are refused (413 / 411) before
the body is read.

Every response carries `X-Request-ID`. A client may send its own (`[A-Za-z0-9-]{1,64}`); anything else is replaced.

## Endpoints

### `GET /api/v1/health`: liveness

No authentication. Says only that the process answers; reveals no internal state.

```json
{"status": "ok", "service": "infra-sentinel", "version": "0.1.0"}
```

### `GET /api/v1/status/self`: self-health (`admin`)

```json
{
  "state": "HEALTHY",
  "version": "0.1.0",
  "checked_at": "2026-11-24T10:00:00Z",
  "started_at": "2026-11-24T09:58:12Z",
  "uptime_s": 108,
  "components": [
    {"name": "core", "state": "HEALTHY", "detail": "process is serving requests"},
    {"name": "database", "state": "HEALTHY", "detail": "reachable; schema up to date",
     "schema_version": 1, "latest_schema_version": 1, "pending_migrations": []}
  ]
}
```

`state` is the worst component state (ADR-0006). Database: `CRITICAL` if unreachable or untrusted (schema from newer
code, edited migration), `DEGRADED` if migrations are pending, `UNKNOWN` if the check itself failed. If the whole
self-check fails, the response is `state: UNKNOWN` with a single `self_check` component. It is never `HEALTHY` by
default. When the monitoring scheduler runs (always, in `sentinel serve`), a `scheduler` component is added:
UNKNOWN before its first run, DEGRADED if the last run failed, CRITICAL if no run completed within 3 intervals.

### `GET /api/v1/device/summary`: Mosaico console (`device`)

Compact, ASCII-only (`\uXXXX` escapes), refused server-side above 16 KB (the board's read buffer).

```json
{"v":1,"core_state":"HEALTHY","generated_at":"2026-11-24T10:00:00Z","poll_after_s":15,"stale_after_s":60,
 "hosts":{"total":3,"healthy":1,"degraded":1,"critical":0,"offline":1,"unknown":0},
 "services":{"total":5,"healthy":4,"degraded":0,"critical":1,"offline":0,"unknown":0},
 "attention":[{"name":"board-http","state":"CRITICAL"},{"name":"lab-pi-1","state":"OFFLINE"}],
 "incidents":{"active":1,"critical":1,"unacknowledged":1,
              "list":[{"id":"inc_1a2b3c4d","name":"board-http","severity":"CRITICAL","ack":false}]}}
```

The device polls every `poll_after_s` and must show its data as **stale** once its last successful fetch is older
than `stale_after_s`. If the core is unreachable, the device shows the last data as stale, never as live.

`hosts` and `attention` (added in S1) and `services` (added in S2), all optional, schema still `v: 1`: counts of
enabled hosts and enabled service checks by state, and up to 4 hosts or services that are not HEALTHY, worst first
(CRITICAL, OFFLINE, DEGRADED, UNKNOWN), then by name. All three are omitted if the inventory cannot be read, so a
device never shows invented counts. `incidents` (S3, optional): active incident counts and up to 4 of them,
critical and unacknowledged first; omitted if incidents cannot be read. `readiness` (S4, optional): up to 4
profiles as `{"name", "title", "verdict", "at"}`; a scheduled profile not evaluated for three periods reports
`UNKNOWN`. `readiness_counts` (console v3, ADR-0022): every profile by verdict as `{"total", "ready", "warnings",
"not_ready", "unknown"}`, counted as shown (an old scheduled verdict counts as unknown).

### Console endpoints (`device`; S6, ADR-0014)

For the board: ASCII text written by the server, bounded, trimmed to fit 16 KB; every reply has `"v": 1`.

| Endpoint | Reply |
|---|---|
| `GET /api/v1/device/systems` | `{"total", "items": [{"kind": "host"\|"service", "id", "name", "state", "line", ...}]}`, worst first, at most 30; hosts add `sub`, `seen` and `tiles`, services `type`, `lat`, `seen` |
| `GET /api/v1/device/systems/{kind}/{id}` | `{"kind", "id", "name", "state", "lines"}` (at most 18 lines of facts) plus the console v2 fields below |
| `GET /api/v1/device/incidents` | `{"active", "items": [{"id", "title", "severity", "status", "ack", "when", "summary"}]}`: up to 15 open, then 5 recent |
| `GET /api/v1/device/incidents/{id}` | `{"id", "title", "severity", "status", "summary", "can_ack", "when", "ack_by", "ai", "lines"}`; `ai` is the stored AI summary `{"t", "older", "when"}` or null |
| `POST /api/v1/device/incidents/{id}/ack` | the incident as above plus `changed`; audited as `device:<token name>`; 409 if resolved |
| `GET /api/v1/device/readiness` | `{"items": [{"name", "title", "verdict", "when", "counts", "lines": [{"state", "text", "fix"}]}]}`, up to 4 profiles; `counts` of the latest run (`pass`, `warn`, `fail`, `unknown`) |
| `POST /api/v1/device/readiness/{name}/run` | re-runs the profile's checks, evaluates, returns `{"items": [profile]}` |

The two POSTs are limited to 6 per minute per device token (429 beyond).

### Spoken alerts (`device`, except the clips; ADR-0021)

| Endpoint | Reply |
|---|---|
| `GET /api/v1/device/voice` | `{"items": [{"id", "event", "severity", "chime", "text", "said", "incident"?, "clip"?}], "retry_in_s"}`: up to 3 announcements of enabled `board` channels, oldest first; `said` is the spoken sentence (ASCII, at most 200 characters) and `incident` its incident's id (not for a test), shown by the board's takeover screen (ADR-0022); `chime` is `critical`, `warning`, `resolved` or `test`; `clip` (when speech is on and ready) is a path under `/api/v1/device/voice/clips/`; `retry_in_s` > 0 when a clip is still being made. Asking marks the board as listening |
| `POST /api/v1/device/voice/played` | body `{"ids": [1-10 ids], "ok", "error"?}` (ASCII, at most 120 characters): the announcements were played (SENT, with the spoken text) or not (retried after 30 s, 2 min, 10 min, then FAILED); `{"recorded"}`; 30 per minute per token |
| `POST /api/v1/device/voice/test` | queues a test announcement on each enabled board channel: `{"queued"}`; 409 if there is none; shares the 6 per minute limit |
| `GET /api/v1/device/voice/clips/{name}.mp3` | the clip (`audio/mpeg`), **without a token**: the board's player cannot send one. The 22-character random name is the credential; a clip lives 15 minutes; unknown names count as failed authentication (429 after 20 per minute) |

**Console v2 fields** (2026-11-25, ADR-0017; added beside the text fields, so console v1 keeps working). A *level* is
the level of the rule that fired for that metric (`ok`, `warn`, `crit`), or `none` when the data is not current: the
board colours by it and never judges.

- Host `tiles` (list and detail): four `{"k", "v", "t", "s", "l"}`: label (`CPU`, `RAM`, `DISK`, `TEMP` or `SWAP`),
  a 0-100 value for the bar (or null), the text to show, a detail (`4 cores`, `1.7/7.6 GiB`, `26/112 GiB`,
  `warns at 75 C`) and the level. The disk is the one a rule complains about, else `/`, else the fullest.
- Host detail: `sub` (role, hostname, OS), `rows` (`{"t", "v", "l"}`: containers, services, serial devices, clock,
  kernel, power, network), `facts` (`[label, value]`), `reasons` (`{"t", "l"}`) and `series` (`cpu`, `mem`, `temp`:
  the last hour averaged into at most 30 integers).
- Service detail: `word` (`UP`, `WARN`, `DOWN`, `NO DATA`), `type`, `lat`, `avg` and `max` (ms), `pct` (share of the
  last `runs` results that answered), `strip` (one letter per recent result, oldest first: `P`, `W`, `F`, `U`),
  `obs`, `exp`, `seen`, `facts` and `series.lat`.

### Pairing a board (core 0.15.0; ADR-0023)

A board console that supports pairing (ADR-0023) gets its device token with a one-time code instead of a typed token.
A code is 8 characters of Crockford base32 (no I, L, O or U: 40 random bits), shown once as `XXXX-XXXX`; only its
SHA-256 is stored. It lives 10 minutes by default (1-60), works once and can be cancelled; at most 5 unused codes
exist at a time. Neither a code nor a token is ever logged or audited.

| Endpoint | Auth | Body | Returns |
|---|---|---|---|
| `POST /api/v1/device/pair-codes` | `admin` | `{"name", "ttl_min"?}`: the board's name (1-64 printable characters; its token gets it) and the code's lifetime in minutes (1-60, default 10) | `{"code": "XXXX-XXXX", "record", "server"}`: the code, **once**; `server` is the suggested `sentinel_server` value (the address this request used; if that was loopback, the address Sentinel listens on; failing both, `http://<Sentinel address>:<port>`). 409 `conflict` while 5 unused codes exist; 422 for a bad name or lifetime |
| `GET /api/v1/device/pair-codes` | `admin` | - | `{"codes": [record], "max_unused": 5}`: the unused codes, oldest first (records only, never the codes) |
| `POST /api/v1/device/pair-codes/{id}/cancel` | `admin` | - | the record, now `cancelled`; 404 unknown id; 409 when the code is used, expired or already cancelled |
| `POST /api/v1/device/pair` | **none** | `{"code"}`, as typed | `{"token", "token_id", "name"}` (ASCII, `Cache-Control: no-store`): a new `device` token named after the code, **once**; the code is then used |

A record is `{"id": "pc_1a2b3c4d", "name", "created_at", "created_by", "expires_at", "expires_in_s", "state":
"unused"|"used"|"expired"|"cancelled", "used_at", "token_id", "cancelled_at", "cancelled_by"}`; `expires_in_s` lets a
client count down without trusting its own clock.

`POST /api/v1/device/pair`, the one unauthenticated endpoint that creates a credential:

- The code is normalised first: upper case, spaces and dashes dropped, `O` read as `0`, `I` and `L` as `1`.
- Every refusal (an unknown, malformed, expired, used or cancelled code) is the same 401 `unauthorized`, message
  `unknown, expired or already used pairing code`; the reason is logged server-side by code id, never by code.
- 5 attempts per client address per minute, right or wrong; beyond that 429 `too_many_requests` (`Retry-After: 60`).
  Every refusal also counts towards the 20-failures-per-minute authentication lockout (see Authentication), which is
  checked first and answers 429 as well.
- 422 `invalid_request` when the body is not `{"code": "<at most 64 characters>"}` (not counted as an attempt);
  503 `auth_unavailable` when the database cannot be read.
- Audit: `pair_code.created` and `pair_code.cancelled` by the admin (`token:<name>` or `cli:<user>`); on success
  `token.created` and `device.paired` by `pair:<code id>`, with the token id, the name and the client address.

The issued token is an ordinary device token, listed, revoked and replaced like any other (its `created_by` is
`pair:<code id>`). CLI: `sentinel device pair-code --name NAME [--ttl-min N]` prints the code once, with the two
settings to make on the board (`sentinel_server`, `sentinel_code` in Vibe Mode > Settings > Shared information).

### `POST /api/v1/agent/report`: Node Agent ingestion (`agent`, host-bound)

Protocol 1 (ADR-0005). The host is the one bound to the token; the report cannot name another.

```json
{"protocol":1,"agent_version":"0.1.0","hostname":"lab-pi-1","seq":12,"sent_at":"2026-11-24T10:00:01Z","dropped":0,
 "samples":[{"observed_at":"2026-11-24T10:00:00Z","metrics":{"cpu_used_pct":12.5,"mem_used_pct":41.0},"errors":[]}]}
```

Reply: `{"accepted": 1, "duplicates": 0, "rejected": 0}`. A sample already stored for that `observed_at` is a
duplicate; a sample over 16 KB is rejected. 1-50 samples per report, unknown fields refused (422), timestamps must
carry a time zone. 403 for a non-agent token, an agent token without a host, or a disabled host. 429 beyond 30 reports
per minute per token.

### `GET /api/v1/hosts` (`admin`)

`{"hosts": [{"id", "name", "role", "enabled", "state", "state_since", "reasons", "last_seen_at", "hostname",
"agent_version", "metrics"}], "limits"}`. `metrics` holds what a host card shows from the latest sample (`observed_at`,
`cpu_used_pct`, `cpu_count`, `mem_used_pct`, `mem_total_bytes`, `mem_available_bytes`, `swap_used_pct`,
`swap_total_bytes`, `swap_used_bytes`, `disk_used_pct_max`, `disk` (`mount`, `used_pct`, `total_bytes`, `free_bytes`
of the filesystem a rule complains about, else `/`, else the fullest), `temp_c`, `uptime_s`, `load_1m` / `5m` / `15m`,
`net_rx_bps`, `net_tx_bps`, `platform`, `containers` and `units` (`running`, `total`), `serial_devices` (a count),
`time_synced`); a value the agent did not report is null. `reasons` explains a non-healthy state:
`[{"check": "disk:/", "level": "CRITICAL", "observed": "96%", "expected": "< 95%"}]`. `limits` gives the rules' warning
and critical levels for drawing them (`{"cpu": [85, 95], "memory": [...], "swap", "disk", "inodes", "temperature"}`;
each host also has `temp_limits`, the temperature levels for its platform);
states still come only from the rules.

### `GET /api/v1/hosts/{host_id}` (`admin`)

The summary above plus `created_at`, `boot_id`, `clock_skew_s`, `limits`, `latest` (the full latest sample with
collector errors) and the 20 most recent `events`.

### `GET /api/v1/hosts/{host_id}/metrics?since=<ISO time>&limit=<1-2000, default 360>&fields=<a,b,...>` (`admin`)

The most recent samples (oldest first): `{"host_id", "samples": [{"observed_at", "metrics", "errors"}]}`. `since` is any
ISO 8601 time with a zone (`Z`, an offset, milliseconds allowed; 422 otherwise). `fields` keeps only those metric keys
(lower case, digits, `_`), for charts: errors are then left out.

### `GET /api/v1/hosts/{host_id}/events?limit=<1-500, default 100>` (`admin`)

Newest first: `{"host_id", "events": [{"seq", "at", "event", "from", "to", "detail"}]}`.

### `GET /api/v1/checks` (`admin`)

`{"checks": [{"id", "name", "kind", "target", "params", "interval_s", "timeout_s", "enabled", "host_id", "state",
"state_since", "last_run_at", "latest"}]}`. `kind` is `http`, `tcp`, `dns`, `ping` or `jenkins`; `state` is HEALTHY
(last run passed), DEGRADED (warning), CRITICAL (failed) or UNKNOWN (no recent result, just enabled, or the run could
not judge). `latest` is the last result or null:
`{"at", "outcome": "PASS|WARN|FAIL|UNKNOWN", "latency_ms", "observed", "expected", "error", "data"}`. For a Jenkins
check `data` holds `executors_total`, `executors_busy`, `nodes`, `nodes_online`, `queue`, `queue_stuck`,
`quieting_down` and per-job `last_result`, `last_completed`, `last_success`, `building`. `params` never includes a
credential file location. Checks are created with the CLI (`sentinel check add`); there is no API to create them.

### `GET /api/v1/checks/{check_id}?limit=<1-1000, default 120>` (`admin`)

The summary above plus `results` (the most recent runs, oldest first) and the 30 most recent `events`, newest first:
`{"at", "event", "from", "to", "detail"}` with `event` one of `added`, `failing`, `recovered`, `stale`,
`state_changed`, `enabled`, `disabled`.

### `GET /api/v1/incidents?status=active|resolved|all&limit=<1-500, default 100>` (`admin`)

Active first, then newest: `{"incidents": [{"id", "status": "ACTIVE|RESOLVED", "severity": "CRITICAL|WARNING",
"title", "summary", "resource": {"kind": "host|check|sentinel", "id", "name"}, "current_state", "started_at", "opened_at",
"last_observed_at", "resolved_at", "resolution", "duration_s", "acknowledged", "acknowledged_at",
"acknowledged_by", "ack_note", "reopen_count"}]}`. `started_at` is when the condition began; `opened_at` when the
sustained window elapsed; `duration_s` counts from `started_at`. Kind `sentinel` (id `network`, name
`sentinel-network`) is Sentinel's own vantage point: "Sentinel cannot reach any monitored target". Rules: ADR-0011.

### `GET /api/v1/incidents/{incident_id}` (`admin`)

The summary plus `evidence` (the latest observation: host reasons, or the check's latest result), `events` (newest
first: `opened`, `escalated`, `acknowledged`, `resolved`, `reopened`) and `notifications` (its delivery history).
S8 (ADR-0018) adds `cause` (the probable cause, text, or null), `related` (`[{"kind": "cause"|"effect"|"related"|
"together", "incident_id", "text"}]`, open incidents only), `proposals` (suggested fixes: `[{"title", "why", "steps":
[{"where", "text", "command", "changes"}]}]`; never executed) and `investigations` (the latest 3, as below).

### `POST /api/v1/incidents/{incident_id}/ack` (`admin`)

Body `{"note": "optional, up to 200 characters"}` (unknown fields: 422). Returns the incident summary plus
`changed` (false if it was already acknowledged). 404 unknown incident, 409 already resolved. Audited.

### `GET /api/v1/notifications?limit=<1-500, default 100>` (`admin`)

`{"channels": [{"id", "name", "kind": "webhook|telegram", "target", "min_severity", "enabled", "failing",
"last_success_at", "last_failure_at", "last_error"}], "notifications": [{"id", "channel", "incident_id", "event",
"severity", "status": "PENDING|SENT|FAILED|SUPERSEDED|DROPPED", "created_at", "not_before", "attempts",
"last_attempt_at", "sent_at", "error", "reason", "message"}]}`. `target` is the webhook URL or Telegram chat id;
credential file locations are never returned.

### `GET /api/v1/readiness/profiles` (`admin`)

`{"profiles": [{"id", "name", "title", "last_verdict", "last_evaluated_at", "schedule_every_s", "requirements"}]}`.
Verdicts: `READY | READY_WITH_WARNINGS | NOT_READY | UNKNOWN` (ADR-0006, ADR-0012).

### `GET /api/v1/readiness/profiles/{name}?history=<1-200, default 20>` (`admin`)

`{"id", "name", "title", "definition", "definition_sha", "updated_at", "last_verdict", "last_evaluated_at",
"unresolved", "latest_run", "history"}`: `unresolved` lists referenced checks or hosts that do not exist,
`latest_run` is a run as below, `history` the most recent run summaries.

### `PUT /api/v1/readiness/profiles/{name}` (`admin`)

Body: the profile definition (ADR-0012); its `name` must match the URL. Creates or replaces the profile (runs are
kept; each run records the profile version). 422 `invalid_profile` with every problem listed. Returns `{"name",
"created", "definition_sha", "unresolved"}`. Profiles only reference existing checks and hosts. Audited.

### `POST /api/v1/readiness/profiles/{name}/run` (`admin`)

Body (optional) `{"refresh": false}`; `true` runs the referenced checks first. Returns the run: `{"id", "verdict",
"started_at", "finished_at", "trigger", "actor", "refreshed", "counts", "definition_sha", "results": [{"name",
"mandatory", "state", "observed", "expected", "observed_at", "rationale", "remediation", "source"}], "previous",
"changes": [{"name", "from", "to"}], "profile", "refreshed_checks"}`. 404 unknown profile.

### `GET /api/v1/readiness/runs/{run_id}` (`admin`)

One stored run, same shape (with `profile`), compared with the run before it.

### Management (S5; ADR-0013; all `admin`)

Bodies are JSON with unknown fields refused (422); errors carry a readable `message`. Every change is audited.

| Endpoint | Body | Returns |
|---|---|---|
| `POST /api/v1/hosts` | `{"name", "role"}` | `{"host", "token", "install"}`: the agent token, **once** |
| `POST /api/v1/hosts/{id}/rotate-token` | - | `{"host", "token", "revoked", "install"}` |
| `PATCH /api/v1/hosts/{id}` | any of `{"enabled"}`, `{"name"}` (rename: the id, agent token and history stay), `{"role"}` | the host summary plus `profiles_updated` (readiness profiles that named the host, now using the new name); 409 if the name is taken, 422 if invalid or empty |
| `DELETE /api/v1/hosts/{id}` | - | `{"removed"}`: samples and events deleted, agent tokens revoked |
| `POST /api/v1/checks` | `{"name", "kind", "target", "interval_s", "timeout_s", "host", "params", "secret"}` | the check; the target must be on the allowlist (422 otherwise); `secret` (Jenkins `user:api-token`) is stored in a private file |
| `PATCH /api/v1/checks/{id}` | `{"enabled"}` and / or `{"host": "<host name>"\|null}` (S8: the host the service runs on; null unlinks) | the check; 422 for an unknown host or an empty body |
| `POST /api/v1/checks/{id}/run` | - | the check with its new result |
| `DELETE /api/v1/checks/{id}` | - | `{"removed"}` |
| `POST /api/v1/notifications/channels` | `{"name", "kind": "telegram"|"webhook", "chat_id"|"url", "secret" or "credential_file", "min_severity"}`, or `{"name", "kind": "board", "speech"?, "min_severity"}` (spoken alerts on the board, ADR-0021; `speech: false` for the chime only) | the channel (never the secret); a board channel adds `speech` and `board`: `{"listening", "last_seen_at", "speech_problem", "last_speech_error"}` |
| `PATCH /api/v1/notifications/channels/{id}` | `{"enabled"}` | the channel |
| `POST /api/v1/notifications/channels/{id}/test` | - | `{"delivered", "error"}`; for a board channel `{"delivered": false, "queued": true, "error": null}` (the board says it when it next asks) |
| `DELETE /api/v1/notifications/channels/{id}` | - | `{"removed"}` (its stored secret is deleted) |
| `DELETE /api/v1/readiness/profiles/{name}` | - | `{"removed"}` |
| `GET /api/v1/auth/whoami` | - | `{"token_id", "name", "scope"}` |
| `GET /api/v1/tokens?include_revoked=false` | - | `{"tokens": [{"id", "name", "scope", "host_id", "created_at", "created_by", "last_used_at", "revoked_at", "revoked_by", "active", "current"}]}` |
| `POST /api/v1/tokens` | `{"name", "scope": "admin"|"device"}` | `{"token", "record"}`: the token, **once** |
| `POST /api/v1/tokens/{id}/revoke` | - | the record plus `signed_out` (it was the caller's); 409 for agent tokens |
| `GET /api/v1/admin/settings` | - | `{"version", "settings", "allowlist", "note"}` (read only) |
| `GET /api/v1/admin/storage` | - | database size, row counts, retention, backups |
| `GET /api/v1/admin/audit?limit=&ref=` | - | `{"events": [{"at", "actor", "event", "ref", "data"}]}` |
| `GET /api/v1/admin/backups` | - | `{"keep", "backups": [{"name", "created_at", "label", "size_bytes"}]}` |
| `POST /api/v1/admin/backups` | - | `{"name", "size_bytes", "pruned"}` |
| `POST /api/v1/admin/backups/{name}/restore` | `{"confirm": name}` | `{"restored", "schema_version", "safety_backup", "migrated"}`; 409 when the backup is damaged, foreign or newer |

### AI diagnostics (S7; ADR-0015; all `admin`)

Advisory only, off unless `SENTINEL_AI_ENABLED`. An explanation is `{"id", "kind", "subject", "created_at", "actor",
"model", "status", "error", "duration_ms", "tokens", "current", "summary", "facts": [{"text", "evidence": [{"id",
"at", "source", "text"}]}], "hypotheses": [{"text", "likelihood", "evidence"}], "next_steps": [{"text"}],
"dropped_unsupported", "evidence": [{"id", "at", "source", "text"}]}`; `current` says whether the subject is unchanged
since (null for questions). Errors: 409 `ai_disabled`, 429 `too_many_requests` (10 per minute per token) or
`ai_limit` (daily limit, or two calls already running), 503 `ai_unavailable` (provider failed; nothing else changes).

| Endpoint | Body | Returns |
|---|---|---|
| `GET /api/v1/ai/status` | - | `{"enabled", "provider", "model", "key_problem", "calls_24h", "daily_limit", "last_call"}` |
| `POST /api/v1/ai/incidents/{id}/explain` | `{"refresh": false}` | an explanation plus `reused` (true: nothing changed, no call made) |
| `GET /api/v1/ai/incidents/{id}` | - | `{"enabled", "explanation"}` (the latest successful one, or null) |
| `POST /api/v1/ai/readiness/{name}/explain` | `{"refresh": false}` | an explanation plus `reused` |
| `GET /api/v1/ai/readiness/{name}` | - | `{"enabled", "explanation"}` |
| `POST /api/v1/ai/ask` | `{"question"}` (3-500 characters) | an explanation (kind `question`) |
| `GET /api/v1/ai/history?limit=<1-200, default 50>` | - | `{"items": [{"id", "kind", "subject", "created_at", "actor", "model", "status", "error", "duration_ms", "tokens", "summary"}]}` |
| `GET /api/v1/ai/explanations/{id}` | - | one stored explanation |

The board's incident detail (`GET /api/v1/device/incidents/{id}`) gains a line `AI (advisory[, older], <age>):
<summary>` when an explanation is stored; the board never triggers a call.

### Trends, forecasts and investigations (S8; ADR-0018; all `admin`)

A forecast (`risk`) is `{"key", "host_id", "host", "metric" ("disk:/", "inodes:/", "memory", "swap"), "label",
"level": "ok"|"watch"|"warn", "computable", "steady", "value", "slope_per_day", "r2", "eta_warn_days",
"eta_crit_days", "eta_full_days", "warn", "crit", "points", "window_days", "computed_at", "level_since", "summary"}`.
An investigation is `{"id", "subject_kind": "incident"|"check"|"host", "subject_id", "created_at", "actor",
"duration_ms", "summary", "steps": [{"title", "status": "ok"|"fail"|"warn"|"info", "finding", "evidence"}]}`.

| Endpoint | Body | Returns |
|---|---|---|
| `GET /api/v1/hosts/{id}/trends?days=<1-180, default 7>` | - | `{"host_id", "days", "hours": [{"hour", "samples", "cpu": [avg, max], "mem", "temp", "load", "swap", "disks": {mount: pct}, "inodes", "net": [rx, tx], "io": [read, write]}], "usual": {"cpu"\|"mem"\|"temp": {"p10", "p50", "p90"} or null}, "risks", "policy": {"warn_days", "watch_days", "window_days"}}` |
| `GET /api/v1/checks/{id}/trends?days=<1-180, default 7>` | - | `{"check_id", "days", "hours": [{"hour", "runs", "answered", "latency_avg", "latency_p95", "latency_max"}], "availability_pct", "usual_latency"}` |
| `GET /api/v1/risks` | - | `{"risks": [...]}`, warnings first |
| `POST /api/v1/investigations` | exactly one of `{"incident_id"}`, `{"check_id"}`, `{"host_id"}` | the investigation; read-only, probes only allowlisted targets; 404 unknown subject; 429 after 6 a minute per token |
| `GET /api/v1/investigations?subject_kind=&subject_id=&limit=<1-100, default 20>` | - | `{"investigations": [...]}`, newest first; a check's or host's include those run from its incidents |
| `GET /api/v1/investigations/{id}` | - | one investigation |

The board's incident detail lines start with `Likely cause: ...` when there is one, and gain `Fix: <first proposal>`
and `Investigated <age>: <summary>`. Notification messages (except `resolved`) end with `Likely cause: ...` before the
`(Sentinel <id>)` reference.

### Dashboard

`GET /` and `GET /dashboard` redirect to `/dashboard/`, which serves the static dashboard (ADR-0009). The assets hold
no data and need no token; the page uses an admin token for the API.

## Time format

UTC ISO 8601 with second precision and `Z`: `2026-11-24T10:00:00Z`.
