# ADR-0018: Trends, forecasts, correlation, investigations and fix proposals (S8)

- Status: Accepted (2026-11-25; roadmap Phase 8). **Executing fixes is not built**: it stays decision D-S13, open.

## Context

Phase 8 asks for four things: baselines, trends and forecasts of disk and resource pressure; incident correlation
across systems and dependencies; multi-step read-only investigations; and allowlisted remediation proposals with an
approval UI, audit and post-action verification, "only after explicit approval". Its gate is a safety review,
dry-run tests, an audit trail, action scopes and a rollback / recovery plan.

Two facts shape the design. Raw agent samples are kept 7 days by default, too short for a trend, and one sample every
30 s is too much to fit lines on. And the agent is deliberately read-only (ADR-0005): Sentinel has no way to change a
host, and the product rules forbid AI-driven restarts, kills, deletions, reboots or network changes.

## Decision

**Hourly rollups** (migration 0008). Every 10 minutes the scheduler rolls the completed hours of each host's samples
and each check's results into `host_rollups` (per hour: CPU, memory and temperature average and peak, load, swap,
each filesystem's use and inodes at the end of the hour, network and disk throughput) and `check_rollups` (runs,
answers, latency average, p95 and maximum). The last 3 hours are rolled again each time, so samples an agent queued
during an outage still count. Rollups are kept `SENTINEL_TREND_RETENTION_DAYS` (180), long after the raw data.

**Baselines.** "Usual" is the 10th to 90th percentile of the last 7 days of hourly averages (CPU, memory,
temperature; check latency), shown beside the current range on the host and service pages, given to the AI as
evidence, and used by investigations to call a latency unusual (more than twice the usual median and 50 ms above it).

**Forecasts.** For each disk (space and inodes), memory and swap, a least-squares line over the last
`SENTINEL_FORECAST_WINDOW_DAYS` (14) of hourly values gives the time to the resource's warning level, its critical
level and 100 %. A forecast is trusted only with at least 36 hours of points over 2 days, a fit r² of 0.5 or better
and a rise of at least 0.05 points a day; otherwise it is "learning" (not enough data) or "steady". Levels:

| Level | When | Effect |
|---|---|---|
| `warn` | the critical level is reached within `SENTINEL_FORECAST_WARN_DAYS` (7) | a **WARNING incident** "pi: disk / heading for 95% in ~4.5 d", through the normal incident rules (sustained window, notifications, acknowledgement) |
| `watch` | a level is reached within `SENTINEL_FORECAST_WATCH_DAYS` (30) | shown on the overview, host page and AI evidence; no incident |
| `ok` | otherwise | shown as steady |

