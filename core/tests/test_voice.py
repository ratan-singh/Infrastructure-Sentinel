"""The board's spoken alerts (ADR-0021): the board channel, what the board says, the clips, and the board's API."""

from __future__ import annotations

import array
import datetime as dt
import http.server
import json
import logging
import math
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

import infra_sentinel.notify.board as board
from conftest import T0, bearer
from infra_sentinel.app import _logged_path, create_app
from infra_sentinel.clock import FixedClock
from infra_sentinel.config import Settings
from infra_sentinel.db.connection import Database
from infra_sentinel.db.migrate import load_migrations, migrate
from infra_sentinel.db.repositories.incidents import IncidentRepository
from infra_sentinel.db.repositories.notifications import PULL_KINDS_SQL, NotificationRepository
from infra_sentinel.domain.states import CheckState, Severity
from infra_sentinel.incidents import evaluate_incidents
from infra_sentinel.notifier import Notifier, NotifyPolicy
from infra_sentinel.notify import PULL_KINDS, ChannelConfigError, normalize_channel, speech
from infra_sentinel.selfhealth import check_self
from test_incidents import POLICY, S, _status, add_channel, add_check, rerun_checks, result, settle, statuses

FAKE_MP3 = b"\xff\xf3\x84\xc4" + bytes(300)


def incident(**over: Any) -> Any:
    base = {"title": "board-ping failing", "resource_name": "board-ping",
            "summary": "0/3 replies (expected 3 replies, average below 1000 ms)", "severity": Severity.CRITICAL,
            "started_at": "2026-11-25T12:17:00+00:00", "resolved_at": None}  # fmt: skip
    return SimpleNamespace(**(base | over))


# --- What the board says --------------------------------------------------------------------------------------------


def test_spoken_words() -> None:
    assert board.spoken_name("lab-pi-1 OFFLINE") == "lab pi 1 offline"
    assert board.spoken_name("lab-pi-1-harness-api failing") == "lab pi 1 harness api failing"
    assert board.spoken_summary("0/3 replies (expected 3 replies, average below 1000 ms)") == "0 of 3 replies"
    assert (board.spoken_summary("connection failed: No route to host (expected HTTP 200 within 3000 ms)")
            == "connection failed: No route to host")  # fmt: skip
    assert board.spoken_summary("HTTP 503 in 12.5 ms") == "HTTP 503 in 12.5 milliseconds"
    assert board.spoken_summary("no report for 3 min") == "no report for 3 minutes"
    assert board.spoken_duration(dt.timedelta(seconds=30)) == "less than a minute"
    assert board.spoken_duration(dt.timedelta(minutes=1)) == "1 minute"
    assert board.spoken_duration(dt.timedelta(hours=17, minutes=38)) == "17 hours 38 minutes"
    assert board.spoken_duration(dt.timedelta(days=2, hours=1, minutes=5)) == "2 days 1 hour"


def test_speech_text_per_event() -> None:
    now = dt.datetime(2026, 11, 25, 13, 17, tzinfo=dt.UTC)
    utc = dt.UTC
    assert (board.speech_text("opened", incident(), now, utc)
            == "Sentinel alert. Critical: board ping failing. 0 of 3 replies. Since 12:17.")  # fmt: skip
    with_cause = board.speech_text("opened", incident(), now, utc, cause="lab-pi-1 OFFLINE")
    assert with_cause.endswith("Since 12:17. Likely cause: lab pi 1 offline.")
    reminder = "Sentinel reminder. board ping failing is still critical after 1 hour, and not acknowledged."
    assert board.speech_text("reminder", incident(), now, utc) == reminder
    resolved = incident(resolved_at="2026-11-25T12:20:30+00:00")
    assert (
        board.speech_text("resolved", resolved, now, utc) == "Sentinel. Resolved: board ping failing, after 3 minutes."
    )
    assert board.speech_text("escalated", incident(), now, utc).startswith(
        "Sentinel alert. board ping is now critical."
    )
    assert (board.speech_text("opened", incident(severity=Severity.WARNING, summary=""), now, utc)
            == "Sentinel alert. Warning: board ping failing. Since 12:17.")  # fmt: skip
    assert board.speech_text("opened", incident(title="café failing"), now, utc).isascii()
    with pytest.raises(ValueError):
        board.speech_text("test", incident(), now, utc)


