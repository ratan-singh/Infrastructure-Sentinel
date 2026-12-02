# ADR-0023: Pairing a board with a one-time code, for a native console IDEA

- Status: Accepted (2026-12-02). Builds on ADR-0004 (tokens and LAN transport), ADR-0021 (spoken alerts) and
  ADR-0022 (console v3). The server side (pairing codes) is implemented in this repository. The native console IDEA
  described below is planned and built separately; it is not part of this repository.

## Context

Community software for ESP-Mosaico is published on mosaico.ai as an **IDEA**: a Software post whose download is one
`.irisfw` file, a complete firmware image built and packaged with the ESP-Mosaico Vibe SDK and reviewed before it is
listed. Visitors install it by typing the IDEA's code in Vibe Mode (Add IDEA); the board keeps downloaded IDEAs on
NAND and boots one of them in its single `main_app` slot.

Today's board console is a Lua app inside the Mosaico Claw IDEA, launched from Works and configured by the deploy
tool, which writes the server URL and a device token into the app's `config.json` over the board's unauthenticated
file API. None of that exists for someone who installs an IDEA.

What an IDEA gets from the platform (the ESP-Mosaico Vibe SDK):
- LVGL 9 and ESP-GSP, a PC simulator, and screen capture and interaction tools for testing on hardware.
- The Wi-Fi saved in Vibe Mode, read with `app_config_load_wifi()` (public `mosaico_shared_get()`, namespace `shared`).
- Any user key saved in Vibe Mode > Settings > Shared information, read with `mosaico_shared_get(key, ...)`.
  Shared information is readable by **every** IDEA on the board.
- MP3 playback through `esp_audio_simple_player`, HTTP through `esp_http_client`.

## Decision

**A native IDEA, "Sentinel console" (planned, separate).** A C application built with the ESP-Mosaico Vibe SDK
that reimplements console v3 (ADR-0022: Home HUD, Systems, host, Alerts and incident with hold to acknowledge, Ready,
More, the spoken-alert takeover) with LVGL 9, against the existing device API unchanged. LVGL arcs take colours
directly, so rings and gauges no longer need line polylines. The Lua console in `device/` stays as it is for boards
running Mosaico Claw.

**Setup without typing a token.** The user saves two keys in Vibe Mode's Shared information, next to the Wi-Fi:
`sentinel_server` (for example `http://198.51.100.50:8710`) and `sentinel_code` (a pairing code from the dashboard). On
first start the IDEA exchanges the code for a device token and keeps the token in its **own** NVS namespace, never in
Shared information. A token typed into Shared information would be readable by every other IDEA; a used pairing code is
worthless. If no token is stored and no valid code is set, the IDEA shows how to pair instead of an error.

**Pairing codes (server, core 0.15.0, schema 10).**
- An admin creates a code for a named board: dashboard (Admin > Boards > Pair a board), API
  `POST /api/v1/device/pair-codes {"name", "ttl_min"?}` or CLI `sentinel device pair-code --name NAME [--ttl-min N]`.
- The code is 8 characters of Crockford base32 (no I, L, O, U; 40 bits), shown once as `XXXX-XXXX`. Input is
  normalised (upper case; spaces and dashes dropped; O read as 0, I and L as 1). Only its SHA-256 is stored.
- A code lives 10 minutes by default (1-60), works once, and can be cancelled; at most 5 unused codes exist at a time.
- The board calls `POST /api/v1/device/pair {"code"}` **without** a token. A valid code creates a `device` token with
  the code's name and returns it once (`{"token", "token_id", "name"}`); the code is then used. Anything else is 401
  with one generic message. Attempts are limited to 5 per client per minute, and failures also count towards the
  existing 20-failures-per-minute lockout (429).
- Audit: `pair_code.created`, `pair_code.cancelled`, `device.paired` (code id and token id, never the code or token).
- The issued token is an ordinary device token: listed, revocable and rotated like any other.

**Release of the IDEA.** It is packaged with the SDK's project packaging (title, category, names and descriptions,
icon) and submitted for review on mosaico.ai. Installing it on a board replaces Mosaico Claw in `main_app` until the
user switches back in Vibe Mode, so it is best tried on a spare board.

## Consequences

- Two board consoles share one device API: the Lua app (Mosaico Claw) and the IDEA. API changes must keep both working.
- Pairing is the first unauthenticated endpoint that creates a credential. Its safety rests on short-lived, single-use,
  hashed, rate-limited codes that only an admin can create; ADR-0004's LAN-only transport conditions still apply.
