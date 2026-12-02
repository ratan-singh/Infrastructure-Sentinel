# ADR-0014: The ESP-Mosaico console (S6)

- Status: Accepted (S6, 2026-11-25). Builds on
  ADR-0007 (launch from the app launcher, polling, LIVE / STALE). The layout and navigation are superseded by
  ADR-0017 (console v2); the rules here (actions, staleness, proof by simulation) still hold.

## Context

The planned console screens: status overview, systems list, host and Jenkins detail, incidents and incident
detail with acknowledgement, readiness with its breakdown, settings / connection; live updates with a visible
connection / stale state; critical state apparent during navigation; confirmation for consequential controls;
designed for the 480x480 touch screen and only for capabilities the firmware really has. The board is a console,
never the source of truth, and the screen cannot be captured remotely, so behaviour has to be proven another way.

## Decision

**Screens** (one LVGL screen; a fixed header and a scrollable body rebuilt per screen, a pattern other apps
already run on this board):

| Screen | Content | Actions |
|---|---|---|
| Home | Sentinel service state (large), lab counts, shortcuts | Incidents, Systems, Readiness (first verdict), Settings, Refresh |
| Systems | Hosts and services, worst first, one line each | open one |
| System | State and up to 18 facts (host metrics with 1 h average / max; service result, latency, pass rate; Jenkins executors, queue, jobs) | - |
| Incidents | Open first, then recent; severity, duration, acknowledged or not | open one |
| Incident | Title, summary, severity, status, evidence, timeline | **Hold to acknowledge** (live only) |
| Readiness | Profiles with verdicts | open one |
| Profile | Verdict and each requirement (state, observation, fix) | **Hold to re-check now** (live only) |
| Settings | Server, version, poll / stale periods, connection, last problem | Close the app |

**Always visible**: the back button, the screen title, LIVE / STALE / NO DATA at the top right, and a status strip
under the title on every screen. It turns red with "N CRITICAL, not acknowledged" while a critical incident is open
and unacknowledged (tap: Incidents), says STALE with the age when the data is not live, else shows the lab counts.

**Stale data** stays visible but grey and labelled ("Not live: shown as of ...", "Last known state - not live"); a
state is coloured only while live. Actions are offered only while the screen's own data and the summary are live.

**Actions** (the only things a device token can change, both non-destructive and audited as `device:<token name>`):
acknowledging an incident and re-checking a readiness profile (runs the profile's allowlisted checks, then
evaluates). Both are long presses ("Hold to ..."), so an accidental tap does nothing; at most 6 per minute per
device. The screen is not rebuilt under a finger that is holding a button. Everything else (removing, configuring)
stays on the dashboard.

**Data** comes from small `device`-scope endpoints whose text is written by the server, in ASCII, bounded and
trimmed to fit the board's 16 KB read buffer: `GET /api/v1/device/systems`, `/systems/{kind}/{id}`, `/incidents`,
`/incidents/{id}`, `/readiness`; `POST /api/v1/device/incidents/{id}/ack`, `/readiness/{name}/run`; plus the S0
summary (which gained `readiness`). One network job at a time (`sentinel_net`): a queued action first, then the
summary when due, then the current screen's data when due; every poll period while the screen is open.

**Proof without seeing the screen**: the app's real `main.lua` and `net.lua` run under Lua 5.4 (lupa, from the local
uv cache, not a project dependency) with the board's modules mocked and HTTP answered by the real API on a temporary
database (`tests/test_board_runtime.py`, a step of `scripts/check.sh`). The test taps through every screen via the
handlers the app registers, acknowledges and re-checks, goes stale, and closes the app. This supersedes the
static-only verification of ADR-0007 (D0P-1) now that an offline Lua runtime is available. The static checks remain
(allowed APIs, ASCII, job names, no token in job arguments). Only LVGL calls other apps already run on this firmware
are used, plus a 16 px font.

**Alerts while another app is in front** (D-S7): not on the board. The console shows incidents while it is open;
the always-on path is the remote channel (Telegram, S3).

## Consequences

- Board taps are proven in simulation; the look on the real screen and the touch behaviour still need a person
  at the board (no remote capture exists).
- A device token can now acknowledge incidents and trigger read-only re-checks. It lives in the board's
  `config.json`; anyone with the board can do those two things, which the audit trail records.
