# Infrastructure Sentinel

Self-hosted infrastructure monitoring and readiness for a small lab: Linux and macOS hosts, network services,
Jenkins and test benches, with a web dashboard, incidents and notifications, and an ESP-Mosaico board as a desk
console that shows the state of everything at a glance and speaks critical alerts.

Monitoring, incidents and readiness are **deterministic** and work with no AI at all. Missing, stale or untrustworthy
evidence is shown as UNKNOWN, never as healthy or ready. An optional AI provider (OpenAI or a compatible endpoint) can
explain an incident or a readiness verdict from minimal, redacted evidence, and voices the board's alerts; it never
changes a state, an incident or a verdict.

## What it does

- **Host monitoring.** A small, read-only Node Agent (`agent/`, one Python file, no dependencies) pushes metrics from
  Linux (Python 3.9+) and macOS (12+) hosts: CPU, memory, swap, disks and inodes, temperature, load, network and disk
  throughput, top processes, systemd or launchd services, Docker containers, serial and USB devices, clock sync and
  kernel trouble. Sentinel detects offline, recovered and rebooted hosts and judges thresholds with explained reasons.
- **Service checks.** HTTP(S), TCP, DNS, ping and a Jenkins connector, each on its own interval, only against an
  allowlist of targets you define.
- **Incidents and notifications.** A problem that lasts opens one incident (sustained windows, recovery hysteresis,
  reopen instead of duplicate), with evidence, a timeline and acknowledgement. Notifications go to Telegram, a
  webhook (Slack, Mattermost, ...) or the board, with severity routing, quiet hours, cooldown, reminders and retries.
- **Readiness.** Profiles answer "is this environment ready to run a test?" from fresh evidence, with every
  requirement explained (observed, expected, why, how to fix); runs are stored and compared, on demand or on a
  schedule. Example: `profiles/example-test-bench.json`.
- **Trends and investigations.** Hourly rollups kept for 180 days, straight-line forecasts of disk, inodes, memory
  and swap (a WARNING incident before a critical level is reached), incident correlation (probable cause), read-only
  investigations and suggested fixes as commands to copy. Sentinel never runs a fix itself.
- **Web dashboard** (`/dashboard/`, no build step): overview, hosts with live gauges and history charts, services,
  incidents, readiness, notifications, AI diagnostics and every administration task (hosts and agent tokens, checks,
  channels, profiles, API tokens, backups and restore, settings, storage, audit trail, self-health).
- **ESP-Mosaico board console** (`device/app/`, Lua, for the board's ESP-Claw / Mosaico Claw firmware, launched from
  the Mosaico Works app): a HUD of host and service rings, systems, incidents (hold to acknowledge), readiness (hold to
  re-check) and settings, always showing whether its data is LIVE or STALE. **Voice alerts are on by default**: with
  a `board` notification channel, the board chimes (and buzzes for critical incidents) and speaks the alert while the
  Sentinel app is open; switch it off or set the volume on the board's More tab.
