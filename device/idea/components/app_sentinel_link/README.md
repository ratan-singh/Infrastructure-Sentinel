# app_sentinel_link

The device link of the Sentinel console (Sentinel ADR-0023): joins the Wi-Fi saved
in Vibe Mode, pairs the board with a one-time code, keeps the device token in this
application's own NVS namespace, polls Sentinel's device API over HTTP (the summary,
and the document of the screen shown), fetches and confirms spoken alerts (ADR-0021)
and sends hold-to-acknowledge and hold-to-re-check. It feeds the console
controller ([`app_sentinel`](../app_sentinel/README.md)) through its data source,
setup, voice and action callbacks, and the speaker through a player interface that
`main` wires to [`app_sentinel_audio`](../app_sentinel_audio/README.md); it draws
nothing and plays nothing itself.

Public dependencies: `app_sentinel_model` (reply and setup types in the API), ESP-IDF
errors. Private: `app_config` (Wi-Fi), `esp_mosaico_app_recovery`
(`mosaico_shared_get()`), `esp_wifi`, `esp_netif`, `esp_event`, `esp_http_client`,
`nvs_flash`, `mbedtls` (PSA SHA-256, zeroize), cJSON, FreeRTOS, `esp_timer`. It never
imports GSP, `app_sentinel` or `main`.

| Path | Purpose |
| --- | --- |
| `include/sentinel_link.h` | Start, take a reply, read the setup state, actions |
| `link_core.c`, `private/link_core.h` | Portable state machine: Wi-Fi backoff, pairing, polling, the screens' documents, voice requests, actions (no ESP-IDF) |
| `link_parse.c` | Portable checks: `sentinel_server`, the pairing code, Retry-After, the token |
| `link_device.c` | Settings, Wi-Fi, the link task, the mailbox, clip downloads and the player (ESP-IDF) |
| `link_http.c` | One `esp_http_client` exchange per request |
| `link_store.c` | The pairing record and the voice settings in NVS |
| `host.cmake`, `test/host/` | Host build of the core and its unit tests |

```c
const sentinel_link_player_t speaker = {.ctx = audio, .play = speaker_play, .stop = speaker_stop};
const sentinel_link_config_t config = {
    .voice_on = SENTINEL_VOICE_DEFAULT_ON, .voice_volume = SENTINEL_VOICE_DEFAULT_VOLUME,
    .player = &speaker,
};
sentinel_link_handle_t link = NULL;
ESP_ERROR_CHECK(sentinel_link_start(&config, &link)); /* after nvs_flash_init() */
/* In app_sentinel's callbacks (UI loop): */
sentinel_link_take(link, poll->poll_ms, &poll->want, &reply);
sentinel_link_status(link, &setup);
sentinel_link_voice(link, &voice);
sentinel_link_ack(link, incident_id);
sentinel_link_recheck(link, profile_name);
sentinel_link_refresh(link);
```

## Settings

Read once at start, in the device adapter only (Vibe Mode changes shared information
only while it runs, so a new setting takes effect when Sentinel is opened again):

| Setting | Where | Use |
| --- | --- | --- |
| `wifi_ssid`, `wifi_password` | Vibe Mode Wi-Fi (`app_config_load_wifi()`) | Station mode with `WIFI_STORAGE_RAM`; the snapshot is zeroized after `esp_wifi_set_config()` |
| `sentinel_server` | Vibe Mode > Settings > Shared information | `[http://]host[:port][/]`: a DNS name, IPv4 or `[IPv6]`, port 1..65535; surrounding blanks ignored. Refused: `https://` and other schemes, a path, query or fragment, user names, percent-escapes, inner spaces, backslashes and control characters |
| `sentinel_code` | same | A pairing code from the dashboard (Admin > Boards > Pair a board) or `sentinel device pair-code`; normalised as Sentinel does (upper case, spaces and dashes dropped, O as 0, I and L as 1), 8..32 of `[0-9A-Z]` |

