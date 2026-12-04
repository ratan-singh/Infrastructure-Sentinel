# app_sentinel_model

The portable core of the Sentinel console: parses Sentinel's device API replies and
derives what every screen (Home, the screens behind it, the takeover) shows, keeps the
navigation between them, and decides what the board plays and confirms of its spoken
alerts. Plain C11 with cJSON; no GSP, RTOS, network or clock of its own, so the device,
the Host simulator and the unit tests run the same code. A port of `sentinel_base.lua`
(`parse_*`, `parse_metric`, `wrap`, `fit`, `lab_verdict`, `counts_level`), of the
binders in `sentinel_home.lua`, `sentinel_lab.lua`, `sentinel_ops.lua` and `main.lua`
(`heading`, `strip`, `footer`, `set_view`, `back`, `view_path`), of `sentinel_voice.lua`
and of `sentinel_alert.lua` (Sentinel's `device/app/scripts`).

| Path | Purpose |
| --- | --- |
| `include/sentinel_model.h` | Replies, Home view, takeover view, setup and voice state, notices |
| `include/sentinel_pages.h` | Navigation and the views of the screens behind Home |
| `include/sentinel_voice.h` | The spoken-alert state machine (driven by the link) |
| `sentinel_model.c`, `sentinel_home.c`, `sentinel_setup.c` | Parsing and the Home view |
| `sentinel_docs.c` | The screens' documents: the systems list, a host or a service, incidents, an incident, readiness, a re-check |
| `sentinel_pages.c` | The screens' views and the chrome (title, strip, footer) |
| `sentinel_nav.c` | Navigation (set_view, back, TAB_OF, view_path) |
| `sentinel_text.c` | Text helpers: clean, fit, wrap, parse_metric, ages |
| `sentinel_voice.c` | Batches, repeats, confirmations, on/off, volume, time limits |
| `sentinel_takeover.c` | The takeover: when it shows, heading, subject, caption, acknowledge gating |

Dependency: `espressif/cjson` (ESP-IDF 6 no longer ships `json`), pinned in
`main/idf_component.yml`. `host.cmake` builds the same sources for the PC.

```c
sentinel_model_t *model = sentinel_model_create();
const sentinel_reply_t reply = {.doc = SENTINEL_DOC_SUMMARY, .http_status = 200,
                                .body = body, .body_len = len};
sentinel_model_apply(model, &reply, now_ms);
sentinel_home_view_t view;
sentinel_model_home(model, now_ms, &view);
```

## Inputs

| Document | Endpoint | Used for |
| --- | --- | --- |
| `SENTINEL_DOC_SUMMARY` | `GET /api/v1/device/summary` | Connection (live/stale), poll and stale intervals, host/service counts, open incidents, readiness counts |
| `SENTINEL_DOC_SYSTEMS` | `GET /api/v1/device/systems` | Ring segments (one per host/service, server order = worst first, at most 24 each) and the worst system with its reason |
| `SENTINEL_DOC_VOICE` | `GET /api/v1/device/voice` | Whether Sentinel answers voice requests ("ON - LISTENING") |
| `SENTINEL_DOC_ACK` | `POST /api/v1/device/incidents/{id}/ack` | "Acknowledged" or why not, in the footer; the answer is kept as the incident |
| `SENTINEL_DOC_SYSTEM` | `GET /api/v1/device/systems/{kind}/{id}` | A host's or a service's page |
| `SENTINEL_DOC_INCIDENTS` | `GET /api/v1/device/incidents` | Alerts |
| `SENTINEL_DOC_INCIDENT` | `GET /api/v1/device/incidents/{id}` | An incident's page |
| `SENTINEL_DOC_READINESS` | `GET /api/v1/device/readiness` | Ready and a profile's page |
| `SENTINEL_DOC_RECHECK` | `POST /api/v1/device/readiness/{name}/run` | "Re-checked" or why not; the profile as evaluated, until the list is fetched again |

A per-item document carries its `subject` (`host/<id>`, `service/<id>`, an incident
id, a profile's name): the model keeps the latest copy of each kind with its subject,
and a screen shows a copy only when it is about the item the screen shows ("Loading..."
otherwise), as `app.docs[path]` in the Lua app.

The summary has no per-system states, so the rings and the callout need the systems
list, as in the Lua app. A reply is accepted only with HTTP 200, a JSON object and
`"v": 1`; every field is optional, type-checked and clamped (counts 0..9999, poll
5..300 s, stale 10..3600 s); text is reduced to printable ASCII (the fonts are ASCII
subsets) and cut to fit with "...". A failure (`http_status` 0 for no answer, or any
other status) is kept as the problem the footer shows, in the Lua app's words.

## Screens (ADR-0022)

`sentinel_pages.h`: `sentinel_nav_t` is the shown screen and its selection (a host or
a service, an incident, a profile's safe name); `sentinel_nav_go()` refuses a missing or
unsafe id, `sentinel_nav_back()` goes from a detail to its list and from a list to Home
(false on Home), `sentinel_nav_tab()` is TAB_OF and `sentinel_nav_want()` the document
the screen needs (Home and Systems the systems list, a profile the readiness list, More
none). Each screen's derivation (`sentinel_model_systems()`, `_system()`,
`_incidents()`, `_incident()`, `_readiness()`, `_profile()`, `_settings()`) and
`sentinel_model_chrome()` are the Lua build and binder functions as plain values:

- Texts are fitted with the Lua widths (`fit(value, px, role)` with `CHAR_W`, `wrapped()`
  with its line limits); levels are Sentinel's (`STATE_LEVEL`, rule levels, verdicts),
  grey unless the screen's document is live (fetched within the stale window, and the
  summary live).
- A screen without its document shows `message()`: "Loading...", the failure in red,
  or what is empty ("No incidents. ...").
- `sentinel_parse_metric()` is `parse_metric()`: the leftmost `name value%`, else the
  first `value%`, and the first `< N%` as the clear line; reasons and incident gauges
  use it (`swap 99.4% (expected < 95% to clear)` gives SWAP, 99.4%, clears below 95%).
- An incident's lines give the timeline (after `Timeline:`, `<when> ago: <what>`), the
  suggested check (`Fix: ... try: <command>`; shown, never run) and the evidence (the
  rest but Severity, Status, Began, Now and Acknowledged).
- The strip (every screen but Home): the setup guide's word while it is shown, then
  connecting, NO DATA, unacknowledged critical incidents (or stale), STALE, open
  incidents, the lab's counts; tapping it opens Alerts when incidents are open.
- The footer on a screen says when the summary was updated, or why the screen's own
  document last failed; notices first.
- More: voice on/off and volume, what was said last, the connection with the poll
  ring, the summary's last problem, the server and the board's name from the link
  (`sentinel_setup_status_t.server`, `.board`) and the version.

## Rules (ADR-0007, ADR-0022)

- Connection: WAITING before any answer, NO DATA after failures without a good
  summary, STALE once the last good summary is older than
  `max(stale_after_s, 2 x poll_after_s)`, else LIVE; SETUP while the setup guide is
  shown.
- Levels come from Sentinel (HEALTHY ok, DEGRADED warn, CRITICAL/OFFLINE crit,
  anything else none) and are shown only while live; otherwise everything is grey,
  with the last counts kept ("OF 18 - LAST KNOWN"). The systems list is live only
  while it is fresh within the stale window and the summary is live.
- Centre chip: CONNECTING, NO DATA, STALE <age>, NO INCIDENT DATA,
  `<n> CRITICAL - ACK|NOT ACK`, `<n> OPEN`, ALL CLEAR or NOT LIVE; the setup state's
  word while the guide is shown.
- Callout: the first listed system that is not HEALTHY, upper-cased, with its `line`.
- Readouts: HOSTS and SERVICES healthy/total, READY from `readiness_counts` (or the
  listed profiles from an older server).
- Footer while WAITING: "<detail> - waiting for Sentinel" when the link says who the
  board is ("Paired as lab-board"), else the version.

## Spoken alerts (ADR-0021)

`sentinel_voice` is `sentinel_voice.lua` without its I/O. Its driver (the link on the
device, `host/sim_link.c` in the simulator) asks it what to send and tells it what
happened:

- **Asking.** `GET /device/voice` once Sentinel answered a summary, while voice is on
  and nothing is being fetched, played or confirmed: every poll interval (also after
  a failure), sooner when `retry_in_s` (1..60) says a clip is being made, at once
  after a batch and when voice is turned on. A shorter poll interval applies from the
  last answer. The reply must be a v1 object with an `items` array.
- **Batches.** Up to three items: ids (numbers or numeric strings, 1..2^31-1; others
  skipped) played on this board before are *repeats*; the others are the batch. The
  batch sounds its highest chime (`critical` > `warning` > `resolved` > `test`;
  unknown is `warning`); its text, sentence, incident and level come from the first
  item with that chime, the text gets " (+N more)". Clips (only this server's
  `/api/v1/device/voice/clips/<name>.mp3`) are fetched in order, then the batch goes
  to the player: chime, a 250 ms buzz when critical, the clips. Text is cleaned to
  printable ASCII (screen line 80, sentence 200 characters); an incident must be a
  safe id.
- **Confirming.** One report per batch, before anything else is asked:
  `{"ids":[batch, repeats],"ok":true}` after a complete play (the ids are remembered,
  the last 64), or `"ok":false` with the first reason (at most 100 characters,
  quotes and backslashes made apostrophes): a clip that could not be fetched, the
  player's reason, "voice turned off on the board", or "the voice player did not
  finish" after 200 s. Repeats alone are confirmed again without playing. A report is
  sent once; a lost one is made again when Sentinel offers the item again, and a
  failed item is played again when Sentinel retries it (30 s, 2 min, 10 min).
- **Settings.** On/off and volume (60, 80 or 100 %; on at 100 by default, as the Lua
  console); turning off cancels a batch (stop the player, drop its clips); a test is
  asked for only while on.

`sentinel_voice_status()` gives the board's view: on, volume, speaking (fetching or
playing), the batch being spoken and the last one played (with when, and whether
completely), and why the last request failed.