A warning is kept until the forecast moves beyond 1.5 times the warning horizon (hysteresis), so a noisy fit does not
open and close incidents. A resource already past its critical level is the host rules' business (they alert on it
now); its forecast says "critical now" and opens nothing. The incident resolves with "the forecast no longer reaches
the critical level soon". Forecasts of a disabled host are dropped; a new host has none until 2 days of data exist.
A fault in rollups or forecasts is logged and shown by the self-check (scheduler DEGRADED, "trends and forecasts
failed"); checks, incidents and notifications carry on, and open forecast incidents are left as they are.

**Correlation** (`correlation.py`): deterministic rules over the open incidents, strongest first:

1. Network: while Sentinel cannot reach any remote target (`sentinel:network`), every incident about something
   reached over the network is probably that.
2. Dependency: a service check linked to a host (new: `PATCH /api/v1/checks/{id}` with `{"host": "<name>"}`, the
   "Runs on" control on the service page; audited as `check.linked` / `check.unlinked`) is probably failing because of
   its host when the host has an open incident or is OFFLINE.
3. Same host: a forecast and the host's own incident.
4. Time: incidents that began within 3 minutes of each other and are not related otherwise.

The result is a **probable cause** and related incidents, shown on the incident page, in the board's incident lines,
in notification messages ("Likely cause: ...") and in the AI's evidence. Correlation never suppresses an incident or a
notification: a wrong guess costs a misleading hint, never a missed alert.

**Investigations** (`investigate.py`, `POST /api/v1/investigations`, the Investigate button on incident, host and
service pages): fixed, read-only steps, each recorded with a status and a finding, and a conclusion drawn by rules.

| Subject | Steps |
|---|---|
| Service check | run the check now (recorded like "Run now"); ping its host and connect to its port; resolve its name; the linked host's state; latency against the usual; whether other remote targets answer; changes in the last 2 hours |
| Host | its state and reasons; re-run up to 3 linked checks; its forecasts; recent changes |
| Sentinel's network | re-run up to 3 remote checks |

The conclusion tells apart, for example, "nothing on the network answers: Sentinel's own network", "the host is
offline", "the host does not answer at all", "the host is up but nothing listens on the port" and "the agent is silent
but the host answers". Probes go through the check runners and only toward addresses on `SENTINEL_CHECK_ALLOWLIST`; an
address off the list is reported as "not tried", never probed. Nothing runs on any host. Each run is stored (90 days),
audited (`investigation.run`), limited to 6 a minute per token, and shown on the subject's pages.

**Fix proposals** (`remediation.py`): for each kind of problem in an incident's evidence (a stopped container or
service, a missing process or serial device, a read-only or filling filesystem, memory, CPU, temperature or power,
clock, kernel trouble, a silent agent, a failing check, Sentinel's own network), what a person can check and do, as
steps that say **where** they run (the host, the Sentinel computer, in person), with the **command** to copy, read-only
steps first, and steps that change something marked "changes the host". Names taken from the lab are reduced to safe
characters before they go into a command. They are shown on the incident page (with Copy buttons), as the first fix
on the board, and Sentinel never runs them.

### What is not built, and why: executing fixes (D-S13)

The roadmap allows state-changing actions "only after explicit approval", with an approval UI, scopes, audit,
post-action verification and a rollback plan. Building it would give Sentinel a way to change lab hosts: either the
agent would execute commands (it is read-only by design, ADR-0005, and runs as an unprivileged user) or the core would
hold SSH or sudo credentials for the lab. Both widen what a stolen token or a bug can do, and neither is needed to know
what to do: the proposals already say it. So S8 stops at proposals. If execution is wanted, D-S13 records the
minimum design to approve first: a fixed allowlist of actions per host (for example "restart container X"), never
free-form commands; an action-scoped token separate from admin; a typed confirmation per run; a dry run showing the
exact effect; an audit entry before and after; automatic re-check (post-action verification) with the incident
timeline showing the result; and a stated rollback for each action.

### The gate

- Safety review: investigations make only the probes checks already make, through the same runners and allowlist
  (tests prove an off-list target is never probed); correlation and forecasts only read Sentinel's database; proposals
  are text; `tests/test_boundaries.py` still holds (only the check runners open connections).
- Dry-run tests: every investigation path runs in tests against fake probes; forecasts and correlation are tested on
  fixed data; proposals are tested for content and for unsafe characters.
- Audit trail: `investigation.run`, `check.linked`, `check.unlinked`; forecast incidents have the normal timeline.
- Action scopes: all S8 endpoints need an admin token; the board (device token) only reads.
- Rollback: migration 0008 only adds tables (a backup is taken before migrating); forecasts can be stopped by
  disabling a host; nothing S8 does changes a host, so there is nothing on a host to roll back.

## Consequences

- Forecasts need 2 days of data: new hosts show "learning" first.
- A forecast WARNING incident is notified like any other, at most once per incident with the usual cooldown.
- Linking service checks to their hosts makes correlation and investigations much more useful; it is a one-time
  setting per check.
- The dashboard gained 7 and 30 day ranges (hourly), the usual range, forecasts on the overview and host pages, the
  probable cause, related incidents, suggested fixes and investigations. The board shows the probable cause, the
  first fix and the latest investigation in an incident's lines.
