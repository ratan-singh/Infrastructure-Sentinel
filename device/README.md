# Sentinel board app (ESP-Mosaico)

The Sentinel console for the ESP-Mosaico board (factory ESP-Claw firmware): the state of the Sentinel service and the
lab at a glance, systems, incidents (with acknowledgement) and readiness (with re-check), always saying whether what
it shows is live or stale. Design: `../docs/adr/0014-mosaico-console.md` (builds on ADR-0007).

Status: v3.0.0 (2026-11-27, ADR-0022): the "Arc Reactor" HUD: ring segments per host and service,
arc gauges, segmented readiness rings, the instrument palette (quiet when normal, amber and red only for problems),
Orbitron and Rajdhani type, and a takeover screen while a critical alert is spoken. v2.0.0 (2026-11-25, ADR-0017) had
tabs, cards, tiles and bars in the style of the dashboard. v0.1.0 was the first
version deployed and verified on the hardware (D0); v0.2-0.4 added the lab summary, services and incidents to a
single screen; v1.0.0 (S6) was the multi-screen text console.

## Files

| File | Purpose |
|---|---|
| `app/launcher.json` | ESP-Claw app manifest: id `sentinel`, display name "Sentinel", entry `scripts/main.lua`, order 2, no icon |
| `app/scripts/main.lua` | Entry: state, polling, LIVE/STALE logic, actions, fonts, the top bar, strip, tabs and frame loop |
| `app/scripts/sentinel_base.lua` | Constants (palette, geometry, font roles) and pure helpers (parsing, wrapping, metrics) |
| `app/scripts/sentinel_widgets.lua` | Panels, chips, bars, sparklines, the HUD drawing (arcs, rings, gauges, icons) and in-place updates |
| `app/scripts/sentinel_home.lua` | Home: the HUD |
| `app/scripts/sentinel_lab.lua` | Systems, a host's and a service's page |
| `app/scripts/sentinel_ops.lua` | Alerts and an incident, Ready and a profile, More |
| `app/scripts/sentinel_voice.lua` | Spoken alerts: asks what to say, plays it with `voice.lua`, confirms (ADR-0021) |
| `app/scripts/sentinel_alert.lua` | The takeover screen while a critical alert is spoken (ADR-0022) |
| `app/scripts/voice.lua` | The audio job `sentinel_voice`: chime, buzz, stream the clip |
| `app/scripts/net.lua` | One request to Sentinel (GET, or POST for an action), run as async job `sentinel_net`; writes the result atomically to a file |
| `app/fonts/*.ttf` | Sentinel Display Bold (an ASCII subset of Orbitron Bold, renamed as the OFL requires), Rajdhani SemiBold and Bold (ASCII subsets); SIL OFL, licences in `fonts/` |

`config.json` (server address and device token) is **not** in the repository. The deploy tool generates it in memory
and uploads it to the board only.

## Screens

```
 [<]  SENTINEL                (* LIVE)       back, title and subtitle, connection pill (opens More)
 [ ! 1 CRITICAL, not acknowledged - tap ]    strip on every screen but Home (urgent first, else lab counts)
          BUILD-HOST-1 ___                 Home: the worst system called out at two o'clock
     .-------------------.  swap 99.4%       outer ring: a segment per host; inner ring: per service;
    /   SYSTEMS  17      \                   ticks and a turning accent arc; in the centre how many of the
    \ OF 18 HEALTHY      /                   systems are healthy and a chip for open incidents
     '---[1 CRITICAL - ACK]'
   HOSTS 6/7  SERVICES 11/11  READY 4/5      each opens its screen
 Updated 3 s ago - v3.0.0                    notices, progress, the last problem
 [HOME] [SYSTEMS] [ALERTS 1] [READY] [MORE]  icon tabs, a badge for open incidents
```

| Screen | Shows | Actions |
|---|---|---|
| Home | the HUD: ring segments per host and service, healthy count, open incidents, the worst system, voice, hosts / services / readiness | open any of them |
| Systems / System | hosts and services worst first; a host (arc gauges, why it is not healthy with clear lines, last hour, inventory and kernel, facts) or a service (status, latency, answered share with a strip of recent results, last hour, observed and expected) | open one |
| Alerts / Incident | open first, then resolved; the incident with a gauge of its metric and clear line, timeline, suggested check, the stored AI summary (advisory), evidence | **Hold to acknowledge** |
| Ready / Profile | a segmented ring per profile (a segment per requirement); each requirement with its state and fix | **Hold to re-check now** |
| More | voice alerts (on/off, volume 60/80/100, test), connection with a poll ring, server, version, last problem | Refresh now, Close the app |
| Takeover | while a critical alert is spoken and 45 s after: the subject, what was said, a waveform | **Hold to acknowledge**, Later |