## Takeover (ADR-0022)

`sentinel_model_set_voice_status()` copies that view into the model (cleaned again);
`sentinel_model_takeover()` derives the takeover (`sentinel_alert.lua`):

- Shown while a CRIT batch is spoken, and for 45 s after it played completely,
  unless that batch was dismissed (`sentinel_model_dismiss()`: Later, Close, the
  subject or acknowledging). A new batch has a new key and shows again.
- The heading and subject come from the screen line by the Lua patterns:
  `^(%u+)%s+(.+)$` gives the kind word and the rest, `%((%a+)%)$` the bracketed word;
  REMINDER gives "REMINDER - STILL CRITICAL", `(escalated)` "ESCALATED TO CRITICAL",
  `(again)` "CRITICAL AGAIN", anything else "CRITICAL ALERT"; the subject drops a
  trailing " - still WORD" and " (word)", upper case, cut to 24 characters.
- The sentence wraps to 52-character lines (`B.wrap`), two at most, the second
  ending in "..." when cut.
- HOLD TO ACKNOWLEDGE when the batch names an incident and the data is live; the
  other button reads LATER then, else CLOSE. The subject opens the incident when one
  is named.

## Footer notices

`sentinel_model_notice()` shows a line for 4 s over the footer (`set_notice`), and
`sentinel_model_ack_sent()` says "Acknowledging..." (muted grey) until the
`SENTINEL_DOC_ACK` reply, then "Acknowledged" (ice) or "Acknowledge failed: <why>"
(red), each for 4 s.

