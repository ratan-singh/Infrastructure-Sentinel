# app_sentinel

The Infrastructure Sentinel board console, console v3 (ADR-0022 in the Sentinel
repository), ported from the Lua board app to a native GSP scene: Home, the "Arc
Reactor" HUD; the screens behind it (Systems, a host, a service, Alerts, an incident,
Ready, a profile, More) with the five tabs, back and the strip; and the takeover that
covers every screen while a critical alert is spoken. It owns the controller (a GSP
timer, the event callback and the pointer observer), the scene and its binders. The
same sources run on the device and in the Host simulator. Data parsing, navigation,
what each screen shows and the spoken-alert state machine live in
[`app_sentinel_model`](../app_sentinel_model/README.md); this component only decides
how they look and which taps do what.

Public dependencies: ESP-GSP and `app_sentinel_model` (its types appear in the
API). It never imports display, BSP, networking, audio or `main`; the device link
([`app_sentinel_link`](../app_sentinel_link/README.md)) reaches it only through the
source, setup, voice and action callbacks that `main` wires.

| Path | Purpose |
| --- | --- |
| `include/app_sentinel.h` | Controller API, data-source, setup, voice, action, pointer and navigation callbacks |
| `app_sentinel.c` | Tick (source and voice state -> model -> views -> scene), navigation, tap routing, scrolling |
| `home_view.c`, `private/home_view.h` | Binder: Home and takeover views to generated scene setters |
| `page_view.c`, `private/page_view.h` | Binder: the chrome and the screens behind Home to the page layer |
| `private/page_scene.h` | Generated: the page layer's setters by screen, block and slot; colour variant enums |
| `private/page_types.h` | The setter types of `page_scene.h` |
| `private/sentinel_palette.h` | The console v3 palette (single source of colours) |
| `private/caption_font.h` | Generated: advance widths of the takeover caption's face |
| `ui/gen_home.py` | Writes `ui/main.json`, `caption_font.h` and `page_scene.h` from the Lua geometry and the palette |
| `ui/gen_pages.py`, `ui/scene_kit.py` | The page layer's authoring (imported by `gen_home.py`); shared helpers |
| `ui/main.json` | The generated scene (commit it with the generator) |
| `ui/fonts/` | Sentinel Display Bold (an ASCII subset of Orbitron Bold, renamed as the OFL requires for modified fonts with a Reserved Font Name), Rajdhani Bold/SemiBold ASCII subsets (SIL OFL 1.1, licences beside them) |
| `ui/icons/` | Navigation icons as SVG, from the Lua polylines |
| `host/` | PC adapter, fixture player and voice/action stand-in for the simulator (not in the ESP-IDF build) |

```c
const app_sentinel_config_t config = {
    .clock = uptime_ms,           /* required: monotonic milliseconds */
    .source = link_poll,          /* optional: replies from Sentinel */
    .source_ctx = link,
    .setup = link_setup,          /* optional: setup and pairing state; NULL = set up */
    .setup_ctx = link,
    .voice = link_voice,          /* optional: spoken-alert state; NULL = voice_on, no takeover */
    .voice_ctx = link,
    .act = link_action,           /* optional: acknowledge, re-check, voice settings, test, refresh */
    .act_ctx = link,
    .pointer = injected_samples,  /* optional: touches injected outside GSP's touch path */
    .navigate = screen_shown,     /* optional: told which screen the controller showed */
    .voice_on = true,
};
app_sentinel_handle_t home = NULL;
esp_gsp_err_t err = app_sentinel_create(ui, &config, &home);
```

## Behaviour

Every 50 ms the controller asks the source for at most four replies (telling it which
document the shown screen needs), applies them to the model, recomputes the shown
screen (Home or a page) and the chrome when something arrived or every 250 ms (ages
and staleness move on), and sends the differences to the scene: at most
`updates_per_tick` (default 40) per tick, Home and the takeover first, the page layer
with the rest but never less than half.

The accent arc turns (one turn per 14.4 s, played by GSP on its render task) only
while the summary is live and the takeover does not cover Home; otherwise it stops,
faint. While data is not live every level is grey; see the model README for the
rules.

VOICE ALERTS shows the link's voice state: OFF, SPEAKING (fetching or playing),
ON - LISTENING (Sentinel answered what to say within two stale windows) or
ON - WAITING. Footer notices (Acknowledging..., Acknowledged, Acknowledge failed: ...,
Re-checking..., Re-checked, Already sending - wait) take the footer for 4 s.

## Navigation and taps

Each control opens what its Lua control opens (`sentinel_home.lua`, `sentinel_lab.lua`,
`sentinel_ops.lua`, `main.lua`); the controller shows the screen at once, from its top,
the link asks for its document with its next poll, and `navigate` is told:

| Where | Control | Does |
| --- | --- | --- |
| Every screen | Tabs HOME, SYSTEMS, ALERTS (and its badge), READY, MORE | That screen; the tab of the shown screen is selected (TAB_OF) |
| Every screen | Back | A host or service to Systems, an incident to Alerts, a profile to Ready, any other screen to Home; on Home `APP_SENTINEL_NAV_BACK` (the Lua app closes; this app is the board's only one) |
| Every screen | The LIVE pill | More |
| Pages | The strip | Alerts while incidents are open, else Home |
| Home | The rings, HOSTS, SERVICES | Systems |
| Home | The chip | Alerts |
| Home | The callout | The called-out host or service |
| Home | READY | Ready |
| Systems | A row | That host or service |
| Alerts | An open card, a resolved row | That incident |
| An incident | HOLD TO ACKNOWLEDGE (500 ms) | `APP_SENTINEL_ACT_ACK`; the answer is shown in the footer and kept as the incident |
| Ready | A profile | That profile |
| A profile | HOLD TO RE-CHECK NOW (500 ms; live data only) | `APP_SENTINEL_ACT_RECHECK` (Sentinel runs the profile's checks, up to 90 s) |
| More | ON/OFF, 60, 80, 100 | `APP_SENTINEL_ACT_VOICE` (kept on the board by the link) |
| More | TEST | `APP_SENTINEL_ACT_VOICE_TEST` (voice on only) |
| More | REFRESH | `APP_SENTINEL_ACT_REFRESH` (the summary now) |
| More | PAIR AGAIN | Opens or closes the steps to pair the board again (replaces the Lua CLOSE APP) |
| The takeover | The subject | Dismisses it and shows the incident |

A vertical drag that starts in the body (24..456 x 106..396) of a page scrolls its
column, as the Lua body scrolls: past 16 px (GSP's tap slop, so the drag does not also
tap what is under it) the column follows the finger, clamped to its height. GSP's
pointer observer reports the touch panel's samples; samples injected over Iris
(`app_iris_pointer`) bypass it and arrive through the `pointer` callback instead.
Opening a screen puts it back at its top.

## Takeover

While a critical alert is spoken, and for 45 s after it played completely, the
takeover covers Home (`sentinel_alert.lua`, 09-takeover.png): SENTINEL IS SPEAKING
(SENTINEL SAID once spoken) with a red dot, rings and 48 ticks round a waveform of 16
bars that swings while Sentinel speaks, the heading, the subject and the sentence on
two lines, HOLD TO ACKNOWLEDGE and LATER, or CLOSE alone. Only its controls act:

| Control | Does |
| --- | --- |
| HOLD TO ACKNOWLEDGE (press 500 ms; shown when the alert names an incident and data is live) | Hands `APP_SENTINEL_ACT_ACK` to `act`, footer "Acknowledging...", and dismisses |
| LATER / CLOSE | Dismisses this batch; a new critical batch shows it again |
| The subject (when an incident is named) | Dismisses and asks for `APP_SENTINEL_NAV_INCIDENT` with the id |
| Anywhere else | Nothing (Home's controls under it are not reached) |

A second hold while the first is unanswered says "Already sending - wait"; an action
the link cannot queue says "Acknowledge failed: not sent - try again".

While the board is being set up (no server, no Wi-Fi, pairing, a refused code or
token) the setup guide replaces the SYSTEMS caption and the count inside the inner
ring: a title and up to four short lines (muted, or the accent for a setting's name
and the server), the state in the chip and a hint or the last problem in the footer.
The pill shows SETUP. The guide never reaches the rings: its lines stay within 66 px
of the centre, clear of the inner circle and the accent arc (`gen_home.py`).

## Contracts

- **Threading.** Create, read, `set_voice`, `pointer` and destroy run on one thread: the
  startup task before GSP dispatch begins, or the UI loop. Tick, event and pointer
  observer callbacks run on GSP's render task (device) or the bridge poll loop (Host).
  `source`, `setup`, `voice`, `act`, `pointer`, `clock` and `navigate` are called there
  and must not block. The device link must therefore
  do its network work in its own task and hand finished replies over through
  `source`, for example from a mutex-protected mailbox it owns.
- **Source.** `source` returns at most one reply per call; the body stays valid until
  the next call. It receives the server's poll interval and the document the shown
  screen needs (`want`) to schedule its requests (an action, the summary, voice, then
  that document, as `main.lua` does; a new screen's document at once). Missing source:
  no data, the header shows WAITING.
- **Setup.** `setup` is called on every tick (and once at create) and must not block;
  returning false keeps the last state. A changed state is copied into the model
  (text cleaned) and Home refreshed. Its `retry_at_ms` uses the controller's clock.
- **Voice and actions.** `voice` is polled like `setup` (its `last_at_ms` on the
  controller's clock); a changed state is copied into the model. `act` receives
  the incident to acknowledge, the profile to re-check, voice on/off and volume, a test
  or a refresh; the answers to acknowledging and re-checking come back through `source`
  as `SENTINEL_DOC_ACK` and `SENTINEL_DOC_RECHECK`. One of those is under way at a time
  ("Already sending - wait").
- **Ownership.** The controller borrows `ui`, claims its one application event
  callback and its pointer observer, and owns its model, binders, views and timer
  (about 30 KiB of views and 60 KiB of binder tables, on the heap).
- **Errors.** Create returns `ESP_GSP_ERR_INVALID_ARG` (NULL `ui`, `config`, `clock`
  or output), `ESP_GSP_ERR_NO_MEM`, or a GSP registration error; the output is
  cleared on failure. Scene update failures stay pending and are retried on the next
  tick; the latest one is in the snapshot's `last_error`.
- **Destroy.** Detaches the event callback, deletes the timer and frees. As in the
  template, deleting a timer does not join a callback already selected to run:
  quiesce GSP first. A failed cleanup keeps the handle for retry.

## Scene and binder

`ui/main.json` is generated: `python ui/gen_home.py` rewrites it (with
`private/caption_font.h` and `private/page_scene.h`) and `python ui/gen_home.py --check`
fails when one is stale (wired into `tools/quality/policy.json`). Geometry is taken from
`sentinel_base.lua`, `sentinel_home.lua`, `sentinel_lab.lua`, `sentinel_ops.lua`,
`sentinel_widgets.lua` and `main.lua`; label baselines are calibrated against the
owner-approved renders (`01-home.png` .. `09-takeover.png`), which lay the pages out as
`board_preview.py` does: a flex column with 10 px gaps and CSS line heights (19.6 px for
a section label, 25.2 px between wrapped 18 px lines), Lua coordinates inside each panel.

The Mosaico GSP bundle holds one scene, so every screen lives in it: Home's objects in
one group, and the page layer (hidden on Home) with the strip and one clipped viewport
(the body) whose single scroll container holds a hidden group per screen. A screen is a
column of blocks, each a group with a dynamic `y` and a visibility bind; the binder
shows the blocks in use and places them 10 px apart, like the Lua flex column, and
scrolls by moving the one container. Every screen is authored with as many slots as its
document can fill (30 system rows, 15 open incidents and 5 resolved, 8 profiles, 14
requirements, 8 inventory and fact rows, and so on: the server's own bounds), and the
binder hides the slots not in use.

How the HUD maps onto GSP 1.5.1:

- Ring segments are arcs with a dynamic `start_angle`, a value of 0..360 degrees and a
  dynamic theme colour each; 24 slots per ring, unused slots at value 0 (nothing
  drawn). A problem's glow is a wider arc under the segment at opacity 46.
- Ticks are 1-degree arc slices as long as the tick; the thin circle and the accent
  are arcs. The leader is two line shapes and a circle.
- A text-bound label cannot change colour at runtime in GSP 1.5.1 (dynamic themes
  are ignored on it), so each multi-colour text is one label per colour: the binder
  writes the text into the wanted one and empties the others. GSP draws an empty
  runtime text with a space, so every runtime charset includes the space.
- The binders remember what the scene shows and send only differences, whole groups at
  a time (a ring slot, a set of colour variants, a row), at most `updates_per_tick`
  (default 40) per tick, so a burst never overruns the device's GSP command queue
  (`CONFIG_ESP_GSP_QUEUE_DEPTH` 64 in `sdkconfig.application.defaults`). They start from
  the scene's authored defaults (documented in `gen_home.py`): keep both in step. The
  page binder keeps a hash of each text and reads the text from the controller's views
  when it sends it; a hidden screen's properties are left alone until it shows again.
- The SYSTEMS caption is a runtime text (authored empty, written by the binder) so
  that the setup guide can take its place; the guide's lines are colour variants
  like any other text.
- What GSP 1.5.1 allows, observed while building the pages (`gen_pages.py` explains
  each primitive): at most 255 dynamic themes (Home takes 104, the pages 131: the
  readiness segments, the gauges, two arcs) and at most 256 component instances, which
  every named arc costs (Home 97, the pages 137: segments and gauge ticks, the only arcs
  whose start moves). A container's fill and a static label's colour can follow a
  colour bind instead of a theme (`set_color_rgb888`), but an arc cannot (the runtime
  rejects the bundle), so a status ring is four hidden groups of fixed arcs, one per
  look, and a border whose colour changes is one border-only overlay per colour. A
  container's dynamic `h` repaints only its authored bounds and its border ignores it,
  so nothing changes size: a panel as tall as its data is a bordered rectangle as tall as
  the panel can get, clipped below the rounded top and moved so that its bottom edge is
  the panel's, under a fixed cap (`vcard()`); a bar is a fill sliding inside a clipping
  container. Runtime text is at most 63 bytes, one line per label. Image tints have
  runtime setters (the tabs' icons).
- Hit testing, observed in GSP 1.5.1: among overlapping style-less hotspots the
  earliest in the object list takes the tap, and a styled container takes taps even
  without a callback. So the callout and chip hotspots precede the ring hotspot, the
  styled chip and badge carry their own callbacks, and the leader group is drawn
  before the ring hotspot. A tap also falls through a styled container that has no
  callback to the controls under it, while a later styled control with a callback
  wins over earlier style-less ones. So the takeover's root (the last object) has a
  callback of its own and absorbs every tap; its subject hotspot is styled (a
  transparent background) and its buttons are styled containers. `tools/sim/capture.py`
  taps every control, and taps Home's under the takeover, to catch a change in this
  behaviour.
- Hidden groups take no taps; a clipping container clips its children's taps too, so a
  row scrolled out of the body cannot be tapped; border overlays and other styled
  children without a callback let taps through to their tap target (a row, a card, a
  button), which carries the callback.
- The takeover is one hidden container over every screen (the Mosaico GSP bundle holds
  one scene). Its waveform bars have bounded dynamic `h` and `y`; while Sentinel speaks
  each swings (alternating, forever) between its height in 09-takeover.png and the
  one half a turn of the Lua wave later. That is 32 animations, GSP's whole pool
  (`CONFIG_ESP_GSP_MAX_ANIMATIONS`), so the binder stops Home's accent before the
  bars start and turns it again only once every bar is stopped and set flat.
- The caption is two left-aligned lines moved together (dynamic `x`) so that the
  block is centred as the board's LVGL label is; `caption_font.h` (the face's
  advances at 16 px, generated from the TTF) gives the widest line's width.

## Host simulator

`host/` builds the same controller and binder with GSP's `sim_bridge` and feeds it
from fixture files (`host/fixture_source.c`), configured through the environment:

| Variable | Values |
| --- | --- |
| `SENTINEL_FIXTURES` | Directory with `summary.json`, `systems.json`, `voice.json` and the screens' documents (`incidents.json`, `incident-<id>.json`, `system-<kind>-<id>.json`, `readiness.json`) (default: `fixtures/critical`) |
| `SENTINEL_LINK` | `up` (default), `down` (never answers: NO DATA), `drop:<s>` (answers, then not: STALE) |
| `SENTINEL_VOICE` | `on` (default), `off` |
| `SENTINEL_VOICE_FIXTURE` | A voice reply to play instead of the directory's `voice.json` (`fixtures/voice/*.json`) |
| `SENTINEL_SPEAK_S` | How long the stub player speaks a batch (default 8) |
| `SENTINEL_ACK` | How Sentinel answers hold to acknowledge and to re-check: `ok` (after 1.5 s, default: the fixture's incident as acknowledged, the profile as just evaluated), `slow` (never), `fail:<status>` |
| `SENTINEL_TRACE` | `1`: each answer of the fixture player on stderr |
| `SENTINEL_SETUP` | `configured` (default: plays the fixtures), `paired` (set up, no answer yet), or a setup state with sample details: `missing`, `bad-server`, `no-code`, `no-wifi`, `wifi-joining`, `wifi-failed`, `pairing`, `pair-retry`, `code-rejected`, `token-rejected` |

Spoken alerts and actions go through `host/sim_link.c`: the model's real voice state
machine on the fixture's voice reply, clips "fetched" at once, a stub player that
speaks a batch for `SENTINEL_SPEAK_S` and confirms it, and scripted answers to
acknowledging and re-checking. It logs what the link would send (`voice play
chime=critical clips=1 volume=100 buzz`, `voice report {"ids":[41],"ok":true}`, `ack
inc_...`, `recheck <name>`, `voice set on=1 volume=60`, `voice test asked`, `refresh`),
and the adapter logs each screen shown (`navigate systems`, `navigate system
host_...`).

Every bridged setter is a synchronous request that costs about one simulator frame,
so a cold first paint takes one to two seconds in the simulator; on the device a
setter is a queue push.