`<` goes back one level; on Home it closes the app. Colours are the levels of Sentinel's own rules (the board never
judges); data that is not live stays on screen, grey and labelled; actions are offered only while live.
Acknowledging and re-checking are recorded in Sentinel's audit trail as `device:<token name>`; everything else is
done on the dashboard.

The board refuses a Lua script above a size it does not document (a 76 KB `main.lua` failed with "Lua script size
invalid"; 35.7 KB ran), so the app is split into modules that `main.lua` loads with `require` (the runtime adds the
script's folder to `package.path`). Keep every file at or under 32 KiB: the deploy tool refuses larger ones.

## Behaviour and board conventions

- **Launch:** from the Mosaico Works app. The script never assumes its job name (Works names it `work_167c332d`).
- **Polling:** `GET /api/v1/device/summary` with the device token, every `poll_after_s` from the reply (clamped to
  5-300 s; 15 s until the first reply), and the open screen's own endpoint as often. One request at a time; a
  queued action goes first. Refresh polls at once.
- **Staleness:** measured with `system.millis()` (monotonic uptime) since the last *successful* update; data is never
  treated as live for less than two poll intervals.
- **Network job:** `sentinel_net` (exclusive, replaced if hung). The token is read by the job from `config.json`; it is
  never passed in job arguments or printed.
- **Storage:** only under `/nand/cache/sentinel/`: the network and voice results, `voice.json` (voice settings) and
  `diag.json` (version, which font faces loaded, the last screen error; no secrets, no replies). Nothing else.
- **Exit:** Back stops `sentinel_net`, releases the display and ends the script, so the Mosaico home screen resumes.
- **Never:** router rules, board config, other apps' files, `/nand/works/`, any capability but `http_request` (and
  `system_control`, only to vibrate for a critical alert).
- **APIs:** board Lua calls already used by other apps on this firmware, plus documented ones:
  `system.millis()`, `storage.rename()`, `obj:set_size()` (bar fills), and the line widget for sparklines, only ever
  inside `pcall` (without it the history cards show their numbers alone).
- **Preview:** `BOARD_PREVIEW_DIR=/tmp/p uv run --with lupa==2.8 pytest tests/test_board_runtime.py` (in `core/`)
  writes each screen as HTML (`tests/board_preview.py`): the layout as the board draws it, with an approximate font.
  `core/tests/test_device_package.py` enforces this, the job and cache names, ASCII text and the API contract.

## Deploying

Use `../deploy/device/deploy_sentinel_app.py`. The default, `--dry-run`, validates the package and prints every
planned call; it needs only Python and uses no serial port or network. `--execute` deploys and `--remove` rolls back;
both talk to the board's console over USB and need pyserial. Create a device token on the Sentinel server
(`sentinel token create --name board --scope device --token-file <file>`), keep the file at mode 600 on the computer
the board is plugged into, and from the repository root run:

```sh
uv run --with pyserial python deploy/device/deploy_sentinel_app.py --execute --token-file <file>
```

The serial port is found automatically (Espressif USB-Serial/JTAG, `303a:1001`) or given with `--serial-port`; the
board's IP comes from its `wifi --status` unless `--board-ip` is given, and the server URL defaults to this computer's
address towards the board (right when Sentinel runs here; otherwise give
`--server-url http://<Sentinel address>:8710`). Only `/apps/sentinel/` on the board is written. Afterwards, open
Sentinel from the Mosaico Works app.

## Known limitations

- Verified on the hardware through the console (D0, and each later deploy); the look of the layout and touch are
  checked by eye on the board (previews approximate the board's font).
- No icon (Works shows its default), no WebSocket (the board has no client): it polls. Spoken alerts play only while
  the app is open (ADR-0021).
- Lab summary lines: "Lab monitoring: not set up yet" (server without host or service data) and "Lab monitoring:
  nothing added yet" (no hosts and no checks) are shown instead of any count, so an empty lab is never an all-clear.