## Setup guide (ADR-0023)

`sentinel_model_set_setup()` records the device link's state
(`sentinel_setup_status_t`: state, detail, problem, retry time); the text is cleaned
like a reply. Every state but READY shows the guide (`sentinel_setup.c`) instead of
the count, with nothing live, the callout hidden and the rings grey, except Wi-Fi
trouble once a summary arrived: then the data simply goes stale.

| State | Chip | Title | Footer |
| --- | --- | --- | --- |
| UNCONFIGURED | NOT CONFIGURED (amber) | SET UP SENTINEL | where to get both values |
| SERVER_INVALID | BAD SERVER ADDRESS (amber) | CHECK SERVER | the reason |
| NEED_CODE | NOT PAIRED (amber) | PAIR THIS BOARD | the reason, or where to create a code |
| NO_WIFI | NO WI-FI SAVED (amber) | SET UP WI-FI | Wi-Fi comes from Vibe Mode |
| WIFI_JOINING | CONNECTING (grey) | JOINING WI-FI | version |
| WIFI_FAILED | WI-FI FAILED (red) | CHECK WI-FI | the reason; the countdown in the guide |
| PAIRING | PAIRING (grey) | PAIRING | the last problem, the server and the countdown in the guide |
| CODE_REJECTED | CODE REJECTED (red) | NEW CODE NEEDED | "Code rejected or expired - create a new one in the dashboard" |
| TOKEN_REJECTED | TOKEN REJECTED (red) | PAIR AGAIN | "Token rejected (HTTP 401) - create a new code to pair again" |

Fixed guide lines fit the inner ring (at most about 20 characters, checked by
capture); link text on a guide line is cut to 20 characters.

## Contracts

- **Ownership/threading.** A model has one owner and no locks: create, apply, set and
  derive on one thread (the Home controller's UI loop). Views are value copies.
- **Time.** `now_ms` is monotonic milliseconds supplied by the caller; it must not go
  backwards.
- **Memory.** One heap allocation per model (about 50 KiB with the screens' documents);
  parsing allocates cJSON nodes for the duration of one apply and frees them; an
  incident's view borrows about 4 KiB of heap while it is derived. A `sentinel_voice_t` is about
  2 KiB, embedded by its driver. Replies are at most 16 KiB
  (the server's limit). Device builds cap cJSON nesting at 32
  (`sdkconfig.application.defaults`); the Host build uses the same bound.
- **Errors.** NULL arguments are ignored (`apply` returns false). `apply` returns
  true only for a reply accepted as fresh data.

## Tests

From the application directory, after `idf.py reconfigure` has installed cJSON:

```sh
cmake -S components/app_sentinel_model/test/host -B build-test
cmake --build build-test && ctest --test-dir build-test --output-on-failure
```

The tests read the committed synthetic fixtures in `../../fixtures` and hand-made
replies for failures, staleness, bounds and non-ASCII text. `test_sentinel_pages`
covers navigation (go, back, tabs, documents, refused ids), `parse_metric`, `wrap`,
every screen's view from the fixtures (healthy, warnings, critical; live and not),
acknowledging and re-checking answers, the strip, the footer and untrusted documents. `test_sentinel_voice`
covers the voice state machine (batch order and chime, repeats, failures and
retries, time limit, on/off while fetching and playing, volume, schedule, untrusted
items, the 64 remembered ids), the takeover (every heading kind and odd screen
lines, the caption of 09-takeover.png, linger, dismissal, acknowledge gating) and
the VOICE ALERTS label and notices.