Neither the code nor the token is logged, shown or written to shared information.
Buffers that held them are cleared with `mbedtls_platform_zeroize()`.

## Pairing record

NVS namespace `sentinel` in the default `nvs` partition (never `sysmeta`, never
Vibe Mode's `shared` namespace): `token`, `token_id`, `server` (the base URL the
token was issued by), `name` (the board name Sentinel gave it), `used_fp` (SHA-256
of the code that paired) and `bad_fp` (SHA-256 of the last code Sentinel refused).
The same namespace keeps the board's voice settings, `voice_on` (u8) and `voice_vol`
(u8: 60, 80 or 100), written only when they change; until then voice is on at 100 %
as in the Lua console.
A token is sent only to the server stored beside it. Fingerprints, not codes, keep a
used or refused code from being sent again. Nothing is erased: a refused token stays
until a new code pairs.

## State machine

At start the core picks a mode from the settings and the record:

| Situation | Mode | Setup state |
| --- | --- | --- |
| No `sentinel_server` (or shared information unreadable) | idle | `UNCONFIGURED` |
| `sentinel_server` invalid | idle | `SERVER_INVALID`, the reason in the footer |
| A code neither used nor refused before | pair (a new code wins over a stored token) | `PAIRING` |
| A token for this server | poll | `READY` |
| The code is malformed, or was refused before | idle | `CODE_REJECTED` |
| A token for another server, a used code, or no code | idle | `NEED_CODE` |
| Pair or poll, but no Wi-Fi saved | (waits) | `NO_WIFI` |

Wi-Fi starts only when the board needs the network. Joining retries after 1, 2, 4
... s, at most a minute apart, and starts over when no address arrives 30 s after a
try; until an address arrives the state is `WIFI_JOINING` or `WIFI_FAILED` with the
reason (network not found, password rejected, no IP address, connection lost).

Pairing: `POST /api/v1/device/pair {"code"}` without a token.

| Answer | Then |
| --- | --- |
| 200 with a token | Record saved (RAM only if NVS fails), polling starts at once |
| 401 or 422 | `bad_fp` saved, never sent again: `CODE_REJECTED` ("Code rejected or expired - create a new one in the dashboard"), or polling with an older token for this server |
| 429 | Wait `Retry-After` (delta-seconds; 60 s when absent or a date; 1..3600 s) |
| 404 | The server predates pairing (core < 0.15): try every 5 minutes |
| No answer, 5xx, other | Retry after 10, 20, 40 ... s, at most 2 minutes |

Polling follows `main.lua`'s schedule, one request at a time: an action, the summary
when due, then (once Sentinel answered a summary, with voice on) what to say, then the
document of the screen shown, each every `poll_after_s` as the controller derives it
(clamped 5..300 s; 15 s until a summary says otherwise). The controller says with each
`take` which document its screen needs (`sentinel_want_t`, main.lua `view_path`): the
systems list (Home, Systems), `systems/{kind}/{id}`, `incidents`, `incidents/{id}`,
`readiness` (Ready, a profile) or none (More); a new one is asked for at once
(`set_view`), and its reply carries the subject (`host/<id>`, the incident). A subject
is put in a path only if it is `host/` or `service/` and an id of `[A-Za-z0-9_.-]`.
REFRESH (More) asks for the summary at once. A failure is handed to the model like a reply and the
document is asked again on the next poll; 429 waits at least `Retry-After`. 401 means
the token is refused: `TOKEN_REJECTED` ("pair again"), the lists stop, and the
summary is tried every 5 minutes (it recovers if Sentinel accepts the token again).
While Wi-Fi is down after the first request, each due summary is reported as
"Cannot reach Sentinel: Wi-Fi not connected", so the data goes grey after the stale
window exactly as for any lost link; the setup guide is not shown once data arrived.

## Spoken alerts and acknowledging

