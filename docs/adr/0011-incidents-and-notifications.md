# ADR-0011: Incidents and notifications

- Status: Accepted (S3, 2026-11-24).

## Context

S1 and S2 give every host and service check an instantaneous state. Turning that into something a person acts on
needs incidents and notifications: a persistent condition must produce exactly one incident and a
bounded number of messages, flapping must not storm, recovery must be confirmed, and everything must survive a
restart and work with no AI.

## Decision

**Incident per resource.** The dedupe key is the resource (`host:<id>` or `check:<id>`), and a partial unique index
guarantees at most one ACTIVE incident per key in the database itself. A host's several reasons (disk, CPU, ...) are
evidence on its one incident, not separate incidents.

**Rules** (`domain/incidents.py`, pure; windows in `SENTINEL_INCIDENT_*`):

| Rule | Default |
|---|---|
| Open CRITICAL: the resource has been CRITICAL/OFFLINE continuously | 60 s |
| Open WARNING: the resource has been DEGRADED (or worse) continuously | 300 s |
| Open WARNING "no current data": the resource has been UNKNOWN continuously | 600 s |
| Escalate WARNING → CRITICAL: critical continuously | 60 s |
| Resolve: HEALTHY continuously (time hysteresis) | 120 s |
| Reopen the same incident instead of a new one, if the condition returns within | 900 s |

Windows are spanned by evidence: they are measured between the times of observations (check results, agent
samples), not by how long a state stays unchanged between them. A check that failed once holds its CRITICAL state
until its next run; that is one observation, so it never opens an incident by itself: with a 60 s check interval,
a CRITICAL incident needs two consecutive failures 60 s apart (found in production on day one: a single failed board
ping, held for its 60 s interval, met a wall-clock window). Missing data (UNKNOWN, OFFLINE) is measured by the clock.
UNKNOWN never resolves an incident and never confirms one: opening and escalating need current evidence. Severity
never drops while an incident is open (it records the worst). Rule tracking is stored, so windows continue across a
restart. Resources that are disabled or removed have their incidents resolved ("monitoring stopped").

**Observer gate** (Sentinel's own vantage point; added on day two). The first production night, the core's host (then
a development laptop) left the lab network in the evening and every lab target failed for hours while only a loopback
check passed: five CRITICAL incidents that were really one fact, "Sentinel cannot see the lab", and would have meant
five alerts plus hourly reminders on the phone. Rule: a failing *remote* resource (any host; any check whose target is
not loopback) may open, reopen or escalate an incident only if another remote resource answered at or after its
trouble began, which proves Sentinel itself could reach the network. While nothing remote answers, nothing is blamed;
instead the vantage point becomes a resource of its own (`sentinel:network`, kind `sentinel`) that is DEGRADED when
none of the remote resources that ever answered is answering and one is failing, giving one WARNING incident "Sentinel
cannot reach any monitored target" (Sentinel's network or the whole lab network is down). Once anything answers again,
the vantage incident resolves and a target that really died meanwhile is blamed, with `started_at` at its first
failure. Resources that never answered carry no information and are left out; with fewer than two that ever answered,
each is judged alone. Migration 0005 widens `incidents.resource_kind` to allow `sentinel`.

**Value hysteresis** for host thresholds: a crossed level clears only below the threshold minus a margin (5 points;
3 °C for temperature), so a value hovering at a limit does not flap.

**Acknowledgement** is a flag on an active incident (who, when, optional note), set from the dashboard, the API
(`POST /api/v1/incidents/{id}/ack`) or the CLI, audited, and cleared if the incident reopens. It stops reminders.

**Notifications.** The in-app channel is the incident list (dashboard, board). Remote channels are pluggable senders
behind one interface; S3 ships `webhook` (JSON with a `text` field, optional bearer token) and `telegram` (Bot API;
the token lives in a mode-600 file and is masked out of every error). Policy:

- routing by severity (`--min-severity warning|critical` per channel);
- quiet hours (`SENTINEL_NOTIFY_QUIET_HOURS`, local time) *defer* WARNING news to the end of the window; CRITICAL
  is never deferred;
- cooldown (`SENTINEL_NOTIFY_COOLDOWN_S`, 900 s) defers a "reopened" message until that long after the last message
  about the incident to that channel;
- relevance is re-checked when a message is due, against the incident as it is then: news that is out of date is
  SUPERSEDED, never sent (an "opened" for an incident already resolved, a "resolved" for a channel never told it was
  open, a duplicate, a reminder for an acknowledged incident). The text is written at send time;
- reminders (`SENTINEL_NOTIFY_REMIND_EVERY_S`, 3600 s; at most 6) for unacknowledged CRITICAL incidents — the
  escalation path;
- bounded retries (30 s, 2 min, 10 min, 30 min, then FAILED) and a bounded queue (beyond 200 pending, the oldest are
  DROPPED). Sends run on a 2-thread pool with a 10 s timeout and never block the scheduler.

Delivery history is kept per message (status, attempts, error, reason) and per channel (last success / failure). The
self-health component `notifications` is DEGRADED when a channel's last attempt failed, a message exhausted its
retries in the last 24 h, or messages are overdue: notification failure is visible.

**Network boundary.** `notify/http.py` joins the check runners as the only modules allowed to open connections
(`tests/test_boundaries.py`). Unlike checks it honours the system proxy (remote services are on the internet), except
for loopback and private addresses. Channel targets are explicit administrator configuration.

## Consequences

- One persistent problem gives one incident and, at most, an opened / resolved pair per cooldown period plus capped
  reminders; flapping is absorbed by the windows and the reopen rule.
- Detection is deliberately not instant: a dead service is reported after ~1 minute (plus the check interval).
  Windows are configuration, not code.
- The remote channel is built and tested against mocks; it goes live once a Telegram bot token and chat id or a
  webhook URL is configured (decision D-S9). Board-side acknowledgement comes with the console work (S6).