def test_butler_wording() -> None:
    """The default persona: the same news in the words of a calm, discreet AI butler."""
    now = dt.datetime(2026, 11, 25, 13, 17, tzinfo=dt.UTC)
    utc = dt.UTC

    def say(event: str, cause: str | None = None, **over: Any) -> str:
        return board.speech_text(event, incident(**over), now, utc, cause, persona="butler")

    assert say("opened") == "Pardon the interruption. Board ping is failing. 0 of 3 replies. This began at 12:17."
    assert say("opened", "lab-pi-1 is offline: this service runs on it").endswith(
        "This began at 12:17. Most likely, lab pi 1 is offline: this service runs on it."
    )
    assert (say("opened", severity=Severity.WARNING, summary="")
            == "If I may, a word of caution. Board ping is failing. This began at 12:17.")  # fmt: skip
    assert say("escalated") == "Pardon the interruption. Board ping is now critical. 0 of 3 replies."
    assert say("reopened") == "I'm afraid board ping is failing again. 0 of 3 replies."
    assert say("reminder") == ("A gentle reminder: board ping is failing, still critical after 1 hour, and no one has "
                               "acknowledged it yet.")  # fmt: skip
    assert say("resolved", resolved_at="2026-11-25T12:20:30+00:00") == (
        "Good news: board ping has recovered, after 3 minutes."
    )
    host = {"resource_name": "lab-pi-1", "summary": "no report for 3 min"}
    assert board.spoken_subject(incident(title="lab-pi-1 OFFLINE", **host)) == "lab pi 1 is offline"
    assert board.spoken_subject(incident(title="lab-pi-1: no current data", **host)) == "lab pi 1 has stopped reporting"
    assert board.spoken_subject(incident(title="web degraded", resource_name="web")) == "web is degraded"
    forecast = incident(title="lab-pi-1: disk / heading for 90%", resource_name="lab-pi-1")
    assert board.spoken_subject(forecast) == "lab pi 1: disk / heading for 90%"
    assert say("opened", title="caf\u00e9 failing", resource_name="caf\u00e9").isascii()
    with pytest.raises(ValueError):
        say("test")


def test_screen_text_and_chimes() -> None:
    assert board.screen_text("opened", incident()) == "CRITICAL board-ping failing"
    assert board.screen_text("reminder", incident()) == "REMINDER board-ping failing - still CRITICAL"
    assert board.screen_text("resolved", incident()) == "RESOLVED board-ping failing"
    long = board.screen_text("opened", incident(title="x" * 120 + "é"))
    assert len(long) == 80 and long.isascii()
    assert [board.chime_for(e, s) for e, s in [("opened", "CRITICAL"), ("reminder", "CRITICAL"), ("opened", "WARNING"),
                                              ("resolved", "CRITICAL"), ("test", None)]] == [
        "critical", "critical", "warning", "resolved", "test"]  # fmt: skip


def test_board_channel_config() -> None:
    assert normalize_channel("board", {}) == {"speech": True}
    assert normalize_channel("board", {"speech": False}) == {"speech": False}
    with pytest.raises(ChannelConfigError, match="unknown parameters"):
        normalize_channel("board", {"url": "http://x"})
    with pytest.raises(ChannelConfigError, match="speech must be"):
        normalize_channel("board", {"speech": "yes"})
    expected = "(" + ", ".join(f"'{k}'" for k in PULL_KINDS) + ")"
    assert expected == PULL_KINDS_SQL


# --- Speech ---------------------------------------------------------------------------------------------------------


def sine(amplitude: int, seconds: float = 0.5, freq: int = 440) -> bytes:
    n = int(speech.SAMPLE_RATE * seconds)
    return array.array("h", (int(amplitude * math.sin(2 * math.pi * freq * i / speech.SAMPLE_RATE))
                             for i in range(n))).tobytes()  # fmt: skip


def test_boost_is_louder_and_never_clips() -> None:
    quiet = array.array("h", sine(4000))
    loud = speech.boost(quiet.tobytes())
    ceiling = 10 ** (speech.CEILING_DB / 20) * 32767

    def rms(a: array.array[int]) -> float:
        return math.sqrt(sum(x * x for x in a) / len(a))

    assert len(loud) == len(quiet)
    assert rms(loud) > 3.5 * rms(quiet)  # +12 dB on a quiet tone, below the ceiling
    hot = speech.boost(sine(30000))
    assert max(abs(x) for x in hot) <= ceiling + 1  # the limiter holds the peaks
    assert len(speech.boost(b"")) == 0