The voice state machine is the model's portable `sentinel_voice` (its README has the
rules: batches, repeats, failures, on/off, volume); the core drives it, one request
per step, in `main.lua`'s order:

1. an action: hold to acknowledge, `POST /api/v1/device/incidents/{id}/ack` with `{}`,
   or hold to re-check, `POST /api/v1/device/readiness/{name}/run` with `{}` (read
   timeout 90 s: Sentinel runs the profile's checks first); the answer (the incident,
   the profile, or a failure) goes to the model as `SENTINEL_DOC_ACK` or
   `SENTINEL_DOC_RECHECK` with its subject, and the summary is asked for at once after
   a 200. A bad id or name, no Wi-Fi or no pairing is answered at once without a
   request; one action waits at a time;
2. what the voice state wants sent first: the confirmation `POST /voice/played`
   (`{"ids":[...],"ok":...,"error"?}`, once: a lost one is made again when Sentinel
   offers the item again), a test `POST /voice/test`, then the batch's clips;
3. the summary when due; 4. `GET /device/voice` when due (voice on, nothing being
   played or confirmed, once Sentinel answered a summary); 5. the shown screen's
   document.

Clips are fetched from this server only (`/api/v1/device/voice/clips/<name>.mp3`,
checked by the voice state) with the Bearer token like every device path (Sentinel
does not need it there: the name is the credential), into PSRAM, at most
`LINK_CLIP_MAX` (512 KiB, about a minute at 64 kbit/s) each. A clip that cannot be
fetched leaves the chime and the other clips to play, and the batch is reported
failed. Without Wi-Fi, the remaining clips are given up at once so the chime still
sounds. The fetched clips go to the player with the batch (`sentinel_link_play_t`);
from then on the player owns and frees them, and answers on its own task; the answer
is latched for the link task (never dropped, never waiting for it) and reaches the core
as `link_core_played()`. Playing never holds up the link: the summary and the shown
screen's document go on every poll while a batch plays (what to say is asked again
once the batch is confirmed, as in the Lua console). A batch not answered within 200 s
is reported failed and the player stopped; no new batch starts until it answers. Turning voice off stops the player, drops fetched clips and reports the
batch "voice turned off on the board". Without a player every batch is reported
"no audio player", so Sentinel retries and finally marks it FAILED.

The voice reply still goes to the model (Home: ON - LISTENING), and the voice state
(on, volume, speaking, the batch spoken now and the last one) is published like the
setup state for `sentinel_link_voice()`.

## Contracts

- **Threading.** `sentinel_link_start()` runs once in task context after
  `nvs_flash_init()`. The core runs only on the link task (priority 3, below GSP's
  render task, 8 KiB stack). `sentinel_link_take()`, `sentinel_link_status()` and
  `sentinel_link_voice()` run on the UI loop: they take the mailbox mutex with a zero
  timeout and return false when it is busy; the link task holds it only to swap
  pointers or copy the status. Wi-Fi events, poll intervals, the shown screen's
  document, `sentinel_link_ack()`, `sentinel_link_recheck()`, `sentinel_link_refresh()`,
  `sentinel_link_set_voice()`, `sentinel_link_voice_test()` (any task, never
  blocking: false when the queue is full) reach the task through a 16-deep queue. The
  player's answer is latched under the mailbox lock and wakes the task (a full queue
  wakes it too). The player's `play` and `stop` are called on the link task and must
  not block.
- **Ownership.** The link lives until reboot (no stop). A taken reply's body is valid
  until the next `take`. One latest reply per slot waits in the mailbox (an action's
  answer, the summary, what to say, the screen's document); a newer one replaces an
  untaken older one, even one for another screen. An action's answer is taken first.
- **Memory.** Six 16 KiB reply buffers and the link's state (about 5.6 KiB with the
  core) in PSRAM, the 8 KiB task stack in internal RAM (the task writes NVS, which
  turns the flash cache off); per request only the HTTP client, and per spoken clip
  a PSRAM buffer of `LINK_CLIP_MAX` + 1 bytes, shrunk to the clip and freed by the
  player (at most three per batch). The model's replies are parsed with cJSON, whose
  trees `main` sends to PSRAM ([`app_memory`](../app_memory/README.md)).
