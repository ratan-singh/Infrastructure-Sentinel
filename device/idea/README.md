# Infrastructure Sentinel board console

Published on mosaico.ai as [IDEA 200358](https://mosaico.ai/en/community/axmUySVXVeQZ): to install it, type 200358 in Vibe
Mode (Add Idea).

The board console of Infrastructure Sentinel as a native ESP-Mosaico IDEA: **Home**,
the "Arc Reactor" HUD of console v3 (Sentinel ADR-0022), the **screens behind it**
(Systems, a host, a service, Alerts, an incident, Ready, a profile, More) with the five
tabs, back and the strip, **spoken alerts** (ADR-0021) and the **takeover** that covers
the screen while a critical alert is spoken, ported from the Lua board app to a GSP
1.5.1 scene and portable C. The same scene and C code run in the PC simulator and on
ESP-Mosaico. Created from the Hello World template with `python mosaico.py project init`.

Home shows one outer ring segment per host and one inner segment per service in the
server's order (worst first, starting at two o'clock), a tick ring, an accent arc
that turns while data is live, the number of healthy systems with a chip for open
incidents or the connection, the worst system called out at two o'clock with its
reason, voice-alert state, and HOSTS, SERVICES and READY readouts. Normal is ice
white and steel; amber and red appear only for Sentinel's own warnings and critical
levels; everything turns grey when the data is not live.