- **Sentinel console IDEA** (`device/idea/`, C with ESP-GSP and LVGL, for any ESP-Mosaico board): the same console as a
  standalone board application instead of running inside Mosaico Claw: install it in Vibe Mode with IDEA code
  **200358** ([on mosaico.ai](https://mosaico.ai/en/community/axmUySVXVeQZ)). It pairs with a one-time code instead of a typed token and speaks critical
  alerts with a full-screen takeover.

## Components

| Path | What it is |
|---|---|
| `core/` | The core service: Python 3.12+, FastAPI, SQLite (versioned migrations, backups), the CLI `sentinel`, the dashboard |
| `agent/` | The Node Agent for Linux and macOS hosts, with install and uninstall scripts (`agent/README.md`) |
| `device/app/` | The ESP-Mosaico board app (Lua) and its fonts (`device/README.md`) |
| `device/idea/` | The Sentinel console IDEA: a native board application built with esp-mosaico-vibe (`device/idea/README.md`, release files in `device/idea/release/`) |
| `deploy/linux/` | Run the core on a Linux server as a systemd user service (`deploy/linux/README.md`) |
| `deploy/launchd/` | Run the core as a macOS LaunchAgent (development) |
| `deploy/device/` | Deploy the board app (`deploy_sentinel_app.py`, dry run by default) and a read-only serial console helper |
| `profiles/` | An example readiness profile |
| `docs/` | The HTTP API contract (`docs/api-v1.md`) and the architecture decision records (`docs/adr/`) |
| `.env.example` | Every setting, with its default |

## Quick start

### 1. Try it on any machine

Requires [uv](https://docs.astral.sh/uv/); everything installs into `core/.venv`.

```sh
git clone https://github.com/ratan-singh/Infrastructure-Sentinel.git
cd Infrastructure-Sentinel/core
uv sync
uv run sentinel check-config      # validate settings (the defaults need no settings file)
uv run sentinel db migrate        # creates data/sentinel.sqlite3 at the repository root
uv run sentinel token create --name dashboard --scope admin   # shown once: keep it
uv run sentinel serve             # http://127.0.0.1:8710 (loopback only)
```

Open `http://127.0.0.1:8710/dashboard/` and sign in with the admin token. `curl -s http://127.0.0.1:8710/api/v1/health`
answers without a token.

### 2. Install the server on a Linux box

The production setup is a systemd **user** service of an ordinary account (no root, no Docker); uv and Python 3.12
are installed for that account only. In short, with a `sentinel` account on `192.0.2.10`:

1. Write `~/.config/infra-sentinel/sentinel.env` on the server (mode 600), for example:

   ```
   SENTINEL_ENVIRONMENT=production
   SENTINEL_DATA_DIR=/home/sentinel/.local/share/infra-sentinel
   SENTINEL_HOST=192.0.2.10
   SENTINEL_ALLOW_LAN=true
   SENTINEL_CHECK_ALLOWLIST=127.0.0.1,::1,192.0.2.0/24
   ```

2. From a checkout of this repository: `deploy/linux/push_release.sh sentinel@192.0.2.10` (it ships the current
   commit over SSH, installs it, migrates the database with a backup, and switches back if the new version does not
   answer). Without SSH, run `deploy/linux/install_core.sh` on the server itself.
3. Create an admin token on the server: `~/infra-sentinel/bin/sentinel token create --name dashboard --scope admin`,
   then open `http://192.0.2.10:8710/dashboard/`.

Details, day-to-day commands, rollback and moving to another host: `deploy/linux/README.md`.

**Transport:** Sentinel speaks plain HTTP with bearer tokens. Run it only on a trusted, isolated LAN (or behind a
TLS-terminating reverse proxy you configure yourself) and never expose the port to the internet
(`docs/adr/0004-auth-and-lan-transport.md`).

### 3. Add hosts

Add the host on the server (or in the dashboard, which shows the install command), then install the agent on the
host with the token file:

```sh
sentinel host add --name build-host-1 --role "Build server" --token-file /tmp/build-host-1.token
# on build-host-1, from a copy of agent/:
sudo ./install.sh --core-url http://192.0.2.10:8710 --token-file ./build-host-1.token --mounts / --processes dockerd
```

macOS hosts use `install_macos.sh`. Options (Docker containers, systemd units, serial devices, ...): `agent/README.md`.

### 4. Add service checks

Targets must be on `SENTINEL_CHECK_ALLOWLIST` (addresses, CIDR ranges or exact host names; loopback only by default).

```sh
sentinel check add --name web --kind http --target http://192.0.2.35/health --interval 60
sentinel check add --name lab-switch --kind ping --target 192.0.2.1
sentinel check add --name ci --kind jenkins --target http://192.0.2.40:8080/ \
    --credential-file ~/.config/infra-sentinel/jenkins.cred
```

Readiness profiles combine checks and host limits: adapt `profiles/example-test-bench.json` and load it with
`sentinel readiness add --file profiles/example-test-bench.json`.

### 5. Get notified

```sh
sentinel notify add --name phone --kind telegram --chat-id <chat-id> \
    --credential-file ~/.config/infra-sentinel/telegram.token
sentinel notify add --name team --kind webhook --url https://chat.example.com/hooks/<id>
sentinel notify add --name board --kind board        # spoken alerts on the board (add --chime-only for no speech)
sentinel notify test phone
```

Credential files hold one secret and must be mode 600: for Telegram the bot token (`<telegram-bot-token>`), for a
webhook an optional bearer token, for Jenkins `<user>:<api-token>`. Checks and channels can also be added in the
dashboard, which stores the secret in its own mode-600 file.

### 6. Set up a board

There are two board consoles; both use the same device API.

**The Sentinel console IDEA** (`device/idea/`) is a board application of its own. Install it in the board's Vibe Mode
(Add Idea, code **200358**; see [its mosaico.ai page](https://mosaico.ai/en/community/axmUySVXVeQZ)), or build it yourself (below). Then pair it, without
typing a token:

1. Create a pairing code: dashboard Admin > Boards > Pair a board, or `sentinel device pair-code --name my-board`.
   It is shown once, works once and expires after 10 minutes.
2. In Vibe Mode > Settings > Shared Info add `sentinel_server` = `http://<server address>:8710` and
   `sentinel_code` = the code. Wi-Fi comes from Vibe Mode's own Wi-Fi setting.
3. Run the IDEA. It exchanges the code for its own device token (kept in the IDEA's private storage, never in Shared
   Info, which every IDEA can read) and shows Home. To pair again, set a new `sentinel_code`.

To build it, put `device/idea/` in a checkout of https://github.com/esp-mosaico/esp-mosaico-vibe as
`projects/sentinel_console` and follow `device/idea/README.md` (ESP-IDF pinned by that workspace; the firmware bundle is
`idf.py -C projects/sentinel_console -DESP_IRIS_PYTHON=<python with the ESP-Iris tools> system-update-bundle`).

**The Lua board app** (`device/app/`) runs inside the ESP-Claw (Mosaico Claw) firmware. It needs a device token and
the server's LAN address; the deploy tool writes both into the app's `config.json` on the board and installs only
Sentinel's own files under `/apps/sentinel/`:

```sh
sentinel token create --name lab-board --scope device --token-file ~/.config/sentinel/device.token
python3 deploy/device/deploy_sentinel_app.py --dry-run --token-file ~/.config/sentinel/device.token
uv run --with pyserial python deploy/device/deploy_sentinel_app.py --execute \
    --token-file ~/.config/sentinel/device.token --server-url http://192.0.2.10:8710
```

The board's USB serial console is found automatically (or pass `--serial-port`). Then open **Sentinel** from the
board's Works app. For spoken alerts add a `board` channel (step 5) and enable the AI provider
(`SENTINEL_AI_ENABLED=true` and `SENTINEL_AI_KEY_FILE` pointing at a mode-600 file holding `<your-openai-api-key>`);
without it the board chimes and shows the alert text. Board consoles that support pairing can instead use a one-time
code: `sentinel device pair-code --name lab-board` (ADR-0023). More: `device/README.md`.

## Commands

| Command | What it does |
|---|---|
| `sentinel check-config` | Validate settings and print them (secret values masked). Exit 2 on any problem. |
| `sentinel serve [--migrate]` | Run the API. Refuses to start if the schema is missing, pending or untrusted; `--migrate` applies pending migrations (with backup) first. |
| `sentinel db migrate` | Create the database or apply pending migrations. Backs up an existing database first. |
| `sentinel db status` | Schema version and pending migrations. Never creates the database. |
| `sentinel db backup` | Write a consistent copy to `<data dir>/backups/` (safe while the service runs); keeps the newest `SENTINEL_BACKUP_KEEP`. |
| `sentinel db backups` / `restore NAME` | List backups; restore one (safe while running: verified first, the current database backed up as `pre-restore`, migrated forward). |
| `sentinel token create --name N --scope admin\|device [--token-file PATH]` | Create an API token. **Shown once**, or with `--token-file` written to a new mode-600 file and not shown; only its SHA-256 is stored. |
| `sentinel token list [--all]` | Token ids, scopes, status, last use. Never token values. |
| `sentinel token revoke TOKEN_ID` | Revoke immediately. |
| `sentinel device pair-code --name N [--ttl-min M]` | A one-time code that pairs a board console that supports pairing (ADR-0023). **Shown once** as `XXXX-XXXX`, with the two settings to make on the board (`sentinel_server`, `sentinel_code`); works once, for 10 minutes by default (1-60); only its SHA-256 is stored. The board exchanges it for its own device token, named N. |
| `sentinel host add --name N [--role R] [--token-file PATH]` | Add a monitored host and issue its agent token (bound to that host). |
| `sentinel host list` | Hosts, state, last report. |
| `sentinel host rotate-token N [--token-file PATH]` | Revoke the host's agent token and issue a new one. |
| `sentinel host disable N` / `enable N` | Stop / resume monitoring a host (a disabled host cannot report). |
| `sentinel host rename N NEW` / `set-role N ROLE` | Rename a host (agent, token and history stay; readiness profiles follow) or change its role; also "Edit" on the host's dashboard page. |
| `sentinel host remove N` | Delete a host with its samples and events; its agent token is revoked. |
| `sentinel check add --name N --kind K --target T [options]` | Add a service check. The target's host must be on `SENTINEL_CHECK_ALLOWLIST`. Kinds and targets: `http` URL, `tcp` host:port, `dns` name, `ping` host, `jenkins` URL. Options: `--interval` (default 60 s), `--timeout` (10 s), `--expect-status`, `--contains`, `--latency-warn-ms`, `--expect-address`, `--count`, `--jobs`, `--credential-file`, `--queue-warn`, `--max-success-age-h`, `--long-build-min`, `--host`, `--capture FIELD` (http: record a JSON field for readiness). |
| `sentinel check list` | Checks, state, last run and last result. |
| `sentinel check run N` | Run a check now and record the result. Exit 0 only on PASS. |
| `sentinel check disable N` / `enable N` | Stop / resume a check (its state becomes UNKNOWN until it runs again). |
| `sentinel check remove N` | Delete a check with its results and events (audited). To change a check, remove it and add it again. |
| `sentinel incident list [--all]` / `show ID` | Open (or all) incidents; one incident with its timeline and deliveries. |
| `sentinel incident ack ID [--note TEXT]` | Acknowledge an open incident (stops reminders; audited). |
| `sentinel notify add --name N --kind telegram --chat-id ID --credential-file F` | Add a Telegram channel (the file, mode 600, holds the bot token). `--kind webhook --url URL [--credential-file F]` for a webhook (optional bearer token). `--min-severity critical` sends only critical incidents. `--kind board [--chime-only]` speaks them on the Mosaico board (ADR-0021). |
| `sentinel notify list` / `test N` | Channels and their delivery status; send a test message now (exit 0 only if delivered; a board channel's test is queued for the board). |
| `sentinel notify disable N` / `enable N` / `remove N` | Pause, resume or delete a channel. |
| `sentinel notify set-credential N --credential-file F` | Point a channel at another credential file (for example after moving the core). |
| `sentinel readiness add --file F` / `update --file F` | Add or replace a readiness profile (JSON, validated). |
| `sentinel readiness run NAME [--refresh]` | Evaluate now (`--refresh`: re-run the referenced checks first). Exit 0 ready (with or without warnings), 1 not ready, 3 unknown. |
| `sentinel readiness list` / `show NAME [--run ID]` / `export NAME` / `remove NAME` | Profiles and verdicts; a run explained, with changes; the definition; delete. |

All commands accept `--env-file PATH`. Exit codes: 0 success, 1 operation failed, 2 configuration/usage problem.

## API

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /api/v1/health` | none | Liveness only |
| `GET /api/v1/status/self` | `admin` | Self-health: core, database, scheduler |
| `GET /api/v1/device/summary` | `device` | Compact ASCII summary for the Mosaico console |
| `POST /api/v1/device/pair` | none (a one-time code) | A board exchanges a pairing code for its device token (ADR-0023) |
| `POST/GET /api/v1/device/pair-codes`, `POST /api/v1/device/pair-codes/{id}/cancel` | `admin` | Create, list and cancel pairing codes |
| `POST /api/v1/agent/report` | `agent` | Node Agent reports |
| `GET /api/v1/hosts[/{id}[/metrics\|/events]]` | `admin` | Hosts, metrics history, events |
| `GET /api/v1/checks[/{id}]` | `admin` | Service checks, results, events |
| `GET /api/v1/incidents[/{id}]`, `POST /api/v1/incidents/{id}/ack` | `admin` | Incidents, timeline, acknowledgement |
| `GET /api/v1/notifications` | `admin` | Channels and delivery history |
| `GET/PUT /api/v1/readiness/profiles[/{name}]`, `POST .../{name}/run`, `GET /api/v1/readiness/runs/{id}` | `admin` | Readiness profiles and runs |
| Management: hosts, checks, channels, tokens, backups, settings, storage, audit | `admin` | See `docs/api-v1.md` (S5) |
| `GET /api/v1/ai/status`, `POST /api/v1/ai/incidents/{id}/explain`, `POST /api/v1/ai/ask`, ... | `admin` | AI diagnostics (S7, optional) |
| `GET /api/v1/hosts/{id}/trends`, `GET /api/v1/checks/{id}/trends`, `GET /api/v1/risks`, `POST/GET /api/v1/investigations` | `admin` | Trends, forecasts, investigations (S8) |

Send `Authorization: Bearer <token>`. Full contract: `docs/api-v1.md`.

## Configuration

Settings come from `SENTINEL_*` environment variables and a settings file: `--env-file`, else `SENTINEL_ENV_FILE`,
else (in a source checkout only) `.env` at the repository root. Start from `.env.example`. Unknown keys in the file are
rejected and error messages never echo values. `sentinel check-config` prints the settings in effect.

The implicit defaults (`.env` and the data directory `data/` at the repository root) exist only when running from a
source checkout. An installed package has no implicit paths: set `SENTINEL_DATA_DIR`, and name the settings file with
`SENTINEL_ENV_FILE` if you use one. With `SENTINEL_ENVIRONMENT=production`, `SENTINEL_DATA_DIR` must be set explicitly
and the settings file must be named explicitly, even in a checkout.

There are no secret settings: API tokens are created with `sentinel token create` / `sentinel host add` and stored
only as hashes; the AI key, Telegram bot token, webhook bearer token and Jenkins credentials live in mode-600 files
that you name.

## Security model and limits (read this)

- **Loopback by default.** The service listens on `127.0.0.1` only. A LAN address needs `SENTINEL_ALLOW_LAN=true`.
- **Plain HTTP on the LAN** (decision D-S4): anyone who can capture traffic on that network can read bearer tokens.
  Use an isolated network; never expose the port to the internet. The TLS path is in
  `docs/adr/0004-auth-and-lan-transport.md`.
- **Tokens** are random 256-bit values with scopes: `admin`, `device`, and `agent` (one per host, issued by
  `sentinel host add`); `read` is reserved. Only hashes are stored; revocation is immediate. Authentication failures
  are throttled (20 per minute per client), and each rejection is logged.
- **Pairing codes** (ADR-0023) are the one way to get a credential without a token: only an admin creates them; each
  is 40 random bits, stored as a SHA-256, works once within 1-60 minutes; at most 5 unused exist; a client gets 5
  attempts a minute and every failure counts towards the authentication lockout. Codes are never logged or audited.
- **The database** (mode 700/600) holds token hashes and the audit trail.
- **Checks only reach what you list.** `SENTINEL_CHECK_ALLOWLIST` is enforced when a check is added and before every
  run. HTTP checks never follow redirects or use a proxy. Only the check runners may open network connections or start
  a process (`ping`, fixed arguments, no shell); a test enforces it (ADR-0010).
- **Secrets stay in files.** Jenkins credentials, the Telegram bot token, webhook bearer tokens and the AI key are read
  from mode-600 files at use and masked out of every error; they never appear in the database, API, logs, audit trail
  or AI context. Every log field and audit value is redacted before it is written. Notification text contains resource
  names and observations: choose channels accordingly.
- **AI diagnostics** (off by default) send minimal evidence to the configured provider only when someone asks (and
  the text of board announcements, to turn it into speech): names, checked addresses and URLs (without user info or
  query), states, observations, metrics and times; never tokens, credentials, channel targets, the audit trail or
  settings. Calls are rate limited, capped per day and audited (ADR-0015).
- **The board** stores its device token in the app's `config.json`; the board's own file API has no authentication,
  so anyone on the same network can read it. Use a `device`-scoped token (it can read the console's views,
  acknowledge incidents, re-check readiness and fetch spoken alerts, never change configuration) and revoke it if the
  board leaves your network.

## Backup and restore

Backups: the dashboard (Admin, Back up now) or `sentinel db backup`, plus automatic ones before every schema
migration and every restore. The newest `SENTINEL_BACKUP_KEEP` (30) are kept; older ones are pruned hourly.

Restore: the dashboard (Admin, Backups, Restore, typing the backup name) or `sentinel db restore <name>`
(`sentinel db backups` lists them). It is safe while Sentinel runs: the backup is verified first (intact, a Sentinel
database no newer than this version), the current database is saved as a `pre-restore` backup (restore that to
undo), the data is copied in through SQLite, and an older backup is migrated forward. Tokens are restored too, so a
token created after the backup stops working.

Last resort, only if the database file itself is missing or unreadable: stop the service, then copy
`<data dir>/backups/<chosen backup>.sqlite3` to `<data dir>/sentinel.sqlite3`, `chmod 600` it, run
`sentinel db migrate` and start the service.

## Development

`core/scripts/check.sh` is the quality gate: `uv sync --locked`, `ruff check`, `ruff format --check`, `mypy --strict`
(core, deploy tools, and the agent as Python 3.10) and `pytest`, then the board app's runtime tests:
`tests/test_board_runtime.py` runs `main.lua` and `net.lua` under Lua 5.4 (lupa) with the board's modules mocked,
against the real API. ruff 0.16.6, mypy 2.3.1 and lupa 2.8 run as pinned standalone tools through `uvx`; the service's
own dependencies are pinned by `core/uv.lock`. The tests block every network connection and name lookup except
loopback (`core/tests/conftest.py`).

`core/scripts/ui_smoke.sh` checks the dashboard in a real browser: it starts a throwaway Sentinel on loopback and
drives headless Chrome through every page and form (needs Google Chrome and Node 22+).

Contributor notes: `CONTRIBUTING.md`. Design decisions: `docs/adr/`.

## Uninstall

From a checkout: `deploy/launchd/install_core_agent.sh --uninstall` (only if you installed the LaunchAgent), then
`rm -rf core/.venv data .env`. On a Linux server: `systemctl --user disable --now infra-sentinel` as the service
account, then remove `~/infra-sentinel`, `~/.config/infra-sentinel` and `~/.local/share/infra-sentinel`. Agents:
`sudo ./uninstall.sh` (or `uninstall_macos.sh`) on each host. The board app:
`deploy/device/deploy_sentinel_app.py --remove`.

## Known limitations

- Plain HTTP between agents, board, browser and core (see above).
- One core is a single point of failure: if it stops, nothing alerts about it, but the board shows STALE / NO DATA.
- The board shows incidents and speaks alerts only while its Sentinel app is open. Alerts reach a phone only once a
  remote channel (Telegram or a webhook) is configured.
- Incident detection is deliberately not instant: by default a failure must last 60 s (plus the check interval).
- If the core's host loses its network, Sentinel opens one WARNING incident ("Sentinel cannot reach any monitored
  target") instead of one per target.
- Service checks run from the core's machine and measure what it can reach. Ping latency includes process start-up
  (a few ms). DNS lookups have no timeout of their own; a hung lookup is abandoned by the runner (ADR-0010).
- Tooling pins are incomplete: `uvx` pins ruff and mypy exactly but not mypy's own dependencies, and the uv version is
  not pinned (developed with uv 0.12.11).
- An existing data folder or restored database with looser permissions is not tightened automatically.
- A read-only or locked database makes even valid tokens fail with 503, because authentication records last use.
- `GET /api/v1/health` is unauthenticated and reports the version.
- Redaction is a second line of defence: in `password=...`-style text, the value is masked only up to its first space,
  quote, comma, semicolon or `}`. Code must not pass secrets to logs or audit records in the first place.
- AI explanations can be wrong: only the listed facts are tied to evidence; summaries and hypotheses are the model's
  reading. They are labelled advisory everywhere and never feed states, incidents or verdicts.
- Forecasts are straight lines over the last 14 days: they need 2 days of data, and a sudden change shows up only once
  it lasts. Correlation is a hint from fixed rules, not proof; it never hides an incident.

## Licence

Infrastructure Sentinel is licensed under the [Apache License, Version 2.0](LICENSE). The board app's fonts
(Orbitron, Rajdhani) are under the SIL Open Font License 1.1; their licence texts are in `device/fonts/`. See
[NOTICE](NOTICE).

ESP-Mosaico, ESP-Claw, Mosaico Claw and Espressif are names of their respective owners, used here only to identify
the hardware and firmware this project works with.