- **Logs.** A request that fails (no answer, 401, 429, 5xx) or takes 3 s or more is
  logged with its method, path (a clip's name elided: it is the credential), status,
  time and reason: `GET /api/v1/device/summary: HTTP 0 after 10012 ms - timed out`.
  Setup state changes are logged as before; never a code or a token.
- **Time.** `esp_timer` milliseconds, the same clock as the controller's, so the
  setup state's `retry_at_ms` counts down on Home.
- **HTTP.** `http://` only (Sentinel ADR-0004: LAN), 10 s per connect, send and read
  step (90 s for a re-check), no redirects, replies above 16 KiB refused as "reply too large",
  `Authorization: Bearer` only on device endpoints.
- **Errors.** Start returns `ESP_ERR_INVALID_ARG` or `ESP_ERR_NO_MEM` with nothing
  left running. A Wi-Fi driver that cannot start is reported as `WIFI_FAILED`
  ("Wi-Fi did not start") and not retried. The Iris TCP transport (sdkconfig) starts
  listening once this component creates the station interface.

## Tests

Host unit tests (fake transport, clock, store and Wi-Fi; the real model for the
end-to-end staleness case), from the application directory after
`idf.py reconfigure` has installed cJSON:

```sh
cmake -S components/app_sentinel_link/test/host -B build-test-link
cmake --build build-test-link && ctest --test-dir build-test-link --output-on-failure
```

They cover the settings checks, every pairing answer, the polling order and
intervals, 401/429/5xx/oversized replies, Wi-Fi backoff and join timeout, staleness
after a Wi-Fi drop, spoken alerts (clips before anything else and in order, the
player handed the batch, confirmation before the next request, repeats confirmed
not replayed, voice off while playing, a speaker that cannot start, Wi-Fi lost while
fetching, a test, a 90 s batch during which the summary and the screen's document
are still asked every 15 s and the step never sleeps past the next poll), memory
(every clip buffer freed whether played, stopped, refused, cut by Wi-Fi, cancelled
while fetching or timed out; two hours of polls with the real model: each reply's
cJSON tree freed within its step and the process heap back to where it was), acknowledging (path, body, token, the answer to the model, the
summary at once, refusals without a request), the screens' documents (each path, the
subject on the reply, at once when the screen changes, then on the poll interval, none
for More, unsafe subjects never put in a path), re-checking (path, body, the 90 s
timeout, one action at a time, refusals) and REFRESH. The ESP-IDF adapter (`link_device.c`,
`link_http.c`, `link_store.c`) needs a board; see the project README.

`link_e2e` (built with the tests, not run by ctest) drives the same core against a
real Sentinel on this computer over plain sockets, with Wi-Fi always up, a file for
NVS and the real model. Use a throwaway server only: a copy of Sentinel's `core`
outside its checkout, a temporary `SENTINEL_DATA_DIR`, loopback
(`SENTINEL_HOST=127.0.0.1`, e.g. `SENTINEL_PORT=18710`), `sentinel db migrate`,
`sentinel serve`, then `sentinel device pair-code --name NAME` for a code:

```sh
build-test-link/link_e2e http://127.0.0.1:18710 XXXX-XXXX /tmp/state.bin 3
```

It prints the setup states, each request's status and Home's header, never the
code or the token. Checked against Sentinel 0.15.0 (2026-12-02): pairing (200,
token stored, then summary, voice and systems 200 with the token), a restart with
the same code (no pairing request), an unknown code (401, then never sent again), a
revoked token (one 401, TOKEN_REJECTED), a new code over a revoked token (pairs
again), and the pairing limit (the sixth attempt in a minute: 429, Retry-After 60).
