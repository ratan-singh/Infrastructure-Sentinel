# ADR-0017: Board console v2

- Status: Accepted (2026-11-25; the board app regenerated in the style of the refreshed dashboard, ADR-0016).
  Supersedes ADR-0014's layout
  and navigation; its actions, staleness rules and proof by simulation still hold.

## Context

Console v1 (ADR-0014) was correct but plain: one column of text and buttons. The dashboard now shows the lab as
cards, tiles, bars and UP / DOWN tiles, and the board should match. The board is a 480 x 480 touch
screen driven by a Lua LVGL binding; nobody can capture its screen remotely, so the look must be designed and checked
without seeing it, and only with widgets this firmware is known to run.

## Decision

**Layout** (pixels on the 480 x 480 screen): a top bar (back, title, a LIVE / STALE / NO DATA pill that opens More),
the alert strip under it on every screen (solid red while a critical incident is unacknowledged), a scrollable body,
a notice line, and five tabs: Home, Systems, Alerts (with the open count), Ready, More.

| Screen | Content |
|---|---|
| Home | verdict card (all operational / N need attention / N critical, tinted by level), Hosts / Services / Alerts tiles, readiness row, a card per host (CPU, RAM, disk, temperature or swap: value, detail and bar), a tile per service (UP, WARN, DOWN on solid red, NO DATA; latency and type) |
| Systems | every host and service, worst first, with a state stripe |
| Host | header, why it is not healthy, four large tiles with bars, last hour (CPU and RAM lines with average and range), inventory and kernel rows, facts |
| Service | header, status and latency tiles, answered share with a strip of the last 24 results, last hour, what was observed and expected, facts (Jenkins details) |
| Alerts / Incident | rows with a severity stripe; the incident card (tinted), acknowledgement, the stored AI summary in its own card (advisory), evidence and timeline, **hold to acknowledge** |
| Ready / Profile | profile cards with verdict and counts; the verdict banner, requirements with their dots and fixes, **hold to re-check** |
| More | connection, server, last problem, refresh, close the app |

**The board never judges.** Every colour is a level the server's rules produced (`ok`, `warn`, `crit`) or grey when
the data is not live; the server sends numbers and levels (`tiles`, `rows`, `strip`, `series`, see `api-v1.md`) beside
the v1 text fields, so v1 keeps working against the same server.

**Updated in place.** Each screen is built once and its labels, colours and bar widths are then updated as data
arrives (only what changed is touched). The body is rebuilt only when what it lists changes (items appear or go, a
section appears, an action becomes available), never while a finger holds a hold button. A screen therefore no longer
jumps back to its top every poll while being read.

**Widgets:** only those other apps already run on this firmware (objects, labels, buttons, flex column, scroll,
styles, scalable fonts at 16, 20, 24 and 36 px), plus `set_size` (a documented core method) for bar fills, and the
line widget for sparklines, which is only ever created and updated inside `pcall`: on firmware without it the card
shows its numbers alone. Bars are two rounded rectangles (an LVGL bar's indicator colour cannot be set through the
binding). No symbols or non-ASCII glyphs; texts are fitted to their space with cautious character widths.

**Modules and the script size limit.** The board refuses to start a Lua script above a size it does not document:
the first v2 deploy, one 76 KB `main.lua`, failed with "Lua script size invalid: 76283 bytes" (v1's 35.7 KB ran). The
app is therefore split into modules beside the entry, loaded with `require` (the runtime puts the script's folder on
`package.path`, per the platform's package authoring guide): `main.lua` (state, network, shell, loop),
`sentinel_base.lua` (constants and pure helpers), `sentinel_widgets.lua` (cards, bars, updates), `sentinel_lab.lua`
(Home, Systems, host and service pages) and `sentinel_ops.lua` (Alerts, Ready, More). They share one `app` table.
Every file stays at or under 32 KiB; the deploy tool refuses a larger one, and a test checks it.

**Proof without the screen:** the real `main.lua` and `net.lua` run under Lua 5.4 against the real API
(`tests/test_board_runtime.py`): every screen, both actions, staleness, the in-place updates and the firmware without
the line widget. The harness loads the modules as the board does, with strict globals (reading or assigning an
undefined global fails the test), which caught two cross-module mistakes during the split. The same harness records every widget's position, size, colour, font and text, and
`tests/board_preview.py` renders that as HTML (`BOARD_PREVIEW_DIR=<dir>`), so the layout was reviewed as pictures,
including against the live lab (read-only), before deploying.

## Consequences

- The board reads like the dashboard; navigation is one tap to any section.
- The preview approximates the board's font (Noto Sans SC there); spacing was chosen with margin, but the look on the
  real screen and touch targets still need checking by a person at the board.
- The server's console replies grew (numbers beside text) but stay far below the 16 KB read buffer.