The screens are the Lua console's (`sentinel_lab.lua`, `sentinel_ops.lua`, `main.lua`):
**Systems** lists hosts and services worst first with status rings; a **host** has four
270-degree gauges (the temperature limit ticked), a panel per reason (a percentage gets
a bar and the line it must drop below to clear), the last hour, inventory and facts; a
**service** its status, latency, the share of recent runs that answered, the last hour,
what it observed and its facts. **Alerts** lists incidents open first; an **incident**
has a 240-degree gauge of its metric with the clear line (parsed from its summary), the
timeline, the suggested check (shown, never run), HOLD TO ACKNOWLEDGE or who
acknowledged, and the evidence. **Ready** has a segmented ring per profile; a
**profile** its requirements and HOLD TO RE-CHECK NOW. **More** has voice alerts on/off,
volume 60/80/100 and a test, the connection with its poll ring and REFRESH, the last
problem, the server, the board's name and the version, and how to pair the board again.
Every control opens what its Lua control opens (the rings, the callout, the readouts,
the chip, the takeover's subject, rows, cards, the strip, tabs, back); long screens
scroll with a drag, as the Lua body does. Each screen asks Sentinel for its own document
when it opens and then every poll, after the summary and what to say, one request at a
time.

Spoken alerts: after each summary the board asks Sentinel what to say, plays up to
three announcements as one batch (a chime, a buzz for critical, then Sentinel's MP3
clips) and confirms them; a repeat is confirmed, not replayed, and a failure is
reported so Sentinel retries it. Voice is on at 100 % until changed on More (the board
keeps on/off and volume 60/80/100 in its own NVS namespace). While a critical alert is spoken, and for 45 s after, the
takeover shows it: the subject, the sentence, a moving waveform, HOLD TO ACKNOWLEDGE
(when the alert names an incident and the data is live) and LATER, or CLOSE.

## Run it

From the workspace root, after `idf.py -C projects/sentinel_console -D IDF_TARGET=esp32s31 reconfigure`
(it installs ESP-GSP and cJSON):

```sh
python mosaico.py project sim --project projects/sentinel_console --interactive
python mosaico.py project sim --project projects/sentinel_console --headless --duration 3
```

The simulator runs the device's controller and model, fed from fixture files
instead of the network. Choose the data with environment variables (details in
[`app_sentinel`](components/app_sentinel/README.md#host-simulator)):

```sh
SENTINEL_FIXTURES=$PWD/projects/sentinel_console/fixtures/warnings \
  python mosaico.py project sim --project projects/sentinel_console --interactive
SENTINEL_LINK=drop:2 ...   # answers for 2 s, then STALE (grey) after the stale window
SENTINEL_LINK=down ...     # never answers: NO DATA
SENTINEL_SETUP=no-code ... # a setup state of the device link: the guide inside the rings
SENTINEL_VOICE_FIXTURE=$PWD/projects/sentinel_console/fixtures/voice/reminder.json \
  SENTINEL_SPEAK_S=20 ...  # a critical reminder spoken for 20 s: the takeover
SENTINEL_ACK=slow ...      # hold to acknowledge never answered (fail:409 refuses it)
```

`SENTINEL_SETUP` shows each state of the device link without a network:
`missing`, `bad-server`, `no-code`, `no-wifi`, `wifi-joining`, `wifi-failed`,
`pairing`, `pair-retry`, `code-rejected`, `token-rejected` and `paired` (set up,
waiting for the first answer).

`fixtures/` holds synthetic replies with made-up names: `healthy`, `warnings`
(degraded systems, open incidents; 5 s poll and 10 s stale window so staleness is
quick to see) and `critical` (the data behind the owner-approved renders), each with
the screens' documents (`incidents.json`, `incident-<id>.json`,
`system-<kind>-<id>.json`, `readiness.json`, written by `tools/sim/make_fixtures.py`;
`--check` reports stale ones), and `voice/` voice replies for the takeover (`opened`,
`escalated`, `reminder`, `no-incident`). Replies saved from a real server can be used in
place, without copying them into the project: the fixture player also reads
`device-summary.json`, `device-systems.json` and `device-voice.json`.

Screenshots of every state, from this directory: Home in every link and setup state
with a tap on each Home control checked against the screen it opens; the takeover's
taps and holds (nothing under it may react); a tour of every screen in the healthy,
warnings, critical and not-live states (`pages-*-<screen>.png`); every tab and back from
every screen, the strip, rows and cards; holding to acknowledge and to re-check; More's
controls; and scrolling (a drag, then a row tapped where it scrolled to):

```sh
python tools/sim/capture.py                    # build-sim/captures/*.png
python tools/sim/capture.py --only pages-critical nav
python tools/sim/capture.py --fixtures DIR --name lab   # a local reply folder too (every screen)
python tools/sim/compare.py --references DIR   # beside the approved renders: build-sim/compare/*.png
```

Model, screens, voice/takeover and link unit tests (plain C, no GSP, no network: the
link's run against a scripted fake server, clock, store, Wi-Fi and player):

```sh
cmake -S components/app_sentinel_model/test/host -B build-test
cmake --build build-test && ctest --test-dir build-test --output-on-failure
cmake -S components/app_sentinel_link/test/host -B build-test-link
cmake --build build-test-link && ctest --test-dir build-test-link --output-on-failure
```

## Layout

| Path | Purpose |
| --- | --- |
| `components/app_sentinel_model` | Portable model: parses the device API replies (cJSON) into every screen's view, navigation, the takeover; the spoken-alert state machine |
| `components/app_sentinel` | Console controller (navigation, taps, scrolling), scene binders, generated scene, fonts, icons; `host/` simulator adapter |
| `components/app_sentinel_link` | Device link: Wi-Fi, pairing, token storage, HTTP polling of the summary and the shown screen's document, spoken-alert requests and clips, acknowledging, re-checking (portable core + ESP-IDF adapter) |
| `components/app_iris_pointer` | Test hook: ESP-Iris pointer/v1, touches injected over USB (device only) |
| `components/app_sentinel_audio` | The speaker: chime, buzz, MP3 clips (ESP-IDF, BSP, esp_audio_codec) |
| `components/app_display` | BSP display and optional touch for GSP (template; PSRAM DMA to the panel, one draw stripe) |
| `components/app_memory` | Memory policy (cJSON and application data in PSRAM) and the `sentinel_mem` heap watch (device only) |
| `components/app_config` | Vibe Mode Wi-Fi read (template) |
| `main` | Device startup and composition only |
| `fixtures/` | Synthetic replies for the simulator and the tests |
| `tools/sim/capture.py` | Simulator screenshots and tap, hold and drag checks |
| `tools/sim/compare.py` | Captures beside the approved renders (renders not in the project) |
| `tools/sim/make_fixtures.py` | Writes the screens' synthetic fixtures |

Dependencies: `main -> app_sentinel -> app_sentinel_model -> cJSON`,
`app_sentinel -> ESP-GSP`, `main -> app_display -> BSP/ESP-GSP`,
`main -> app_sentinel_link -> app_sentinel_model, app_config, esp_mosaico_app_recovery,
esp_wifi, esp_http_client, nvs_flash, mbedtls`, `app_config -> esp_mosaico_app_recovery`,
`main -> app_sentinel_audio -> BSP (esp_codec_dev, motor), esp_audio_codec`,
`main -> app_iris_pointer -> ESP-GSP, esp_iris`, `main -> app_memory -> cJSON`.
No component depends on `main` or on a sibling it does not name; the link, the
speaker and Home meet only in `main`. Public headers live in `include/`, private state in
implementation files; each component README holds its contracts.

## Device status

The device build runs the whole chain: `app_sentinel_link` reads the Wi-Fi saved in
Vibe Mode and the shared information `sentinel_server` and `sentinel_code` (Vibe Mode
> Settings > Shared information), joins Wi-Fi, exchanges the code for a device token
(`POST /api/v1/device/pair`, Sentinel core 0.15.0 or later), keeps the token in this
app's own NVS namespace, and polls the summary, voice and systems endpoints for Home.
Until then Home shows the setup guide for the state the board is in (and the other
screens' strip its word). To set up a
board: create a code in the Sentinel dashboard (Admin > Boards > Pair a board) or
with `sentinel device pair-code --name NAME`, save both values in Vibe Mode, then open
Sentinel. Details: [`app_sentinel_link`](components/app_sentinel_link/README.md).

Test hook: the app registers ESP-Iris's optional `pointer/v1` RPC profile (service
`0x1001`, method `1`), so a host can tap, hold and drag the running console over USB
(details: [`app_iris_pointer`](components/app_iris_pointer/README.md)).

Not ported from the Lua console: CLOSE APP on More (the IDEA is the board's only app;
PAIR AGAIN shows how to pair the board again instead) and Home's back leaving the app
(it does nothing).

Needs a board to validate: the screens on the device renderer (about 2,400 scene
objects, mostly hidden; switching screens sends up to a few hundred properties at 40 per
50 ms tick through a 64-deep GSP queue), scrolling with a finger (GSP's pointer observer
on the CO5300 touch path, the 16 px drag threshold against the tap slop), hold to
acknowledge and to re-check on the panel, re-check's 90 s read timeout, the heap the
console takes (about 150 KiB: model, views, binder tables; PSRAM), `esp_gsp_inject_touch` from
Iris's task (pointer/v1), Wi-Fi join, reasons and reconnects on the real driver,
`esp_http_client` against a real server (timeouts, 16 KiB cap, Retry-After, clips up
to 512 KiB), NVS persistence across reboots, PSA SHA-256, internal RAM headroom with
Wi-Fi, GSP and the audio task together (Memory, below), the Iris TCP transport now
that a station interface exists, and spoken alerts on the speaker: loudness at 60/80/100 %, the
ES8311 mono path at 24 kHz, the chime and clip edges, the vibration motor, MP3 decode
time, latency from Sentinel's answer to the first sound, and the takeover's
waveform animations on the device renderer (32 at once, GSP's pool).

Memory: the first hardware run froze the panel: internal RAM (one 512 KiB DMA-capable region
on the ESP32-S31, about 420 KiB of it heap) fell to a few hundred bytes free, so the
display's per-frame internal DMA bounce buffers (up to ten of 8 KiB) could not be
allocated and every frame failed; the link most likely stalled for the same reason
while a clip played (the MP3 decoder took the rest, and Wi-Fi/lwIP buffers had to be
internal). The console now leaves internal RAM to the drivers: the panel
DMAs straight from PSRAM and the presenter keeps one draw stripe
([`app_display`](components/app_display/README.md)); cJSON trees, the link's state,
the audio task's stack and buffers go to PSRAM; `malloc()` above 2 KiB takes PSRAM first
(`sdkconfig.defaults`); the speaker stays open between alerts with
its amplifier off. `sentinel_mem` lines (every 15 s, at once after a failed render)
and `mosaico.py iris memory` show the headroom on a board
([`app_memory`](components/app_memory/README.md)).

`idf.py app` builds the application image; the installable bundle comes from
`idf.py -DESP_IRIS_PYTHON=<iris venv python> system-update-bundle` (bundles carry no
bootloader). A full `idf.py build` currently stops in the bootloader size check
(0x6120 bytes for 0x6000 at partition-table offset 0x8000); the unmodified template
fails identically, so it is a template/BSP configuration issue to settle before
device delivery. With Wi-Fi and HTTP the application image (about 1.9 MB) is larger
than the retained `vibe_mode` slot, so the size check warns about that partition;
the image is only ever installed to `main_app` (13 MB), which it fits. Install through the product
CLI only, after simulator validation:

```sh
python mosaico.py recover
python mosaico.py iris system-update --project projects/sentinel_console
```

Run `recover` before the first install on a blank or unverified device. Use
`system-update` for new apps or changed resources/layouts; `app-update` only for
code changes with an identical full partition table and resources.

To add an Iris UART link, run from this directory with ESP-IDF activated:

```sh
idf.py -B build-uart -D SDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.application.defaults;sdkconfig.uart.defaults" build
```

For USB Serial/JTAG, replace `uart` with `usj` in the build directory and overlay
filename. These optional overlays retain the default transports. UART uses the
UART0 console pins at 115200 baud. Separate build directories keep each generated
`sdkconfig` independent; changing defaults does not override an existing config.

## Conventions

`project sim` discovers the scene under `components/*/ui/main.json` and runs the
PC backend next to it; `--scene PATH` previews a scene without C callbacks. The
Home scene is generated: edit `components/app_sentinel/ui/gen_home.py`, run it, and
commit both (`--check` reports a stale scene; see `tools/quality/policy.json`).

When adding behaviour, keep `main` as a composition root. Add cohesive `app_*`
components only for independent responsibilities, declare public/private CMake
dependencies explicitly, and keep the graph acyclic. Avoid cross-module globals;
pass handles, context and value snapshots. Keep each public API comment within
three lines; put ownership, lifecycle, threading and timeout contracts in the
component README, units and ranges beside fields. Third-party dependencies retain
upstream names; pins and overrides live in `main/idf_component.yml`; never edit
`managed_components/` in place.

Keep credentials out of source, sdkconfig defaults, logs and UI diagnostics.
Git, editor and hook entry files stay at the root; format rules, project policy and
setup instructions live in `tools/quality/`. Formatter and static-analysis success
alone does not establish architecture or API contracts.