def test_mp3_frames() -> None:
    mp3 = speech.to_mp3(speech.boost(sine(8000)))
    assert len(mp3) > 1000 and mp3[0] == 0xFF and mp3[1] & 0xE0 == 0xE0  # MPEG frame sync


class FakeProvider(http.server.BaseHTTPRequestHandler):
    status = 200
    seen: ClassVar[list[tuple[str, dict[str, Any], str]]] = []

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeProvider.seen.append((self.path, body, self.headers.get("Authorization", "")))
        payload = sine(6000, 0.3) if self.status == 200 else b'{"error": {"message": "bad key sk-test-123"}}'
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def provider() -> Iterator[str]:
    FakeProvider.status, FakeProvider.seen = 200, []
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeProvider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    server.shutdown()


def speech_settings(settings: Settings, tmp_path: Path, base_url: str = "https://api.openai.com/v1") -> Settings:
    key = tmp_path / "openai.key"
    key.write_text("sk-test-123\n")
    key.chmod(0o600)
    return settings.model_copy(update={"ai_enabled": True, "ai_key_file": key, "ai_base_url": base_url})


def test_synthesize_with_the_provider(settings: Settings, tmp_path: Path, provider: str) -> None:
    s = speech_settings(settings, tmp_path, provider)
    assert speech.unavailable(s) is None
    mp3 = speech.synthesize(s, "Sentinel alert.")
    assert mp3[0] == 0xFF
    ((path, body, auth),) = FakeProvider.seen
    assert path == "/v1/audio/speech" and auth == "Bearer sk-test-123"
    assert body == {"model": "gpt-4o-mini-tts", "voice": "onyx", "input": "Sentinel alert.",
                    "instructions": speech.BUTLER, "response_format": "pcm"}  # fmt: skip
    announcer = s.model_copy(update={"voice_persona": "announcer", "voice_name": "alloy"})
    speech.synthesize(announcer, "Sentinel alert.")
    assert FakeProvider.seen[-1][1]["voice"] == "alloy" and FakeProvider.seen[-1][1]["instructions"] == speech.ANNOUNCE
    FakeProvider.status = 401
    with pytest.raises(speech.SpeechError) as e:
        speech.synthesize(s, "again")
    assert "HTTP 401" in str(e.value) and "sk-test-123" not in str(e.value)
    s.ai_key_file.chmod(0o644)  # type: ignore[union-attr]
    with pytest.raises(speech.SpeechError, match="chmod 600"):
        speech.synthesize(s, "again")


def test_speech_needs_the_ai_provider(settings: Settings) -> None:
    assert "SENTINEL_AI_ENABLED" in (speech.unavailable(settings) or "")
    with pytest.raises(speech.SpeechError, match="no API key file"):
        speech.synthesize(settings, "x")


# --- The board channel ----------------------------------------------------------------------------------------------


class Synth:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.fail: Exception | None = None
        self.gate: threading.Event | None = None

    def __call__(self, text: str) -> bytes:
        if self.gate is not None:
            self.gate.wait(5)
        self.texts.append(text)
        if self.fail:
            raise self.fail
        return FAKE_MP3


class Ticker:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def synth() -> Synth:
    return Synth()


@pytest.fixture
def desk(settings: Settings, clock: FixedClock, tmp_path: Path, synth: Synth) -> board.BoardVoice:
    voice = board.BoardVoice(speech_settings(settings, tmp_path), clock, synthesize=synth)
    voice.background = False
    voice.monotonic = Ticker()
    return voice


@pytest.fixture
def notifier(db: Database, clock: FixedClock) -> Iterator[Notifier]:
    n = Notifier(db, clock, NotifyPolicy(tz=dt.UTC))
    yield n
    n.shutdown()


def collect(db: Database, desk: board.BoardVoice) -> dict[str, Any]:
    with db.connect() as conn:
        return desk.collect(conn, dt.UTC)


