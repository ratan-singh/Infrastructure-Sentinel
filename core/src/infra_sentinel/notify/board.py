"""The board's spoken alerts (ADR-0021): a notification channel the board pulls.

Routing is the notifier's (severity, quiet hours for warnings, cooldown, hourly reminders while a critical incident
is not acknowledged, resolved notices): a `board` channel's messages wait in the same outbox, PENDING, until the board
collects them. While its Sentinel app is open with voice alerts on, the board asks for them after every summary
(GET /api/v1/device/voice), plays a chime and the spoken sentence, then confirms (POST /api/v1/device/voice/played):
the message is SENT, with what was said. A failure on the board (its speaker busy, say) is retried shortly, a few
times, then FAILED.

Relevance is re-checked when the board collects, as when the dispatcher sends: news that is out of date is SUPERSEDED,
never spoken. On top of the notifier's rules, the board does not announce an incident someone has acknowledged (they
know), and a test nobody collects within 10 minutes is dropped. So a board that was off, or showing another app, says
on its return only what still matters, with its time ("since 17:47").

What the board says is written here, deterministic and short, in the words of the configured persona (the default
is a calm AI butler, "butler"; "announcer" is the plain public-announcement wording). Only the voice comes from the
AI provider (notify.speech), made in the background while the board waits a few seconds; without it (AI off, provider
down, the channel set to chime only) the board plays its chime and shows the text. Clips are served without a token,
because the board's audio player cannot send one: each has an unguessable 22-character name and is deleted after 15
minutes.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from infra_sentinel.clock import Clock, isoformat_z
from infra_sentinel.config import Settings
from infra_sentinel.correlation import Relation, correlations, probable_cause
from infra_sentinel.db.repositories.incidents import IncidentRecord, IncidentRepository
from infra_sentinel.db.repositories.notifications import ChannelRecord, NotificationRecord, NotificationRepository
from infra_sentinel.notify import OPEN_EVENTS, relevance, told_from
from infra_sentinel.notify import speech as speech_mod

log = logging.getLogger(__name__)

ITEMS_MAX = 3  # announcements per collection; the rest follow on the next one
SAID_MAX = 200  # the spoken sentence (already ASCII), shown as the takeover screen's caption (console v3)
CLIP_TTL_S = 15 * 60
CLIP_WAIT_S = 20  # hold an announcement back this long while its clip is made, then speak it without one
RETRY_SOON_S = 3  # when something is held back, the board asks again this soon
TEXT_TTL_S = 10 * 60  # what to say is written once, and again if the board comes back after this long
TEST_TTL = dt.timedelta(minutes=10)
LISTENING_S = 120  # the board counts as listening if it asked within this long
SYNTH_PER_HOUR = 60  # clips made per hour at most (identical sentences are made once)
FAILED_RETRY_S = 60  # a failed clip is not tried again for the same sentence before this
BOARD_RETRY_S = (30, 120, 600)  # after a failure on the board; then FAILED
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22}")
CLIP_PATH = "/api/v1/device/voice/clips/"
TEST_TEXTS = {  # by persona (SENTINEL_VOICE_PERSONA)
    "announcer": "This is Sentinel. Voice alerts on this board are working.",
    "butler": "At your service. Sentinel voice alerts are online on this board.",
}
TEST_TEXT = TEST_TEXTS["announcer"]
TEST_SCREEN = "Voice test: alerts will sound like this"
SEVERITY_WORD = {"CRITICAL": "critical", "WARNING": "warning"}


# --- What to say ----------------------------------------------------------------------------------------------------


def _calm(text: str) -> str:
    """A shouted word (OFFLINE) is spoken, not spelled; short ones (API, HTTP) stay as letters."""
    return re.sub(r"\b[A-Z]{5,}\b", lambda m: m.group(0).lower(), text)


def spoken_name(name: str) -> str:
    """Names as a voice should read them: "lab-pi-1" -> "lab pi 1"."""
    return _calm(re.sub(r"[-_]+", " ", name))


def spoken_duration(delta: dt.timedelta) -> str:
    s = max(0, int(delta.total_seconds()))
    if s < 60:
        return "less than a minute"
    minutes, hours, days = s // 60 % 60, s // 3600 % 24, s // 86400

    def unit(n: int, word: str) -> str:
        return f"{n} {word}{'' if n == 1 else 's'}"

    if days:
        return unit(days, "day") + (f" {unit(hours, 'hour')}" if hours else "")
    if hours:
        return unit(hours, "hour") + (f" {unit(minutes, 'minute')}" if minutes else "")
    return unit(minutes, "minute")


def spoken_summary(summary: str) -> str:
    """An incident summary without its rule ("(expected ...)"), in words a voice reads well, kept short."""
    text = re.sub(r"\s*\([^)]*\)", "", summary or "").strip().rstrip(".")
    text = re.sub(r"(\d+)/(\d+)", r"\1 of \2", text)
    for unit, word in (("ms", "milliseconds"), ("s", "seconds"), ("min", "minutes"), ("h", "hours"), ("d", "days")):
        text = re.sub(rf"(\d)\s*{unit}\b", rf"\1 {word}", text)
    text = _calm(re.sub(r"\s+", " ", text))
    if len(text) > 120:
        text = text[:120].rsplit(" ", 1)[0]
    return text


def spoken_subject(incident: IncidentRecord) -> str:
    """What happened, as a clause: "board ping is failing", "lab pi 1 is offline", "lab pi 2 has stopped reporting";
    a title of another form is read as it is."""
    name, title, raw = spoken_name(incident.resource_name), incident.title, incident.resource_name
    if title == f"{raw} failing":
        return f"{name} is failing"
    if title == f"{raw} degraded":
        return f"{name} is degraded"
    if title == f"{raw}: no current data":
        return f"{name} has stopped reporting"
    state = re.fullmatch(re.escape(raw) + r" (OFFLINE|CRITICAL|DEGRADED|UNKNOWN)", title)
    if state:
        return f"{name} is {state.group(1).lower()}"
    return spoken_name(title)


def _first_upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def butler_text(event: str, incident: IncidentRecord, now: dt.datetime, tz: dt.tzinfo | None = None,
                cause: str | None = None) -> str:  # fmt: skip
    """The same news in the voice of a calm, discreet AI butler (persona "butler", the default)."""
    subject = spoken_subject(incident)
    sev = SEVERITY_WORD.get(incident.severity.value, "critical")
    summary = spoken_summary(incident.summary)
    detail = f" {_first_upper(summary)}." if summary else ""
    began = dt.datetime.fromisoformat(incident.started_at)
    if event == "opened":
        since = began.astimezone(tz).strftime("%H:%M")
        opening = "Pardon the interruption." if sev == "critical" else "If I may, a word of caution."
        text = f"{opening} {_first_upper(subject)}.{detail} This began at {since}."
    elif event == "escalated":
        name = _first_upper(spoken_name(incident.resource_name))
        text = f"Pardon the interruption. {name} is now critical.{detail}"
    elif event == "reopened":
        text = f"I'm afraid {subject} again.{detail}"
    elif event == "reminder":
        text = (f"A gentle reminder: {subject}, still {sev} after {spoken_duration(now - began)}, and no one has "
                "acknowledged it yet.")  # fmt: skip
    elif event == "resolved":
        end = dt.datetime.fromisoformat(incident.resolved_at) if incident.resolved_at else now
        text = f"Good news: {spoken_name(incident.resource_name)} has recovered, after {spoken_duration(end - began)}."
    else:
        raise ValueError(f"unknown event {event!r}")
    if cause and event in ("opened", "escalated", "reopened"):
        text += f" Most likely, {spoken_name(cause)}."
    return text.encode("ascii", "replace").decode("ascii")


def speech_text(event: str, incident: IncidentRecord, now: dt.datetime, tz: dt.tzinfo | None = None,
                cause: str | None = None, persona: str = "announcer") -> str:  # fmt: skip
    """The sentence the board speaks for one event about one incident, in the persona's words."""
    if persona == "butler":
        return butler_text(event, incident, now, tz, cause)
    title = spoken_name(incident.title)
    sev = SEVERITY_WORD.get(incident.severity.value, "critical")
    summary = spoken_summary(incident.summary)
    began = dt.datetime.fromisoformat(incident.started_at)
    if event == "opened":
        since = dt.datetime.fromisoformat(incident.started_at).astimezone(tz).strftime("%H:%M")
        text = f"Sentinel alert. {sev.capitalize()}: {title}. {summary}. Since {since}."
    elif event == "escalated":
        text = f"Sentinel alert. {spoken_name(incident.resource_name)} is now critical. {summary}."
    elif event == "reopened":
        text = f"Sentinel alert. {sev.capitalize()}: {title}, again. {summary}."
    elif event == "reminder":
        text = (f"Sentinel reminder. {title} is still {sev} after {spoken_duration(now - began)}, "
                "and not acknowledged.")  # fmt: skip
    elif event == "resolved":
        end = dt.datetime.fromisoformat(incident.resolved_at) if incident.resolved_at else now
        text = f"Sentinel. Resolved: {title}, after {spoken_duration(end - began)}."
    else:
        raise ValueError(f"unknown event {event!r}")
    if cause and event in ("opened", "escalated", "reopened"):
        text += f" Likely cause: {spoken_name(cause)}."
    text = re.sub(r"\.\s*\.", ".", text).replace(" . ", " ")
    return text.encode("ascii", "replace").decode("ascii")


