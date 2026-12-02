# Running the Sentinel core on a Linux server

The production core runs as a systemd **user** service of an ordinary account (in these examples `sentinel` on the
server `192.0.2.10`): no root is needed to install, update or restart it, and Docker is not used. It was built and
tested on Ubuntu 22.04. Everything lives in that account:

| What | Where |
|---|---|
| Releases (one per commit) | `~/infra-sentinel/releases/<version>-<commit>/` (`core/`, `deploy/linux/`), 3 kept |
| The release in use | `~/infra-sentinel/current` (symlink) |
| Settings and secrets (mode 600, folder 700) | `~/.config/infra-sentinel/`: `sentinel.env`, and for example `openai.key`, `telegram.token` |
| Database, backups | `~/.local/share/infra-sentinel/` (mode 700) |
| Service | `~/.config/systemd/user/infra-sentinel.service` |
| CLI with these settings | `~/infra-sentinel/bin/sentinel <command>` |
| Python 3.12 and uv | uv 0.12.11 in `~/.local/bin`, Python downloaded by uv for this user |

## Prepare the server (once)

1. Create the account (for example `sudo adduser sentinel`) and let your SSH key log in as it. `push_release.sh` uses
   `$SENTINEL_SSH_KEY`, by default `~/.ssh/sentinel_ed25519`.
2. Make sure `curl` is installed: the installer downloads uv 0.12.11 for this account, and uv downloads Python 3.12.
3. As `sentinel`, write `~/.config/infra-sentinel/sentinel.env` (see below; the installer sets folder 700, file 600).
4. To start Sentinel at boot without anyone logged in, an administrator enables lingering once:
   `sudo loginctl enable-linger sentinel` (the installer tries without sudo and says if this is still needed).

## Deploy or update

From a checkout of this repository, after committing:

```
deploy/linux/push_release.sh sentinel@192.0.2.10
```

A release is a commit: uncommitted changes are refused. The script copies the commit's `core/` and `deploy/linux/`
over SSH and runs `install_core.sh` there, which builds the environment from the lockfile, checks the settings,
stops the service, migrates the database (with a backup), switches `current`, starts the service and waits for the
new version to answer; if it does not, it switches back to the previous release. Pushing the same commit again only
re-runs the installer.

Without SSH from another machine, put a release (for example `git archive --prefix=<name>/ HEAD core deploy/linux`,
extracted) under `~/infra-sentinel/releases/<name>/` on the server and run, as `sentinel`:
`~/infra-sentinel/releases/<name>/deploy/linux/install_core.sh --release ~/infra-sentinel/releases/<name>`.

Then create the first admin token and open the dashboard at `http://192.0.2.10:8710/dashboard/`:

```
~/infra-sentinel/bin/sentinel token create --name dashboard --scope admin
```

## Day to day (on the server, as `sentinel`)

```
systemctl --user status infra-sentinel
journalctl --user -u infra-sentinel -f
~/infra-sentinel/bin/sentinel notify list
~/infra-sentinel/bin/sentinel db backup
```

Rollback by hand: `ln -sfn ~/infra-sentinel/releases/<older> ~/infra-sentinel/current && systemctl --user restart
infra-sentinel`. A release that added a migration leaves the database at the newer schema; restore its `pre-NNNN`
backup with `sentinel db restore` if the older release refuses it.

## `sentinel.env`

An example (all settings and their defaults: `.env.example` at the repository root). Keep comments on their own
lines: the installer reads `SENTINEL_HOST` and `SENTINEL_PORT` from this file to check that the new release answers.

```
SENTINEL_ENVIRONMENT=production
SENTINEL_DATA_DIR=/home/sentinel/.local/share/infra-sentinel
# The server's address on the network it monitors (an IP literal). Plain HTTP on a LAN: see ADR-0004.
SENTINEL_HOST=192.0.2.10
SENTINEL_ALLOW_LAN=true
SENTINEL_PORT=8710
# What service checks may reach: addresses, CIDR ranges or exact host names.
SENTINEL_CHECK_ALLOWLIST=127.0.0.1,::1,192.0.2.0/24
# Optional: AI diagnostics and spoken alerts on the board (ADR-0015, ADR-0021).
SENTINEL_AI_ENABLED=true
SENTINEL_AI_KEY_FILE=/home/sentinel/.config/infra-sentinel/openai.key
```

## Moving a core to another host

1. Push a release to the new host (it starts with an empty database: nothing to check or send).
2. Stop the old core, write a consistent copy (`sentinel db backup`), stop the new service, copy the backup to the
   new data folder as `sentinel.sqlite3` (mode 600). Tokens, history, incidents, checks and channels come with it.
3. Point channels at their credential files on the new host: `sentinel notify set-credential <channel>
   --credential-file <path>`; then `sentinel notify test <channel>`.
4. Checks that only make sense where the old core ran (loopback targets) are re-created or disabled.
5. Start the service; redeploy the board app with `--server-url http://<new address>:8710`; on each agent host run
   `sudo ./install.sh --move-core http://<new address>:8710` (keeps the token and settings; queued reports follow).
6. Stop the old core's service for good (a macOS development LaunchAgent: `deploy/launchd/install_core_agent.sh
   --uninstall`; a Linux user service: `systemctl --user disable --now infra-sentinel`). Its database stays where it
   was, as an archive.