def report(db: Database, desk: board.BoardVoice, ids: list[int], ok: bool = True, error: str | None = None) -> int:
    with db.connect() as conn:
        return desk.report(conn, ids, ok, error)


def fail(db: Database, clock: FixedClock, notifier: Notifier, check: Any, seconds: int) -> None:
    result(db, clock, check, CheckState.FAIL, "connection failed: No route to host")
    tick(db, clock, notifier, seconds)


def tick(db: Database, clock: FixedClock, notifier: Notifier, seconds: int) -> None:
    for _ in range(seconds // 10):
        clock.advance(10 * S)
        rerun_checks(db, clock)
        settle(notifier, evaluate_incidents(db, clock, POLICY))


def board_channel(db: Database, clock: FixedClock, min_severity: Severity = Severity.CRITICAL,
                  speech_on: bool = True) -> str:  # fmt: skip
    return add_channel(db, clock, "board-voice", "", min_severity, kind="board", params={"speech": speech_on})


def test_the_board_says_each_event_once_and_confirms_it(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice, synth: Synth
) -> None:
    channel = board_channel(db, clock)
    check = add_check(db, clock, "board-ping")
    fail(db, clock, notifier, check, 80)
    assert statuses(db, clock) == [("opened", "PENDING", None)]  # never pushed: the board collects it

    first = collect(db, desk)
    (item,) = first["items"]
    assert first["retry_in_s"] == 0
    assert item["event"] == "opened" and item["chime"] == "critical" and item["severity"] == "CRITICAL"
    assert item["text"] == "CRITICAL board-ping failing"
    assert synth.texts == ["Pardon the interruption. Board ping is failing. Connection failed: No route to host. "
                           f"This began at {clock.now().astimezone(dt.UTC) - 80 * S:%H:%M}."]  # fmt: skip
    # Console v3 (ADR-0022): the takeover screen shows what was said and can acknowledge the incident it names.
    assert item["said"] == synth.texts[0] and item["incident"].startswith("inc_")
    token = item["clip"].removeprefix(board.CLIP_PATH).removesuffix(".mp3")
    clip = desk.clip_file(token)
    assert clip is not None and clip.read_bytes() == FAKE_MP3 and clip.stat().st_mode & 0o777 == 0o600
    assert collect(db, desk)["items"] == first["items"]  # still offered until confirmed; the clip is reused
    assert len(synth.texts) == 1

    assert report(db, desk, [item["id"]]) == 1
    assert statuses(db, clock) == [("opened", "SENT", None)]
    with db.connect() as conn:
        notes = NotificationRepository(conn, clock)
        assert notes.get(item["id"]).message == synth.texts[0]  # type: ignore[union-attr]
        assert notes.channel(channel).last_success_at is not None  # type: ignore[union-attr]
    assert collect(db, desk)["items"] == []
    assert report(db, desk, [item["id"]]) == 0  # a repeated confirmation changes nothing

    tick(db, clock, notifier, 3600)  # an hour later, not acknowledged: a reminder
    (reminder,) = collect(db, desk)["items"]
    assert reminder["event"] == "reminder" and reminder["text"] == "REMINDER board-ping failing - still CRITICAL"
    assert synth.texts[-1].startswith("A gentle reminder: board ping is failing, still critical after 1 hour")
    report(db, desk, [reminder["id"]])

    result(db, clock, check, CheckState.PASS, "HTTP 200")
    tick(db, clock, notifier, 200)
    (resolved,) = collect(db, desk)["items"]
    assert resolved["event"] == "resolved" and resolved["chime"] == "resolved"
    assert synth.texts[-1].startswith("Good news: board ping has recovered, after 1 hour")
    report(db, desk, [resolved["id"]])
    assert [s[:2] for s in statuses(db, clock)] == [("opened", "SENT"), ("reminder", "SENT"), ("resolved", "SENT")]


def test_an_absent_board_holds_nothing_up_and_hears_only_what_still_matters(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice
) -> None:
    board_channel(db, clock)
    a, b = add_check(db, clock, "svc-a"), add_check(db, clock, "svc-b")
    fail(db, clock, notifier, a, 80)
    fail(db, clock, notifier, b, 80)
    tick(db, clock, notifier, 20 * 60)  # the board is away for 20 minutes
    with db.connect() as conn:
        notes = NotificationRepository(conn, clock)
        assert notes.overdue(clock.now()) == 0  # waiting for the board is not a stuck dispatcher
        assert notes.due(clock.now()) == [] and len(notes.due(clock.now(), pull=True)) == 2
    health = check_self(db, clock, T0, load_migrations(), _status(clock))
    assert next(c for c in health.components if c.name == "notifications").state.value == "HEALTHY"

    result(db, clock, a, CheckState.PASS, "HTTP 200")  # svc-a recovers while the board is away
    tick(db, clock, notifier, 200)
    assert ("opened", "SUPERSEDED", "resolved before it was sent") in statuses(db, clock)
    assert ("resolved", "SUPERSEDED", "the channel was never told it was open") in statuses(db, clock)
    (only,) = collect(db, desk)["items"]  # back: only what is still true, with its time
    assert only["text"] == "CRITICAL svc-b failing"


def test_acknowledged_incidents_are_not_announced(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice
) -> None:
    board_channel(db, clock)
    fail(db, clock, notifier, add_check(db, clock), 80)
    with db.connect() as conn:
        (inc,) = IncidentRepository(conn, clock).active()
        IncidentRepository(conn, clock).acknowledge(inc.id, "test", None)
    assert collect(db, desk)["items"] == []
    assert statuses(db, clock) == [("opened", "SUPERSEDED", "acknowledged before the board said it")]


def test_board_failures_are_retried_then_failed(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice
) -> None:
    channel = board_channel(db, clock)
    fail(db, clock, notifier, add_check(db, clock), 80)
    for wait in (*board.BOARD_RETRY_S, None):
        (item,) = collect(db, desk)["items"]
        report(db, desk, [item["id"]], ok=False, error="speaker busy")
        if wait:
            assert collect(db, desk)["items"] == []  # not before the retry time
            clock.advance(dt.timedelta(seconds=wait))
    with db.connect() as conn:
        notes = NotificationRepository(conn, clock)
        failed = notes.get(item["id"])
        assert failed is not None and failed.status == "FAILED" and failed.attempts == 4
        assert failed.error == "the board could not play it: speaker busy"
        assert notes.channel(channel).failing  # type: ignore[union-attr]


def test_clips_are_awaited_briefly_then_skipped(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice, synth: Synth
) -> None:
    board_channel(db, clock)
    fail(db, clock, notifier, add_check(db, clock), 80)
    desk.background, synth.gate = True, threading.Event()
    first = collect(db, desk)
    assert first == {"items": [], "retry_in_s": board.RETRY_SOON_S}  # held back while the clip is made
    synth.gate.set()
    for _ in range(200):
        if desk._clips and next(iter(desk._clips.values())).state == "ready":
            break
        threading.Event().wait(0.01)
    (item,) = collect(db, desk)["items"]
    assert "clip" in item

    slow = Synth()
    slow.gate = threading.Event()  # never set: the clip does not come
    desk.synthesize = slow
    report(db, desk, [item["id"]])
    fail(db, clock, notifier, add_check(db, clock, "other"), 80)
    assert collect(db, desk)["items"] == []
    desk.monotonic.now += board.CLIP_WAIT_S + 1  # type: ignore[attr-defined]
    (late,) = collect(db, desk)["items"]
    assert "clip" not in late and late["chime"] == "critical"  # said with the chime and the text alone
    slow.gate.set()


def test_speech_failures_fall_back_to_the_chime(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice, synth: Synth
) -> None:
    board_channel(db, clock)
    synth.fail = speech.SpeechError("the speech provider did not answer usefully: HTTP 500")
    fail(db, clock, notifier, add_check(db, clock), 80)
    (item,) = collect(db, desk)["items"]
    assert "clip" not in item
    assert desk.last_speech_error == "the speech provider did not answer usefully: HTTP 500"
    assert len(synth.texts) == 1
    collect(db, desk)
    assert len(synth.texts) == 1  # a failed sentence is not retried at once


def test_chime_only_channel_and_speech_off(
    db: Database, clock: FixedClock, notifier: Notifier, settings: Settings, synth: Synth
) -> None:
    board_channel(db, clock, speech_on=False)
    fail(db, clock, notifier, add_check(db, clock), 80)
    off = board.BoardVoice(settings, clock, synthesize=synth)  # AI off: no speech either
    (item,) = collect(db, off)["items"]
    assert "clip" not in item and synth.texts == []
    with db.connect() as conn:
        channel = NotificationRepository(conn, clock).channels()[0]
    assert off.status(channel)["speech_problem"] == "chime only (set on the channel)"
    assert off.status(channel)["listening"] is True


def test_synthesis_is_rate_limited(db: Database, clock: FixedClock, desk: board.BoardVoice, synth: Synth) -> None:
    for i in range(board.SYNTH_PER_HOUR):
        assert desk._clip(f"sentence {i}")[1] == "ready"
    assert desk._clip("one more") == (None, "failed")
    assert "clips in an hour" in (desk.last_speech_error or "")
    desk.monotonic.now += 3601  # type: ignore[attr-defined]
    assert desk._clip("one more")[1] == "ready"


def test_tests_expire_and_paused_channels_are_skipped(
    db: Database, clock: FixedClock, notifier: Notifier, desk: board.BoardVoice
) -> None:
    board_channel(db, clock)
    with db.connect() as conn:
        assert desk.queue_test(conn) == 1
    (item,) = collect(db, desk)["items"]
    assert item["event"] == "test" and item["chime"] == "test" and item["text"] == board.TEST_SCREEN
    assert "incident" not in item and item["said"]  # a test names no incident
    clock.advance(dt.timedelta(minutes=11))
    settle(notifier)
    assert statuses(db, clock) == [("test", "SUPERSEDED", "the board did not collect it within 10 minutes")]
    with db.connect() as conn:
        NotificationRepository(conn, clock).set_channel_enabled("board-voice", False, "test")
        assert desk.queue_test(conn) == 0


def test_the_notifier_never_sends_to_the_board(db: Database, clock: FixedClock, notifier: Notifier) -> None:
    channel = board_channel(db, clock)
    with db.connect() as conn:
        record = NotificationRepository(conn, clock).channel(channel)
    with pytest.raises(ValueError, match="collects its messages"):
        notifier.send_test(record)  # type: ignore[arg-type]


# --- API ------------------------------------------------------------------------------------------------------------


@pytest.fixture
def voice_client(settings: Settings, db: Database, clock: FixedClock, tmp_path: Path, synth: Synth
                 ) -> Iterator[TestClient]:  # fmt: skip
    app = create_app(speech_settings(settings, tmp_path), clock=clock, run_scheduler=False)
    app.state.runtime.voice.synthesize = synth
    app.state.runtime.voice.background = False
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def test_board_voice_through_the_api(voice_client: TestClient, admin_token: str, device_token: str) -> None:
    c = voice_client
    assert c.get("/api/v1/device/voice").status_code == 401
    assert c.post("/api/v1/device/voice/test", headers=bearer(device_token)).status_code == 409  # no channel yet
    bad = c.post("/api/v1/notifications/channels", headers=bearer(admin_token),
                 json={"name": "b", "kind": "board", "url": "http://127.0.0.1/"})  # fmt: skip
    assert bad.status_code == 422
    telegram = {"name": "t", "kind": "telegram", "chat_id": "1", "speech": True}
    assert c.post("/api/v1/notifications/channels", headers=bearer(admin_token), json=telegram).status_code == 422
    added = c.post("/api/v1/notifications/channels", headers=bearer(admin_token),
                   json={"name": "board-voice", "kind": "board", "min_severity": "CRITICAL"})  # fmt: skip
    assert added.status_code == 200
    view = added.json()
    assert view["kind"] == "board" and view["speech"] is True and view["board"]["listening"] is False
    assert view["board"]["speech_problem"] is None

    test = c.post(f"/api/v1/notifications/channels/{view['id']}/test", headers=bearer(admin_token))
    assert test.json() == {"delivered": False, "queued": True, "error": None}
    body = c.get("/api/v1/device/voice", headers=bearer(device_token)).json()
    (item,) = body["items"]
    assert item["event"] == "test" and body["v"] == 1
    clip = c.get(item["clip"])  # no token: the board's player cannot send one
    assert clip.status_code == 200 and clip.headers["content-type"] == "audio/mpeg" and clip.content == FAKE_MP3
    assert c.post("/api/v1/device/voice/played", headers=bearer(device_token), json={"ids": []}).status_code == 422
    assert c.post("/api/v1/device/voice/played", headers=bearer(device_token),
                  json={"ids": [item["id"]], "ok": True, "error": "café"}).status_code == 422  # fmt: skip
    played = c.post("/api/v1/device/voice/played", headers=bearer(device_token),
                    json={"ids": [item["id"]], "ok": True})  # fmt: skip
    assert played.json() == {"v": 1, "recorded": 1}

    listing = c.get("/api/v1/notifications", headers=bearer(admin_token)).json()
    (channel,) = listing["channels"]
    assert channel["board"]["listening"] is True and channel["last_success_at"] is not None
    (sent,) = listing["notifications"]
    assert sent["status"] == "SENT" and sent["message"] == board.TEST_TEXTS["butler"]

    queued = c.post("/api/v1/device/voice/test", headers=bearer(device_token))
    assert queued.status_code == 200 and queued.json()["queued"] == 1


def test_clip_names_are_credentials(voice_client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="infra_sentinel.access")
    path = "/api/v1/device/voice/clips/" + "a" * 22 + ".mp3"
    assert voice_client.get(path).status_code == 404
    logged = [getattr(r, "path", None) for r in caplog.records if r.name == "infra_sentinel.access"]
    assert logged == ["/api/v1/device/voice/clips/***"]
    assert _logged_path("/api/v1/device/voice/clips/x.mp3") == "/api/v1/device/voice/clips/***"
    assert _logged_path("/api/v1/device/voice") == "/api/v1/device/voice"
    codes = [voice_client.get(path).status_code for _ in range(25)]
    assert codes[-1] == 429  # guessing names is throttled like failed authentication


# --- CLI and migration ----------------------------------------------------------------------------------------------


def test_cli_board_channel(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    import infra_sentinel.cli as cli

    env = tmp_path / "sentinel.env"
    env.write_text(f"SENTINEL_DATA_DIR={tmp_path / 'data'}\n")
    env.chmod(0o600)
    args = ["--env-file", str(env)]
    assert cli.main([*args, "db", "migrate"]) == 0
    assert cli.main([*args, "notify", "add", "--name", "b", "--kind", "board", "--url", "http://x"]) != 0
    assert cli.main([*args, "notify", "add", "--name", "t", "--kind", "telegram", "--chime-only"]) != 0
    capsys.readouterr()
    assert cli.main([*args, "notify", "add", "--name", "board-voice", "--kind", "board", "--chime-only",
                     "--min-severity", "critical"]) == 0  # fmt: skip
    assert "Sentinel app is open with voice alerts on" in capsys.readouterr().out
    assert cli.main([*args, "notify", "test", "board-voice"]) == 0
    assert "test queued for board-voice" in capsys.readouterr().out
    assert cli.main([*args, "notify", "list"]) == 0
    assert "board" in capsys.readouterr().out


def test_migration_keeps_channels_and_history(tmp_path: Path, clock: FixedClock) -> None:
    db = Database(tmp_path / "data" / "sentinel.sqlite3")
    shipped = load_migrations()
    migrate(db, tmp_path / "backups", clock, "test", migrations=shipped[:8])
    with db.connect() as conn:
        conn.execute("INSERT INTO notification_channels (id, name, kind, params, min_severity, created_at, created_by)"
                     " VALUES ('ch_0000abcd', 'phone', 'telegram', '{}', 'WARNING', 'x', 'test')")  # fmt: skip
        conn.execute("INSERT INTO notifications (channel_id, event, created_at, not_before, status)"
                     " VALUES ('ch_0000abcd', 'test', 'x', 'x', 'SENT')")  # fmt: skip
        conn.commit()
    migrate(db, tmp_path / "backups", clock, "test")
    with db.connect() as conn:
        assert [tuple(r) for r in conn.execute("SELECT id, kind FROM notification_channels")] == [
            ("ch_0000abcd", "telegram")
        ]
        assert [tuple(r) for r in conn.execute("SELECT id, channel_id FROM notifications")] == [(1, "ch_0000abcd")]
        repo = NotificationRepository(conn, clock)
        assert repo.add_channel("board-voice", "board", {"speech": True}, Severity.CRITICAL, "test").kind == "board"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