def screen_text(event: str, incident: IncidentRecord) -> str:
    """The line the board shows while it speaks (ASCII, short)."""
    sev, title = incident.severity.value, incident.title
    text = {
        "opened": f"{sev} {title}",
        "escalated": f"CRITICAL {title} (escalated)",
        "reopened": f"{sev} {title} (again)",
        "reminder": f"REMINDER {title} - still {sev}",
        "resolved": f"RESOLVED {title}",
    }.get(event, title)
    text = "".join(c if 32 <= ord(c) < 127 else "?" for c in text)
    return text if len(text) <= 80 else text[:77] + "..."


def chime_for(event: str, severity: str | None) -> str:
    if event == "test":
        return "test"
    if event == "resolved":
        return "resolved"
    return "critical" if severity == "CRITICAL" else "warning"


def board_relevance(event: str, severity: str | None, incident: IncidentRecord | None,
                    history: list[tuple[str, str | None, str]]) -> str | None:  # fmt: skip
    """None if the board should say it now; otherwise why it is superseded (the notifier's rules, and: nothing is
    announced about an incident someone has acknowledged, except that it is resolved)."""
    why = relevance(event, severity, incident, told_from(history))
    if why is None and incident is not None and event in OPEN_EVENTS and incident.acknowledged_at is not None:
        return "acknowledged before the board said it"
    return why


