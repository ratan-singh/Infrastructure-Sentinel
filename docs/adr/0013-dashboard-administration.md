# ADR-0013: Dashboard hardening and administration

- Status: Accepted (S5, 2026-11-25).

## Context

Phase 5 gate: "user can configure and debug the MVP without shell-only steps except documented install/deploy tasks".
After S4, adding hosts (and their agent tokens), checks, notification channels and API tokens, backups and restores,
and reading settings or the audit trail all needed the CLI. The requirements also ask for loading / error / empty
states, an authenticated UI and a responsive layout.

## Decision

**Admin write API** (admin scope only; bodies validated with unknown fields refused; every change audited by the
repositories; error messages say what is wrong):

| Area | Endpoints |
|---|---|
| Hosts | `POST /api/v1/hosts` (returns the agent token once, with the install command), `POST /{id}/rotate-token`, `PATCH /{id}` `{"enabled"}`, `DELETE /{id}` |
| Checks | `POST /api/v1/checks`, `PATCH /{id}` `{"enabled"}`, `POST /{id}/run`, `DELETE /{id}` |
| Channels | `POST /api/v1/notifications/channels`, `PATCH /{id}`, `POST /{id}/test`, `DELETE /{id}` |
| Tokens | `GET /api/v1/tokens`, `POST /api/v1/tokens` (admin or device; returned once), `POST /{id}/revoke` |
| Readiness | `DELETE /api/v1/readiness/profiles/{name}` (create / replace / run since S4) |
| Admin | `GET /api/v1/auth/whoami`, `GET /api/v1/admin/settings`, `/storage`, `/audit`, `/backups`; `POST /api/v1/admin/backups`; `POST /api/v1/admin/backups/{name}/restore` with `{"confirm": name}` |

**What stays out of the API on purpose**: the check allowlist (`SENTINEL_CHECK_ALLOWLIST`) and every other setting
remain in the settings file, read-only in the dashboard. Adding a check over the API is safe because the server
enforces the allowlist when it is added and before every run (ADR-0010): an admin token can never point Sentinel at
an address the settings file does not list. Agent tokens are only managed through their host.

**Secrets from the dashboard** (a Telegram bot token, a webhook bearer token, Jenkins credentials) are written once
to `<data dir>/secrets/<kind>-<random>.secret` (directory 700, file 600) and referenced by path, exactly like a
hand-made credential file. They are never stored in the database, returned, logged or audited, and are deleted with
their channel or check. Over plain HTTP on the LAN they cross the network once, like the bearer tokens themselves
(D-S4); on loopback they do not.

**Backups and restore.** Backups are listed, made on demand, and pruned to the newest `SENTINEL_BACKUP_KEEP`
(default 30) by the hourly retention job. Restore is online and reversible: the backup is verified first (integrity
check, a Sentinel schema no newer than this code), the current database is backed up as `pre-restore`, the pages are
copied in through SQLite's backup API (never by replacing files under open connections), then pending migrations
bring an older backup forward. The dashboard requires typing the backup name; the API requires it in `confirm`.
Restoring also restores the token table, so a token created after the backup stops working (the UI says so).
CLI: `sentinel db backups`, `sentinel db restore NAME`; also `sentinel host remove NAME`.

**Dashboard structure.** Still no framework and no build step (ADR-0009), now split into ES modules served from a
fixed list (`ui.js` helpers and one `view-*.js` per page), with hash navigation: Overview, Incidents, Readiness,
Hosts, Services, Notifications, Admin. Each page loads its data with independent requests, so one failing request
shows an error in its own section instead of blanking the page; pages show loading, empty and error states. The
15 s auto-refresh never overwrites a form or editor the user is typing in, or a one-time token on screen. Secrets
shown once (agent and API tokens) have a copy button and a warning. Destructive actions confirm (removing a host
needs its name typed; restore needs the backup name typed). The layout works on a phone (no horizontal page scroll;
navigation and wide tables scroll on their own).

**Verification.** Static tests check headers, the absence of HTML sinks in every module, page / script agreement,
that every API path the dashboard calls has a route and that every module import resolves
(`tests/test_dashboard.py`). `scripts/ui_smoke.sh` drives headless Chrome through every page and form against a
throwaway Sentinel on loopback and fails on any JavaScript exception, console error or missing content; with
`--read-only yes` the same driver checks a real deployment without changing anything.

## Consequences

- Install and deploy steps stay documented shell tasks (the LaunchAgent, the Node Agent installer, the board deploy
  tool, the settings file); everything else can be done from the dashboard.
- The admin token is powerful: it can add checks within the allowlist, add channels, issue tokens and restore
  backups. It stays loopback-or-LAN only (D-S4) and every action is in the audit trail.
