# ADR-0022: Board console v3, the "Arc Reactor" HUD

- Status: Accepted (2026-11-27). A more eye-catching, futuristic board UI without stock AI-looking colour themes: four
  concepts and then two full nine-screen sets were compared on a design canvas, and concept A ("Arc Reactor HUD",
  instrument palette) was chosen and built. Builds on ADR-0017 (console v2), ADR-0014
  (console screens) and ADR-0021 (spoken alerts).

## Context

Console v2 was a clean card layout. The goal was a board that looks like a heads-up display while staying
readable at arm's length, and specifically not like a stock "neon cyan and magenta" AI theme. The board's LVGL binding
(per its documentation) has arcs and spinners but no way to colour them; it documents line widgets with a colour,
images, opacity, hidden objects and TTF fonts loaded from a path. The app's files must each stay at or under 32 KiB.

## Decision

**Instrument palette ("dark cockpit").** Normal is quiet: ice white `#c9d6df` and steel `#6f808c` on blue-black
`#080b0e`. Colour appears only for Sentinel's own levels: amber `#f0a830` for warnings, red `#ff5a48` for critical. One
pale steel-blue accent `#8cc8dc` marks what is selected or live. Data that is not live is grey, as before. The board
still never judges: every colour is the level Sentinel's rules gave.

**Screens.**
- **Home (the HUD):** an outer ring with one segment per host and an inner ring with one per service, in the server's
  order (worst first) starting at two o'clock; a tick ring; an accent arc that turns while the data is live; in the
  centre how many systems are healthy ("17 OF 18 HEALTHY") and a chip for open incidents or the connection; the worst
  system called out at two o'clock with its reason; voice alerts top left; HOSTS, SERVICES and READY below. A problem
  segment glows (a wider, faint line under it). Home has no strip: its centre says what the strip would.
- **Systems:** hosts and services in two lists with status rings, worst first.
- **A host:** four 270-degree arc gauges (with the temperature limit marked when the server states it), a panel per
  reason (a percentage gets a bar and the line it must drop below to clear), the last hour, inventory, facts.
- **Alerts, an incident:** open incidents first; an incident with a 240-degree gauge of its metric and clear line
  (parsed from its summary, e.g. "swap 99.4% (expected < 95% to clear)"), the timeline, the suggested check (never run
  by Sentinel), hold to acknowledge or who acknowledged.
- **Ready, a profile:** one segmented ring per profile (a segment per requirement, coloured by result).
- **More:** voice on/off switch, volume 60/80/100, test; connection with a poll ring; server and version.
- **Takeover (new):** while the board speaks a critical alert, and for 45 s after, the whole screen shows it: the
  subject, the sentence that was spoken, a voice waveform, hold to acknowledge (when Sentinel named the incident and the
  data is live) and Later.

**Drawing.** Rings, arcs, gauges, ticks and the navigation icons are polylines with the line widget (a point at least
every 4 degrees), created inside pcall like v2's sparklines: on firmware without the line widget, the numbers carry
the screens alone. Hiding uses the documented `HIDDEN` flag; the body moves with `set_pos` between Home (full width)
and the other screens (inside a 24 px gutter, clear of the rounded corners).

**Type.** Orbitron Bold (shipped as "Sentinel Display Bold": a subset is a modified font, and Orbitron's licence reserves its name) for titles and numbers, Rajdhani SemiBold and Bold for words: both SIL Open Font License,
subset to printable ASCII (about 11 KB each), shipped in the app's `fonts/` folder (licences in
`device/fonts/`), loaded with `lvgl.font_load(path, opts)` as the board's own TTF test does. A face that
cannot load falls back to the board's font at the same size.

**Server additions (backward compatible).** The device summary adds `readiness_counts` (every profile by verdict, for
READY x/y); each voice item adds `said` (the spoken sentence, ASCII, at most 200 characters) and `incident` (its id,
except for tests), for the takeover.

**Checking a deploy without seeing the screen.** The app writes `cache/sentinel/diag.json` (version, which faces
loaded, the last screen error; no secrets, no replies), readable with the board's file API.

## Consequences

- The app is 11 files: 9 Lua modules (each under 32 KiB) and 3 fonts; the deploy tool uploads `fonts/` first.
- Allowed board calls grow by `math.pi/cos/sin/abs`, `obj:add_flag` and `obj:set_pos`; the tests pin them.
- Ring segments are recoloured in place each frame; the body is rebuilt only when what it lists changes (as in v2).