def sweep(notes: NotificationRepository, incidents: IncidentRepository, now: dt.datetime, limit: int = 50) -> int:
    """Supersede the board's waiting messages that no longer matter, whether or not the board is there to collect them
    (run by the notifier every tick, so an absent board's queue holds only what is still true)."""
    count = 0
    for item in notes.due(now, limit=limit, pull=True):
        why = _why_not(notes, incidents, item, now)
        if why is not None:
            notes.supersede(item.id, why)
            count += 1
    return count


def _why_not(notes: NotificationRepository, incidents: IncidentRepository, item: NotificationRecord,
             now: dt.datetime) -> str | None:  # fmt: skip
    channel = notes.channel(item.channel_id)
    if channel is None or not channel.enabled:
        return "channel disabled"
    if item.event == "test":
        if now - dt.datetime.fromisoformat(item.created_at) > TEST_TTL:
            return "the board did not collect it within 10 minutes"
        return None
    if item.incident_id is None:
        return "not about an incident"
    incident = incidents.get(item.incident_id)
    return board_relevance(item.event, item.severity, incident, notes.sent_history(item.incident_id, channel.id))


# --- The board's voice desk -----------------------------------------------------------------------------------------


@dataclass
class _Clip:
    token: str
    state: str  # making | ready | failed
    at: float  # monotonic time when started


@dataclass
class _Said:
    text: str
    screen: str
    chime: str
    first_at: float  # monotonic time when first collected


