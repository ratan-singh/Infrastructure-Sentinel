# ADR-0007: ESP-Mosaico console and Works launch

- Status: Accepted (2026-11-24). The first board app (D0) was built and deployed on 2026-11-24; the full console
  followed in S6 (ADR-0014).

## Context

The board runs the factory ESP-Claw firmware with the closed-source Mosaico home UI. Observed on 2026-11-23/24 (serial
logs and a read-only file read): the Mosaico **Works** app lists apps from the ESP-Claw app registry
(`/nand/apps/<id>/launcher.json`, refreshed by `publish_app`) and launches the entry script as a Lua async job named
`work_<FNV-1a-32 of the app id>` with `exclusive=none`; it records recent apps in `/nand/works/recent.json`. Other
apps on the board are launched this way. Board Lua has no WebSocket client; responses are read into a 16 KB buffer;
the font is ASCII-only.

## Decision

- **Launch:** Sentinel is a standard ESP-Claw app package (`launcher.json` with id `sentinel`, `scripts/main.lua`,
  optional `assets/icon.jpg`) launched from Works. No custom launcher, hub, BOOT-button or hotkey change, router
  rule, board-config change or firmware change.
- **App rules:** find its own files from the script's location (never assume a job name); read settings from its own
  `config.json`, not launcher `args`; prefix helper jobs `sentinel_`; exit cleanly on Back so the home UI resumes;
  never read or write `/nand/works/`.
- **Transport:** HTTP polling of `/api/v1/device/*` with a `device` token, following the `poll_after_s` and
  `stale_after_s` hints. Responses stay ASCII and under 16 KB (enforced server-side).
- **Staleness:** the device shows its last data as STALE once its last successful fetch is older than
  `stale_after_s`, and never shows stale data as live.
- **Deployment:** upload only Sentinel's own files (with retries; a failed upload deletes the
  file on the board), `launcher.json` last, then `publish_app`. Source in `device/`, tool in
  `deploy/device/` (with its own serial console helper, `claw_console.py`).

## D0 app design (D0-prep, 2026-11-24)

- **Content:** the state of the Sentinel *service* (not the lab), a LIVE / STALE / NO DATA / Connecting line, the reason
  for the last failure, a fixed "Lab monitoring: not set up yet" line, Refresh, and the server address.
- **Timing:** poll `GET /api/v1/device/summary` every `poll_after_s` (clamped 5-300 s, default 15 s). Staleness uses
  `system.millis()` (monotonic) since the last successful update, with a floor of two poll intervals. Stale data stays
  visible, greyed and labelled "Last known state - not live"; it is never coloured as live.
- **Strictness:** only reply schema `v: 1` is accepted; an unknown `core_state` is shown as UNKNOWN; 401/403/503 and
  network failures are named on screen.
- **Isolation:** network job `sentinel_net` (token read from the app's own `config.json`, never in job arguments or
  output); cache file `/nand/cache/sentinel/summary.json` only; capability `http_request` only; only board Lua calls
  already used by other apps on this firmware, plus the documented `system.millis()` and `storage.rename()`.
- **Verification:** no Lua interpreter on the development Mac at first (D0P-1), so `core/tests/test_device_package.py`
  checks the package statically (APIs, blocks, names, paths, ASCII, API contract); runtime behaviour was verified on
  the hardware in D0 (and since S6 also under Lua 5.4 in the tests, ADR-0014).
- **Deployment tool:** `deploy/device/deploy_sentinel_app.py`, dry run by default; writes only under
  `/apps/sentinel/` (launcher.json last, every upload retried and read back), console commands limited to
  `wifi --status`, `lua --jobs` and publish/remove of this app; the device token comes from a mode-600 file created by
  `sentinel token create --token-file` and is never printed.

## Open risks

- Works is closed-source; listing, icon, `args` and ordering behaviour are observed, not documented. Relying only on
  the documented package contract keeps Sentinel working if Works changes.
- Another app with a BOOT-button hotkey may start on top of a Works-launched app if its hotkey checks only for its own
  job name; any fix belongs to that app.
- Alerts while another app is in front (D-S7) were left open here; ADR-0014 settles them.
