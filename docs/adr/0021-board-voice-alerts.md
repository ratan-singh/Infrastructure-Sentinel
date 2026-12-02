# ADR-0021: Spoken alerts on the Mosaico board

- Status: Accepted (2026-11-26; voice alerts on the board, to hear about problems when not looking at the dashboard
  or Telegram). Builds on ADR-0011 (notifications) and ADR-0014 / ADR-0017 (board console).

## Context

The board has a speaker (ES8311), a vibration motor and a Lua `audio` module. Earlier experiments with speech on this
board settled what works: the player streams **MP3** over HTTP (it has no WAV/PCM decoder), `output:play_tone` works,
and speech is too quiet at volume 100 unless the clip is boosted. The first voice tried was OpenAI `gpt-4o-mini-tts`,
voice `alloy`, announcement-style. The board cannot be called: it polls. Works runs one app at a time, so the Sentinel
app is either on screen or not running.

## Decision

**A notification channel of kind `board`, pulled by the board.** It is routed like Telegram: its minimum severity,
quiet hours for warnings, the cooldown for reopened incidents, a reminder every hour (at most 6) while a critical
incident is not acknowledged, and resolved notices. Its messages wait in the same outbox, PENDING, until the board
collects them; SENT means *the board played it*, and the delivery history shows what was said. The dispatcher never
sends them, and they do not count as overdue: an absent board must not hold up the other channels or degrade
self-health.

**What is said is written by Sentinel, deterministically.** For example (the "announcer" wording; see the update
below for the default):
"Sentinel alert. Critical: board ping failing. connection failed: No route to host. Since 17:47."
"Sentinel reminder. board ping failing is still critical after 2 hours, and not acknowledged."
"Sentinel. Resolved: board ping failing, after 17 hours 38 minutes."
Names are read as words (`lab-pi-1` as "lab pi 1"), a summary loses its rule ("(expected ...)"), and the likely cause
is added when correlation knows it. The board shows a short line with it ("CRITICAL board-ping failing").

**Chime first, voice second.** The board plays a chime (`play_tone`: no network, no provider), different for
critical (with a short buzz of the vibration motor), warning, resolved and test, then streams the clip. Without a
clip (AI off, the provider down, the channel set to chime only) the chime and the text are the alert.

**The voice.** Clips are made in Sentinel's own code: the speech
API's PCM, about +8 dB with a look-ahead peak limiter (peaks at -1 dBFS), 24 kHz mono MP3 encoded by `lameenc`
(LGPL-3.0-or-later; the one new dependency; a small C extension with wheels for Linux and macOS). Speech needs the AI
provider to be enabled (`SENTINEL_AI_ENABLED` and its key file), the switch that lets incident text leave the core;
`SENTINEL_VOICE_MODEL` and `SENTINEL_VOICE_NAME` choose the model and voice. Only the sentence is sent. This is not AI
in the sense of ADR-0008: nothing is generated or decided, and a missing clip changes nothing but the sound. The
notification code still never imports the AI package (tests/test_boundaries.py); it reads the key file itself. Clips
are made in the background, at most 60 an hour, an identical sentence once; the board waits up to 20 s for one.

**Clips without a token.** The board's player cannot send an Authorization header, so a clip is served at
`/api/v1/device/voice/clips/<name>.mp3` where the name is 22 random characters. Clips live 15 minutes,
in `<data>/voice` (folder 700, files 600), and are removed at start. The name is never logged (the access log shows
`***`), and guessing names is throttled like failed authentication.

**Relevance when the board collects.** The notifier's rules apply (news out of date is SUPERSEDED, never spoken),
plus two for the board: an incident someone has acknowledged is not announced (they know), and a test nobody
collects within 10 minutes is dropped. So a board that was off, or showing another app, says on its return only what
is still true, with its time.

**On the board** (console 2.1.0): after each summary (every 15 s) the app asks what to say, while it is open and voice
is on. Up to 3 announcements play as one batch, one chime, in their own async job (`sentinel_voice`), so the screen
and polling never wait for the speaker; the app then confirms. A repeat whose confirmation was lost is confirmed
again, not replayed. A failure (the speaker busy, say, because another app is speaking) is reported and Sentinel
retries after 30 s, 2 min and 10 min, then marks it FAILED. The More tab has a Voice alerts card: on or off, volume
60, 80 or 100 %, a Test button and what was said last; these settings stay on the board
(`/nand/cache/sentinel/voice.json`). Closing the app stops any sound.

**Where to manage it.** A board channel is added like any other: on the dashboard (Notifications, kind "Mosaico board
(spoken alerts)"), the API (`kind: "board"`, optional `speech`), or `sentinel notify add --kind board
[--chime-only]`. The channel's row shows whether the board is listening.

**Update (2026-11-26): the default voice.** After listening to samples, the voice `onyx` was chosen, delivered as
a calm, refined British AI butler, with matching words: "Pardon the interruption. Board ping is failing. Connection
failed: no route to host. This began at 17:47." / "A gentle reminder: board ping is failing, still critical after 2
hours, and no one has acknowledged it yet." / "Good news: board ping has recovered, after 17 hours 38 minutes." /
"If I may, a word of caution." for warnings. This is a style, not a copy of any real person's voice. It is the default
(`SENTINEL_VOICE_NAME=onyx`, `SENTINEL_VOICE_PERSONA=butler`); `SENTINEL_VOICE_PERSONA=announcer` with
`SENTINEL_VOICE_NAME=alloy` gives the plain announcement wording above.

## Consequences

- The board speaks only while its Sentinel app is open. Sentinel starts nothing on the board in the background and
  never touches other apps; the dashboard says when the board has not asked for a while.
- Everyone near the board hears critical alerts, and the hourly reminders, at night too, until someone acknowledges.
  Quiet hours apply to warnings only; acknowledging, turning voice off on the board or pausing the channel stops it.
- Each spoken alert is one request to OpenAI's speech API on the configured account (a fraction of a cent each).
- The board's announcements count as a delivery channel in self-health: if the board reports failures, delivery
  shows as failing there, as for Telegram.