class BoardVoice:
    """Collects the board's announcements, makes their clips and records what the board played. One per core
    process; the clip files live in `<data>/voice` (folder 700, files 600)."""

    def __init__(self, settings: Settings, clock: Clock, synthesize: Callable[[str], bytes] | None = None) -> None:
        self.settings, self.clock = settings, clock
        self.dir = Path(settings.data_path) / "voice"
        self.synthesize = synthesize or (lambda text: speech_mod.synthesize(settings, text))
        self.background = True  # tests make clips inline
        self.monotonic: Callable[[], float] = time.monotonic  # tests control the clip waits
        self.seen_at: dt.datetime | None = None
        self.last_speech_error: str | None = None
        self._clips: dict[str, _Clip] = {}
        self._said: dict[int, _Said] = {}
        self._made: deque[float] = deque()
        self._lock = threading.Lock()  # the clips
        self._desk = threading.Lock()  # collecting and reporting
        self._slots = threading.BoundedSemaphore(2)
        if self.dir.is_dir():  # clips of an earlier run: their names were in memory only
            for f in self.dir.glob("*"):
                f.unlink(missing_ok=True)

    # Speech -------------------------------------------------------------------------------------------------------

    def speech_problem(self, channel: ChannelRecord) -> str | None:
        """None if this channel's announcements are spoken; otherwise why it plays its chime only."""
        if channel.params.get("speech") is False:
            return "chime only (set on the channel)"
        return speech_mod.unavailable(self.settings)

    def clip_file(self, token: str) -> Path | None:
        if not TOKEN_RE.fullmatch(token or ""):
            return None
        with self._lock:
            known = any(c.token == token and c.state == "ready" for c in self._clips.values())
        path = self.dir / f"{token}.mp3"
        return path if known and path.is_file() else None

    def _clip(self, text: str) -> tuple[str | None, str]:
        """(token, state) of the clip for `text`, starting it if needed. state: ready, making or failed."""
        now = self.monotonic()
        with self._lock:
            self._expire(now)
            clip = self._clips.get(text)
            if clip is not None and (clip.state != "failed" or now - clip.at < FAILED_RETRY_S):
                return (clip.token if clip.state == "ready" else None), clip.state
            while self._made and now - self._made[0] > 3600:
                self._made.popleft()
            if len(self._made) >= SYNTH_PER_HOUR:
                self.last_speech_error = f"more than {SYNTH_PER_HOUR} clips in an hour: chime only for now"
                return None, "failed"
            self._made.append(now)
            clip = _Clip(secrets.token_urlsafe(16), "making", now)
            self._clips[text] = clip
        if self.background:
            threading.Thread(target=self._make, args=(text, clip), name="speech", daemon=True).start()
        else:
            self._make(text, clip)
        return (clip.token if clip.state == "ready" else None), clip.state

    def _make(self, text: str, clip: _Clip) -> None:
        with self._slots:
            try:
                mp3 = self.synthesize(text)
                self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                tmp = self.dir / f"{clip.token}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(mp3)
                tmp.replace(self.dir / f"{clip.token}.mp3")
                state, error = "ready", None
            except speech_mod.SpeechError as e:
                state, error = "failed", str(e)
            except Exception as e:  # a bug or a disk problem: the board still plays its chime
                log.exception("voice clip failed")
                state, error = "failed", f"clip failed ({type(e).__name__})"
        with self._lock:
            clip.state = state
            if error:
                self.last_speech_error = error[:200]
                log.warning("voice clip not made", extra={"error": error[:200]})

    def _expire(self, now: float) -> None:
        for text, clip in list(self._clips.items()):
            if now - clip.at > CLIP_TTL_S:
                del self._clips[text]
                for suffix in (".mp3", ".tmp"):
                    (self.dir / f"{clip.token}{suffix}").unlink(missing_ok=True)

    # Collect, report, test ----------------------------------------------------------------------------------------

    def collect(self, conn: sqlite3.Connection, tz: dt.tzinfo | None = None) -> dict[str, Any]:
        """What the board should say now (at most ITEMS_MAX), oldest first. Marks the board as listening."""
        with self._desk:
            return self._collect(conn, tz)

    def _collect(self, conn: sqlite3.Connection, tz: dt.tzinfo | None) -> dict[str, Any]:
        now = self.clock.now()
        self.seen_at = now
        notes, incidents = NotificationRepository(conn, self.clock), IncidentRepository(conn, self.clock)
        relations: dict[str, list[Relation]] | None = None
        items: list[dict[str, Any]] = []
        waiting = False
        pending: set[int] = set()
        for item in notes.due(now, limit=20, pull=True):
            why = _why_not(notes, incidents, item, now)
            if why is not None:
                notes.supersede(item.id, why)
                continue
            pending.add(item.id)
            if len(items) >= ITEMS_MAX:
                continue
            said = self._said.get(item.id)
            if said is None or self.monotonic() - said.first_at > TEXT_TTL_S:
                if item.event == "test":
                    test_text = TEST_TEXTS.get(self.settings.voice_persona, TEST_TEXT)
                    said = _Said(test_text, TEST_SCREEN, "test", self.monotonic())
                else:
                    incident = incidents.get(item.incident_id or "")
                    if incident is None:
                        continue
                    if relations is None:
                        relations = correlations(conn, self.clock)
                    cause = probable_cause(relations.get(incident.id, []))
                    words = speech_text(item.event, incident, now, tz, cause, self.settings.voice_persona)
                    said = _Said(words, screen_text(item.event, incident), chime_for(item.event, item.severity),
                                 self.monotonic())  # fmt: skip
                self._said[item.id] = said
            channel = notes.channel(item.channel_id)
            token, state = (None, "off") if channel is None or self.speech_problem(channel) else self._clip(said.text)
            if state == "making" and self.monotonic() - said.first_at < CLIP_WAIT_S:
                waiting = True
                continue
            entry: dict[str, Any] = {"id": item.id, "event": item.event, "severity": item.severity,
                                     "chime": said.chime, "text": said.screen,
                                     "said": said.text[:SAID_MAX]}  # fmt: skip
            if item.incident_id and item.event != "test":
                entry["incident"] = item.incident_id  # console v3: the takeover screen can acknowledge it
            if token:
                entry["clip"] = CLIP_PATH + token + ".mp3"
            items.append(entry)
        for stale in set(self._said) - pending:
            del self._said[stale]
        return {"items": items, "retry_in_s": RETRY_SOON_S if waiting else 0}

    def report(self, conn: sqlite3.Connection, ids: list[int], ok: bool, error: str | None) -> int:
        """The board played (or could not play) these announcements. Returns how many were recorded."""
        with self._desk:
            return self._report(conn, ids, ok, error)

    def _report(self, conn: sqlite3.Connection, ids: list[int], ok: bool, error: str | None) -> int:
        now = self.clock.now()
        notes = NotificationRepository(conn, self.clock)
        recorded = 0
        for notification_id in dict.fromkeys(ids):
            item = notes.get(notification_id)
            channel = notes.channel(item.channel_id) if item else None
            if item is None or channel is None or channel.kind != "board" or item.status != "PENDING":
                continue
            said = self._said.get(item.id)
            text = said.text if said else (item.message or "")
            if ok:
                notes.mark_sent(item.id, text, now)
                notes.channel_result(channel.id, None, now)
                self._said.pop(item.id, None)
            else:
                problem = "the board could not play it: " + (error or "no reason given")
                retry = BOARD_RETRY_S[item.attempts] if item.attempts < len(BOARD_RETRY_S) else None
                notes.mark_failed_attempt(item.id, text, problem, now,
                                          now + dt.timedelta(seconds=retry) if retry else None)  # fmt: skip
                notes.channel_result(channel.id, problem, now)
            recorded += 1
        return recorded

    def queue_test(self, conn: sqlite3.Connection) -> int:
        """A test announcement on every enabled board channel. Returns how many were queued."""
        notes = NotificationRepository(conn, self.clock)
        now = self.clock.now()
        boards = [c for c in notes.channels(enabled_only=True) if c.kind == "board"]
        for channel in boards:
            notes.enqueue_test(channel.id, now)
        return len(boards)

    def status(self, channel: ChannelRecord) -> dict[str, Any]:
        """For the dashboard: is the board asking for its announcements, and can they be spoken?"""
        now = self.clock.now()
        listening = self.seen_at is not None and (now - self.seen_at).total_seconds() <= LISTENING_S
        return {
            "listening": listening,
            "last_seen_at": isoformat_z(self.seen_at) if self.seen_at else None,
            "speech_problem": self.speech_problem(channel),
            "last_speech_error": self.last_speech_error,
        }
